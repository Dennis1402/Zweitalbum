"""Immich: Datenordner finden, Datenbank-Backups lesen und Originale öffnen. Alles nur lesend."""
import errno, glob, gzip, heapq, json, os, re, sqlite3, stat, time, zlib
from datetime import datetime, timezone
from typing import Any
from config import DAY, HELP, HOST, MONTHS
from store import WORK, again, db, get, in_photo, live, lock, log, put, q, together

PARTS = {"upload", "uploads", "library", "thumbs", "profile", "encoded-video", "video", "backups"}

def named(dump):
    """Zeit im Dateinamen eines Datenbank-Backups. Anders als die Dateizeit ändert sie sich beim Kopieren nicht."""
    m = re.search(r"backup-(?:(\d{8}T\d{6})|(\d{13}))", os.path.basename(dump))
    try:
        if m:
            return datetime.strptime(m[1], "%Y%m%dT%H%M%S").timestamp() if m[1] else int(m[2]) / 1000
    except (ValueError, OverflowError):
        pass
    try:
        return os.path.getmtime(dump)
    except OSError:  # gerade gelöscht oder nicht lesbar: zählt als ältestes, statt die ganze Suche abzubrechen
        return 0

def made(dump):
    """Alter eines Datenbank-Backups. Die Dateizeit ist genauer, weil im Namen die Zeitzone fehlt."""
    written = named(dump)
    try:
        changed = os.path.getmtime(dump)
    except OSError:  # der Name ist sichtbar, die Datei aber nicht erreichbar oder gerade gelöscht
        return written
    return changed if abs(changed - written) < 1.5 * DAY else written

def dumps_in(d):
    """Datenbank-Backups, die direkt in diesem Ordner liegen, das neueste zuletzt."""
    return sorted(glob.glob(glob.escape(d) + "/immich-db-backup-*.sql.gz"), key=named)

def same_size(path, size):
    """Schneller Vergleich, bevor eine vorhandene Kopie übernommen wird. Der genaue Vergleich folgt später."""
    try:
        return size is not None and os.path.getsize(local(path)[0]) == int(size)
    except (OSError, RuntimeError):
        return False

def shown(p):
    return "/mnt" + p[len(HOST):]

ADVICE = "Lösungen stehen in der Anleitung unter „Leserechte“: " + HELP

def barrier(p, need):
    """Der Ordner oder die Datei auf dem Weg zu p, an der das Leserecht fehlt. None, wenn alles lesbar ist oder p fehlt."""
    try:
        os.stat(p)
    except PermissionError:  # schon ein Ordner darüber ist gesperrt
        up = os.path.dirname(p)
        return barrier(up, os.X_OK) or up
    except OSError:
        return None
    return None if os.access(p, need) else p

def doors(base, dumps):
    """Die Ordner, ohne die nichts geht: Bezeichnung, Pfad und nötiges Recht."""
    for folder in ("", "/library", "/upload", "/uploads", "/encoded-video", "/video"):
        yield "den Immich-Ordner", base + folder, os.X_OK
    yield "die Datenbank-Backups von Immich", dumps, os.R_OK | os.X_OK

def needed():
    """Was Zweitalbum lesen können muss: Bezeichnung, Pfad und nötiges Recht. Bei Fotos genügt eine Stichprobe."""
    base = get("source")
    if not base:
        yield "/mnt", HOST, os.R_OK | os.X_OK
        return
    dumps = get("dumps") or base + "/backups"
    yield from doors(base, dumps)
    for dump in dumps_in(dumps)[-1:]:
        yield "die Datenbank-Backups von Immich", dump, os.R_OK
    # Dateien, die schon einmal nicht lesbar waren, und die neuesten
    sample = "SELECT path FROM media WHERE gone=0 AND kind<>'DB' "
    for (path,) in (q(sample + "AND error IS NOT NULL AND (error LIKE 'Kein Leserecht%' OR error LIKE 'Externe Bibliothek%') LIMIT 5")
                    + q(sample + "ORDER BY rowid DESC LIMIT 5")):
        if path.startswith("ext:/mnt/") and not path.startswith("ext:/mnt/.ix-apps/") and ".." not in path.split("/"):
            yield "eine externe Bibliothek von Immich", HOST + path.removeprefix("ext:/mnt"), os.R_OK
            continue
        try:
            yield "Originale von Immich", local(path)[0], os.R_OK
        except RuntimeError:  # falscher oder fehlender Pfad, das steht bei der Datei selbst
            pass

