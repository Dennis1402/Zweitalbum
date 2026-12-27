"""Sicherung: Abgleich mit Google Drive, Hochladen, Nachprüfen und der Hintergrund-Thread."""
import hashlib, json, mimetypes, os, random, sqlite3, threading, time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any
import requests
from config import CHECK_BYTES, CHUNK, DAY, DRIVE, FOLDER, HOST, UPLOAD, UPLOADS
from drive import ApiError, Halt, Lost, Paused, change, check, find, folder, google, http, info, move, pages, paths, quoted, reserve, token
from immich import (DumpError, Shrunk, bad, dumps_in, newest_dump, no_access, open_original, present, print_of, same_size,
                    scan, watch_access, within)
from store import PENDING, UNCHECKED, backup_state, get, live, lock, log, put, q, together, wake

active: dict[int, str] = {}
moved: deque[tuple[float, int]] = deque(maxlen=5000)  # laufende Uploads und zuletzt übertragene Datenmengen

# ---------- Abgleich mit Google Drive ----------

FORGET = "done=NULL, fid=NULL, place=NULL, session=NULL, newid=NULL, md5=NULL, size=NULL, checked=NULL, tries=0, next=0"

def forget(aid):
    """Kopie fehlt oder passt nicht: Die Datei wird neu gesichert."""
    q("DELETE FROM media WHERE id=? AND gone=1", aid)
    q("UPDATE media SET " + FORGET + " WHERE id=?", aid)

def compare(page, seen, place, started):
    """Vergleicht eine Seite der Dateiliste von Google mit der eigenen Liste. Gibt zurück, wie viele Kopien verändert sind."""
    found: dict[str, list[dict[str, Any]]] = {}
    altered = 0
    for f in page:
        aid = (f.get("appProperties") or {}).get("immichId")
        if aid:
            found.setdefault(aid, []).append(f)
    rows = q("SELECT rowid, id, kind, path, fid, done, md5, newid FROM media WHERE id IN (" + ",".join("?" * len(found)) + ")",
             *found)
    for row, aid, kind, path, fid, done, md5, newid in rows:
        for f in found[aid]:
            if fid == f["id"]:
                seen[row] = 1
                if done is None or kind == "DB":
                    continue
                if md5 is None:  # vor 1.2.0 gesichert: Inhalt der Kopie merken, Vergleich folgt später
                    q("UPDATE media SET md5=?, size=? WHERE id=?", f.get("md5Checksum"), f.get("size"), aid)
                elif f.get("md5Checksum", md5) != md5:  # in Drive verändert: Datei dort bleibt, Original kommt neu dazu
                    forget(aid)
                    altered += 1
            elif fid is None and kind == "DB":
                q("UPDATE media SET fid=? WHERE id=?", f["id"], aid)
                fid = f["id"]
            elif newid == f["id"]:  # eigener, noch nicht bestätigter Upload: upload() vergleicht den Inhalt genau
                continue
            elif fid is None and same_size(path, f.get("size")):  # Stand verloren: vorhandene Kopie übernehmen
                fid = f["id"]
                seen[row] = 1
                q("UPDATE media SET fid=?, place=?, done=?, md5=?, size=?, checked=NULL, session=NULL, newid=NULL,"
                  " error=NULL, tries=0 WHERE id=?", fid,
                  place((f.get("parents") or [""])[0]) + "/" + f["name"], started, f.get("md5Checksum"), f["size"], aid)
    return altered

