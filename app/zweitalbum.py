#!/usr/bin/env python3
"""Zweitalbum: sichert Immich-Originale direkt vom Datenträger nach Google Drive. Die Quelle wird nur gelesen."""
import base64, glob, gzip, hashlib, heapq, hmac, ipaddress, json, mimetypes, os, re, secrets, signal, sqlite3
import threading, time
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import requests

VERSION = "1.1.0"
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
SETUP_SECONDS = 3600  # so lange nach dem Start ist die Ersteinrichtung ohne Passwort möglich
ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "").lower().split()
for ext, mime in (("heic", "image/heic"), ("heif", "image/heif"), ("avif", "image/avif"), ("webp", "image/webp"),
                  ("jxl", "image/jxl"), ("dng", "image/x-adobe-dng"), ("mkv", "video/x-matroska"),
                  ("3gp", "video/3gpp"), ("mts", "video/mp2t"), ("m4v", "video/x-m4v")):
    mimetypes.add_type(mime, "." + ext)

# ---------- Speicher ----------

os.umask(0o077)  # Token und Datenbank nur für diesen Dienst lesbar
os.makedirs(DATA, exist_ok=True)
db = sqlite3.connect(DATA + "/state.db", check_same_thread=False, isolation_level=None)
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA synchronous=NORMAL")
db.execute("PRAGMA secure_delete=ON")  # gelöschte Token auch auf dem Datenträger überschreiben
lock, login_lock, search_lock, wake = threading.RLock(), threading.Lock(), threading.Lock(), threading.Event()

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

http = Google()  # nur für den Upload-Thread
live = {"speed": 0, "current": "", "login": None, "problem": "", "dump": None, "token": "", "exp": 0,
        "folders": [], "quota": None}

def q(sql, *a):
    with lock:
        return db.execute(sql, a).fetchall()

# folder/name: Soll-Ablage, place: tatsächliche Ablage in Drive, gone: in Immich gelöscht
q("CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY, name TEXT, kind TEXT, folder TEXT, path TEXT, taken TEXT,"
  " fid TEXT, place TEXT, done REAL, gone INT DEFAULT 0, error TEXT, tries INT DEFAULT 0, next REAL DEFAULT 0,"
  " session TEXT)")
q("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")

def in_photo(path):
    """Von Immich aus einem Android-Motion-Photo kopiertes Video: steckt bereits im Originalfoto."""
    return bool(re.search(r"(?:^|/)encoded-video/(?:.*/)?[^/]*-MP\.mp4\Z", path))

PENDING = "gone=0 AND (done IS NULL OR place<>folder||'/'||name)"

def get(k):
    r = q("SELECT v FROM kv WHERE k=?", k)
    return r[0][0] if r else None

def put(k, v):
    q("REPLACE INTO kv VALUES(?,?)", k, v)

def tidy():
    """Räumt nach einem Update falsche Fehlereinträge früherer Versionen auf."""
    wrong = [i for i, p in q("SELECT id, path FROM media WHERE done IS NULL AND path LIKE '%encoded-video/%'") if in_photo(p)]
    for i in wrong:
        q("DELETE FROM media WHERE id=?", i)
    if wrong:
        put("skipped", str(len(wrong)))
    q("UPDATE media SET error=NULL, tries=0, next=0 WHERE error LIKE 'Externe Bibliothek ist unter diesem Pfad%'")

tidy()

# ---------- Google Drive ----------

class Paused(Exception): pass

class ApiError(Exception):
    def __init__(self, r):
        self.status, self.reason, text = r.status_code, "", r.text[:200]
        try:
            e = r.json()["error"]
            text = e["message"] if isinstance(e, dict) else r.json().get("error_description", e)
            self.reason = e["errors"][0]["reason"] if isinstance(e, dict) else e
        except (ValueError, KeyError, IndexError, TypeError):
            pass
        super().__init__(f"Google meldet {self.status}: {text} {self.reason}".strip())

def check(r, ok=(200, 201)):
    if r.status_code not in ok:
        raise ApiError(r)
    return r