def no_access(places=None):
    """Klare Meldung, wenn Zweitalbum die Dateien von Immich nicht lesen darf, sonst None. Sie steht auch im App-Log und
    nennt deshalb nur Benutzernummern und Rechte, keine Pfade."""
    for what, p, need in needed() if places is None else places:
        closed = barrier(p, need)
        if closed:
            try:
                st = os.stat(closed)
                owner = f"der Besitzer ist {st.st_uid}:{st.st_gid} mit den Rechten {stat.S_IMODE(st.st_mode):03o}"
            except OSError:
                owner = "der Besitzer ist nicht erkennbar"
            return f"Kein Leserecht für {what}: Zweitalbum läuft als {os.getuid()}:{os.getgid()}, {owner}. {ADVICE}"
    return None

def watch_access():
    """Hält für Log und Statusseite fest, ob Immich lesbar ist. Ins Log kommt nur, was sich geändert hat."""
    before, now = live["access"], no_access()
    live["access"] = now
    if now and now != before:
        log(now)
    elif before and not now:
        log("Die Dateien von Immich sind wieder lesbar.")
        again()

def entry(d, dumps_dir=None):
    dumps_dir = dumps_dir or d + "/backups"
    dumps = dumps_in(dumps_dir)
    return {"path": shown(d), "backup": made(dumps[-1]) if dumps else 0, "dumps": dumps_dir,
            "closed": no_access(doors(d, dumps_dir)) or ""}

def detect():
    """Sucht Immich-Datenordner unter /mnt: erkennbar an ihren Unterordnern oder am Datenbank-Backup."""
    roots, loose, denied, seen, end = [], [], 0, 0, time.time() + 60
    todo = [(0, 0, HOST)]  # zuerst, was nach Immich aussieht, dann von oben nach unten
    skip = {".zfs", "upload", "uploads", "thumbs", "encoded-video", "node_modules", "pgData", "System Volume Information"}
    while todo and time.time() < end:
        _, depth, d = heapq.heappop(todo)
        seen += 1
        try:
            subs = [e.name for e in os.scandir(d) if e.is_dir(follow_symlinks=False)]
        except OSError as e:
            denied += isinstance(e, PermissionError)
            continue
        if len(PARTS & set(subs)) >= 3 and {"upload", "uploads", "library"} & set(subs):
            roots.append(d)
        elif dumps_in(d):
            loose.append(d)
        else:
            likely = "immich" in d.lower() or "/.ix-apps" in d
            if depth < (8 if likely else 6):
                for name in subs:
                    if name not in skip and not (name == "docker" and d.endswith("/.ix-apps")):
                        near = likely or "immich" in name.lower() or name == ".ix-apps"
                        heapq.heappush(todo, (0 if near else 1, depth + 1, d + "/" + name))
    found = [entry(d) for d in roots]
    loose.sort(key=lambda d: -made(dumps_in(d)[-1]))
    for d in loose:
        bare = [x for x in found if not x["backup"]]
        if len(bare) == 1:  # Backups liegen in einem eigenen Dataset
            bare[0].update(entry(HOST + bare[0]["path"][4:], d))
        elif os.path.basename(d) == "backups":
            found.append(entry(os.path.dirname(d), d))
    live["folders"] = sorted(found, key=lambda x: -x["backup"])
    try:
        pools = sorted(e.name for e in os.scandir(HOST) if e.is_dir() and not e.name.startswith("."))
    except OSError:
        pools = []
    advice = ""
    if not found and denied:
        advice = f"Zweitalbum läuft als {os.getuid()}:{os.getgid()}. {ADVICE}"
        log(f"Immich nicht gefunden, {denied} Ordner ohne Leserecht. {advice}")
    return {"folders": live["folders"], "seen": seen, "denied": denied, "pools": pools, "timeout": bool(todo), "advice": advice}

