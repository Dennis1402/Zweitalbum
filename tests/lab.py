"""Gemeinsames Werkzeug der Tests: startet die App in einem eigenen Ordner neben einem Nachbau von Google."""
import gzip
import hashlib
import http.client
import http.server
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import google_mock as g
import requests
from requests.adapters import HTTPAdapter

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.environ.get("APP") or os.path.join(HERE, "..", "app", "zweitalbum.py")
STARTED = time.time()
WORK = tempfile.mkdtemp(prefix="zweitalbum-test-")
os.chdir(WORK)
SRC = "mnt/.ix-apps/app_mounts/immich/data"
URL = "http://127.0.0.1:8090/"
CID = "good.apps.googleusercontent.com"
COLS = ["id", "ownerId", "type", "originalPath", "fileCreatedAt", "localDateTime", "deletedAt", "originalFileName",
        "libraryId", "isExternal", "visibility", "checksum", "fileModifiedAt"]
output = open("app.log", "wb")
ORIGINAL = requests.Session.request


class Browser(requests.Session):
    """Merkt sich wie die Oberfläche neben dem Cookie auch den Schlüssel der Sitzung."""
    def __init__(self):
        super().__init__()
        self.headers["X-App"] = "1"

    def request(self, *a, **k):
        r = super().request(*a, **k)
        if r.headers["Content-Type"].startswith("application/json") and "key" in r.json():
            self.headers["X-Key"] = r.json()["key"]
        return r

    def forget(self):
        self.cookies.clear()
        self.headers.pop("X-Key", None)


web = Browser()
rows, blobs, dumps = [], {}, []
DAY, OLD = "2024-03-05 10:00:00+00", "2020-01-01 00:00:00+00"


def asset(i, name, kind, date, path, data=None, owner="u1", deleted="\\N", view="timeline", library="\\N", modified=OLD):
    checksum = hashlib.sha1(data or b"").hexdigest()
    rows.append([i, owner, kind, path, "2020-01-01 00:00:00+00", date, deleted, name, library,
                 "f" if library == "\\N" else "t", view, "\\\\x" + checksum, modified])
    if data is not None:
        disk = "mnt" + path[4:] if path.startswith("/mnt/") else SRC + "/" + path.split("/", 2)[2]
        os.makedirs(os.path.dirname(disk), exist_ok=True)
        with open(disk, "wb") as f:
            f.write(data)
        blobs[i] = (disk, data)


def backup(end="\n--\n-- PostgreSQL database dump complete\n--\n\n"):
    """Legt ein neues Datenbank-Backup an, wie Immich es nachts tut."""
    at = STARTED - 3600 + len(dumps)
    name = f"{SRC}/backups/immich-db-backup-{time.strftime('%Y%m%dT%H%M%S', time.localtime(at))}-v4.0.0-pg14.19.sql.gz"
    dumps.append(name)
    with gzip.open(name, "wt") as f:
        cols = ", ".join(c if c.islower() else f'"{c}"' for c in COLS)
        f.write("\\restrict abc\nCOPY public.album (id) FROM stdin;\nq\n\\.\n\nCOPY public.asset (" + cols + ") FROM stdin;\n")
        f.write("".join("\t".join(r) + "\n" for r in rows))
        f.write('\\.\n\nCOPY public.asset_file (id) FROM stdin;\nzz\n\\.\n\nCOPY public."user" (id, email, password, name)'
                " FROM stdin;\nu1\ta@b\tHASH\tAnna\nu2\tb@b\tHASH\tBen/B\n\\.\n" + end)
    os.utime(name, (at, at))
    return name


def start(**extra):
    env = {"PATH": os.environ["PATH"], "APP": APP, "HOST_DIR": WORK + "/mnt", "DATA_DIR": WORK + "/data", **extra}
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "start_app.py")], env=env, stdout=output, stderr=output)
    for _ in range(100):
        try:
            requests.get(URL, timeout=5)
            return p
        except requests.ConnectionError:
            time.sleep(.1)
    raise SystemExit("Die App startet nicht:\n" + open("app.log").read())


def stop(p):
    begin = time.time()
    p.send_signal(signal.SIGTERM)
    p.wait(10)
    assert time.time() - begin < 3


def status():
    return web.get(URL + "api/status", timeout=30).json()


def post(action, **body):
    return web.post(URL + "api/" + action, json=body, timeout=60)


