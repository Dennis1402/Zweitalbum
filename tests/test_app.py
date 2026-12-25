"""Spielt Einrichtung, Sicherung, Störungen und Angriffe durch. Aufruf: python3 tests/test_app.py"""
import gzip
import http.client
import http.server
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import google_mock as g
import requests

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.environ.get("APP") or os.path.join(HERE, "..", "app", "zweitalbum.py")
WORK = tempfile.mkdtemp(prefix="zweitalbum-test-")
os.chdir(WORK)
SRC = "mnt/.ix-apps/app_mounts/immich/data"
URL = "http://127.0.0.1:8090/"
CID = "good.apps.googleusercontent.com"
COLS = ["id", "ownerId", "type", "originalPath", "fileCreatedAt", "localDateTime", "deletedAt", "originalFileName",
        "libraryId", "isExternal", "visibility", "checksum"]
output = open("app.log", "wb")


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
rows, blobs = [], {}


def asset(i, name, kind, date, path, data=None, owner="u1", deleted="\\N", view="timeline", library="\\N"):
    rows.append([i, owner, kind, path, "2020-01-01 00:00:00+00", date, deleted, name, library,
                 "f" if library == "\\N" else "t", view, "\\\\x00"])
    if data is not None:
        disk = "mnt" + path[4:] if path.startswith("/mnt/") else SRC + "/" + path.split("/", 2)[2]
        os.makedirs(os.path.dirname(disk), exist_ok=True)
        with open(disk, "wb") as f:
            f.write(data)
        blobs[i] = (disk, data)


def backup(n=[0]):
    n[0] += 1
    stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime(time.time() - 3600 + n[0]))
    name = f"{SRC}/backups/immich-db-backup-{stamp}-v4.0.0-pg14.19.sql.gz"
    with gzip.open(name, "wt") as f:
        cols = ", ".join(c if c.islower() else f'"{c}"' for c in COLS)
        f.write("\\restrict abc\nCOPY public.album (id) FROM stdin;\nq\n\\.\n\nCOPY public.asset (" + cols + ") FROM stdin;\n")
        f.write("".join("\t".join(r) + "\n" for r in rows))
        f.write('\\.\n\nCOPY public.asset_file (id) FROM stdin;\nzz\n\\.\n\nCOPY public."user" (id, email, password, name)'
                " FROM stdin;\nu1\ta@b\tHASH\tAnna\nu2\tb@b\tHASH\tBen/B\n\\.\n\n--\n-- PostgreSQL database dump complete\n--\n\n")
    os.utime(name, (time.time() - 3600 + n[0], time.time() - 3600 + n[0]))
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
DAY = "2024-03-05 10:00:00+00"
motion = b"\xff\xd8\xff\xe1" + os.urandom(4000) + b"\xff\xd9" + b"\0\0\0\x18ftypmp42" + os.urandom(9000)
asset("a1", "foto.jpg", "IMAGE", DAY, "/data/library/admin/2024/foto.jpg", os.urandom(3000))
asset("a2", "groß 'Urlaub'.mp4", "VIDEO", "2025-02-01 00:30:00.5+01", "/data/upload/u2/aa/x.mp4", os.urandom(20_000_000), "u2")
asset("a3", "papierkorb.jpg", "IMAGE", DAY, "/data/upload/u1/w.jpg", b"weg", deleted=DAY)
asset("a4", "gesperrt.jpg", "IMAGE", DAY, "/data/upload/u1/g.jpg", b"geheim", view="locked")
asset("a5", "live.MOV", "VIDEO", DAY, "/data/upload/u1/live-MP.mp4", b"iphone" * 9, view="hidden")
asset("a6", "uralt.heic", "IMAGE", "0044-03-15 10:00:00+00 BC", "/data/upload/u1/k.heic", b"alt" * 9)
asset("a7", "extern.jpg", "IMAGE", "2023-12-31 23:59:59+00", "/mnt/tank/fotos/e.jpg", b"extern" * 9, library="L")
asset("m1", "PXL.MP.jpg", "IMAGE", DAY, "/data/upload/u1/pxl.jpg", motion)
asset("m2", "PXL.mp4", "VIDEO", DAY, "/data/encoded-video/u1/aa/m2-MP.mp4", b"kopie" * 9, view="hidden")
asset("x1", "fehlt.jpg", "IMAGE", DAY, "/data/upload/u1/fehlt.jpg")
asset("x2", "extern2.jpg", "IMAGE", DAY, "/extern/x.jpg", library="L")
asset("x3", "ausbruch.jpg", "IMAGE", DAY, "/data/upload/../../../../../tank/privat.txt")
os.makedirs("mnt/tank", exist_ok=True)
with open("mnt/tank/privat.txt", "w") as f:
    f.write("PRIVAT")

