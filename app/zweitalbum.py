#!/usr/bin/env python3
"""Zweitalbum: sichert Immich-Originale direkt vom Datenträger nach Google Drive. Die Quelle wird nur gelesen."""
import base64, glob, gzip, hashlib, heapq, hmac, ipaddress, json, mimetypes, os, random, re, secrets, shutil, signal
import socket, sqlite3, stat, sys, threading, time, zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import requests

VERSION = "1.2.0"
HOST = os.environ.get("HOST_DIR", "/host")
DATA = os.environ.get("DATA_DIR", "/data")
PORT = int(os.environ.get("PORT", "8090"))
OAUTH = "https://oauth2.googleapis.com"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
MONTHS = "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()
CHUNK = 8 * 1024 * 1024
DAY = 86400
UPLOADS = 3  # so viele Dateien werden gleichzeitig hochgeladen
CHECK_BYTES = 100 * 10**9  # so viel wird höchstens pro Tag nachgeprüft
SETUP_SECONDS = 3600  # so lange nach dem Start ist die Ersteinrichtung ohne Passwort möglich
ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "").lower().split()
for ext, mime in (("heic", "image/heic"), ("heif", "image/heif"), ("avif", "image/avif"), ("webp", "image/webp"),
                  ("jxl", "image/jxl"), ("dng", "image/x-adobe-dng"), ("mkv", "video/x-matroska"),
                  ("3gp", "video/3gpp"), ("mts", "video/mp2t"), ("m4v", "video/x-m4v")):
    mimetypes.add_type(mime, "." + ext)

# ---------- Speicher ----------

os.umask(0o077)  # Token und Datenbank nur für diesen Dienst lesbar
os.makedirs(DATA, exist_ok=True)
os.environ["SQLITE_TMPDIR"] = DATA  # große Sortierungen nicht im kleinen /tmp des Containers
STATE, COPY, BROKEN, WORK = (DATA + n for n in ("/state.db", "/state-kopie.db", "/state-defekt.db", "/liste.db"))

def healthy(path):
    """Prüft eine Datenbankdatei. Nur echte Schäden zählen, keine vorübergehenden Lesefehler."""
    con = sqlite3.connect(path)
    try:
        return con.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError:
        return False
    finally:
        con.close()

def rescue():
    """Beschädigte Datenbank beiseitelegen und mit der letzten Kopie weitermachen."""
    if not os.path.exists(STATE) or healthy(STATE):
        return False
    os.replace(STATE, BROKEN)
    for extra in ("-wal", "-shm"):
        if os.path.exists(STATE + extra):
            os.remove(STATE + extra)
    if os.path.exists(COPY) and healthy(COPY):
        shutil.copyfile(COPY, STATE)
    return True

rescued = rescue()
db = sqlite3.connect(STATE, check_same_thread=False, isolation_level=None)
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA synchronous=FULL")  # auch nach einem Stromausfall gilt nur, was wirklich gespeichert ist
db.execute("PRAGMA secure_delete=ON")  # gelöschte Token auch auf dem Datenträger überschreiben
lock, search_lock, wake = threading.RLock(), threading.Lock(), threading.Event()

def log(text):
    """Meldungen für das App-Log: nur Zahlen und Fehlerarten, nie Namen, Adressen oder Zugangsdaten."""
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + text, flush=True)

def google(url):
    """Lässt nur die beiden Google-Server zu, mit denen die App sprechen soll."""
    u = urlsplit(url)
    if u.scheme != "https" or u.netloc not in ("oauth2.googleapis.com", "www.googleapis.com"):
        raise RuntimeError(f"Unerwartete Adresse statt Google, nichts gesendet: {u.scheme}://{u.hostname}")
    return url

class Google(requests.Session):
    """Prüft jede Adresse und folgt keinen Umleitungen, damit Token und Dateien nur zu Google gehen."""
    def __init__(self):
        super().__init__()
        self.trust_env = False  # weder Proxy noch .netrc aus der Umgebung übernehmen

    def request(self, method, url, **k):
        return super().request(method, google(url), **{**k, "allow_redirects": False})

class PerThread:
    """Jeder Upload-Thread bekommt seine eigene Verbindung."""
    store = threading.local()

    def __getattr__(self, name):
        if not hasattr(self.store, "session"):
            self.store.session = Google()
        return getattr(self.store.session, name)

http = PerThread()
live = {"current": "", "login": None, "problem": "", "dump": None, "token": "", "exp": 0, "folders": [], "quota": None,
        "strikes": 0, "counts": None, "ids": []}
active, moved = {}, deque(maxlen=5000)  # laufende Uploads und zuletzt übertragene Datenmengen

def q(sql, *a):
    with lock:
        return db.execute(sql, a).fetchall()

@contextmanager
def together():
    """Mehrere Änderungen auf einmal speichern: ganz oder gar nicht."""
    with lock:
        db.execute("BEGIN")
        try:
            yield
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise

# folder/name: Soll-Ablage, place: tatsächliche Ablage in Drive, gone: in Immich gelöscht
q("CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY, name TEXT, kind TEXT, folder TEXT, path TEXT, taken TEXT,"
  " fid TEXT, place TEXT, done REAL, gone INT DEFAULT 0, error TEXT, tries INT DEFAULT 0, next REAL DEFAULT 0,"
  " session TEXT)")