def add_folder(path):
    """Prüft einen von Hand eingetragenen Immich-Ordner."""
    path = "/" + path.strip().strip("/")
    d = os.path.realpath(HOST + path.removeprefix("/mnt"))
    if not path.startswith("/mnt/") or not d.startswith(os.path.realpath(HOST) + "/"):
        raise ValueError("Der Pfad muss mit /mnt/ beginnen, zum Beispiel /mnt/tank/immich/data.")
    if barrier(d, os.R_OK | os.X_OK):
        raise RuntimeError(f"Zweitalbum läuft als {os.getuid()}:{os.getgid()} und darf diesen Ordner nicht lesen. {ADVICE}")
    if not os.path.isdir(d):
        raise ValueError("Diesen Ordner gibt es nicht. Achte auf Groß- und Kleinschreibung.")
    d = HOST + d[len(os.path.realpath(HOST)):]
    if os.path.basename(d) in PARTS and not PARTS & set(os.listdir(d)):
        d = os.path.dirname(d)  # Unterordner statt Datenordner gewählt
    if not {"upload", "uploads", "library"} & set(os.listdir(d)):
        raise ValueError("In diesem Ordner liegt kein Immich: Es fehlen die Unterordner „upload“ und „library“.")
    live["folders"] = [entry(d)] + [x for x in live["folders"] if x["path"] != shown(d)]
    return {"folders": live["folders"]}

class DumpError(Exception):
    """Dieses Datenbank-Backup ist nicht verwendbar."""

class Shrunk(Exception):
    """Im neuen Datenbank-Backup fehlen auffällig viele Dateien."""

ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}
NEEDED = {"id", "type", "ownerId", "originalPath", "originalFileName", "localDateTime", "fileCreatedAt", "deletedAt"}

def unescape(v):
    if v == "\\N":
        return None
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[1]), v) if "\\" in v else v

def sort_out(x):
    """Warum eine Datei nicht gesichert wird, sonst None."""
    if not (x.get("id") and x.get("type") and x.get("originalPath")):
        return "invalid"
    if x["deletedAt"]:
        return "trash"
    if x.get("visibility") == "locked":
        return "locked"
    if x["type"] not in ("IMAGE", "VIDEO"):
        return "other"
    return "motion" if in_photo(x["originalPath"]) else None

def mark(x):
    """Woran eine Änderung des Originals zu erkennen ist: Prüfsumme oder, bei externen Dateien, die Änderungszeit."""
    if x.get("libraryId") or "path" in (x.get("checksumAlgorithm") or ""):
        return "zeit:" + (x.get("fileModifiedAt") or "")
    checksum = (x.get("checksum") or "").removeprefix("\\x")
    return "sha1:" + checksum if len(checksum) == 40 else ""

def read_dump(dump, work):
    """Liest die Dateiliste in eine Arbeitsdatei. Erst wenn das Backup nachweislich vollständig ist, zählt sie."""
    want = {b"asset": "asset", b"assets": "asset", b"user": "user", b"users": "user"}
    users, counts, seen = {}, dict.fromkeys(("motion", "trash", "locked", "other", "invalid"), 0), set()
    batch: list[tuple[str, ...]] = []
    cols: list[str] = []
    target = None
    copying = complete = False

    def flush():
        work.executemany("INSERT OR REPLACE INTO roh VALUES(?,?,?,?,?,?,?)", batch)
        batch.clear()

    try:
        raw = open_dump(dump)
    except (RuntimeError, OSError) as e:  # auch eine Verknüpfung ins Leere oder im Kreis und ein Socket
        if isinstance(e, OSError) and e.errno not in (errno.ENOENT, errno.ELOOP, errno.ENXIO):
            raise
        raise DumpError("Die Datei ist keine normale Datei im Backup-Ordner.") from e
    try:
        with gzip.open(raw, "rb") as f:
            for line in f:
                if copying:
                    if line == b"\\.\n":
                        copying, target = False, None
                    elif target:
                        try:
                            values = line.decode().rstrip("\n").split("\t")
                            x = {k: unescape(v) for k, v in zip(cols, values, strict=True)}
                        except ValueError:  # falsche Spaltenzahl oder kein gültiger Text
                            counts["invalid"] += target == "asset"
                            continue
                        if target == "user":
                            users[x.get("id")] = x.get("name")
                            continue
                        reason = sort_out(x)
                        if reason:
                            counts[reason] += 1
                            continue
                        d = capture_date(x)
                        batch.append((x["id"], x["originalFileName"] or os.path.basename(x["originalPath"]), x["type"],
                                      d.isoformat() if d else "", ("ext:" if x.get("libraryId") else "") + x["originalPath"],
                                      x["ownerId"], mark(x)))
                        if len(batch) >= 5000:
                            flush()
                elif line.startswith(b"COPY "):
                    m = re.match(rb'COPY (?:public\."?(\w+)"?|\S+) \((.*)\) FROM stdin;', line)
                    copying, target = bool(m), want.get(m[1]) if m else None
                    if m and target:
                        seen.add(target)
                        cols = [c.strip(' "') for c in m[2].decode().split(",")]
                        lacking = (NEEDED if target == "asset" else {"id", "name"}) - set(cols)
                        if target == "asset" and not {"visibility", "isVisible", "isArchived"} & set(cols):
                            lacking.add("visibility")
                        if lacking:
                            raise DumpError("Immich hat sein Datenbankformat geändert (es fehlt: " + ", ".join(sorted(lacking))
                                            + "). Bitte Zweitalbum aktualisieren.")
                elif line.startswith(b"-- PostgreSQL database dump complete"):
                    complete = seen == {"asset", "user"}
    except (EOFError, zlib.error, gzip.BadGzipFile) as e:
        raise DumpError("Die Datei ist beschädigt oder unvollständig.") from e
    finally:
        raw.close()
    if not complete:
        raise DumpError("Die Datei endet zu früh oder enthält keine Dateiliste.")
    flush()
    return users, counts