def index():
    """Gleicht die eigene Liste mit dem ab, was wirklich in Drive liegt."""
    about = check(http.get(DRIVE + "/about", headers=token(), timeout=60, params={
        "fields": "user(emailAddress,permissionId),storageQuota(limit,usage)"})).json()
    live["quota"] = about.get("storageQuota")
    put("email", about["user"].get("emailAddress", ""))
    if get("account") != about["user"]["permissionId"]:  # anderes Konto: alles neu prüfen
        q("UPDATE media SET error=NULL, " + FORGET)
        live["ids"] = []
        put("account", about["user"]["permissionId"])
    started = time.time()
    folders = {f["id"]: f for page in pages(f"mimeType='{FOLDER}'", "id,name,parents,createdTime") for f in page}

    def place(i):
        parts: list[str] = []
        while i in folders and len(parts) < 50:
            parts.insert(0, folders[i]["name"])
            i = (folders[i].get("parents") or [""])[0]
        return "/".join(parts)

    chosen, twins = paths(folders)
    with together():
        q("DELETE FROM kv WHERE k LIKE 'f:%'")
        for path, i in chosen.items():
            put("f:" + path, i)
        put("twins", json.dumps(twins))
    if twins:
        log(f"In Google Drive gibt es {len(twins)} Ordner mehrfach. Verwendet wird jeweils der älteste.")
    top = q("SELECT MAX(rowid) FROM media")[0][0] or 0
    seen, altered = bytearray(top + 1), 0
    for page in pages(f"mimeType!='{FOLDER}'", "id,name,parents,md5Checksum,size,appProperties"):
        with together():
            altered += compare(page, seen, place, started)
    # In Drive verschwunden: erneut sichern, aber nur, wenn Google das auf Nachfrage bestätigt
    missing, last = [], 0
    while rows := q("SELECT rowid, id, fid FROM media WHERE rowid>? AND rowid<=? AND done<? ORDER BY rowid LIMIT 5000",
                    last, top, started - 3600):
        last = rows[-1][0]
        missing += [(aid, fid) for row, aid, fid in rows if not seen[row]]
    sample = missing if len(missing) <= 20 else random.sample(missing, 20)
    gone = [x for x in sample if not info(x[1])]
    if len(missing) > 20:  # Ist nur ein Teil der Stichprobe weg, war die Liste unvollständig: einzeln nachfragen
        gone = missing if len(gone) == len(sample) else [x for x in missing[:1000] if not info(x[1])]
    with together():
        for aid, _ in gone:
            forget(aid)
    log(f"Abgleich mit Google Drive: {sum(seen)} gefunden, {len(gone)} fehlen, {altered} dort verändert")

# ---------- Hochladen ----------

def received(r):
    return int(r.headers.get("Range", "bytes=0--1").split("-", 1)[1]) + 1

def state_of(f):
    st = os.fstat(f.fileno())
    return st.st_size, st.st_mtime_ns, st.st_ctime_ns

CHANGED = "Die Datei hat sich während der Sicherung geändert, neuer Versuch folgt"

def temporary(r):
    """Antwort, nach der sich ein angefangener Upload fortsetzen lässt."""
    return r.status_code != 401 and bool(for_all(ApiError(r)))

class Sums:
    """MD5 zum Vergleich mit Google, SHA-1 zum Vergleich mit Immich."""
    def __init__(self):
        self.md5, self.sha1 = hashlib.md5(usedforsecurity=False), hashlib.sha1(usedforsecurity=False)

    def add(self, data):
        self.md5.update(data)
        self.sha1.update(data)

    def read(self, f, start, end, gently=False):
        f.seek(start)
        while start < end:
            began = time.time()
            data = f.read(min(CHUNK, end - start))
            if not data:
                raise RuntimeError(CHANGED)
            self.add(data)
            start += len(data)
            if gently:  # beim Nachprüfen höchstens die halbe Zeit lesen und auf Wunsch sofort aufhören
                if interrupted() or get("rescan") == "1":  # auch „Jetzt synchronisieren“ wartet nicht auf ein langes Video
                    raise Paused()
                time.sleep(min(time.time() - began, 1))
        return self

def interrupted():
    return get("paused") == "1" or not get("refresh")

def remark(sums, mark):
    """Hinweis, wenn der Inhalt nicht zu der Prüfsumme passt, die Immich beim Hinzufügen gespeichert hat."""
    if mark and mark.startswith("sha1:") and mark != "sha1:" + sums.sha1.hexdigest():
        return "Weicht von der Prüfsumme in Immich ab: Das Original wurde nachträglich verändert oder ist beschädigt."