def printed_code():
    """Der neueste Einrichtungscode aus dem App-Log, wie ihn der Besitzer in TrueNAS abliest."""
    with open("app.log", encoding="utf-8") as f:
        return re.findall(r"Einrichtungscode: ([A-Z0-9]{5}-[A-Z0-9]{5}) ", f.read())[-1]


def unlock():
    r = post("code", code=printed_code())
    assert r.ok, r.text


def idle():
    s = status()
    return s["current"] == "" and not s["moving"]


def until(check, what, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(.2)
    raise SystemExit(f"Zeit abgelaufen: {what}\n{status()}\n{g.media()}")


def connected(**changes):
    """Richtet die laufende App ein und verbindet sie mit dem nachgebauten Google-Konto."""
    unlock()
    web.get(URL + "api/folders", timeout=60)
    r = setup(**changes)
    assert r.ok, r.text
    g.state["granted"] = True
    assert post("connect").ok


def fresh(app=None, **env):
    """Neue Installation mit leerem Google Drive, Fotos und Datenbank-Backups."""
    if app:
        stop(app)
    if os.path.exists("data"):
        shutil.rmtree("data")
    with g.guard:
        for x in (g.drive, g.sessions, g.log, g.faults, rows, blobs):
            x.clear()
        g.state.update(account="A", token_ok=True)
    for f in os.listdir(SRC + "/backups"):
        os.remove(f"{SRC}/backups/{f}")
    web.forget()
    app = start(**env)
    unlock()
    return app


def photos(n, size=2000, prefix="p"):
    for i in range(n):
        asset(f"{prefix}{i}", f"{prefix}{i}.jpg", "IMAGE", DAY, f"/data/upload/u1/{prefix}{i}.jpg", os.urandom(size))


def state(sql, *a):
    """Blickt in die Datenbank der App."""
    with sqlite3.connect("data/state.db", timeout=20) as x:
        return x.execute(sql, a).fetchall()


def untouched():
    """Kein Test darf ein Original verändern, außer er meldet es über blobs."""
    for disk, data in blobs.values():
        with open(disk, "rb") as f:
            assert f.read() == data, disk


class From(HTTPAdapter):
    """Verbindet von einer anderen Adresse aus, wie ein zweites Gerät."""
    def __init__(self, ip):
        self.ip = ip
        super().__init__()

    def init_poolmanager(self, *a, **k):
        super().init_poolmanager(*a, source_address=(self.ip, 0), **k)


def load():
    """Lädt die Module der App in diesen Prozess, ohne sie zu starten, um einzelne Funktionen zu prüfen."""
    os.environ.update(HOST_DIR=WORK + "/mnt", DATA_DIR=WORK + "/einzeln")
    sys.path.insert(0, os.path.dirname(os.path.abspath(APP)))
    import drive
    import immich
    import store
    import sync
    import web
    store.put("source", f"{WORK}/{SRC}")
    return SimpleNamespace(drive=drive, immich=immich, store=store, sync=sync, web=web)


def uploads():
    """So viele Uploads wurden begonnen."""
    with g.guard:
        return sum(p.startswith("/upload") for _, p in g.log)


def device(ip):
    b = Browser()
    b.mount("http://", From(ip))
    return b


def ok(text):
    print("OK ", text, flush=True)


def raw(request):
    """Schickt eine von Hand gebaute Anfrage, die requests nie erzeugen würde."""
    c = http.client.HTTPConnection("127.0.0.1", 8090, timeout=10)
    c.putrequest(request.pop("method"), request.pop("path"), skip_host=True)
    for k, v in request.items():
        c.putheader(k, v)
    c.endheaders()
    r = c.getresponse()
    raw.text = r.read().decode()
    return r.status


def setup(**changes):
    return post("setup", **{"password": "langes-passwort", "source": "/mnt/.ix-apps/app_mounts/immich/data", "secret": "sec",
                            "layout": "{typ}/{jahr}/{monat}-{monatsname}", "cid": CID, **changes})


stray = []


class Stranger(http.server.BaseHTTPRequestHandler):
    """Hier darf nie etwas ankommen."""
    def do_POST(self):
        stray.append(self.path)
        self.send_response(200)
        self.end_headers()
    do_GET = do_PUT = do_POST

    def log_message(self, *a):
        pass


threading.Thread(target=http.server.HTTPServer(("127.0.0.1", 9998), Stranger).serve_forever, daemon=True).start()
g.serve()
for folder in ("upload", "library", "thumbs", "profile", "backups"):
    os.makedirs(f"{SRC}/{folder}")
