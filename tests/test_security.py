"""Greift die laufende App an und erwartet, dass nichts davon gelingt. Aufruf: python3 tests/test_security.py"""
import base64
import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time

import google_mock as g
import lab
import requests
from lab import (
    CID,
    DAY,
    SRC,
    URL,
    asset,
    backup,
    blobs,
    connected,
    device,
    fresh,
    idle,
    ok,
    photos,
    post,
    setup,
    state,
    status,
    until,
    untouched,
    web,
)

app = None
PASSWORD = "langes-passwort"
ANYONE = {"X-App": "1"}
HOME = "Host: 192.168.1.10:30490\r\n"


def ready(n=1, **env):
    global app
    app = fresh(app, **env)
    photos(n)
    backup()


def wire(data, wait=5):
    """Schickt rohe Bytes und gibt die erste Zeile der Antwort zurück."""
    with socket.create_connection(("127.0.0.1", 8090), timeout=wait) as s:
        try:
            s.sendall(data if isinstance(data, bytes) else data.encode("latin-1"))
            s.shutdown(socket.SHUT_WR)
            return s.recv(65536).decode("latin-1").split("\r\n")[0]
        except (TimeoutError, ConnectionError):
            return "keine Antwort"


def setup_code():
    global app
    if app:
        lab.stop(app)
    if os.path.exists("data"):
        shutil.rmtree("data")
    web.forget()
    app = lab.start()
    code, visitor = lab.printed_code(), device("127.0.0.12")
    r = visitor.get(URL + "api/status", timeout=9)
    assert r.status_code == 401 and r.json() == {"error": "Bitte gib den Einrichtungscode aus dem App-Log ein.", "setup": True}
    assert "Set-Cookie" not in r.headers and code not in visitor.get(URL, timeout=9).text
    assert visitor.get(URL + "api/folders", timeout=9).status_code == 401
    for action in ("setup", "folder", "connect", "disconnect", "toggle", "sync", "accept", "ack", "logout"):
        r = visitor.post(URL + "api/" + action, json={"password": PASSWORD, "path": "/mnt/tank", "code": code}, timeout=9)
        assert r.status_code == 401, action
    assert state("SELECT COUNT(*) FROM kv WHERE k IN ('pw','source','cid','secret','refresh')") == [(0,)]
    bad = [None, "", "AAAAA-AAAAA", code[:-1], code + "A", ["x"], "ä" * 10]
    answers = [visitor.post(URL + "api/code", json={"code": x}, timeout=9) for x in bad]
    assert [r.status_code for r in answers] == [401] * 5 + [429] * 2 and not any("key" in r.json() for r in answers)
    assert visitor.post(URL + "api/code", json={"code": code}, timeout=9).status_code == 429, "Raten wird gebremst"
    r = web.post(URL + "api/code", json={"code": code}, headers={"Host": "boese.example"}, timeout=9)
    assert r.status_code == 403 and "IP-Adresse" in r.json()["error"]
    assert web.get(URL + "api/status", headers={"Host": "boese.example"}, timeout=9).status_code == 403
    assert web.post(URL + "api/code", json={"code": code}, headers={"X-App": None}, timeout=9).status_code == 403
    assert post("code", code=f" {code.lower().replace('-', ' ')} ").ok, "Schreibweise ist egal"
    assert not status()["configured"]
    other = device("127.0.0.13")  # auch mit Code nur ein Browser zur selben Zeit
    assert other.post(URL + "api/code", json={"code": code}, timeout=9).status_code == 403
    assert code not in json.dumps(state("SELECT k, v FROM kv")) and code.replace("-", "") not in json.dumps(state("SELECT k, v FROM kv"))
    lab.stop(app)
    app = lab.start()
    assert lab.printed_code() != code and web.get(URL + "api/status", timeout=9).status_code == 401, "neuer Start, neuer Code"
    assert post("code", code=code).status_code == 401
    code = lab.printed_code()
    connected()
    late = device("127.0.0.14")
    assert late.post(URL + "api/code", json={"code": code}, timeout=9).status_code == 400, "Code gilt nur einmal"
    r = late.get(URL + "api/status", timeout=9)
    assert r.status_code == 401 and not r.json()["setup"]
    with open("app.log", encoding="utf-8") as f:
        before = f.read().count("Einrichtungscode")
    lab.stop(app)
    app = lab.start()
    with open("app.log", encoding="utf-8") as f:
        assert f.read().count("Einrichtungscode") == before, "nach der Einrichtung gibt es keinen Code mehr"
    ok("Ersteinrichtung nur mit dem Einmalcode aus dem App-Log")