def token():
    if time.time() > live["exp"]:
        r = http.post(OAUTH + "/token", timeout=30, data={
            "client_id": get("cid"), "client_secret": get("secret"),
            "refresh_token": get("refresh"), "grant_type": "refresh_token"})
        if r.status_code in (400, 401) and re.search("invalid_grant|unauthorized_client", r.text):
            q("DELETE FROM kv WHERE k='refresh'")
            raise RuntimeError("Die Google-Anmeldung ist abgelaufen. Bitte neu verbinden.")
        t = check(r).json()
        live.update(token=t["access_token"], exp=time.time() + t["expires_in"] - 120)
    return {"Authorization": "Bearer " + live["token"]}

def quoted(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

def find(query):
    r = check(http.get(DRIVE + "/files", headers=token(), timeout=60,
                       params={"q": query + " and trashed=false", "fields": "files(id)"}))
    f = r.json()["files"]
    return f[0]["id"] if f else None

def folder(path):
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

def index():
    """Gleicht die eigene Liste mit dem ab, was wirklich in Drive liegt."""
    about = check(http.get(DRIVE + "/about", headers=token(), timeout=60, params={
        "fields": "user(emailAddress,permissionId),storageQuota(limit,usage)"})).json()
    live["quota"] = about.get("storageQuota")
    put("email", about["user"].get("emailAddress", ""))
    if get("account") != about["user"]["permissionId"]:  # anderes Konto: alles neu prüfen
        q("UPDATE media SET done=NULL, fid=NULL, place=NULL, session=NULL, error=NULL, tries=0, next=0")
        put("account", about["user"]["permissionId"])
    items, page = {}, None
    while True:
        r = check(http.get(DRIVE + "/files", headers=token(), timeout=120, params={
            "q": "trashed=false", "pageSize": 1000, "pageToken": page,
            "fields": "nextPageToken,files(id,name,parents,mimeType,appProperties)"})).json()
        items.update((f["id"], f) for f in r["files"])
        page = r.get("nextPageToken")
        if not page:
            break

    def place(f):
        parts = []
        while f and len(parts) < 50:
            parts.insert(0, f["name"])
            f = items.get((f.get("parents") or [""])[0])
        return "/".join(parts)

    found = {}
    q("DELETE FROM kv WHERE k LIKE 'f:%'")
    for f in items.values():
        aid = (f.get("appProperties") or {}).get("immichId")
        if aid:
            found.setdefault(aid, f)
        elif f["mimeType"] == FOLDER:
            put("f:" + place(f), f["id"])
    now = time.time()
    for aid, f in found.items():
        q("UPDATE media SET fid=?, place=COALESCE(place,?), done=CASE kind WHEN 'DB' THEN done ELSE COALESCE(done,?) END"
          " WHERE id=? AND (fid IS NULL OR done IS NULL)", f["id"], place(f), now, aid)
    # In Drive verschwunden: erneut sichern (frische Uploads tauchen dort evtl. verzögert auf)
    for (aid,) in q("SELECT id FROM media WHERE done<?", now - 3600):
        if aid not in found:
            q("UPDATE media SET done=NULL, fid=NULL, place=NULL, session=NULL WHERE id=?", aid)

# ---------- Immich lesen ----------

PARTS = {"upload", "uploads", "library", "thumbs", "profile", "encoded-video", "video", "backups"}

def dumps_in(d):
    """Datenbank-Backups, die direkt in diesem Ordner liegen, das neueste zuletzt."""
    return sorted(glob.glob(glob.escape(d) + "/immich-db-backup-*.sql.gz"), key=os.path.getmtime)

def shown(p):
    return "/mnt" + p[len(HOST):]

def entry(d, dumps_dir=None):
    dumps_dir = dumps_dir or d + "/backups"
    dumps = dumps_in(dumps_dir)
    return {"path": shown(d), "backup": os.path.getmtime(dumps[-1]) if dumps else 0, "dumps": dumps_dir}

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
    loose.sort(key=lambda d: -os.path.getmtime(dumps_in(d)[-1]))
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

def unescape(v):
    if v == "\\N":
        return None
    return re.sub(r"\\(.)", lambda m: {"t": "\t", "n": "\n", "r": "\r"}.get(m[1], m[1]), v)

def read_dump(dump):
    """Liest Dateien und Benutzernamen in einem Durchgang aus dem Datenbank-Backup."""
    want = {b"asset": "assets", b"assets": "assets", b"user": "users", b"users": "users"}
    out, target, cols = {}, None, []
    with gzip.open(dump, "rb") as f:
        for line in f:
            if target is None:
                m = line.startswith(b"COPY ") and re.match(rb'COPY public\."?(\w+)"? \((.*)\) FROM stdin;', line)
                if m and m[1] in want:
                    target = out.setdefault(want[m[1]], [])
                    cols = [c.strip(' "') for c in m[2].decode().split(",")]
            elif line == b"\\.\n":
                target = None
                if len(out) == 2:
                    return out["assets"], {u["id"]: u.get("name") for u in out["users"]}
            else:
                row = dict(zip(cols, line.decode().rstrip("\n").split("\t")))
                target.append({k: unescape(row.get(k, "\\N")) for k in (
                    "id", "name", "type", "deletedAt", "visibility", "localDateTime", "fileCreatedAt", "ownerId",
                    "libraryId", "originalPath", "originalFileName")})
    raise RuntimeError("Das Datenbank-Backup von Immich ist unvollständig oder hat ein unbekanntes Format")

def local(path):
    """Übersetzt einen Immich-Pfad in den Pfad auf dem Datenträger."""
    if ".." in path.split("/"):
        raise RuntimeError("Ungültiger Pfad: " + path)
    if path.startswith("ext:"):  # gehört laut Immich zu einer externen Bibliothek
        path = path.removeprefix("ext:")
        p = HOST + path[4:]
        if not path.startswith("/mnt/") or not os.path.exists(p):
            raise RuntimeError("Externe Bibliothek nicht erreichbar: " + path)
    else:
        own = "library|upload|encoded-video"
        m = re.search(rf"(?:^|/)({own})/(?!(?:{own})/)(.*)", path)
        if m:
            base = get("source")
            p = f"{base}/{m[1]}/{m[2]}"
            old = base + "/" + {"library": "library", "upload": "uploads", "encoded-video": "video"}[m[1]]
            if not os.path.exists(p) and os.path.exists(f"{old}/{m[2]}"):
                p = f"{old}/{m[2]}"  # ältere TrueNAS-Ordnernamen
            elif not os.path.isdir(f"{base}/{m[1]}") and not os.path.isdir(old):
                raise RuntimeError(f"Immich-Ordner „{m[1]}“ fehlt: {shown(base)}/{m[1]}")
        elif path.startswith("/mnt/"):
            p = HOST + path[4:]
        else:
            raise RuntimeError("Immich-Ordner nicht gefunden: " + os.path.dirname(path))
    if not os.path.realpath(p).startswith(os.path.realpath(HOST) + "/"):
        raise RuntimeError("Pfad liegt außerhalb von /mnt")
    return p

def present(path):
    try:
        return os.path.exists(local(path))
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

def newest_dump():
    dumps = dumps_in(get("dumps") or get("source") + "/backups")
    if not dumps:
        raise RuntimeError("Immich hat noch kein Datenbank-Backup erstellt. Sobald eines da ist, geht es hier automatisch los"
                           " (normalerweise nachts um 2 Uhr).")
    return dumps[-1]

def scan(dump):
    rows, users = read_dump(dump)
    tpl, prefix, seen = get("layout"), get("prefix") == "1", set()
    rows = [x for x in rows if x["type"] in ("IMAGE", "VIDEO") and not x["deletedAt"] and x["visibility"] != "locked"]
    originals = [x for x in rows if not in_photo(x["originalPath"])]
    skipped, rows = len(rows) - len(originals), originals
    sample = [x["originalPath"] for x in rows if not x["libraryId"]][-200:]
    if sample and not any(map(present, sample)):
        raise RuntimeError("Im gewählten Immich-Ordner fehlen die Fotos. Bitte in den Einstellungen einen anderen wählen.")
    with lock:
        db.execute("BEGIN")
        try:
            for x in rows:
                d = capture_date(x)
                name = x["originalFileName"]
                if prefix and d:
                    name = f"{d:%Y-%m-%d_%H-%M-%S}_{name}"
                seen.add(x["id"])
                q("INSERT INTO media(id,name,kind,folder,path,taken) VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
                  " name=excluded.name, folder=excluded.folder, path=excluded.path, taken=excluded.taken, gone=0",
                  x["id"], name, x["type"], render(tpl, d, x["type"], users.get(x["ownerId"]) or "Unbekannt"),
                  ("ext:" if x["libraryId"] else "") + x["originalPath"], d.isoformat() if d else "")
            for (i,) in q("SELECT id FROM media WHERE kind<>'DB'"):
                if i not in seen:  # in Immich gelöscht: in Drive bleibt die Kopie
                    q("DELETE FROM media WHERE id=? AND done IS NULL", i)
                    q("UPDATE media SET gone=1 WHERE id=?", i)
            put("skipped", str(skipped))
            if get("dbcopy") == "1":
                q("INSERT INTO media(id,name,kind,folder,path,taken) VALUES('db',?,'DB','Immich Backup/Datenbank',?,'')"
                  " ON CONFLICT(id) DO UPDATE SET done=NULL, session=NULL, tries=0, next=0, name=excluded.name,"
                  " path=excluded.path WHERE path<>excluded.path", os.path.basename(dump), dump)
            else:
                q("DELETE FROM media WHERE id='db'")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    live["dump"] = os.path.getmtime(dump)

# ---------- Hochladen ----------

def move(fid, target, name):
    parent = folder(target)
    old = check(http.get(f"{DRIVE}/files/{fid}", headers=token(), timeout=60, params={"fields": "parents"}))
    old = old.json().get("parents", [])
    params = {} if parent in old else {"addParents": parent, "removeParents": ",".join(old)}
    check(http.patch(f"{DRIVE}/files/{fid}", headers=token(), timeout=60, params=params, json={"name": name}))
    return fid

def received(r):
    return int(r.headers.get("Range", "bytes=0--1").split("-", 1)[1]) + 1

def upload(aid, name, kind, target, path, fid, done, session, tries):
    if not fid and tries:  # nach einem Fehlversuch: liegt die Datei doch schon in Drive?
        fid = find("appProperties has { key='immichId' and value=" + quoted(aid) + " }")
    if fid and not (kind == "DB" and done is None):
        return move(fid, target, name)
    path, md5 = path if kind == "DB" else local(path), hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as f:
        while part := f.read(1 << 20):
            md5.update(part)
        size = f.tell()
        if not size:
            raise RuntimeError("Die Datei ist leer")
        offset, res = 0, None
        if session:
            r = http.put(session, headers={"Content-Range": f"bytes */{size}"}, timeout=60, allow_redirects=False)
            if r.status_code == 308:
                offset = received(r)
            elif r.status_code in (200, 201):
                res = r
            else:
                session = None
        if not session:
            headers = {**token(), "X-Upload-Content-Length": str(size)}
            mime = mimetypes.guess_type(name)[0]
            if mime:
                headers["X-Upload-Content-Type"] = mime
            meta = {"name": name, "appProperties": {"immichId": aid}}
            if not fid:
                meta["parents"] = [folder(target)]
            r = http.request("PATCH" if fid else "POST", UPLOAD + ("/" + fid if fid else ""), headers=headers, json=meta,
                             timeout=60, params={"uploadType": "resumable", "fields": "id,md5Checksum"})
            session = google(check(r).headers["Location"])
            q("UPDATE media SET session=? WHERE id=?", session, aid)
        while res is None:
            if get("paused") == "1" or not get("refresh"):  # auch nach dem Trennen sofort aufhören
                raise Paused()
            f.seek(offset)
            data, start = f.read(CHUNK), time.time()
            r = http.put(session, data=data, timeout=600, allow_redirects=False,
                         headers={"Content-Range": f"bytes {offset}-{offset + len(data) - 1}/{size}"})
            if 400 <= r.status_code < 500 and r.status_code != 429:  # Sitzung ungültig: beim nächsten Mal neu
                q("UPDATE media SET session=NULL WHERE id=?", aid)
            check(r, (200, 201, 308))
            live["speed"] = len(data) / max(time.time() - start, 0.05)
            if r.status_code != 308:
                res = r
            elif received(r) <= offset:
                raise RuntimeError("Google hat keine Daten angenommen, neuer Versuch folgt")
            else:
                offset = received(r)
    if res.json()["md5Checksum"] != md5.hexdigest():
        q("UPDATE media SET session=NULL WHERE id=?", aid)
        if kind != "DB":  # nur die eigene, fehlerhafte Kopie in Drive entfernen
            check(http.delete(f"{DRIVE}/files/{res.json()['id']}", headers=token(), timeout=60), (200, 204, 404))
        raise RuntimeError("Die Prüfsumme stimmt nicht, die Datei wird neu hochgeladen")
    return res.json()["id"]

def explain(e):
    if isinstance(e, FileNotFoundError):
        return "Datei nicht gefunden: " + str(e.filename).replace(HOST, "/mnt", 1)
    if isinstance(e, PermissionError):
        return "Kein Leserecht: " + str(e.filename).replace(HOST, "/mnt", 1)
    if isinstance(e, (requests.ConnectionError, requests.Timeout)):
        return "Keine Verbindung zu Google. Neuer Versuch folgt automatisch."
    return str(e)[:300]

def rest(message, seconds):
    """Hält alles an, bis die Zeit um ist oder jemand etwas anklickt."""
    live.update(problem=message, current="", speed=0)
    wake.wait(seconds)

def transfer(row):
    aid, name, _, target = row[:4]
    live["current"] = name
    try:
        fid = upload(*row)
        q("UPDATE media SET done=?, fid=?, place=?, error=NULL, session=NULL, tries=0 WHERE id=?",
          time.time(), fid, target + "/" + name, aid)
        live.update(problem="", slow=60)
    except Paused:
        pass
    except (requests.ConnectionError, requests.Timeout) as e:
        rest(explain(e), 30)
    except Exception as e:
        reason, status = getattr(e, "reason", ""), getattr(e, "status", 0)
        if status == 401:
            live["exp"] = 0
        if reason == "storageQuotaExceeded":
            rest("Dein Google-Speicher ist voll. Neuer Versuch in einer Stunde.", 3600)
        elif status == 429 or reason.endswith("LimitExceeded"):
            live["slow"] = min(live.get("slow", 60) * 2, 3600)
            rest(f"Google bremst gerade ({reason or status}). Es geht automatisch weiter.", live["slow"])
        elif not get("refresh"):
            raise
        else:
            tries = row[-1] + 1
            q("UPDATE media SET error=?, tries=?, next=? WHERE id=?", explain(e), tries,
              time.time() + min(30 * 2 ** min(tries - 1, 7), 3600), aid)

def worker():
    indexed = checked = 0
    dump = None
    while True:
        wake.clear()
        try:
            if not (get("refresh") and get("source")) or get("paused") == "1":
                live.update(current="", speed=0)
                wake.wait(5)
                continue
            force = get("rescan") == "1" or time.time() - indexed > DAY
            if force or time.time() - checked > 300:
                put("rescan", "0")
                try:
                    newest = newest_dump()
                    if force or newest != dump:
                        live["current"] = "Dateiliste wird gelesen"
                        scan(newest)
                        dump = newest
                    if force:
                        live["current"] = "Abgleich mit Google Drive"
                        index()
                        indexed = time.time()
                except Exception:
                    put("rescan", "1")
                    raise
                checked = time.time()
                live["problem"] = ""
            rows = q("SELECT id,name,kind,folder,path,fid,done,session,tries FROM media WHERE " + PENDING +
                     " AND next<? ORDER BY tries, taken LIMIT 50", time.time())
            for row in rows:
                if get("rescan") == "1" or get("paused") == "1" or not get("refresh"):
                    break
                transfer(row)
            if not rows:
                live.update(current="", speed=0)
                wake.wait(20)
        except Exception as e:
            rest(explain(e), 60)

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
    if refresh:
        try:
            r = Google().post(OAUTH + "/revoke", data={"token": refresh}, timeout=15)
            revoked = r.status_code == 200 or "invalid_token" in r.text  # oder war schon ungültig
        except requests.RequestException:
            revoked = False
        if not revoked:
            put("notice", "1")

# ---------- Weboberfläche ----------

def status():
    total, done, failed, latest = q("SELECT COUNT(*), COUNT(done), COUNT(error), MAX(done) FROM media"
                                    " WHERE kind<>'DB' AND gone=0")[0]
    photos = q("SELECT COUNT(*) FROM media WHERE kind='IMAGE' AND gone=0")[0][0]
    moving = q("SELECT COUNT(*) FROM media WHERE kind<>'DB' AND done IS NOT NULL AND " + PENDING)[0][0]
    copy = q("SELECT done FROM media WHERE id='db'")
    return {**{k: live[k] for k in ("speed", "current", "login", "problem", "dump", "quota")},
            "connected": bool(get("refresh")), "email": get("email"), "paused": get("paused") == "1",
            "total": total, "done": done, "failed": failed, "last": latest, "photos": photos,
            "videos": total - photos, "moving": moving, "dbcopy": copy[0][0] if copy else None,
            "skipped": int(get("skipped") or 0), "notice": bool(get("notice")),
            "stale": bool(live["dump"] and time.time() - live["dump"] > 3 * DAY),
            "errors": q("SELECT name, error FROM media WHERE error IS NOT NULL AND gone=0 LIMIT 50"),
            "cfg": {"cid": get("cid"), "layout": get("layout"), "prefix": get("prefix") == "1",
                    "dbcopy": get("dbcopy") == "1", "source": "/mnt" + (get("source") or HOST)[len(HOST):]}}

def hashpw(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000).hex()

def save(c):
    text = {k: str(c.get(k) or "").strip() for k in ("source", "layout", "cid", "secret")}
    pw, source = str(c.get("password") or ""), HOST + text["source"].removeprefix("/mnt")
    picked = [x for x in live["folders"] if x["path"] == text["source"]]
    if (pw or not get("pw")) and len(pw) < 10:
        raise ValueError("Das Passwort braucht mindestens 10 Zeichen.")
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

def at_home(host):
    """Adresse aus dem Heimnetz? Schützt die Ersteinrichtung vor fremden Webseiten (DNS-Rebinding)."""
    try:
        name = (urlsplit("//" + host).hostname or "").rstrip(".")
    except ValueError:
        return False
    try:
        return bool(ipaddress.ip_address(name))
    except ValueError:
        return name in ALLOWED_HOSTS or bool(name) and "." not in name or name.endswith(
            (".local", ".lan", ".home", ".internal", ".home.arpa", ".fritz.box"))

class Server(ThreadingHTTPServer):
    """Begrenzt gleichzeitige Verbindungen, damit niemand den Dienst mit offenen Leitungen lahmlegt."""
    slots = threading.BoundedSemaphore(40)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

class Web(BaseHTTPRequestHandler):
    timeout = 30
    server_version, sys_version = "Zweitalbum", ""

    def log_message(self, *a): pass

    def reply(self, code, data, kind="application/json; charset=utf-8", cookie=None):
        body = data if isinstance(data, bytes) else (data if isinstance(data, str) else json.dumps(data)).encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))),
                     ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
                     ("Referrer-Policy", "no-referrer"), ("Content-Security-Policy", CSP)):
            self.send_header(k, v)
        if cookie:
            age = 90 * DAY if cookie != "-" else 0
            self.send_header("Set-Cookie", f"immich_gdrive={cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}")
        self.end_headers()
        self.wfile.write(body)

    def new_session(self):
        sid = secrets.token_urlsafe(32)
        q("DELETE FROM kv WHERE k LIKE 'sid:%' AND CAST(v AS REAL)<?", time.time())
        put("sid:" + hashlib.sha256(sid.encode()).hexdigest(), str(time.time() + 90 * DAY))
        return sid

    def session(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("immich_gdrive")
        except CookieError:
            return None
        return c and "sid:" + hashlib.sha256(c.value.encode()).hexdigest()

    def refusal(self):
        """Grund, warum die Anfrage abgelehnt wird, sonst None."""
        if get("pw"):
            sid = self.session()
            until = sid and get(sid)
            return None if until and float(until) > time.time() else (401, "Bitte anmelden")
        if not at_home(self.headers.get("Host", "")):
            return 403, ("Öffne die Seite für die Einrichtung über die IP-Adresse deines TrueNAS,"
                         " zum Beispiel http://192.168.1.10:30490.")
        if time.monotonic() - STARTED > SETUP_SECONDS:
            return 403, ("Die Ersteinrichtung ist aus Sicherheitsgründen nur in der ersten Stunde nach dem Start möglich."
                         " Starte die App in TrueNAS neu.")

    def do_GET(self):
        if self.path == "/":
            return self.reply(200, PAGE, "text/html; charset=utf-8")
        if self.path in ICONS:
            return self.reply(200, ICONS[self.path][1], ICONS[self.path][0])
        if not self.path.startswith("/api/"):
            return self.reply(404, {"error": "Nicht gefunden"})
        if self.headers.get("X-App") != "1":  # Schutz vor fremden Webseiten
            return self.reply(403, {"error": "Nicht erlaubt"})
        no = self.refusal()
        if no:
            self.reply(no[0], {"error": no[1]})
        elif self.path == "/api/folders":
            with search_lock:
                found = detect()
            self.reply(200, found)
        else:
            self.reply(200, {"configured": bool(get("pw")), "version": VERSION, **status()})

    def login(self, password):
        if not login_lock.acquire(timeout=10):
            return self.reply(429, {"error": "Zu viele Anmeldeversuche. Bitte kurz warten."})
        try:
            salt, digest = (get("pw") or "00:x").split(":")
            if not hmac.compare_digest(hashpw(password, bytes.fromhex(salt)), digest):
                time.sleep(1)  # bremst Passwort-Raten
                return self.reply(401, {"error": "Das Passwort stimmt nicht."})
        finally:
            login_lock.release()
        self.reply(200, {}, cookie=self.new_session())

    def do_POST(self):
        if self.headers.get("X-App") != "1":
            return self.reply(403, {"error": "Nicht erlaubt"})
        cookie = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= 10000:
                return self.reply(413, {"error": "Anfrage zu groß"})
            body = json.loads(self.rfile.read(length) or "{}")
            if self.path == "/api/login":
                return self.login(str(body.get("password"))[:1000])
            no = self.refusal()
            if no:
                return self.reply(no[0], {"error": no[1]})
            if self.path == "/api/setup":
                if save(body):
                    cookie = self.new_session()
            elif self.path == "/api/folder":
                return self.reply(200, add_folder(str(body.get("path") or "")))
            elif self.path == "/api/connect":
                connect()
            elif self.path == "/api/disconnect":
                disconnect()
            elif self.path == "/api/logout":
                q("DELETE FROM kv WHERE k=?", self.session())
                cookie = "-"
            elif self.path == "/api/ack":
                q("DELETE FROM kv WHERE k='notice'")
            elif self.path == "/api/toggle":
                put("paused", "0" if get("paused") == "1" else "1")
            elif self.path == "/api/sync":
                put("paused", "0")
                put("rescan", "1")
                q("UPDATE media SET next=0")
            else:
                return self.reply(404, {"error": "Nicht gefunden"})
        except Exception as e:
            return self.reply(400, {"error": explain(e)}, cookie=cookie)
        wake.set()
        self.reply(200, {}, cookie=cookie)

signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
threading.Thread(target=worker, daemon=True).start()
print(f"Zweitalbum {VERSION} läuft auf Port {PORT}", flush=True)
Server(("0.0.0.0", PORT), Web).serve_forever()  # Container: erreichbar über den freigegebenen Port