def upload(row):
    """Sichert eine Datei. Als gesichert gilt sie nur, wenn Google genau die gelesenen Bytes bestätigt."""
    aid, name, kind, target, path, fid, done, session, tries, newid, mark = row
    if fid and done is not None:
        move(fid, target, name)
        return {}
    if kind != "DB":
        fid = None  # eine vorhandene Kopie wird nie überschrieben
    elif fid and not info(fid):
        raise Lost()
    with open_dump(path) if kind == "DB" else open_original(path) as f:
        before = state_of(f)
        size = before[0]
        if not size:
            raise RuntimeError("Die Datei ist leer")
        if kind == "DB" and not fid and newid and info(newid):  # angelegt, aber die Antwort ging verloren
            fid = newid
        if kind != "DB" and (session or tries or newid):  # früherer Versuch: Kam die Datei doch vollständig an?
            there = info(newid) if newid else None
            if there and not there.get("md5Checksum"):
                there = None
            if there or not newid:
                sums = Sums().read(f, 0, size)
                match = newid if there and there["md5Checksum"] == sums.md5.hexdigest() else None
                if not match and not newid:
                    match = find("appProperties has { key='immichId' and value=" + quoted(aid) + " }",
                                 sums.md5.hexdigest())
                if state_of(f) != before:
                    raise RuntimeError(CHANGED)
                if match:
                    move(match, target, name)
                    return {"fid": match, "md5": sums.md5.hexdigest(), "size": size, "warn": remark(sums, mark)}
            if there:
                discard(aid, newid)
                session = newid = None
        offset, res, sums = 0, None, Sums()
        if session:
            r = http.put(session, headers={"Content-Range": f"bytes */{size}"}, timeout=60)
            if r.status_code in (200, 201):
                res, offset = r, size
            elif r.status_code == 308 and received(r) < size:
                offset = received(r)
            elif temporary(r):
                check(r)
            else:  # abgelaufen oder unbrauchbar: von vorn
                session = None
            sums.read(f, 0, offset)
        if not session:
            headers = {**token(), "X-Upload-Content-Length": str(size)}
            mime = mimetypes.guess_type(name)[0]
            if mime:
                headers["X-Upload-Content-Type"] = mime
            meta = {"name": name, "appProperties": {"immichId": aid}}
            if not fid:
                meta["parents"] = [folder(target)]
                newid = newid or reserve()
                if newid:
                    meta["id"] = newid
            r = http.request("PATCH" if fid else "POST", UPLOAD + ("/" + fid if fid else ""), headers=headers, json=meta,
                             timeout=60, params={"uploadType": "resumable", "fields": "id,md5Checksum,size,trashed"})
            if r.status_code == 409 and newid:  # vergeben, zum Beispiel an eine Kopie im Papierkorb
                q("UPDATE media SET newid=NULL WHERE id=?", aid)
                raise RuntimeError("Google hat den Upload abgelehnt, neuer Versuch folgt")
            session = google(check(r).headers["Location"])
            q("UPDATE media SET session=?, newid=? WHERE id=?", session, newid, aid)
        while res is None:
            if interrupted():  # auch nach dem Trennen sofort aufhören
                raise Paused()
            f.seek(offset)
            data = f.read(min(CHUNK, size - offset))
            if not data:
                raise RuntimeError(CHANGED)
            r = http.put(session, data=data, timeout=600,
                         headers={"Content-Range": f"bytes {offset}-{offset + len(data) - 1}/{size}"})
            if 400 <= r.status_code < 500 and not temporary(r):  # Sitzung ungültig: beim nächsten Mal neu
                q("UPDATE media SET session=NULL WHERE id=?", aid)
            check(r, (200, 201, 308))
            end = received(r) if r.status_code == 308 else size
            if end <= offset:
                raise RuntimeError("Google hat keine Daten angenommen, neuer Versuch folgt")
            sums.add(data[:end - offset])
            moved.append((time.time(), end - offset))
            offset, res = end, r if r.status_code != 308 else None
        changed = state_of(f) != before
    there = res.json()
    if there.get("trashed"):  # der Zielordner liegt im Papierkorb: Ordner neu suchen, Datei neu sichern
        q("DELETE FROM kv WHERE k LIKE 'f:%'")
        q("UPDATE media SET session=NULL, newid=NULL WHERE id=?", aid)
        raise RuntimeError("Der Zielordner liegt im Papierkorb von Google Drive, neuer Versuch folgt")
    if not there.get("md5Checksum"):
        there = info(there["id"]) or {}
        if not changed and not there.get("md5Checksum"):
            raise RuntimeError("Google hat keine Prüfsumme genannt, neuer Versuch folgt")
    if changed or there.get("md5Checksum") != sums.md5.hexdigest():
        if kind == "DB":  # wird an derselben Stelle ersetzt, Drive behält die früheren Fassungen
            q("UPDATE media SET session=NULL WHERE id=?", aid)
        elif there.get("id"):
            discard(aid, there["id"])
        raise RuntimeError(CHANGED if changed else "Die Prüfsumme stimmt nicht, die Datei wird neu hochgeladen")
    return {"fid": there["id"], "md5": there["md5Checksum"], "size": size, "warn": remark(sums, mark)}