def takeover():
    ready()
    intruder = device("127.0.0.9")
    for action in ("setup", "folder", "connect", "disconnect", "toggle", "accept", "logout"):
        r = intruder.post(URL + "api/" + action, json={"password": "angreifer-passwort"}, timeout=9)
        assert r.status_code == 403, action
    assert intruder.get(URL + "api/status", timeout=9).status_code == 403
    # die Kennung der Einrichtung lässt sich weder erraten noch nur mit dem Cookie nachahmen
    r = requests.get(URL + "api/status", headers={**ANYONE, "Cookie": "immich_gdrive=" + web.cookies["immich_gdrive"]}, timeout=9)
    assert r.status_code == 403
    web.get(URL + "api/folders", timeout=60)
    results, twins = [], []
    for _ in range(6):  # derselbe Browser schickt das Formular gleichzeitig mehrfach
        t = threading.Thread(target=lambda: results.append(setup().status_code))
        t.start()
        twins.append(t)
    for t in twins:
        t.join()
    assert results.count(200) == 1, results
    assert post("login", password=PASSWORD).ok and status()["configured"]
    assert intruder.post(URL + "api/setup", json={"password": "angreifer-passwort"}, timeout=9).status_code == 401
    ok("laufende Ersteinrichtung lässt sich nicht übernehmen, auch nicht gleichzeitig")


def brute_force():
    ready()
    connected()
    attacker, codes = device("127.0.0.7"), []

    def guess(n):
        codes.append(attacker.post(URL + "api/login", json={"password": f"falsch{n}"}, timeout=60).status_code)

    many = [threading.Thread(target=guess, args=(n,)) for n in range(12)]
    for t in many:
        t.start()
    for t in many:
        t.join()
    assert codes.count(401) <= 5 and codes.count(429) >= 7, codes
    begin, tried = time.time(), 0
    while time.time() < begin + 6:
        tried += attacker.post(URL + "api/login", json={"password": "x"}, timeout=60).status_code == 401
        time.sleep(.05)
    assert tried <= 3, tried
    r = attacker.post(URL + "api/login", json={"password": PASSWORD}, timeout=60)
    assert r.status_code == 429 and "Sekunden" in r.json()["error"], "auch das richtige Passwort muss jetzt warten"
    owner = device("127.0.0.3")
    begin = time.time()
    assert owner.post(URL + "api/login", json={"password": PASSWORD}, timeout=60).ok and time.time() - begin < 5
    ok("Passwort-Raten wird je Gerät gebremst, der Besitzer kommt trotzdem hinein")


def stolen_session():
    ready()
    connected()
    cookie, key = "immich_gdrive=" + web.cookies["immich_gdrive"], web.headers["X-Key"]
    r = requests.post(URL + "api/login", json={"password": PASSWORD}, headers=ANYONE, timeout=9)
    head = r.headers["Set-Cookie"]
    assert "HttpOnly" in head and "SameSite=Strict" in head and "Max-Age=2592000" in head
    assert web.cookies["immich_gdrive"] not in head, "Sitzung wiederverwendet"

    def code(**headers):
        return requests.get(URL + "api/status", headers={**ANYONE, **headers}, timeout=9).status_code

    assert code(Cookie=cookie) == code(**{"X-Key": key}) == code(Cookie=cookie, **{"X-Key": key[:-1]}) == 401
    assert code(Cookie=cookie, **{"X-Key": key}) == 200
    other = "immich_gdrive=" + r.cookies["immich_gdrive"]
    assert code(Cookie=other, **{"X-Key": key}) == 401, "Schlüssel einer anderen Sitzung"
    stored = json.dumps(state("SELECT k, v FROM kv"))
    assert key not in stored and web.cookies["immich_gdrive"] not in stored, "Sitzung im Klartext gespeichert"
    # Wer eine Sitzung hat, kann das Passwort trotzdem nicht ändern
    for old in ("", "falsch"):
        r = setup(password="neues-passwort-1", old=old)
        assert r.status_code == 400 and "bisherige Passwort" in r.json()["error"]
    second = device("127.0.0.4")
    assert second.post(URL + "api/login", json={"password": PASSWORD}, timeout=9).ok
    assert setup(password="neues-passwort-1", old=PASSWORD).ok
    assert status()["configured"], "die eigene Sitzung läuft weiter"
    assert second.get(URL + "api/status", timeout=9).status_code == 401 and code(Cookie=cookie, **{"X-Key": key}) == 401
    assert second.post(URL + "api/login", json={"password": PASSWORD}, timeout=9).status_code == 401
    # Ablauf
    with lab.sqlite3.connect("data/state.db", timeout=20) as x:
        x.execute("UPDATE kv SET v=? || substr(v, instr(v, ' ')) WHERE k LIKE 'sid:%'", (time.time() - 1,))
    assert web.get(URL + "api/status", timeout=9).status_code == 401
    for odd in ("immich_gdrive=", "immich_gdrive=\"\\", "=;;=", "immich_gdrive=%00; immich_gdrive=x", "a" * 9000, "\xff\xfe", "sid:x"):
        line = wire(f"GET /api/status HTTP/1.1\r\n{HOME}X-App: 1\r\nCookie: {odd}\r\n\r\n")
        assert " 401 " in line, (odd[:20], line)
    ok("gestohlenes Cookie allein nützt nichts, alte und abgelaufene Sitzungen sind ungültig")