def within(p, root):
    return p == root or p.startswith(root.rstrip("/") + "/")

def local(path):
    """Übersetzt einen Immich-Pfad in den Pfad auf dem Datenträger und den Ordner, den er nicht verlassen darf."""
    if ".." in path.split("/"):
        raise RuntimeError("Ungültiger Pfad: " + path)
    host = os.path.realpath(HOST)
    if path.startswith("ext:"):  # gehört laut Immich zu einer externen Bibliothek
        path = path.removeprefix("ext:")
        p = HOST + path[4:]
        # Auch der aufgelöste Pfad: Eine Verknüpfung darf nicht nach .ix-apps zeigen, sonst läse die App fremde App-Daten
        if (not path.startswith("/mnt/") or within(p, HOST + "/.ix-apps") or not os.path.exists(p)
                or within(os.path.realpath(p), host + "/.ix-apps")):
            raise RuntimeError("Externe Bibliothek nicht erreichbar: " + path)
        return p, host
    own = "library|upload|encoded-video"
    m = re.search(rf"(?:^|/)({own})/(?!(?:{own})/)(.*)", path)
    if m:
        base = get("source")
        top, old = f"{base}/{m[1]}", base + "/" + {"library": "library", "upload": "uploads", "encoded-video": "video"}[m[1]]
        if not os.path.exists(f"{top}/{m[2]}") and os.path.exists(f"{old}/{m[2]}"):
            top = old  # ältere TrueNAS-Ordnernamen
        elif not os.path.isdir(top) and not os.path.isdir(old):
            raise RuntimeError(f"Immich-Ordner „{m[1]}“ fehlt: {shown(base)}/{m[1]}")
        return f"{top}/{m[2]}", os.path.realpath(top)
    if path.startswith("/mnt/"):
        return HOST + path[4:], os.path.realpath(get("source"))
    raise RuntimeError("Immich-Ordner nicht gefunden: " + os.path.dirname(path))

