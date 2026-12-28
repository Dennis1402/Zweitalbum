"""Prüft einzelne Bausteine der App, vor allem Gleichzeitiges, das sich von außen nicht sicher auslösen lässt.
Aufruf: python3 tests/test_units.py"""
import ast
import itertools
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time

import lab
import requests
from lab import ok

APP_DIR = os.path.dirname(os.path.abspath(lab.APP))
a = lab.load()
drive, store, sync = a.drive, a.store, a.sync
TOKEN = "GEHEIM-REFRESH"


class Reply:
    headers: dict = {}

    def __init__(self, body, code=200):
        self.body, self.status_code, self.text = body, code, str(body)

    def json(self):
        return self.body


class Oauth:
    """Steht für drive.Google. Hält Anfragen an, bis der Test sie freigibt."""
    def __init__(self):
        self.revoked, self.asked, self.go = [], threading.Event(), threading.Event()

    def __call__(self):
        return self

    def post(self, url, data=None, timeout=None):
        if url.endswith("/revoke"):
            self.revoked.append(data["token"])
            return Reply({})
        self.asked.set()
        assert self.go.wait(20)
        if url.endswith("/device/code"):
            return Reply({"device_code": "d", "user_code": "ABCD", "verification_url": "https://www.google.com/device",
                          "interval": 0, "expires_in": 20})
        return Reply({"refresh_token": TOKEN, "access_token": "t", "expires_in": 3600})


def background(f, *args):
    t = threading.Thread(target=f, args=args, daemon=True)
    t.start()
    return t


def finished(*threads):
    for t in threads:
        t.join(20)
        assert not t.is_alive(), "hängt"


def forget_login():
    store.q("DELETE FROM kv WHERE k IN ('refresh', 'notice', 'rescan')")
    store.live.update(login=None, problem="", token="", exp=0)