def foreign_pages():
    ready()
    connected()
    before = status()["paused"]
    for headers in ({}, {"X-App": "0"}, {"Content-Type": "text/plain"}, {"Origin": "http://boese.example"}):
        r = web.post(URL + "api/toggle", data="{}", headers={"X-App": None, **headers}, timeout=9)
        assert r.status_code == 403, headers
    r = web.options(URL + "api/toggle", timeout=9, headers={"Origin": "http://boese.example",
                    "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-app"})
    assert r.status_code >= 400 and not any(h.lower().startswith("access-control") for h in r.headers)
    assert status()["paused"] == before
    r = requests.get(URL, timeout=9)
    for header, value in (("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                          ("Cross-Origin-Resource-Policy", "same-origin"), ("Cache-Control", "no-store")):
        assert r.headers[header] == value
    policy = r.headers["Content-Security-Policy"]
    for part in ("default-src 'none'", "frame-ancestors 'none'", "base-uri 'none'", "form-action 'none'", "connect-src 'self'"):
        assert part in policy
    assert "unsafe" not in policy and "http:" not in policy and "*" not in policy
    page = r.text
    for tag in ("script", "style"):
        found = re.findall(f"<{tag}>(.*?)</{tag}>", page, re.S)
        assert len(found) == 1 and base64.b64encode(hashlib.sha256(found[0].encode()).digest()).decode() in policy
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "Function(", "srcdoc", "javascript:"):
        assert risky not in page, risky
    markup = page.split("<script>")[0]
    assert not re.search(r"<[^>]+\son\w+=", markup), "Ereignis im HTML"
    assert not re.search(r"<[^>]+\sstyle=", markup), "die CSP verwirft style-Attribute"
    assert not re.search(r"@import|url\((?!#)|<(?:img|link|use|script)\b[^>]*(?:src|href)=\"(?![/#])", markup), "fremde Inhalte"
    evil = "<img src=x onerror=alert(1)>.jpg"
    asset("evil", evil, "IMAGE", DAY, "/data/upload/u1/fehlt-evil.jpg")
    backup()
    post("sync")
    until(lambda: status()["errors"], "Fehler mit bösem Dateinamen")
    r = web.get(URL + "api/status", timeout=9)
    assert r.json()["errors"][0][0] == evil and r.headers["Content-Type"].startswith("application/json")
    ok("fremde Seiten können nichts auslösen, Dateinamen werden nie als HTML eingesetzt")


def odd_requests():
    ready()
    connected()
    post_line = "POST /api/login HTTP/1.1\r\n" + HOME + "X-App: 1\r\n"
    good = json.dumps({"password": "falsch"})
    size = f"Content-Length: {len(good)}\r\n"
    for name, request, code in (
            ("chunked", post_line + "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n", "413"),
            ("chunked und Länge", post_line + size + "Transfer-Encoding: chunked\r\n\r\n" + good, "413"),
            ("Unicode-Ziffern", (post_line + "Content-Length: ").encode() + "٣".encode() + b"\r\n\r\n{}", "413"),
            ("riesige Länge", post_line + "Content-Length: 99999999999999999999\r\n\r\n", "413"),
            ("Liste statt Objekt", post_line + "Content-Length: 2\r\n\r\n[]", "400"),
            ("kein JSON", post_line + "Content-Length: 3\r\n\r\n{{{", "400"),
            ("tief verschachtelt", post_line + "Content-Length: 9000\r\n\r\n" + "[" * 9000, "400"),
            ("Kopfzeile zu lang", "GET / HTTP/1.1\r\n" + HOME + "X: " + "a" * 70000 + "\r\n\r\n", "431"),
            ("zu viele Kopfzeilen", "GET / HTTP/1.1\r\n" + HOME + "X: a\r\n" * 200 + "\r\n", "431"),
            ("Adresse zu lang", "GET /" + "a" * 70000 + " HTTP/1.1\r\n\r\n", "414"),
            ("Pfad nach oben", "GET /../../../etc/passwd HTTP/1.1\r\n" + HOME + "\r\n", "404"),
            ("Pfad kodiert", "GET /%2e%2e/%2e%2e/data/state.db HTTP/1.1\r\n" + HOME + "\r\n", "404"),
            ("Pfad im Symbol", "GET /icon.svg/../../data/state.db HTTP/1.1\r\n" + HOME + "\r\n", "404"),
            ("Pfad doppelt", "GET //data/state.db HTTP/1.1\r\n" + HOME + "\r\n", "404"),
            ("volle Adresse", "GET http://boese.example/api/status HTTP/1.1\r\n" + HOME + "\r\n", "404"),
            ("fremde Methode", "DELETE /api/status HTTP/1.1\r\n" + HOME + "X-App: 1\r\n\r\n", "501"),
            ("Unsinn", b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03", "")):
        line = wire(request)
        assert (f" {code} " in line) if code else ("200" not in line), (name, line)
    # angekündigter Inhalt kommt nie: keine Endlosverbindung, kein Fehler im Log
    assert "200" not in wire(post_line + "Content-Length: 500\r\n\r\n{", 20)
    for body in ({"path": {"a": 1}}, {"path": None}, {"path": "x" * 9000}, {"path": "/mnt/\0"}, {"path": "/mnt/../data"}):
        assert web.post(URL + "api/folder", json=body, timeout=9).status_code == 400, body
    for change in ({"source": "/mnt/../data"}, {"source": "/data"}, {"cid": "boese.example"}, {"layout": ""}, {"layout": ["x"] * 9}):
        r = setup(password="", **change)
        assert r.status_code in (200, 400), change
    assert setup(password="", layout="../../{jahr}/./..//x").ok
    until(lambda: g.media().get("p0") == "Immich Backup/2024/x/p0.jpg" and idle(), "Ablage bleibt im eigenen Ordner")
    assert status()["configured"]
    ok("überlange, widersprüchliche und unsinnige Anfragen, Pfadtricks")


def slow_connections():
    ready()
    connected()
    owner, held = device("127.0.0.3"), []
    for _ in range(60):
        try:
            s = socket.create_connection(("127.0.0.1", 8090), timeout=2)
            s.sendall(b"GET / HT")
            held.append(s)
        except OSError:
            pass
    end = time.time() + 20
    while time.time() < end:
        for s in held:
            try:
                s.sendall(b"T")
            except OSError:
                pass
        begin = time.time()
        assert owner.get(URL, timeout=5).ok and time.time() - begin < 3
        time.sleep(1)
    closed = 0
    for s in held:
        s.setblocking(False)
        try:
            closed += s.recv(10) == b""
        except BlockingIOError:
            pass
        except OSError:
            closed += 1
        s.close()
    assert closed == len(held), f"{closed} von {len(held)} getrennt"
    ok("60 absichtlich langsame Verbindungen: Oberfläche bleibt erreichbar, Verbindungen werden getrennt")


def links():
    ready()
    os.makedirs("mnt/tank/geheim", exist_ok=True)
    with open("mnt/tank/geheim/privat.jpg", "w") as f:
        f.write("PRIVAT")
    for i, target in (("s1", "mnt/tank/geheim/privat.jpg"), ("s2", "/etc/passwd"), ("s3", "/proc/self/environ")):
        asset(i, i + ".jpg", "IMAGE", DAY, f"/data/upload/u1/{i}.jpg")
        os.symlink(os.path.abspath(target), f"{SRC}/upload/u1/{i}.jpg")
    os.symlink(os.path.abspath("mnt/tank/geheim"), f"{SRC}/upload/u1/ordner")
    asset("s4", "s4.jpg", "IMAGE", DAY, "/data/upload/u1/ordner/privat.jpg")
    asset("s5", "s5.jpg", "IMAGE", DAY, "/data/upload/../../../../../tank/geheim/privat.jpg")
    asset("s6", "s6.jpg", "IMAGE", DAY, "/mnt/tank/geheim/privat.jpg")  # ohne externe Bibliothek
    asset("s7", "s7.jpg", "IMAGE", DAY, "/mnt/.ix-apps/app_mounts/andere/config.jpg", library="L")
    os.makedirs("mnt/.ix-apps/app_mounts/andere", exist_ok=True)
    with open("mnt/.ix-apps/app_mounts/andere/config.jpg", "w") as f:
        f.write("PRIVAT")
    os.symlink(os.path.abspath("data/state.db"), f"{SRC}/upload/u1/s8.jpg")
    asset("s8", "s8.jpg", "IMAGE", DAY, "/data/upload/u1/s8.jpg")
    os.makedirs("mnt/tank/fotos", exist_ok=True)
    os.symlink(os.path.abspath("mnt/.ix-apps/app_mounts/andere/config.jpg"), "mnt/tank/fotos/ueber-link.jpg")
    asset("s9", "s9.jpg", "IMAGE", DAY, "/mnt/tank/fotos/ueber-link.jpg", library="L")
    backup()
    connected()
    until(lambda: status()["done"] == 1 and status()["failed"] == 9 and idle(), "nur das echte Foto")
    assert set(g.media()) == {"p0"}
    ok("Verknüpfungen und Pfade, die aus dem Immich-Ordner führen, werden abgelehnt")


def foreign_host_after_setup():
    ready()
    connected()
    until(lambda: status()["done"] == 1 and idle(), "erste Sicherung")  # sonst träfe der nächste Neustart eine laufende Anfrage
    headers = {"Host": "boese.example", "X-App": "1", "X-Key": web.headers["X-Key"],
               "Cookie": "immich_gdrive=" + web.cookies["immich_gdrive"]}
    assert requests.get(URL + "api/status", headers=headers, timeout=9).status_code == 403
    assert requests.post(URL + "api/toggle", json={}, headers=headers, timeout=9).status_code == 403
    assert requests.post(URL + "api/login", json={"password": PASSWORD}, headers={"Host": "boese.example", "X-App": "1"}, timeout=9).status_code == 403
    assert status()["paused"] is False
    port = URL.rsplit(":", 1)[1].strip("/")
    for host in ("192.168.178.20", "truenas", "truenas.local", "truenas.fritz.box", "100.101.102.103", "[fd00::5]"):
        assert requests.get(URL + "api/status", headers={**headers, "Host": f"{host}:{port}"}, timeout=9).ok, host
    ready(ALLOWED_HOSTS="fotos.example.de")
    connected()
    until(lambda: status()["done"] == 1 and idle(), "zweite Sicherung")
    headers.update({"Host": "fotos.example.de", "X-Key": web.headers["X-Key"], "Cookie": "immich_gdrive=" + web.cookies["immich_gdrive"]})
    assert requests.get(URL + "api/status", headers=headers, timeout=9).ok
    assert requests.get(URL + "api/status", headers={**headers, "Host": "boese.example"}, timeout=9).status_code == 403
    ok("auch nach der Einrichtung nur über eine Heimnetz-Adresse")


def dump_links():
    ready()
    connected()
    until(lambda: status()["done"] == 1 and idle(), "erste Sicherung")
    # Ein gültiges fremdes Backup mit einem Foto mehr: Würde die App der Verknüpfung folgen, käme es in Drive an
    os.makedirs("mnt/tank", exist_ok=True)
    outside = "mnt/tank/fremd.sql.gz"
    asset("fremd", "fremd.jpg", "IMAGE", DAY, "/data/upload/u1/fremd.jpg", b"fremd")
    newest = os.path.basename(backup())
    os.rename(f"{SRC}/backups/{newest}", outside)
    os.symlink(os.path.abspath(outside), f"{SRC}/backups/{newest}")
    post("sync")
    until(lambda: idle() and status()["hints"], "Hinweis auf unbrauchbares Backup")
    assert status()["done"] == 1 and status()["total"] == 1 and set(g.media()) == {"p0"}
    os.remove(f"{SRC}/backups/{newest}")
    fifo = f"{SRC}/backups/immich-db-backup-20990101T020000-v4.0.0-pg14.19.sql.gz"
    os.mkfifo(fifo)
    begin = time.time()
    assert web.get(URL + "api/status", timeout=5).ok and time.time() - begin < 3
    post("sync")
    until(lambda: idle(), "nach der Pipe weiter erreichbar")
    assert time.time() - begin < 20
    os.remove(fifo)
    ok("Datenbank-Backup als Verknüpfung oder Pipe: nichts Fremdes gelesen, die App bleibt erreichbar")


def only_google():
    # Proxy-Einstellungen der Umgebung dürfen nichts umleiten
    trap = "http://127.0.0.1:9998"
    ready(HTTP_PROXY=trap, HTTPS_PROXY=trap, http_proxy=trap, https_proxy=trap, ALL_PROXY=trap)
    connected()
    until(lambda: status()["done"] == 1, "Sicherung ohne Proxy")
    assert lab.stray == []
    a = lab.load()
    for url in ("http://www.googleapis.com/x", "https://www.googleapis.com.boese.example/", "https://boese.example/www.googleapis.com",
                "https://www.googleapis.com@boese.example/", "https://www.googleapis.com:444/", "https://user:x@www.googleapis.com/",
                "https://169.254.169.254/", "file:///etc/passwd", "https://googleapis.com/", "//www.googleapis.com/", ""):
        try:
            a.drive.Google().get(url, timeout=1)
        except RuntimeError as e:
            assert "Unerwartete Adresse" in str(e)
            continue
        raise AssertionError("zugelassen: " + url)
    # Ein Server mit fremdem Zertifikat gibt sich als Google aus
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
                    "-subj", "/CN=www.googleapis.com", "-addext", "subjectAltName=DNS:www.googleapis.com",
                    "-keyout", "tls.key", "-out", "tls.crt"], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("tls.crt", "tls.key")
    server = http.server.HTTPServer(("127.0.0.1", 9443), lab.Stranger)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.handle_error = lambda *x: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = socket.getaddrinfo
    socket.getaddrinfo = lambda *x, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 9443))]
    try:
        fake = requests.Session()
        fake.trust_env = False
        assert lab.ORIGINAL(fake, "GET", "https://www.googleapis.com/x", verify="tls.crt", timeout=5).ok, "der Aufbau stimmt nicht"
        lab.stray.clear()
        a.drive.Google().post("https://www.googleapis.com/x", data="geheim", timeout=5)
    except requests.exceptions.SSLError as e:
        assert "nicht vertrauenswürdig" in a.sync.explain(e)
    else:
        raise AssertionError("fremdes Zertifikat angenommen")
    finally:
        socket.getaddrinfo = real
        server.shutdown()
    assert lab.stray == []
    ok("nur Google über geprüftes TLS, keine Proxys, keine Umleitungen, keine ähnlichen Adressen")