q("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
# Neu seit 1.2.0, ältere Versionen ignorieren diese Spalten:
# md5/size: Inhalt der Kopie in Drive, mark: Prüfsumme oder Änderungszeit laut Immich, warn: Auffälligkeit,
# checked: Original und Kopie verglichen (leer: noch nicht, -1: Original hat sich geändert), newid: reservierte Drive-ID
for column in ("md5 TEXT", "size INT", "mark TEXT", "warn TEXT", "checked REAL", "newid TEXT"):
    if column.split()[0] not in {c[1] for c in q("PRAGMA table_info(media)")}:
        q("ALTER TABLE media ADD COLUMN " + column)

def in_photo(path):
    """Von Immich aus einem Android-Motion-Photo kopiertes Video: steckt bereits im Originalfoto."""
    return bool(re.search(r"(?:^|/)encoded-video/(?:.*/)?[^/]*-MP\.mp4\Z", path))

PENDING = "gone=0 AND (done IS NULL OR place<>folder||'/'||name)"
UNCHECKED = "gone=0 AND done IS NOT NULL AND md5 IS NOT NULL AND kind<>'DB' AND "
q("CREATE INDEX IF NOT EXISTS pending ON media(tries, taken) WHERE " + PENDING)
q("CREATE INDEX IF NOT EXISTS errors ON media(id) WHERE error IS NOT NULL")
q("CREATE INDEX IF NOT EXISTS flagged ON media(id) WHERE warn IS NOT NULL")
q("CREATE INDEX IF NOT EXISTS changed ON media(checked) WHERE checked<0")
q("CREATE INDEX IF NOT EXISTS unchecked ON media(id) WHERE checked IS NULL AND done IS NOT NULL")

def get(k):
    r = q("SELECT v FROM kv WHERE k=?", k)
    return r[0][0] if r else None

def put(k, v):
    q("REPLACE INTO kv VALUES(?,?)", k, v)

def backup_state():
    """Kopie der eigenen Datenbank, damit ein Schaden nicht zur Neueinrichtung zwingt."""
    try:
        copy = sqlite3.connect(COPY + ".neu")
        try:
            db.backup(copy, pages=2000)
        finally:
            copy.close()
        os.replace(COPY + ".neu", COPY)
    except (sqlite3.Error, OSError) as e:
        log(f"Kopie der eigenen Datenbank nicht möglich ({type(e).__name__})")

def tidy():
    """Räumt nach einem Update falsche Fehlereinträge früherer Versionen auf."""
    wrong = [i for i, p in q("SELECT id, path FROM media WHERE done IS NULL AND path LIKE '%encoded-video/%'") if in_photo(p)]
    for i in wrong:
        q("DELETE FROM media WHERE id=?", i)
    if wrong:
        put("skipped", str(len(wrong)))
    q("UPDATE media SET error=NULL, tries=0, next=0 WHERE error LIKE 'Externe Bibliothek ist unter diesem Pfad%'")

tidy()
if rescued:
    log("Die eigene Datenbank war beschädigt. " + ("Weiter mit der letzten Kopie." if get("pw") else "Neue Einrichtung nötig."))
    q("DELETE FROM kv WHERE k LIKE 'sid:%'")  # die Kopie könnte abgemeldete Sitzungen enthalten
    put("rescued", "1")
    put("rescan", "1")

# ---------- Google Drive ----------

class Paused(Exception): pass

class Halt(Exception):
    """Ein Problem, das alle Dateien betrifft: Pause für alle statt Fehler bei jeder einzelnen."""
    def __init__(self, message, seconds=None):
        super().__init__(message)
        self.seconds = seconds

class Lost(Exception):
    """Die Kopie in Drive ist nicht mehr da."""

token_lock, folder_lock, id_lock = threading.Lock(), threading.Lock(), threading.Lock()

class ApiError(Exception):
    def __init__(self, r):
        self.status, self.reason, text = r.status_code, "", r.text[:200]
        try:
            e = r.json()["error"]
            text = e["message"] if isinstance(e, dict) else r.json().get("error_description", e)
            self.reason = e["errors"][0]["reason"] if isinstance(e, dict) else e
        except (ValueError, KeyError, IndexError, TypeError):
            pass
        super().__init__(f"Google meldet {self.status}: {text} {self.reason}".strip()[:300])

def check(r, ok=(200, 201)):
    if r.status_code not in ok:
        raise ApiError(r)
    return r

def token():
    with token_lock:
        if time.time() > live["exp"]:
            r = http.post(OAUTH + "/token", timeout=30, data={
                "client_id": get("cid"), "client_secret": get("secret"),
                "refresh_token": get("refresh"), "grant_type": "refresh_token"})
            if r.status_code in (400, 401) and re.search("invalid_grant|unauthorized_client", r.text):
                q("DELETE FROM kv WHERE k='refresh'")
                raise Halt("Die Google-Anmeldung ist abgelaufen. Bitte neu verbinden.", 5)
            if r.status_code in (400, 401) and "invalid_client" in r.text:
                raise Halt("Google lehnt den Client-Schlüssel ab. Bitte in den Einstellungen prüfen.", 600)
            t = check(r).json()
            live.update(token=t["access_token"], exp=time.time() + int(t["expires_in"]) - 120)
        return {"Authorization": "Bearer " + live["token"]}

def quoted(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

def find(query, md5=None):
    """Sucht eine eigene Datei in Drive, auf Wunsch nur mit genau diesem Inhalt."""
    r = check(http.get(DRIVE + "/files", headers=token(), timeout=60,
                       params={"q": query + " and trashed=false", "fields": "files(id,md5Checksum)"}))
    f = [f["id"] for f in r.json()["files"] if md5 is None or f.get("md5Checksum") == md5]
    return f[0] if f else None

def info(fid):
    """Angaben zu einer Datei in Drive, None wenn sie fehlt oder im Papierkorb liegt."""
    r = check(http.get(f"{DRIVE}/files/{fid}", headers=token(), timeout=60,
                       params={"fields": "id,md5Checksum,size,parents,trashed"}), (200, 404))
    if r.status_code == 404 or r.json().get("trashed"):
        return None
    return r.json()

def change(fid, body, **params):
    check(http.patch(f"{DRIVE}/files/{fid}", headers=token(), timeout=60, params=params, json=body))

def reserve():
    """Vorab vergebene Drive-ID: Wird ein Upload wiederholt, entsteht damit nie eine zweite Datei."""
    with id_lock:
        if not live["ids"]:
            r = http.get(DRIVE + "/files/generateIds", headers=token(), timeout=60, params={"count": 200, "space": "drive"})
            if r.status_code in (400, 403, 404):
                return None  # dann schützt die Suche nach der Immich-Kennung
            live["ids"] = check(r).json()["ids"]
        return live["ids"].pop()

def folder(path):
    with folder_lock:
        parent, done = "root", ""
        for name in path.split("/"):
            done = (done + "/" + name).strip("/")
            fid = get("f:" + done)
            if not fid:
                fid = find(f"name={quoted(name)} and '{parent}' in parents and mimeType='{FOLDER}'")
            if not fid:
                fid = check(http.post(DRIVE + "/files", headers=token(), timeout=60, json={
                    "name": name, "parents": [parent], "mimeType": FOLDER})).json()["id"]
            put("f:" + done, fid)
            parent = fid
        return parent

def pages(query, fields):
    page = None
    while True:
        r = check(http.get(DRIVE + "/files", headers=token(), timeout=120, params={
            "q": query + " and trashed=false", "pageSize": 1000, "pageToken": page,
            "fields": f"nextPageToken,files({fields})"})).json()
        yield r["files"]
        page = r.get("nextPageToken")
        if not page:
            return

FORGET = "done=NULL, fid=NULL, place=NULL, session=NULL, newid=NULL, md5=NULL, size=NULL, checked=NULL, tries=0, next=0"

def forget(aid):
    """Kopie fehlt oder passt nicht: Die Datei wird neu gesichert."""
    q("DELETE FROM media WHERE id=? AND gone=1", aid)
    q("UPDATE media SET " + FORGET + " WHERE id=?", aid)

def compare(page, seen, place, started):
    """Vergleicht eine Seite der Dateiliste von Google mit der eigenen Liste. Gibt zurück, wie viele Kopien verändert sind."""
    found, altered = {}, 0
    for f in page:
        aid = (f.get("appProperties") or {}).get("immichId")
        if aid:
            found.setdefault(aid, []).append(f)
    rows = q("SELECT rowid, id, kind, path, fid, done, md5 FROM media WHERE id IN (" + ",".join("?" * len(found)) + ")",
             *found)
    for row, aid, kind, path, fid, done, md5 in rows:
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
    started, folders = time.time(), {}
    for page in pages(f"mimeType='{FOLDER}'", "id,name,parents"):
        folders.update((f["id"], (f["name"], (f.get("parents") or [""])[0])) for f in page)

    def place(i):
        parts = []
        while i in folders and len(parts) < 50:
            parts.insert(0, folders[i][0])
            i = folders[i][1]
        return "/".join(parts)

    with together():
        q("DELETE FROM kv WHERE k LIKE 'f:%'")
        for i in folders:
            put("f:" + place(i), i)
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

# ---------- Immich lesen ----------

PARTS = {"upload", "uploads", "library", "thumbs", "profile", "encoded-video", "video", "backups"}

def named(dump):
    """Zeit im Dateinamen eines Datenbank-Backups. Anders als die Dateizeit ändert sie sich beim Kopieren nicht."""
    m = re.search(r"backup-(?:(\d{8}T\d{6})|(\d{13}))", os.path.basename(dump))
    try:
        return datetime.strptime(m[1], "%Y%m%dT%H%M%S").timestamp() if m[1] else int(m[2]) / 1000
    except (TypeError, ValueError, OverflowError):
        return os.path.getmtime(dump)

def made(dump):
    """Alter eines Datenbank-Backups. Die Dateizeit ist genauer, weil im Namen die Zeitzone fehlt."""
    changed = os.path.getmtime(dump)
    return changed if abs(changed - named(dump)) < 1.5 * DAY else named(dump)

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

def entry(d, dumps_dir=None):
    dumps_dir = dumps_dir or d + "/backups"
    dumps = dumps_in(dumps_dir)
    return {"path": shown(d), "backup": made(dumps[-1]) if dumps else 0, "dumps": dumps_dir}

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
        except OSError:
            denied += 1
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
    return {"folders": live["folders"], "seen": seen, "denied": denied, "pools": pools, "timeout": bool(todo)}

def add_folder(path):
    """Prüft einen von Hand eingetragenen Immich-Ordner."""
    path = "/" + path.strip().strip("/")
    d = os.path.realpath(HOST + path.removeprefix("/mnt"))
    if not path.startswith("/mnt/") or not d.startswith(os.path.realpath(HOST) + "/"):
        raise ValueError("Der Pfad muss mit /mnt/ beginnen, zum Beispiel /mnt/tank/immich/data.")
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
    users, counts, batch, seen = {}, dict.fromkeys(("motion", "trash", "locked", "other", "invalid"), 0), [], set()
    target = cols = None
    copying = complete = False

    def flush():
        work.executemany("INSERT OR REPLACE INTO roh VALUES(?,?,?,?,?,?,?)", batch)
        batch.clear()

    try:
        with gzip.open(dump, "rb") as f:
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
                    if target:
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
        if not path.startswith("/mnt/") or within(p, HOST + "/.ix-apps") or not os.path.exists(p):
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

def open_original(path):
    """Öffnet ein Original nur lesend. Verknüpfungen nach außen und Sonderdateien werden abgelehnt."""
    p, root = local(path)
    fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError("Keine normale Datei: " + shown(p))
        real = os.readlink(f"/proc/self/fd/{fd}")  # der tatsächlich geöffnete Pfad, nicht der behauptete
        if not within(real, root) or not within(real, os.path.realpath(HOST)):
            raise RuntimeError("Der Pfad führt aus dem Immich-Ordner heraus: " + shown(p))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise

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
    parts = (re.sub(r"\{(\w+)\}", lambda m: v.get(m[1], m[0]), p).strip() for p in tpl.split("/"))
    return "/".join(["Immich Backup", *(p for p in parts if p not in ("", ".", ".."))])

def capture_date(x):
    for value in (x["localDateTime"], x["fileCreatedAt"]):
        try:  # Immich speichert die Ortszeit der Aufnahme als UTC-Wert
            return datetime.fromisoformat(value).astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            pass

bad = {}  # Datenbank-Backups, die sich als unbrauchbar erwiesen haben: Pfad -> (Kennzeichen, Grund)

def print_of(dump):
    st = os.stat(dump)
    return st.st_mtime_ns, st.st_size

def newest_dump():
    """Das neueste Datenbank-Backup, das nicht schon als unbrauchbar bekannt ist."""
    dumps = dumps_in(get("dumps") or get("source") + "/backups")
    if not dumps:
        raise RuntimeError("Immich hat noch kein Datenbank-Backup erstellt. Sobald eines da ist, geht es hier automatisch los"
                           " (normalerweise nachts um 2 Uhr).")
    usable = [d for d in dumps if bad.get(d, (None,))[0] != print_of(d)]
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
        raise RuntimeError("Im gewählten Immich-Ordner fehlen die Fotos. Bitte in den Einstellungen einen anderen wählen.")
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

# ---------- Hochladen ----------

def move(fid, target, name):
    old = info(fid)
    if not old:
        raise Lost()
    parent, old = folder(target), old.get("parents", [])
    change(fid, {"name": name}, **({} if parent in old else {"addParents": parent, "removeParents": ",".join(old)}))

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
                if interrupted():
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
    wake.wait(seconds)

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
        return Halt("Der Immich-Ordner ist gerade nicht erreichbar. Ist das Dataset eingehängt?", 300)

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
    halts = []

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
            if source_gone():
                raise for_all(e) from e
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
            scan(dump)
        except DumpError as e:
            bad[dump] = (print_of(dump), str(e))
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
    force = get("rescan") == "1" or time.time() - seen["index"] > DAY
    if force or time.time() - seen["list"] > 300:
        put("rescan", "0")
        try:
            trouble = ""
            try:
                refresh_list(force)
            except (RuntimeError, OSError) as e:  # ohne neue Liste geht es mit der bisherigen weiter
                trouble = explain(e)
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
        wake.wait(20)

def worker():
    os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)  # andere Apps auf dem TrueNAS gehen vor
    seen = {"index": 0, "list": 0}
    with ThreadPoolExecutor(UPLOADS, thread_name_prefix="upload") as pool:
        while True:
            wake.clear()
            try:
                if not (get("refresh") and get("source")) or get("paused") == "1":
                    wake.wait(5)
                    continue
                cycle(pool, seen)
            except Paused:
                pass
            except Exception as e:
                halt = for_all(e) or Halt(explain(e))
                log("Pause: " + (str(halt).split("(")[0].strip() if isinstance(e, (Halt, ApiError)) else type(e).__name__))
                rest(str(halt), halt.seconds)

# ---------- Google-Anmeldung ----------

def connect():
    if live["login"] or get("refresh"):
        return
    r = Google().post(OAUTH + "/device/code", timeout=30, data={
        "client_id": get("cid"), "scope": "https://www.googleapis.com/auth/drive.file"})
    if r.status_code in (400, 401):
        raise ValueError("Google kennt diese Client-ID nicht. Prüfe sie in den Einstellungen und achte auf den"
                         " Client-Typ „TVs and Limited Input devices“.")
    d = check(r).json()
    u = urlsplit(d["verification_url"])
    if u.scheme != "https" or u.netloc not in ("www.google.com", "google.com", "accounts.google.com"):
        raise ValueError("Google hat eine unerwartete Anmeldeseite genannt. Bitte später erneut versuchen.")
    live.update(login={"url": d["verification_url"], "code": d["user_code"]}, problem="")
    threading.Thread(target=poll, args=(d,), daemon=True).start()

def poll(d):
    wait, end = d.get("interval", 5), time.time() + d["expires_in"]
    problem = "Der Code ist abgelaufen. Bitte neu verbinden."
    try:
        while time.time() < end:
            time.sleep(wait)
            try:
                r = Google().post(OAUTH + "/token", timeout=30, data={
                    "client_id": get("cid"), "client_secret": get("secret"), "device_code": d["device_code"],
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}).json()
            except (requests.RequestException, ValueError):
                continue  # kurz kein Netz: weiter warten
            if "refresh_token" in r:
                if "drive.file" not in r.get("scope", "drive.file"):
                    problem = "Der Zugriff auf Google Drive wurde nicht erlaubt. Bitte neu verbinden und den Haken setzen."
                    break
                problem = ""
                live["exp"] = 0
                put("rescan", "1")
                put("refresh", r["refresh_token"])
                wake.set()
                break
            if r.get("error") == "slow_down":
                wait += 5
            elif r.get("error") != "authorization_pending":
                problem = {"access_denied": "Die Anmeldung wurde bei Google abgelehnt.",
                           "invalid_client": "Der Client-Schlüssel ist falsch. Bitte in den Einstellungen prüfen.",
                           }.get(r.get("error"), "Google-Anmeldung fehlgeschlagen: " + str(r.get("error")))
                break
    finally:
        live.update(login=None, problem=problem)

def disconnect():
    refresh = get("refresh")
    q("DELETE FROM kv WHERE k IN ('refresh','email')")
    live.update(exp=0, token="", quota=None)
    with lock:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for old in (COPY, BROKEN):  # auch dort steht das Token
        if os.path.exists(old):
            os.remove(old)
    if refresh:
        try:
            r = Google().post(OAUTH + "/revoke", data={"token": refresh}, timeout=15)
            revoked = r.status_code == 200 or "invalid_token" in r.text  # oder war schon ungültig
        except requests.RequestException:
            revoked = False
        if not revoked:
            put("notice", "1")

# ---------- Weboberfläche ----------

def speed():
    """Übertragungsrate der letzten 15 Sekunden."""
    start = time.time() - 15
    return sum(n for at, n in list(moved) if at > start) / 15

def counts():
    """Zählt die Dateien. Bei großen Mediatheken wird das Ergebnis kurz aufgehoben, um den Server zu schonen."""
    kept = live["counts"]
    if kept and time.time() < kept[0]:
        return kept[1]
    began = time.time()
    total, done, latest, photos, checked = q(
        "SELECT COUNT(*), COUNT(done), MAX(done), COALESCE(SUM(kind='IMAGE'),0), COALESCE(SUM(done IS NOT NULL AND checked>0),0)"
        " FROM media WHERE kind<>'DB' AND gone=0")[0]
    todo = q("SELECT COUNT(*) FROM media WHERE kind<>'DB' AND done IS NOT NULL AND " + PENDING)[0][0]
    r = {"total": total, "done": done, "last": latest, "photos": photos, "videos": total - photos, "checked": checked,
         "moving": todo, "failed": q("SELECT COUNT(*) FROM media WHERE error IS NOT NULL AND gone=0")[0][0],
         "flagged": q("SELECT COUNT(*) FROM media WHERE warn IS NOT NULL AND gone=0")[0][0]}
    cost = time.time() - began
    live["counts"] = (time.time() + min(30, cost * 30 if cost > 0.03 else 0), r)
    return r

def hints(left):
    """Hinweise, die nicht untergehen sollen."""
    out = []
    if get("rescued"):
        out.append("Die eigene Datenbank war beschädigt. Zweitalbum macht mit der letzten Kopie weiter und gleicht sie mit"
                   " Google Drive ab.")
    if live.get("trouble"):
        out.append(live["trouble"])
    if get("bad"):
        out.append("Das neueste Datenbank-Backup von Immich ist unbrauchbar, deshalb gilt ein älterer Stand. " + get("bad"))
    if live["dump"] and time.time() - live["dump"] > 3 * DAY:
        out.append("Immich hat seit mehr als 3 Tagen kein brauchbares Datenbank-Backup erstellt. Neue Fotos werden deshalb"
                   " nicht erkannt.")
    if left.get("invalid"):
        out.append(f"{left['invalid']} Einträge im Immich-Backup sind unlesbar und werden nicht gesichert.")
    if left.get("other"):
        out.append(f"{left['other']} Dateien sind weder Foto noch Video und werden nicht gesichert.")
    return out

def mounts():
    """Der engste Zugriff, der für diese Einrichtung reicht, als Zeile für die YAML in TrueNAS."""
    base = get("source")
    if not base:
        return None
    dumps = get("dumps") or base + "/backups"
    places = [base] + ([] if within(dumps, base) else [dumps])
    return "volumes: [" + ", ".join(['"data:/data"'] + [f'"{shown(p)}:/host{p[len(HOST):]}:ro"' for p in places]) + "]"

def status():
    copy, left = q("SELECT MAX(done) FROM media WHERE kind='DB'")[0][0], json.loads(get("counts") or "{}")
    names, shrink = list(active.values()), json.loads(get("shrink") or "null")
    return {**counts(), **{k: live[k] for k in ("login", "problem", "dump", "quota")},
            "current": names[0] + (f" und {len(names) - 1} weitere" if len(names) > 1 else "") if names else "",
            "speed": speed(), "connected": bool(get("refresh")), "email": get("email"), "paused": get("paused") == "1",
            "dbcopy": copy, "skipped": left.get("motion", int(get("skipped") or 0)),
            "left": left.get("trash", 0) + left.get("locked", 0), "notice": bool(get("notice")), "hints": hints(left),
            "rescued": bool(get("rescued")), "shrink": shrink,
            "errors": q("SELECT name, error FROM media WHERE error IS NOT NULL AND gone=0 LIMIT 50"),
            "odd": q("SELECT name, warn FROM media WHERE warn IS NOT NULL AND gone=0 LIMIT 50"),
            "cfg": {"cid": get("cid"), "layout": get("layout"), "prefix": get("prefix") == "1", "mounts": mounts(),
                    "dbcopy": get("dbcopy") == "1", "source": "/mnt" + (get("source") or HOST)[len(HOST):]}}

def hashpw(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000).hex()

def right(password):
    salt, digest = (get("pw") or "00:x").split(":")
    return hmac.compare_digest(hashpw(password, bytes.fromhex(salt)), digest)

def save(c):
    text = {k: str(c.get(k) or "").strip() for k in ("source", "layout", "cid", "secret")}
    pw, source = str(c.get("password") or ""), HOST + text["source"].removeprefix("/mnt")
    picked = [x for x in live["folders"] if x["path"] == text["source"]]
    if (pw or not get("pw")) and len(pw) < 10:
        raise ValueError("Das Passwort braucht mindestens 10 Zeichen.")
    if pw and get("pw") and not right(str(c.get("old") or "")[:1000]):
        time.sleep(1)
        raise ValueError("Das bisherige Passwort stimmt nicht.")
    if source != get("source") and not picked:
        raise ValueError("Bitte einen gefundenen Immich-Ordner wählen.")
    if not text["layout"]:
        raise ValueError("Bitte eine Vorlage für die Ablage eintragen.")
    if not text["cid"].endswith(".apps.googleusercontent.com"):
        raise ValueError("Die Client-ID muss auf .apps.googleusercontent.com enden.")
    if not (text["secret"] or (get("secret") and text["cid"] == get("cid"))):
        raise ValueError("Bitte den Client-Schlüssel eintragen.")
    if get("cid") and text["cid"] != get("cid"):
        disconnect()
    if pw:
        salt = os.urandom(16)
        put("pw", salt.hex() + ":" + hashpw(pw, salt))
        q("DELETE FROM kv WHERE k LIKE 'sid:%'")
    if picked:
        put("dumps", picked[0]["dumps"])
    for k, v in (("source", source), ("layout", text["layout"]), ("cid", text["cid"]),
                 ("secret", text["secret"] or get("secret")), ("prefix", "1" if c.get("prefix") else "0"),
                 ("dbcopy", "1" if c.get("dbcopy") else "0"), ("rescan", "1")):
        put(k, v)
    backup_state()
    return bool(pw)

def bundled(name):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name), "rb") as f:
        return f.read()