def open_dump(path):
    if not within(os.path.realpath(path), os.path.realpath(HOST)):
        raise RuntimeError("Das Datenbank-Backup liegt außerhalb von /mnt")
    return open(path, "rb")

def discard(aid, fid):
    """Eine nachweislich falsche eigene Kopie kommt in den Papierkorb von Drive. Endgültig gelöscht wird nie etwas."""
    q("UPDATE media SET session=NULL, newid=? WHERE id=?", fid, aid)  # scheitert das Folgende, geht es später damit weiter
    change(fid, {"trashed": True})
    q("UPDATE media SET newid=NULL WHERE id=?", aid)

def set_aside(aid, fid, name):
    """Das Original hat sich geändert: Die bisherige Kopie bleibt als frühere Fassung in Drive."""
    stem, ext = os.path.splitext(name)
    change(fid, {"name": f"{stem} (frühere Fassung bis {time.strftime('%Y-%m-%d')}){ext}",
                 "appProperties": {"immichId": None, "immichFrueher": aid}})

def explain(e):
    if isinstance(e, FileNotFoundError):
        return "Datei nicht gefunden: " + str(e.filename).replace(HOST, "/mnt", 1)
    if isinstance(e, PermissionError):
        return "Kein Leserecht: " + str(e.filename).replace(HOST, "/mnt", 1)
    if isinstance(e, OSError) and e.errno in (5, 116):
        return "Lesefehler auf dem Datenträger. Prüfe den Pool in TrueNAS. " + str(e.filename or "").replace(HOST, "/mnt", 1)
    if isinstance(e, requests.exceptions.SSLError):
        return "Die Verbindung zu Google ist nicht vertrauenswürdig (Zertifikat ungültig). Stimmt die Uhrzeit auf dem TrueNAS?"
    if isinstance(e, (requests.ConnectionError, requests.Timeout)):
        return "Keine Verbindung zu Google. Neuer Versuch folgt automatisch."
    if isinstance(e, sqlite3.Error) or isinstance(e, OSError) and e.errno == 28:
        return ("Der Speicher für die App-Daten ist voll." if "full" in str(e) or isinstance(e, OSError)
                else "Die eigene Datenbank lässt sich nicht beschreiben. Starte die App neu.")
    if isinstance(e, (KeyError, TypeError, requests.RequestException)) or type(e) is ValueError and not str(e).endswith("."):
        return "Google hat unerwartet geantwortet. Neuer Versuch folgt automatisch."
    if isinstance(e, json.JSONDecodeError):
        return "Google hat unerwartet geantwortet. Neuer Versuch folgt automatisch."
    return str(e)[:300]

def rest(message, seconds=None):
    """Hält alles an, bis die Zeit um ist oder jemand etwas anklickt. Ohne Vorgabe wird die Pause jedes Mal länger."""
    if seconds is None:
        seconds = min(15 * 2 ** live["strikes"], 3600) * random.uniform(0.75, 1.25)
        live["strikes"] = min(live["strikes"] + 1, 12)
    live["problem"] = message
    nap(seconds)

def nap(seconds):
    """Wartet, bis die Zeit um ist oder jemand etwas anklickt. Gelöscht wird das Signal erst nach dem Warten: Ein Klick
    während der Arbeit beendet so die nächste Pause, statt verloren zu gehen."""
    wake.wait(seconds)
    wake.clear()

def wanted():
    """Holt den Wunsch nach einem vollen Abgleich ab. In einem Schritt, damit kein gleichzeitiger Klick überschrieben wird."""
    with lock:
        asked = get("rescan") == "1"
        if asked:
            put("rescan", "0")
    return asked

RATE = {"rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded", "uploadLimitExceeded", "sharingRateLimitExceeded",
        "backendError", "internalError"}

def source_gone():
    """Fehlt nur eine Datei oder gleich alles? Dann ist vermutlich das Dataset nicht eingehängt."""
    top = q("SELECT MAX(rowid) FROM media")[0][0] or 1
    pick = "SELECT path FROM media WHERE rowid>=? AND gone=0 AND kind<>'DB' LIMIT 1"
    picks = [q(pick, random.randint(1, top)) for _ in range(20)]
    paths = {p[0][0] for p in picks if p}
    return len(paths) > 2 and not any(map(present, paths))