# ---------- Ersteinrichtung ----------
app = start(SETUP_SECONDS="0")
time.sleep(.1)
r = web.get(URL + "api/status", timeout=5)
assert r.status_code == 403 and "ersten Stunde" in r.json()["error"] and setup().status_code == 403
ok("Ersteinrichtung nach Ablauf der Frist gesperrt")
stop(app)
app = start()
try:
    page = requests.get(URL, timeout=5)
    assert "default-src 'none'" in page.headers["Content-Security-Policy"] and page.headers["X-Frame-Options"] == "DENY"
    assert "Python" not in page.headers["Server"]
    for icon, start_bytes in (("icon.svg", b"<svg"), ("icon.png", b"\x89PNG")):
        assert requests.get(URL + icon, timeout=5).content.startswith(start_bytes)
    assert requests.get(URL + "api/folders", timeout=5).status_code == 403
    assert web.get(URL + "api/status", timeout=5).ok
    for host, answer in (("boese.example:8090", "IP-Adresse deines"), ("boese.example.", "IP-Adresse deines"),
                         ("[::ffff:8.8.8.8]", "IP-Adresse deines"), ("192.168.1.5:30490", "anderen Browser"),
                         ("truenas.local", "anderen Browser"), ("100.101.102.103", "anderen Browser")):
        assert raw({"method": "GET", "path": "/api/status", "Host": host, "X-App": "1"}) == 403 and answer in raw.text, (host, raw.text)
    for length in ("-1", "10001", "99999999999", "+5", "5, 5", "0x5"):
        assert raw({"method": "POST", "path": "/api/login", "Host": "x", "X-App": "1", "Content-Length": length}) == 413
    assert raw({"method": "GET", "path": "/../../etc/passwd", "Host": "x"}) == 404
    ok("fremde Webseiten, überlange Anfragen und Pfadtricks abgewiesen")
    found = web.get(URL + "api/folders", timeout=60).json()["folders"]
    assert [x["path"] for x in found] == ["/mnt/.ix-apps/app_mounts/immich/data"] and not found[0]["backup"], found
    assert setup(password="kurz").status_code == 400 and setup(source="/mnt/../etc").status_code == 400
    assert post("folder", path="/mnt/../../etc").status_code == 400
    assert setup().ok
    assert post("connect").ok
    anyone = {"X-App": "1"}
    for path in ("status", "folders"):
        assert requests.get(URL + "api/" + path, headers=anyone, timeout=5).status_code == 401
    for path in ("setup", "folder", "connect", "disconnect", "toggle", "sync", "ack", "logout"):
        assert requests.post(URL + "api/" + path, json={}, headers=anyone, timeout=5).status_code == 401
        assert web.post(URL + "api/" + path, json={}, headers={"X-App": None}, timeout=5).status_code == 403
    forged = {**anyone, "Cookie": "immich_gdrive=falsch"}
    assert requests.get(URL + "api/status", headers=forged, timeout=5).status_code == 401
    ok("ohne Anmeldung kein Zugriff")
    assert requests.post(URL + "api/login", json={"password": "falsch"}, headers=anyone, timeout=9).status_code == 401
    old = web.cookies.get("immich_gdrive")
    assert post("logout").ok and web.get(URL + "api/status", timeout=5).status_code == 401
    stale = {**anyone, "Cookie": "immich_gdrive=" + old, "X-Key": web.headers["X-Key"]}
    assert requests.get(URL + "api/status", headers=stale, timeout=5).status_code == 401
    assert post("login", password="langes-passwort").ok and status()["configured"]
    ok("Anmelden, falsches Passwort, Abmelden")

    # ---------- Sicherung ----------
    g.faults["mid500"] = 1
    g.state["granted"] = True
    backup()
    post("sync")
    until(lambda: status()["done"] == 6 and status()["failed"] == 3 and idle(), "erste Sicherung")
    assert g.media() == {
        "a1": "Immich Backup/Fotos/2024/03-März/foto.jpg",
        "a2": "Immich Backup/Videos/2025/01-Januar/groß 'Urlaub'.mp4",
        "a5": "Immich Backup/Videos/2024/03-März/live.MOV",
        "a6": "Immich Backup/Fotos/2020/01-Januar/uralt.heic",
        "a7": "Immich Backup/Fotos/2023/12-Dezember/extern.jpg",
        "m1": "Immich Backup/Fotos/2024/03-März/PXL.MP.jpg"}, g.media()
    assert all(g.content(i) == blobs[i][1] for i in g.media()) and g.content("m1") == motion
    errors = dict(status()["errors"])
    assert errors["extern2.jpg"].startswith("Externe Bibliothek") and errors["fehlt.jpg"].startswith("Datei nicht gefunden")
    assert errors["ausbruch.jpg"].startswith("Ungültiger Pfad") and status()["skipped"] == 1
    ok("Ablage, Inhalte, Fortsetzen nach Abbruch, Motion Photos, Papierkorb und gesperrter Ordner")

    def uploads():
        return sum(p.startswith("/upload") for _, p in g.log)

    before = uploads()
    assert setup(password="", secret="", layout="{benutzer}/{jahr}", prefix=True, dbcopy=True).ok
    until(lambda: g.media().get("a2") == "Immich Backup/Ben-B/2025/2025-01-31_23-30-00_groß 'Urlaub'.mp4"
          and any(i.startswith("db") for i in g.media()) and idle(), "Formatwechsel")
    assert uploads() - before == 1
    ok("Formatwechsel verschiebt nur, Datenbank mitgesichert")

    rows[:] = [r for r in rows if r[0] not in ("a5", "x1", "x2", "x3")]
    asset("b1", "neu.jpg", "IMAGE", DAY, "/data/upload/u1/neu.jpg", b"neu" * 9)
    g.faults["lostreply"] = 1
    backup()
    post("sync")
    until(lambda: "b1" in g.media() and status()["done"] == 6 and idle(), "neue Datei")
    assert "a5" in g.media() and status()["failed"] == 0
    ok("Neues erkannt, in Immich Gelöschtes bleibt in Drive")

    stop(app)
    app = start()
    with sqlite3.connect("data/state.db") as x:
        x.execute("UPDATE media SET done=done-7200")
    for f in g.drive.values():
        if f.get("appProperties", {}).get("immichId") == "a1":
            f["trashed"] = True
    g.faults["session404"] = 1
    post("sync")
    until(lambda: "a1" in g.media() and idle(), "Wiederherstellung")
    ok("Neustart, in Drive Gelöschtes wird neu gesichert")

    g.faults["quota"] = 1
    asset("b2", "neu2.jpg", "IMAGE", DAY, "/data/upload/u1/neu2.jpg", b"neu2" * 9)
    backup()
    post("sync")
    until(lambda: "Google-Speicher ist voll" in status()["problem"], "Speicher voll")
    post("sync")
    until(lambda: "b2" in g.media() and idle(), "weiter nach vollem Speicher")
    ok("voller Speicher: Meldung, danach weiter")

    # ---------- Google-Adressen ----------
    g.faults["badhost"] = 1
    asset("b3", "neu3.jpg", "IMAGE", DAY, "/data/upload/u1/neu3.jpg", b"neu3" * 9)
    backup()
    post("sync")
    until(lambda: any("Unerwartete Adresse" in e[1] for e in status()["errors"]), "fremde Upload-Adresse")
    post("sync")
    until(lambda: "b3" in g.media() and idle(), "weiter nach fremder Upload-Adresse")
    g.faults["revoke"] = 1
    post("disconnect")
    assert status()["notice"] and not status()["connected"]
    secret = b"GEHEIM-REFRESH"
    assert not any(secret in open("data/" + f, "rb").read() for f in os.listdir("data")), "Token noch auf dem Datenträger"
    post("ack")
    for name in ("redirect", "badpage"):
        g.faults[name] = 1
        assert post("connect").status_code == 400
    assert stray == []
    ok("Token und Dateien gehen nur an Google, nach dem Trennen ist das Token gelöscht")

    # ---------- Kein Duplikat nach Neuinstallation ----------
    count = len(g.media())
    stop(app)
    os.rename("data", "data-alt")
    app = start()
    web.forget()
    status()
    web.get(URL + "api/folders", timeout=60)
    before = uploads()
    assert setup().ok and post("connect").ok
    until(lambda: status()["done"] == 8 and idle() and g.media()["a1"].startswith("Immich Backup/Fotos/2024/"), "Neuinstallation")
    assert uploads() == before and len(g.media()) == count
    ok("Neuinstallation: nichts doppelt, nichts erneut hochgeladen")
    for disk, data in blobs.values():
        with open(disk, "rb") as f:
            assert f.read() == data
    assert os.stat("data/state.db").st_mode & 0o777 == 0o600
    printed = open("app.log", "rb").read()
    assert secret not in printed and b"langes-passwort" not in printed and b"Traceback" not in printed, printed.decode()
    ok("Quelldateien unverändert, keine Geheimnisse im Log")
    print("Alle Tests bestanden.")
finally:
    app.kill()