def opened(path, root):
    """Öffnet nur eine normale Datei, deren tatsächlich geöffneter Pfad in root und unter /mnt bleibt."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)  # O_NONBLOCK: eine Pipe blockiert nicht
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError("Keine normale Datei: " + shown(path))
        real = os.readlink(f"/proc/self/fd/{fd}")  # der tatsächlich geöffnete Pfad, nicht der behauptete
        if not within(real, root) or not within(real, os.path.realpath(HOST)):
            raise RuntimeError("Der Pfad führt aus dem erlaubten Ordner heraus: " + shown(path))
        return fd, real
    except BaseException:
        os.close(fd)
        raise

def open_original(path):
    """Öffnet ein Original nur lesend. Verknüpfungen nach außen und Sonderdateien werden abgelehnt."""
    p, root = local(path)
    fd, real = opened(p, root)
    if path.startswith("ext:") and within(real, os.path.realpath(HOST) + "/.ix-apps"):
        os.close(fd)
        raise RuntimeError("Externe Bibliothek nicht erreichbar: " + path.removeprefix("ext:"))
    return os.fdopen(fd, "rb")

def open_dump(path):
    """Öffnet ein Datenbank-Backup nur, wenn es eine normale Datei im eigenen Ordner ist."""
    root = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    if not within(root, os.path.realpath(HOST)):
        raise RuntimeError("Das Datenbank-Backup liegt außerhalb von /mnt")
    fd, _ = opened(path, root)
    return os.fdopen(fd, "rb")

def present(path):
    try:
        return os.path.exists(local(path)[0])
    except RuntimeError:
        return False

def render(tpl, d, kind, user):
    if not d:
        return "Immich Backup/Ohne Datum"
    v = {"typ": "Fotos" if kind == "IMAGE" else "Videos", "jahr": f"{d.year:04}", "monat": f"{d.month:02}",
         "monatsname": MONTHS[d.month - 1], "tag": f"{d.day:02}", "benutzer": user.replace("/", "-")}
    parts = (re.sub(r"\{(\w+)\}", lambda m: v.get(str(m[1]), str(m[0])), p).strip() for p in tpl.split("/"))
    return "/".join(["Immich Backup", *(p for p in parts if p not in ("", ".", ".."))])

def capture_date(x):
    for value in (x["localDateTime"], x["fileCreatedAt"]):
        try:  # Immich speichert die Ortszeit der Aufnahme als UTC-Wert
            return datetime.fromisoformat(value).astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            pass

bad: dict[str, tuple[Any, str]] = {}  # Datenbank-Backups, die sich als unbrauchbar erwiesen haben: Pfad -> (Kennzeichen, Grund)

def print_of(dump):
    try:
        st = os.stat(dump)
    except OSError:  # Verknüpfung ins Leere: dann zählt sie selbst
        st = os.lstat(dump)
    return st.st_mtime_ns, st.st_size

def newest_dump():
    """Das neueste Datenbank-Backup, das nicht schon als unbrauchbar bekannt ist."""
    place = get("dumps") or get("source") + "/backups"
    dumps = dumps_in(place)
    if not dumps:
        raise RuntimeError(barrier(place, os.R_OK | os.X_OK) and no_access() or "Immich hat noch kein Datenbank-Backup erstellt. Sobald eines da ist, geht es hier automatisch los"
                           " (normalerweise nachts um 2 Uhr).")
    usable = [d for d in dumps if d not in bad or bad[d][0] != print_of(d)]
    if not usable:
        raise RuntimeError("Keines der Datenbank-Backups von Immich ist lesbar. " + bad[dumps[-1]][1])
    return usable[-1]

def target_name(name, taken, prefix):
    return f"{datetime.fromisoformat(taken):%Y-%m-%d_%H-%M-%S}_{name}" if prefix and taken else name

def scan(dump):
    """Übernimmt die Dateiliste aus einem Datenbank-Backup, aber nur ganz oder gar nicht."""
    if os.path.exists(WORK):
        os.remove(WORK)
    work = sqlite3.connect(WORK, isolation_level=None)
    try:
        work.execute("PRAGMA journal_mode=OFF")
        work.execute("PRAGMA synchronous=OFF")
        work.execute("CREATE TABLE roh(id TEXT PRIMARY KEY, name TEXT, kind TEXT, taken TEXT, path TEXT, owner TEXT, mark TEXT)")
        work.execute("CREATE TABLE neu(id TEXT PRIMARY KEY, name TEXT, kind TEXT, folder TEXT, path TEXT, taken TEXT, mark TEXT)")
        work.execute("BEGIN")
        users, counts = read_dump(dump, work)
        tpl, prefix = get("layout"), get("prefix") == "1"
        work.create_function("ordner", 3, lambda taken, kind, owner: render(
            tpl, datetime.fromisoformat(taken) if taken else None, kind, users.get(owner) or "Unbekannt"), deterministic=True)
        work.create_function("dateiname", 2, lambda name, taken: target_name(name, taken, prefix), deterministic=True)
        work.execute("INSERT INTO neu SELECT id, dateiname(name, taken), kind, ordner(taken, kind, owner), path, taken, mark"
                     " FROM roh")
        work.execute("COMMIT")
        sample = [p for (p,) in work.execute("SELECT path FROM neu WHERE path NOT LIKE 'ext:%' ORDER BY rowid DESC LIMIT 200")]
        total = work.execute("SELECT COUNT(*) FROM neu").fetchone()[0]
    finally:
        work.close()
    if sample and not any(map(present, sample)):
        raise RuntimeError(no_access() or
                           "Im gewählten Immich-Ordner fehlen die Fotos. Bitte in den Einstellungen einen anderen wählen.")
    with lock:
        db.execute("ATTACH DATABASE ? AS liste", (WORK,))
        try:
            merge(dump, total)
        finally:
            db.execute("DETACH DATABASE liste")
            os.remove(WORK)
    put("counts", json.dumps(counts))
    live["dump"] = made(dump)
    log(f"Dateiliste gelesen: {total} zu sichern, " + ", ".join(f"{k} {v}" for k, v in counts.items()))

def merge(dump, total):
    known = q("SELECT COUNT(*) FROM media WHERE gone=0 AND kind<>'DB'")[0][0]
    lost = q("SELECT COUNT(*) FROM media WHERE gone=0 AND kind<>'DB' AND NOT EXISTS"
             " (SELECT 1 FROM liste.neu n WHERE n.id=media.id)")[0][0]
    same_place = get("source_used") in (None, get("source"))
    if same_place and known and get("shrink_ok") != "1" and (not total or lost >= 50 and lost > known * 0.3):
        put("shrink", json.dumps({"known": known, "lost": lost}))
        raise Shrunk(f"Im neuen Immich-Backup fehlen {lost} von {known} Dateien. Die bisherige Liste bleibt vorerst gültig.")
    with together():
        q("INSERT INTO media(id,name,kind,folder,path,taken,mark) SELECT id,name,kind,folder,path,taken,mark FROM liste.neu"
          " WHERE true ON CONFLICT(id) DO UPDATE SET"
          " checked=CASE WHEN media.mark<>'' AND media.mark<>excluded.mark THEN -1 ELSE media.checked END,"
          " error=NULL, tries=0, next=0, name=excluded.name, kind=excluded.kind, folder=excluded.folder,"
          " path=excluded.path, taken=excluded.taken, mark=excluded.mark, gone=0"
          " WHERE media.gone<>0 OR media.path<>excluded.path OR media.name<>excluded.name OR media.folder<>excluded.folder"
          " OR media.mark IS NOT excluded.mark OR media.taken<>excluded.taken OR media.kind<>excluded.kind")
        # in Immich gelöscht: In Drive bleibt die Kopie
        q("DELETE FROM media WHERE done IS NULL AND kind<>'DB' AND NOT EXISTS (SELECT 1 FROM liste.neu n WHERE n.id=media.id)")
        q("UPDATE media SET gone=1 WHERE gone=0 AND kind<>'DB' AND NOT EXISTS (SELECT 1 FROM liste.neu n WHERE n.id=media.id)")
        q("DELETE FROM kv WHERE k IN ('shrink','shrink_ok','skipped')")
        put("source_used", get("source"))
        keep_database(dump)

def keep_database(dump):
    """Merkt das geprüfte Datenbank-Backup zum Hochladen vor: drei Monatsstände, damit ein schlechter nie alle ersetzt."""
    if get("dbcopy") != "1":
        q("DELETE FROM media WHERE kind='DB'")
        return
    month = datetime.fromtimestamp(made(dump), timezone.utc)
    aid = f"db{(month.year * 12 + month.month) % 3}"
    if not q("SELECT 1 FROM media WHERE id=?", aid):
        q("UPDATE media SET id=? WHERE id='db'", aid)  # bis 1.1.0 gab es nur einen Stand
    q("INSERT INTO media(id,name,kind,folder,path,taken) VALUES(?,?,'DB','Immich Backup/Datenbank',?,'')"
      " ON CONFLICT(id) DO UPDATE SET done=NULL, session=NULL, tries=0, next=0, error=NULL, name=excluded.name,"
      " path=excluded.path WHERE path<>excluded.path", aid, os.path.basename(dump), dump)