def for_all(e):
    """Betrifft der Fehler alle Dateien? Dann als Halt zurückgeben."""
    if isinstance(e, Halt):
        return e
    if isinstance(e, (requests.ConnectionError, requests.Timeout)):
        return Halt(explain(e))
    if isinstance(e, sqlite3.Error):
        return Halt(explain(e), 300)
    if isinstance(e, ApiError):
        if e.status == 401:
            live["exp"] = 0
            return Halt("Google hat die Anmeldung nicht angenommen. Neuer Versuch folgt automatisch.")
        if e.reason == "storageQuotaExceeded":
            return Halt("Dein Google-Speicher ist voll. Neuer Versuch in einer Stunde.", 3600)
        if e.status == 429 or e.status >= 500 or e.reason in RATE:
            return Halt(f"Google ist gerade überlastet oder bremst ({e.reason or e.status}). Es geht automatisch weiter.")
    if isinstance(e, (OSError, RuntimeError)) and source_gone():
        return Halt(no_access() or "Der Immich-Ordner ist gerade nicht erreichbar. Ist das Dataset eingehängt?", 300)

def transfer(row):
    """Sichert eine Datei und hält das Ergebnis fest. Gibt einen Halt zurück, wenn alle pausieren sollen."""
    aid, name, _, target = row[:4]
    active[threading.get_ident()] = name
    try:
        r = upload(row)
        if r:
            q("UPDATE media SET done=?, fid=?, place=?, md5=?, size=?, checked=?, warn=?, error=NULL, session=NULL, newid=NULL,"
              " tries=0 WHERE id=?", time.time(), r["fid"], target + "/" + name, r["md5"], r["size"], time.time(), r["warn"], aid)
        else:
            q("UPDATE media SET place=?, error=NULL, tries=0 WHERE id=?", target + "/" + name, aid)
        live.update(problem="", strikes=0)
    except Paused:
        pass
    except Lost:
        forget(aid)
    except Exception as e:
        if isinstance(e, ApiError) and e.status == 404:  # Ordner in Drive entfernt: beim nächsten Mal neu suchen
            q("DELETE FROM kv WHERE k LIKE 'f:%'")
        halt, tries = for_all(e), row[8] + 1
        if not halt:
            q("UPDATE media SET error=?, tries=?, next=? WHERE id=?", explain(e), tries,
              time.time() + min(30 * 2 ** min(tries - 1, 10), 6 * 3600) * random.uniform(0.75, 1.25), aid)
        elif halt.seconds is None:  # vorübergehend: Datei ans Ende der Schlange, damit eine einzelne nicht alle aufhält
            q("UPDATE media SET error=?, tries=? WHERE id=?", explain(e) if tries > 3 else None, tries, aid)
        return halt
    finally:
        active.pop(threading.get_ident(), None)

def send(pool, rows):
    """Lädt mehrere Dateien gleichzeitig hoch und hört gemeinsam auf, sobald es ein Problem für alle gibt."""
    halts: list[Halt] = []

    def one(row):
        if not halts and not interrupted() and get("rescan") != "1":
            halt = transfer(row)
            if halt:
                halts.append(halt)

    list(pool.map(one, rows))
    if halts:
        worst = max(halts, key=lambda h: h.seconds or 0)
        log("Pause: " + str(worst).split("(")[0].strip())
        rest(str(worst), worst.seconds)

def recheck():
    """Vergleicht Originale mit ihren Kopien: geänderte sofort, vor 1.2.0 gesicherte nach und nach im Leerlauf."""
    columns = "SELECT id, name, path, fid, md5, mark, checked FROM media WHERE next<? AND " + UNCHECKED
    rows = q(columns + "checked<0 LIMIT 20", time.time()) or q(columns + "checked IS NULL LIMIT 20", time.time())
    today = time.strftime("%Y-%m-%d")
    day, used = (get("check_day") or "- 0").split()
    used = int(used) if day == today else 0
    for aid, name, path, fid, md5, mark, checked in rows:
        if interrupted() or get("rescan") == "1" or checked is None and used > CHECK_BYTES:
            return False
        active[0] = "Nachprüfen: " + name
        try:
            with open_original(path) as f:
                before = state_of(f)
                sums = Sums().read(f, 0, before[0], gently=True)
                if state_of(f) != before:
                    raise RuntimeError(CHANGED)
        except (OSError, RuntimeError) as e:  # später noch einmal, die Kopie bleibt solange, wie sie ist
            halt = for_all(e)  # nur einmal fragen: Die Stichprobe dahinter ist zufällig
            if halt:
                raise halt from e
            q("UPDATE media SET next=?, warn=? WHERE id=?", time.time() + 6 * 3600,
              "Der Vergleich mit dem Original ist nicht möglich. " + explain(e), aid)
            continue
        finally:
            active.pop(0, None)
        used += before[0]
        put("check_day", f"{today} {used}")
        if sums.md5.hexdigest() == md5:
            q("UPDATE media SET checked=?, warn=? WHERE id=?", time.time(), remark(sums, mark), aid)
            continue
        try:
            if info(fid):
                set_aside(aid, fid, name)
        except ApiError as e:
            if for_all(e):
                raise
        forget(aid)
        log("Ein Original weicht von seiner Kopie ab und wird zusätzlich neu gesichert")
    return bool(rows)