def modules():
    """Der Einstieg läuft wie im Image (-I sucht nicht neben der Datei), und jedes Modul ist eingebunden."""
    names = {n[:-3] for n in os.listdir(APP_DIR) if n.endswith(".py")}
    assert names == {"config", "store", "drive", "immich", "sync", "web", "zweitalbum"}, names
    assert not names - {"zweitalbum"} & set(sys.stdlib_module_names), "Name verdeckt ein Modul von Python"
    order = ["config", "store", "drive", "immich", "sync", "web", "zweitalbum"]  # jedes kennt nur die davor
    for i, name in enumerate(order):
        with open(f"{APP_DIR}/{name}.py", encoding="utf-8") as f:
            used = {x.module for x in ast.walk(ast.parse(f.read())) if isinstance(x, ast.ImportFrom)}
        assert not used & set(order[i:]), (name, used)
    env = {"PATH": os.environ["PATH"], "HOST_DIR": lab.WORK + "/mnt", "DATA_DIR": lab.WORK + "/echt", "PORT": "8091"}
    p = subprocess.Popen([sys.executable, "-I", "-B", "-u", lab.APP], env=env, cwd="/", stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    try:
        assert p.stdout
        first = [p.stdout.readline(), p.stdout.readline()]
        assert "läuft auf Port 8091" in first[0] and "Einrichtungscode: " in first[1], first
        for _ in range(50):
            try:
                assert requests.get("http://127.0.0.1:8091/health", timeout=5).json() == {"ok": True}
                break
            except requests.ConnectionError:
                time.sleep(.1)
        else:
            raise AssertionError("antwortet nicht")
    finally:
        p.kill()
    ok("Aufteilung in Module, Start wie im Image")


def page():
    """Jede Kennung gibt es genau einmal, und Skript, Beschriftungen und Hinweise zeigen nur auf vorhandene."""
    with open(f"{APP_DIR}/page.html", encoding="utf-8") as f:
        text = f.read()
    markup, script = text.split("<script>")
    ids = re.findall(r'\sid="([^"]+)"', markup)
    assert len(ids) == len(set(ids)), "Kennung doppelt"
    used = set(re.findall(r"\b(?:el|say|draw|list)\('(\w+)'", script)) | set(re.findall(r'href="#(\w+)"', markup))
    labels = set(re.findall(r'<label for="(\w+)"', markup))
    described = {i for x in re.findall(r'aria-describedby="([^"]+)"', markup) for i in x.split()}
    assert not (used | labels | described) - set(ids), (used | labels | described) - set(ids)
    assert set(re.findall(r'<(?:input|select) id="(\w+)"', markup)) == labels, "Feld ohne Beschriftung"
    ok("Oberfläche: Kennungen eindeutig, jedes Feld beschriftet")


def foreign_storage():
    if os.getuid() == 0:
        return print("--  übersprungen: Root darf alles beschreiben")
    os.makedirs("fremd", mode=0o500)
    env = {"PATH": os.environ["PATH"], "HOST_DIR": lab.WORK + "/mnt", "DATA_DIR": lab.WORK + "/fremd", "PORT": "8091"}
    r = subprocess.run([sys.executable, "-I", "-B", lab.APP], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 1 and "truenas.yaml" in r.stderr and "bei beiden Diensten" in r.stderr and "Traceback" not in r.stderr, r.stderr
    ok("App-Speicher eines anderen Benutzers: klare Meldung statt Absturz")


def unreadable_immich():
    """Jede Stelle, an der das Leserecht fehlen kann, ergibt dieselbe klare Meldung ohne Pfade."""
    if os.getuid() == 0:
        return print("--  übersprungen: Root darf alles lesen")
    im, src = a.immich, lab.SRC
    os.makedirs(src + "/upload/u1", exist_ok=True)
    os.makedirs("mnt/tank/extern", exist_ok=True)
    photo, dump = src + "/upload/u1/geheimer-name.jpg", src + "/backups/immich-db-backup-20260101T020000-v4.0.0-pg14.19.sql.gz"
    outside = "mnt/tank/extern/geheimer-name.jpg"
    for path in (photo, dump, outside):
        with open(path, "wb") as f:
            f.write(b"x")
    store.q("INSERT INTO media(id, name, kind, folder, path, taken) VALUES('r1','a','IMAGE','f','/data/upload/u1/geheimer-name.jpg',''),"
            " ('r2','b','IMAGE','f','ext:/mnt/tank/extern/geheimer-name.jpg','')")
    assert im.no_access() is None, im.no_access()

    def closed(path, what, bits=0):
        mode = os.stat(path).st_mode & 0o777
        os.chmod(path, bits)
        try:
            text = im.no_access()
            assert text and text.startswith(f"Kein Leserecht für {what}: "), (path, text)
            assert f"als {os.getuid()}:{os.getgid()}, der Besitzer ist {os.getuid()}:{os.getgid()} mit den Rechten {bits:03o}." in text, text
            assert "#leserechte" in text and "geheim" not in text and "app_mounts" not in text and len(text) < 300, text
        finally:
            os.chmod(path, mode)
        assert im.no_access() is None

    for path in (src, src + "/upload", os.path.dirname(src)):
        closed(path, "den Immich-Ordner")
    for path, bits in ((src + "/backups", 0), (src + "/backups", 0o100), (src + "/backups", 0o400), (dump, 0)):
        closed(path, "die Datenbank-Backups von Immich", bits)
    closed(photo, "Originale von Immich")
    closed(outside, "eine externe Bibliothek von Immich")
    os.remove(photo)  # fehlt nur: kein Rechteproblem
    assert im.no_access() is None

    # Fehlt das Datenbank-Backup, darf eine gesperrte externe Bibliothek diese Meldung nicht verdecken
    os.rename(dump, "weg.sql.gz")
    os.chmod(outside, 0)
    try:
        im.newest_dump()
    except RuntimeError as e:
        assert "noch kein Datenbank-Backup" in str(e), e
    else:
        raise AssertionError("Backup erfunden")
    finally:
        os.chmod(outside, 0o644)
        os.rename("weg.sql.gz", dump)
    # Ein Backup mit unbekanntem Namen, das gerade verschwindet, stört weder Suche noch Prüfung
    lost = os.path.dirname(dump) + "/immich-db-backup-x.sql.gz"
    os.symlink("/gibt/es/nicht", lost)
    assert im.no_access() is None and im.newest_dump().endswith(os.path.basename(dump))
    os.remove(lost)

    # Schon bei der Einrichtung zeigt der gefundene Ordner, was fehlt. 0400: Die Namen sind sichtbar, die Dateien nicht
    for path, what in ((src + "/backups", "die Datenbank-Backups von Immich"), (src, "den Immich-Ordner")):
        os.chmod(path, 0o400)
        try:
            entry = next(x for x in im.detect()["folders"] if x["path"] == "/" + src)
            assert entry["closed"].startswith(f"Kein Leserecht für {what}: "), entry
        finally:
            os.chmod(path, 0o755)
    entry = next(x for x in im.detect()["folders"] if x["path"] == "/" + src)
    assert entry["closed"] == "" and entry["backup"], entry

    # Suche und Eintrag von Hand vor der Einrichtung
    source = store.get("source")
    store.q("DELETE FROM kv WHERE k='source'")
    os.chmod(src, 0)
    try:
        found = im.detect()
        assert not found["folders"] and found["denied"] == 1 and "#leserechte" in found["advice"], found
        try:
            im.add_folder("/" + src)
        except RuntimeError as e:
            assert "#leserechte" in sync.explain(e), e
        else:
            raise AssertionError("angenommen")
        os.chmod("mnt", 0)
        assert im.no_access().startswith("Kein Leserecht für /mnt: ")
    finally:
        os.chmod("mnt", 0o755)
        os.chmod(src, 0o755)
        store.put("source", source)
        store.q("DELETE FROM media WHERE id IN ('r1', 'r2')")
        os.remove(dump)
        os.remove(outside)
    ok("fehlendes Leserecht auf Ordner, Backups, Fotos und externe Bibliotheken: klare Meldung mit Lösung")


def disconnect_while_polling():
    real = drive.Google
    try:
        # Google bestätigt genau in dem Moment, in dem der Besitzer trennt
        forget_login()
        drive.Google = fake = Oauth()
        mine = drive.supersede()
        store.live["login"] = {"url": "u", "code": "c"}
        t = background(drive.poll, {"device_code": "d", "interval": 0, "expires_in": 20}, mine)
        assert fake.asked.wait(10)
        drive.disconnect()
        assert store.live["login"] is None
        fake.go.set()
        finished(t)
        assert store.get("refresh") is None and store.get("rescan") is None, "Token nach dem Trennen gespeichert"
        assert fake.revoked == [TOKEN], "das überzählige Token muss bei Google ungültig werden"

        # eine alte Anmeldung darf eine neue weder beenden noch überschreiben
        forget_login()
        drive.Google = fake = Oauth()
        t = background(drive.poll, {"device_code": "d", "interval": 0, "expires_in": 20}, drive.supersede())
        assert fake.asked.wait(10)
        drive.supersede()
        store.live.update(login={"url": "neu", "code": "neu"}, problem="neu")
        fake.go.set()
        finished(t)
        assert store.live["login"] == {"url": "neu", "code": "neu"} and store.live["problem"] == "neu"
        assert store.get("refresh") is None

        # getrennt, während noch der Code angefordert wird
        forget_login()
        drive.Google = fake = Oauth()
        t = background(drive.connect)
        assert fake.asked.wait(10)
        drive.disconnect()
        fake.go.set()
        finished(t)
        assert store.live["login"] is None and store.get("refresh") is None

        # ohne Störung klappt es
        forget_login()
        store.wake.clear()
        drive.connect()
        assert store.wake.wait(10)
        assert store.get("refresh") == TOKEN and store.get("rescan") == "1"
        for _ in range(100):
            if store.live["login"] is None:
                break
            time.sleep(.05)
        assert store.live["login"] is None and store.live["problem"] == ""

        # viele Versuche mit zufälligem Zeitpunkt
        for n in range(200):
            forget_login()
            t = background(drive.poll, {"device_code": "d", "interval": 0, "expires_in": 20}, drive.supersede())
            time.sleep(n % 10 / 5000)
            drive.disconnect()
            finished(t)
            assert store.get("refresh") is None, n
    finally:
        drive.Google = real
        forget_login()
        store.wake.clear()
    ok("Trennen während der Google-Anmeldung: das Token wird nie nachträglich gespeichert")


def late_access_token():
    real = drive.http

    class Slow:
        answer = Reply({"access_token": "alt", "expires_in": 3600})

        def post(self, url, **k):
            store.put("refresh", "neu")  # inzwischen getrennt und neu verbunden
            return self.answer

    try:
        drive.http = slow = Slow()
        for answer in (slow.answer, Reply({"error": "invalid_grant"}, 400)):
            forget_login()
            store.put("refresh", "alt")
            slow.answer = answer
            try:
                drive.token()
            except drive.Halt:
                pass
            else:
                raise AssertionError("altes Zugriffstoken übernommen")
            assert store.live["token"] == "" and store.get("refresh") == "neu"
    finally:
        drive.http = real
        forget_login()
    ok("verspätete Antworten zu einer alten Anmeldung ändern die neue nicht")


def backups_in_parallel():
    real, logged = store.db, []

    class Watched:
        """Prüft bei jeder Kopie, dass kein anderer Thread an die Datenbank kommt."""
        during = staticmethod(lambda: None)

        def __getattr__(self, name):
            return getattr(real, name)

        def backup(self, *args, **k):
            got = []
            finished(background(lambda: got.append(store.lock.acquire(blocking=False))))
            assert got == [False], "Kopie ohne Sperre"
            self.during()
            return real.backup(*args, **k)

    store.log, old_log = logged.append, store.log
    store.db = drive.db = watched = Watched()
    try:
        end, wrong = time.time() + 3, []

        def work(f):
            try:
                while time.time() < end:
                    f()
            except Exception as e:
                wrong.append(e)

        def change():
            with store.together():
                store.put("a", "1")
                store.put("b", "1")
            with store.together():
                store.put("a", "2")
                store.put("b", "2")

        change()
        finished(*(background(work, f) for f in (store.backup_state, store.backup_state, store.backup_state, change)))
        assert not wrong and not logged, (wrong, logged)
        assert store.healthy(store.COPY)
        copy = sqlite3.connect(store.COPY)
        assert len(set(copy.execute("SELECT v FROM kv WHERE k IN ('a', 'b')"))) == 1, "halbe Änderung in der Kopie"
        copy.close()

        # Trennen mitten in einer Kopie: Das Token darf danach in keiner Datei mehr stehen
        google, drive.Google = drive.Google, Oauth()
        try:
            store.put("refresh", TOKEN)
            threads = []
            watched.during = lambda: (threads.append(background(drive.disconnect)), time.sleep(.3))
            store.backup_state()
            finished(*threads)
        finally:
            drive.Google = google
        assert len(threads) == 1 and store.get("refresh") is None
        for name in os.listdir(store.DATA):
            with open(f"{store.DATA}/{name}", "rb") as f:
                assert TOKEN.encode() not in f.read(), name
    finally:
        store.db = drive.db = real
        store.log = old_log
    ok("Kopien der Datenbank aus mehreren Threads: gesperrt, vollständig und ohne altes Token")


def clicks_while_working():
    store.wake.clear()
    store.wake.set()
    begin = time.time()
    sync.nap(5)
    assert time.time() - begin < 1, "Signal vor der Pause verloren"
    sync.nap(.3)
    assert time.time() - begin >= .3, "Signal wirkt nur einmal"

    store.put("refresh", "r")
    store.put("paused", "0")
    cycle, waited = sync.cycle, []

    def fake(pool, seen):
        waited.append(time.time())
        if len(waited) == 1:
            store.wake.set()  # Klick, während gearbeitet wird; danach folgt noch eine Runde ohne Pause
        elif len(waited) == 2:
            sync.nap(15)
        else:
            raise SystemExit

    sync.cycle = fake
    try:
        finished(background(sync.worker))
    finally:
        sync.cycle = cycle
    assert len(waited) == 3 and waited[2] - waited[1] < 5, "Klick während der Arbeit ging verloren"

    # „Jetzt synchronisieren“ genau zwischen Lesen und Zurücksetzen des Wunsches
    get, threads = store.get, []

    def slow_get(k):
        value = get(k)
        threads.append(background(store.put, "rescan", "1"))
        time.sleep(.2)
        return value

    for before in ("0", "1"):
        store.put("rescan", before)
        sync.get = slow_get
        try:
            assert sync.wanted() == (before == "1")
        finally:
            sync.get = get
        finished(*threads)
        assert store.get("rescan") == "1", "gleichzeitiger Klick überschrieben"
    forget_login()
    ok("Klicks während der Arbeit gehen nicht verloren")


def google_hiccup():
    """Eine kurze Störung bei Google beendet die Anmeldung nicht, der angezeigte Code gilt weiter."""
    real, answers = drive.Google, [Reply({"error": "internal_failure"}, 503),
                                   Reply({"refresh_token": TOKEN, "access_token": "t", "expires_in": 3600})]

    class Shaky:
        def post(self, *a, **k):
            return answers.pop(0)

    forget_login()
    try:
        drive.Google = Shaky
        drive.poll({"device_code": "d", "interval": 0, "expires_in": 20}, drive.supersede())
        assert store.get("refresh") == TOKEN and store.live["problem"] == "", store.live["problem"]
    finally:
        drive.Google = real
        forget_login()
    ok("kurze Störung bei Google während der Anmeldung")


def logged_out_upload():
    """Läuft die Anmeldung ab, während mehrere Dateien unterwegs sind, ist das kein Fehler der einzelnen Datei."""
    forget_login()
    os.makedirs(lab.SRC + "/upload/u1", exist_ok=True)
    with open(lab.SRC + "/upload/u1/t.jpg", "wb") as f:
        f.write(b"x")
    store.q("INSERT INTO media(id, name, kind, folder, path, taken) VALUES('t', 't.jpg', 'IMAGE', 'f', '/data/upload/u1/t.jpg', '')")
    real, drive.http = drive.http, None  # ohne Anmeldung darf gar keine Anfrage hinausgehen
    try:
        row = store.q("SELECT id,name,kind,folder,path,fid,done,session,tries,newid,mark FROM media WHERE id='t'")[0]
        assert sync.transfer(row) is None
        assert store.q("SELECT error, tries FROM media WHERE id='t'") == [(None, 0)]
    finally:
        drive.http = real
        store.q("DELETE FROM media WHERE id='t'")
    ok("Anmeldung endet während eines Uploads: kein Fehler bei der Datei")


def dump_just_finished():
    """Wird ein Datenbank-Backup erst fertig, während es gelesen wird, zählt es beim nächsten Blick."""
    dump, real, reads = lab.SRC + "/backups/immich-db-backup-20260101T020000-v4.0.0-pg14.19.sql.gz", sync.scan, []
    with open(dump, "wb") as f:
        f.write(b"halb")

    def scan(path):
        reads.append(path)
        if len(reads) == 1:
            with open(path, "ab") as f:
                f.write(b"-fertig")
            raise a.immich.DumpError("Die Datei ist beschädigt oder unvollständig.")

    try:
        sync.scan = scan
        sync.refresh_list(True)
        assert len(reads) == 2 and not a.immich.bad and store.get("bad") is None, (reads, a.immich.bad)
    finally:
        sync.scan = real
        store.live.pop("read", None)
        os.remove(dump)
    ok("Datenbank-Backup wird während des Lesens fertig")


def odd_dumps():
    """Was kein normales Backup ist, darf das nächstältere nicht aufhalten."""
    folder = os.path.abspath(lab.SRC + "/backups")
    good, odd = (f"{folder}/immich-db-backup-{day}T020000-v4.0.0-pg14.19.sql.gz" for day in ("20260101", "20260102"))
    with open(good, "wb") as f:
        f.write(b"x")
    real, read = sync.scan, []

    def scan(path):
        with sqlite3.connect(":memory:") as work:
            if path == odd:
                a.immich.read_dump(path, work)
        read.append(path)

    def listen(path):
        os.chdir(folder)  # der Pfad eines Sockets darf nur kurz sein
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.bind(os.path.basename(path))
        finally:
            os.chdir(lab.WORK)

    try:
        sync.scan = scan
        for make in (lambda p: os.symlink(folder + "/fehlt", p), lambda p: os.symlink(p, p), os.mkfifo, listen, os.mkdir):
            make(odd)
            sync.refresh_list(True)
            assert read.pop() == good and store.get("bad") == "Die Datei ist keine normale Datei im Backup-Ordner.", store.get("bad")
            os.rmdir(odd) if os.path.isdir(odd) else os.remove(odd)
            a.immich.bad.clear()
    finally:
        sync.scan = real
        store.live.pop("read", None)
        store.q("DELETE FROM kv WHERE k='bad'")
        os.remove(good)
    ok("tote Verknüpfung, Pipe, Socket oder Ordner statt Backup: das nächstältere zählt")


def changing_sample():
    """Ob der ganze Ordner fehlt, zeigt eine zufällige Stichprobe. Sie darf nur einmal gefragt werden."""
    store.put("refresh", TOKEN)
    store.q("INSERT INTO media(id, name, kind, folder, path, taken, fid, place, done, md5, checked) VALUES"
            "('w', 'w.jpg', 'IMAGE', 'f', '/data/upload/u1/weg.jpg', '', 'F', 'f/w.jpg', 1, 'x', -1)")
    real, answers = sync.source_gone, [True, False]
    try:
        sync.source_gone = lambda: answers.pop(0)
        sync.recheck()
    except sync.Halt as e:
        assert "nicht erreichbar" in str(e), e
    else:
        raise AssertionError("keine Pause")
    finally:
        sync.source_gone = real
        store.q("DELETE FROM media WHERE id='w'")
        forget_login()
    ok("Nachprüfen bei fehlendem Dataset")


def never_dies():
    """Scheitert schon die Behandlung eines Fehlers, läuft der Hintergrund-Thread trotzdem weiter."""
    real, naps, again = (sync.cycle, sync.source_gone, sync.nap, sync.watch_access), [], threading.Event()

    def cycle(*_):
        if naps:
            again.set()
            threading.Event().wait()  # hier endet der Test, der Thread gehört zu keinem anderen
        raise OSError(5, "Lesefehler")

    def broken():
        raise sqlite3.OperationalError("disk I/O error")

    store.put("source", f"{lab.WORK}/{lab.SRC}")
    store.put("refresh", TOKEN)
    try:
        sync.cycle, sync.source_gone, sync.nap, sync.watch_access = cycle, broken, naps.append, lambda: None
        t = background(sync.worker)
        assert again.wait(10) and t.is_alive() and naps == [60], naps
        assert "startet in einer Minute" in store.live["problem"]
    finally:
        sync.cycle, sync.source_gone, sync.nap, sync.watch_access = real
        forget_login()
    ok("Hintergrund-Thread übersteht auch unerwartete Fehler")


def half_setup():
    """Scheitert das Speichern mittendrin, bleibt keine halbe Einrichtung zurück."""
    web, real = a.web, a.web.put
    source = store.get("source")
    store.q("DELETE FROM kv WHERE k IN ('source', 'pw')")
    web.live["folders"] = [{"path": "/mnt/x", "dumps": "/mnt/x/backups", "backup": 1}]

    def full(k, v):
        if k == "secret":
            raise sqlite3.OperationalError("database or disk is full")
        real(k, v)

    try:
        web.put = full
        web.save({"password": "langes-passwort", "source": "/mnt/x", "layout": "{jahr}", "secret": "s", "cid": lab.CID})
    except sqlite3.OperationalError:
        assert store.get("pw") is None and store.get("source") is None and store.get("cid") is None
    else:
        raise AssertionError("kein Fehler")
    finally:
        web.put = real
        web.live["folders"] = []
        store.put("source", source)
    ok("voller Speicher bei der Einrichtung: ganz oder gar nicht")


def failing_status():
    """Scheitert die Statusabfrage, nennt die App den Grund, statt die Verbindung ohne Antwort zu schließen."""
    web = a.web
    real = web.status, web.Web.refusal

    def full():
        raise sqlite3.OperationalError("database or disk is full")

    server = web.Server(("127.0.0.1", 0), web.Web)
    background(server.serve_forever)
    try:
        web.status, web.Web.refusal = full, lambda self: None
        r = requests.get(f"http://127.0.0.1:{server.server_port}/api/status", headers={"X-App": "1"}, timeout=10)
        assert r.status_code == 500 and r.json() == {"error": "Der Speicher für die App-Daten ist voll."}, r.text
    finally:
        web.status, web.Web.refusal = real
        server.shutdown()
        server.server_close()
    ok("Störung bei der Statusabfrage: Antwort mit Grund")


def same_names():
    def f(i, name, parent, created="2024"):
        return {"id": i, "name": name, "parents": [parent], "createdTime": created}

    tree = [f("wurzel", "Immich Backup", "?"), f("f2", "Fotos", "wurzel", "2025"), f("f1", "Fotos", "wurzel", "2023"),
            f("j2", "2024", "f2", "2001"), f("j1", "2024", "f1", "2024"), f("x2", "gleich", "f1"), f("x1", "gleich", "f1"),
            f("nur", "2020", "f2")]
    results = [drive.paths({x["id"]: x for x in order}) for order in itertools.permutations(tree, len(tree)) if order[0]["id"] < "f3"]
    chosen, twins = results[0]
    assert all(r == (chosen, twins) for r in results), "hängt von der Reihenfolge ab"
    # auch die Unterordner gehören zum ältesten Ordner, wie bei der Suche in folder()
    assert chosen == {"Immich Backup": "wurzel", "Immich Backup/Fotos": "f1", "Immich Backup/Fotos/2024": "j1",
                      "Immich Backup/Fotos/gleich": "x1"}
    assert twins == ["Immich Backup/Fotos", "Immich Backup/Fotos/gleich"]
    assert drive.paths({"a": f("a", "A", "b"), "b": f("b", "B", "a")}) == ({}, []), "Kreis"

    real = drive.http

    class Listing:
        """Verteilt das Ergebnis auf mehrere Seiten, die erste ist leer. Das kommt bei Google vor."""
        def __init__(self, order):
            self.parts = [[], *([x] for x in order)]

        def get(self, url, params=None, **k):
            n = int(params["pageToken"] or 0)
            more = {"nextPageToken": str(n + 1)} if n + 1 < len(self.parts) else {}
            return Reply({"files": self.parts[n], **more})

    store.live.update(token="t", exp=9e12)
    try:
        for order in itertools.permutations([f("c", "Fotos", "r", "2024"), f("b", "Fotos", "r", "2023"), f("a", "Fotos", "r", "2024")]):
            store.q("DELETE FROM kv WHERE k LIKE 'f:%'")
            drive.http = Listing(order)
            assert drive.folder("Fotos") == "b"
    finally:
        drive.http = real
        store.q("DELETE FROM kv WHERE k LIKE 'f:%'")
        forget_login()
    ok("gleichnamige Ordner: die Wahl hängt nicht von der Reihenfolge ab")


ALL = [modules, page, foreign_storage, unreadable_immich, disconnect_while_polling, late_access_token, backups_in_parallel, clicks_while_working, google_hiccup,
       logged_out_upload, dump_just_finished, odd_dumps, changing_sample, half_setup, failing_status, same_names, never_dies]
for test in ALL:
    if len(sys.argv) == 1 or test.__name__ in sys.argv[1:]:
        test()
assert lab.stray == []
print("Alle Bausteintests bestanden.")