PAGE = bundled("page.html").decode()
ICONS = {"/icon.svg": ("image/svg+xml", bundled("icon.svg")), "/icon.png": ("image/png", bundled("icon.png"))}

def inline(tag):
    """Prüfsumme des eingebetteten Skripts oder Stils: Der Browser führt nur genau diesen Inhalt aus."""
    text = re.search(f"<{tag}>(.*?)</{tag}>", PAGE, re.S)[1]
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"

CSP = (f"default-src 'none'; script-src {inline('script')}; style-src {inline('style')}; connect-src 'self'; img-src 'self';"
       " base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
STARTED = time.monotonic()

def private(address):
    """Adresse aus dem eigenen Netz, einschließlich VPN-Adressen wie bei Tailscale?"""
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network(
        "100.64.0.0/10" if ip.version == 4 else "fe80::/10")

def at_home(host):
    """Aufruf über eine Heimnetz-Adresse? Schützt die Ersteinrichtung vor fremden Webseiten (DNS-Rebinding)."""
    try:
        name = (urlsplit("//" + host).hostname or "").rstrip(".")
    except ValueError:
        return False
    try:
        return private(name)
    except ValueError:
        return name in ALLOWED_HOSTS or bool(name) and "." not in name or name.endswith(
            (".local", ".lan", ".home", ".internal", ".home.arpa", ".fritz.box"))

def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()

class Brake:
    """Bremst Passwort-Raten je Gerät: fünf Versuche, danach wird die Wartezeit jedes Mal doppelt so lang."""
    def __init__(self):
        self.tries, self.lock = {}, threading.Lock()

    def key(self, ip):
        return ":".join(ip.split(":")[:4]) if ":" in ip and "." not in ip else ip

    def enter(self, ip):
        """Zählt den Versuch sofort, damit auch gleichzeitige Versuche gebremst werden. Gibt die Wartezeit zurück."""
        with self.lock:
            now, ip = time.monotonic(), self.key(ip)
            n, until = self.tries.get(ip, (0, 0))
            if now < until:
                return int(until - now) + 1
            if len(self.tries) > 1000:
                self.tries = {k: v for k, v in self.tries.items() if v[1] > now}
            self.tries[ip] = n + 1, now + (min(2 ** (n - 3), 900) if n >= 4 else 0)
            return 0

    def leave(self, ip):
        with self.lock:
            self.tries.pop(self.key(ip), None)

brake, hashing, setup_lock = Brake(), threading.BoundedSemaphore(2), threading.RLock()
claim = {"who": None, "seen": 0}  # welcher Browser die Ersteinrichtung begonnen hat

class Server(ThreadingHTTPServer):
    """Begrenzt Verbindungen insgesamt, je Gerät und in der Dauer, damit niemand den Dienst lahmlegt."""
    daemon_threads = True

    def __init__(self, *a):
        self.open, self.guard = {}, threading.Lock()
        super().__init__(*a)

    def process_request(self, request, client_address):
        ip = client_address[0]
        with self.guard:
            full = len(self.open) >= 48 or sum(x[0] == ip for x in self.open.values()) >= 16
            if not full:
                self.open[request] = [ip, time.monotonic() + 15]  # so lange darf eine Anfrage zum Eintreffen brauchen
        if full:
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def received(self, request):
        with self.guard:
            if request in self.open:
                self.open[request][1] = None

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.guard:
                self.open.pop(request, None)

    def service_actions(self):
        with self.guard:
            late = [r for r, (_, end) in self.open.items() if end and time.monotonic() > end]
        for request in late:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def handle_error(self, request, client_address):
        log(f"Verbindung abgebrochen ({type(sys.exception()).__name__})")

class Web(BaseHTTPRequestHandler):
    timeout = 30
    server_version, sys_version = "Zweitalbum", ""

    def log_message(self, *a): pass

    def reply(self, code, data, kind="application/json; charset=utf-8", cookie=None):
        body = data if isinstance(data, bytes) else (data if isinstance(data, str) else json.dumps(data)).encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))),
                     ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
                     ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin"),
                     ("Cross-Origin-Opener-Policy", "same-origin"), ("Content-Security-Policy", CSP)):
            self.send_header(k, v)
        if cookie:
            age = 30 * DAY if cookie != "-" else 0
            self.send_header("Set-Cookie", f"immich_gdrive={cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}")
        self.end_headers()
        self.wfile.write(body)

    def new_session(self):
        """Eine Sitzung braucht Cookie und Schlüssel. Das Cookie sehen auch andere Apps auf demselben Server, den
        Schlüssel hebt der Browser nur für diese Seite auf."""
        sid, key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        q("DELETE FROM kv WHERE k LIKE 'sid:%' AND CAST(v AS REAL)<?", time.time())
        put("sid:" + digest(sid), f"{time.time() + 30 * DAY} {digest(key)}")
        return sid, key

    def session(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("immich_gdrive")
        except CookieError:
            c = None
        return ("sid:" + digest(c.value) if c else ""), digest(self.headers.get("X-Key", ""))

    def refusal(self):
        """Grund, warum die Anfrage abgelehnt wird, sonst None."""
        sid, key = self.session()
        if get("pw"):
            until, _, known = (sid and get(sid) or "0 ").partition(" ")
            return None if float(until) > time.time() and hmac.compare_digest(known, key) else (401, "Bitte anmelden")
        if not at_home(self.headers.get("Host", "")) or not private(self.client_address[0]):
            return 403, ("Öffne die Seite für die Einrichtung über die IP-Adresse deines TrueNAS,"
                         " zum Beispiel http://192.168.1.10:30490.")
        if time.monotonic() - STARTED > SETUP_SECONDS:
            return 403, ("Die Ersteinrichtung ist aus Sicherheitsgründen nur in der ersten Stunde nach dem Start möglich."
                         " Starte die App in TrueNAS neu.")
        with setup_lock:
            if claim["who"] == (sid, key):
                claim["seen"] = time.monotonic()
            elif claim["who"] and time.monotonic() - claim["seen"] < 900:
                return 403, ("Die Einrichtung läuft gerade in einem anderen Browser oder auf einem anderen Gerät. Mach dort"
                             " weiter. Warst du das nicht, starte die App in TrueNAS neu.")
            elif self.path != "/api/status":
                return 403, "Bitte lade die Seite neu."

    def begin_setup(self):
        """Der erste Browser, der die Seite öffnet, richtet sie ein. Alle anderen müssen warten."""
        with setup_lock:
            if get("pw") or claim["who"] == self.session():
                return None, {}
            sid, key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            claim.update(who=("sid:" + digest(sid), digest(key)), seen=time.monotonic())
            return sid, {"key": key}

    def do_GET(self):
        self.server.received(self.connection)
        self.path = self.path.partition("?")[0]
        if self.path == "/":
            return self.reply(200, PAGE, "text/html; charset=utf-8")
        if self.path in ICONS:
            return self.reply(200, ICONS[self.path][1], ICONS[self.path][0])
        if self.path == "/health":  # für die Zustandsanzeige in TrueNAS
            alive = work.is_alive()
            return self.reply(200 if alive else 503, {"ok": alive})
        if self.path not in ("/api/status", "/api/folders"):
            return self.reply(404, {"error": "Nicht gefunden"})
        if self.headers.get("X-App") != "1":  # Schutz vor fremden Webseiten
            return self.reply(403, {"error": "Nicht erlaubt"})
        no = self.refusal()
        if no:
            return self.reply(no[0], {"error": no[1]})
        if self.path == "/api/folders":
            with search_lock:
                found = detect()
            return self.reply(200, found)
        cookie, extra = self.begin_setup()
        self.reply(200, {"configured": bool(get("pw")), "version": VERSION, **status(), **extra}, cookie=cookie)

    def login(self, password):
        ip = self.client_address[0]
        left = brake.enter(ip)
        if left:
            return self.reply(429, {"error": f"Zu viele falsche Versuche. Bitte warte {left} Sekunden."})
        if not hashing.acquire(timeout=10):
            return self.reply(429, {"error": "Gerade melden sich zu viele Geräte an. Bitte kurz warten."})
        try:
            good = right(password)
        finally:
            hashing.release()
        if not good:
            return self.reply(401, {"error": "Das Passwort stimmt nicht."})
        brake.leave(ip)
        sid, key = self.new_session()
        self.reply(200, {"key": key}, cookie=sid)

    def body(self):
        """Liest den Inhalt einer Anfrage, None bei ungültiger Länge."""
        length = self.headers.get("Content-Length") or "0"
        if self.headers.get("Transfer-Encoding") or not re.fullmatch("[0-9]{1,5}", length) or int(length) > 10000:
            return None
        raw = self.rfile.read(int(length))
        self.server.received(self.connection)
        try:
            data = json.loads(raw or "{}")
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise ValueError("Die Anfrage ist ungültig.")
        return data

    def do_POST(self):
        self.path = self.path.partition("?")[0]
        if self.headers.get("X-App") != "1":
            return self.reply(403, {"error": "Nicht erlaubt"})
        cookie, extra = None, {}
        try:
            body = self.body()
            if body is None:
                return self.reply(413, {"error": "Anfrage zu groß oder ungültig"})
            if self.path == "/api/login":
                return self.login(str(body.get("password"))[:1000])
            no = self.refusal()
            if no:
                return self.reply(no[0], {"error": no[1]})
            if self.path == "/api/setup":
                with setup_lock:
                    no = self.refusal()  # inzwischen könnte ein anderer die Einrichtung abgeschlossen haben
                    if no:
                        return self.reply(no[0], {"error": no[1]})
                    if save(body):
                        claim["who"] = None
                        cookie, extra["key"] = self.new_session()
            elif self.path == "/api/folder":
                return self.reply(200, add_folder(str(body.get("path") or "")))
            elif self.path == "/api/connect":
                connect()
            elif self.path == "/api/disconnect":
                disconnect()
            elif self.path == "/api/logout":
                q("DELETE FROM kv WHERE k=?", self.session()[0])
                cookie = "-"
            elif self.path == "/api/ack":
                q("DELETE FROM kv WHERE k IN ('notice','rescued')")
            elif self.path == "/api/accept":  # die deutlich kürzere Dateiliste ist gewollt
                put("shrink_ok", "1")
                put("rescan", "1")
            elif self.path == "/api/toggle":
                put("paused", "0" if get("paused") == "1" else "1")
            elif self.path == "/api/sync":
                put("paused", "0")
                put("rescan", "1")
                q("UPDATE media SET next=0 WHERE next>0")
            else:
                return self.reply(404, {"error": "Nicht gefunden"})
        except (ValueError, OSError, RuntimeError, ApiError, Halt, sqlite3.Error) as e:
            return self.reply(400, {"error": explain(e)}, cookie=cookie)
        except Exception as e:
            log(f"Interner Fehler ({type(e).__name__})")
            return self.reply(500, {"error": "Interner Fehler. Bitte versuche es noch einmal."})
        live["counts"] = None
        wake.set()
        self.reply(200, extra, cookie=cookie)

signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
work = threading.Thread(target=worker, daemon=True)
work.start()
log(f"Zweitalbum {VERSION} läuft auf Port {PORT}")
Server(("0.0.0.0", PORT), Web).serve_forever()  # Container: erreichbar über den freigegebenen Port