def refresh_list(force):
    """Übernimmt neue Datenbank-Backups. Ist eines unbrauchbar, gilt das nächstältere oder die bisherige Liste weiter."""
    while True:
        dump = newest_dump()
        if not force and dump == live.get("read"):
            break
        try:
            active[0] = "Dateiliste wird gelesen"
            look = print_of(dump)  # vor dem Lesen: Schreibt Immich noch daran, sieht die Datei danach anders aus
            scan(dump)
        except DumpError as e:
            bad[dump] = (look, str(e))
            log("Datenbank-Backup unbrauchbar: " + str(e))
            continue
        except Shrunk as e:
            log(str(e))
        finally:
            active.pop(0, None)
        bad.pop(dump, None)
        live["read"] = dump
        break
    newest = dumps_in(os.path.dirname(dump))[-1]
    if newest in bad and newest != dump:
        put("bad", bad[newest][1])
    else:
        q("DELETE FROM kv WHERE k='bad'")

def cycle(pool, seen):
    force = wanted() or time.time() - seen["index"] > DAY
    if force or time.time() - seen["list"] > 300:
        try:
            trouble = ""
            try:
                refresh_list(force)
            except (RuntimeError, OSError) as e:  # ohne neue Liste geht es mit der bisherigen weiter
                trouble = isinstance(e, PermissionError) and no_access() or explain(e)
            if force:
                active[0] = "Abgleich mit Google Drive"
                index()
                seen["index"] = time.time()
                backup_state()
        except Exception:
            put("rescan", "1")
            raise
        finally:
            active.pop(0, None)
        seen["list"] = time.time()
        live["trouble"] = trouble
        live["problem"] = ""
    rows = q("SELECT id,name,kind,folder,path,fid,done,session,tries,newid,mark FROM media WHERE " + PENDING +
             " AND next<? ORDER BY tries, taken LIMIT 60", time.time())
    if rows:
        send(pool, rows)
    elif not recheck():
        nap(20)

def worker():
    """Hält die Sicherung am Leben. Endet run() doch einmal, zum Beispiel weil der Pool kurz weg ist und schon die Behandlung
    eines Fehlers scheitert, geht es nach einer Minute weiter. Docker startet eine App nicht neu, nur weil sie „unhealthy“ ist."""
    os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)  # andere Apps auf dem TrueNAS gehen vor
    while True:
        try:
            run()
        except Exception as e:
            log(f"Unerwarteter Fehler im Hintergrund ({type(e).__name__}), neuer Anlauf in einer Minute")
            live["problem"] = "Unerwarteter Fehler. Die Sicherung startet in einer Minute von selbst neu."
            nap(60)

def run():
    seen = {"index": 0.0, "list": 0.0}
    looked = None
    with ThreadPoolExecutor(UPLOADS, thread_name_prefix="upload") as pool:
        while True:
            try:
                turn = get("source"), time.time() // 300  # gleich nach dem Start, nach jedem Ordnerwechsel und alle 5 Minuten
                if turn != looked or live["access"]:
                    looked, closed = turn, live["access"]
                    watch_access()
                    if closed and not live["access"]:
                        seen["list"] = 0.0  # Dateiliste gleich neu lesen, damit auch alte Hinweise verschwinden
                if not (get("refresh") and get("source")) or get("paused") == "1":
                    nap(5)
                    continue
                cycle(pool, seen)
            except Paused:
                pass
            except Exception as e:
                halt = for_all(e) or Halt(explain(e))
                log("Pause: " + (str(halt).split("(")[0].strip() if isinstance(e, (Halt, ApiError)) else type(e).__name__))
                rest(str(halt), halt.seconds)

work = threading.Thread(target=worker, daemon=True)
