"""Spielt Einrichtung, Sicherung, Störungen und Angriffe durch. Aufruf: python3 tests/test_app.py"""
import os
import sqlite3
import time

import google_mock as g
import requests
from lab import DAY, URL, asset, backup, blobs, idle, ok, post, raw, rows, setup, start, status, stop, stray, unlock, until, uploads, web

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
    for icon, kind, start_bytes in (("icon.svg", "image/svg+xml", b"<svg"), ("icon.png", "image/png", b"\x89PNG"),
                                    ("favicon.ico", "image/png", b"\x89PNG")):
        r = requests.get(URL + icon, timeout=5)
        assert r.ok and r.content.startswith(start_bytes) and r.headers["Content-Type"] == kind, icon
        assert r.headers["X-Content-Type-Options"] == "nosniff" and "default-src 'none'" in r.headers["Content-Security-Policy"]
    assert requests.get(URL + "api/folders", timeout=5).status_code == 403
    assert web.get(URL + "api/status", timeout=5).status_code == 401 and setup().status_code == 401
    unlock()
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
    unlock()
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
    assert g.broken == [], g.broken
    print("Alle Tests bestanden.")
finally:
    app.kill()