def no_traces():
    ready()
    connected(dbcopy=True)
    until(lambda: status()["done"] == 1 and idle(), "Sicherung")
    r = web.get(URL + "api/status", timeout=9).text
    for private in ("GEHEIM-REFRESH", '"sec"', PASSWORD, '"pw"'):
        assert private not in r, private
    for name in os.listdir("data"):
        assert os.stat("data/" + name).st_mode & 0o077 == 0, name
    post("sync")  # legt auch die Kopie der Datenbank neu an
    until(lambda: idle() and os.path.exists("data/state-kopie.db"), "Kopie")
    post("disconnect")
    for name in os.listdir("data"):
        with open("data/" + name, "rb") as f:
            assert b"GEHEIM-REFRESH" not in f.read(), name
    ok("keine Geheimnisse in Antworten, nach dem Trennen auch nicht auf dem Datenträger")


ALL = [setup_code, takeover, brute_force, stolen_session, foreign_pages, foreign_host_after_setup, odd_requests, slow_connections, links, dump_links, only_google, no_traces]
try:
    for test in ALL:
        if len(sys.argv) == 1 or test.__name__ in sys.argv[1:]:
            test()
            assert app.poll() is None, "Die App ist abgestürzt"
            untouched()
            blobs.clear()
    assert lab.stray == [] and g.broken == [], g.broken
    with open("app.log", "rb") as f:
        printed = f.read()
    for private in (b"GEHEIM-REFRESH", PASSWORD.encode(), b"neues-passwort-1", b"Traceback", b".jpg", b"127.0.0.", CID.encode()):
        assert private not in printed, private
    print("Alle Sicherheitstests bestanden.")
finally:
    if app:
        app.kill()
