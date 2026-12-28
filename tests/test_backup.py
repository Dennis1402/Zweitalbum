"""Prüft, dass kein Foto unbemerkt fehlt, beschädigt ankommt oder doppelt entsteht. Aufruf: python3 tests/test_backup.py"""
import gzip
import os
import random
import sqlite3
import subprocess
import sys
import time

import google_mock as g
import lab
from lab import (
    DAY,
    SRC,
    asset,
    backup,
    blobs,
    connected,
    dumps,
    fresh,
    idle,
    ok,
    photos,
    post,
    rows,
    setup,
    start,
    state,
    status,
    stop,
    until,
    untouched,
    uploads,
)

app = None
PLACE = "/mnt/.ix-apps/app_mounts/immich/data"


def fine(*ids):
    """Von jeder Datei liegt genau eine sichtbare Kopie in Drive, bytegenau."""
    for i in ids or blobs:
        found = g.copies(i)
        assert len(found) == 1, f"{i}: {len(found)} Kopien"
        assert found[0]["data"] == blobs[i][1], f"{i}: Inhalt weicht ab"
    untouched()


def settled(n, what, seconds=60):
    """Wartet, bis n Dateien gesichert sind. „ack“ beendet nur die Wartepausen, damit die Tests schnell bleiben."""
    def done():
        post("ack")
        s = status()
        return s["done"] == n and s["total"] == n and idle()
    until(done, what, seconds)


def ready(n=0, size=2000, **env):
    global app
    app = fresh(app, **env)
    photos(n, size)


def aged():
    """Lässt alle Sicherungen einen Tag alt aussehen: Frische Uploads prüft der Abgleich noch nicht."""
    with sqlite3.connect("data/state.db", timeout=20) as x:
        x.execute("UPDATE media SET done=done-90000 WHERE done IS NOT NULL")


def crash():
    app.kill()
    app.wait()


def broken_dumps():
    ready(3)
    asset("geheim", "geheim.jpg", "IMAGE", DAY, "/data/upload/u1/geheim.jpg", b"geheim" * 9, view="locked")
    hidden = blobs.pop("geheim")
    good = backup()
    os.utime(good, (time.time() - 7200, time.time() - 7200))
    with open(good, "rb") as f:
        whole = f.read()

    def spoiled(change):
        name = backup()
        with open(name, "wb") as f:
            f.write(change(whole))
        return name

    spoiled(lambda b: b[:len(b) // 2])  # Immich wurde beim Schreiben unterbrochen
    connected()
    settled(3, "älteres Backup statt des abgeschnittenen")
    assert "älterer Stand" in " ".join(status()["hints"]) and "unvollständig" in " ".join(status()["hints"])
    asset("neu", "neu.jpg", "IMAGE", DAY, "/data/upload/u1/neu.jpg", b"neu" * 99)
    spoiled(lambda b: b[:-8] + bytes(8))  # Prüfsumme von gzip falsch
    spoiled(lambda b: b"kein gzip")
    spoiled(lambda b: b"")
    backup(end="")  # Endmarke von PostgreSQL fehlt
    column = lab.COLS.index("visibility")
    lab.COLS[column] = "sichtbarkeit"  # künftiges Immich mit anderem Datenbankformat
    backup()
    lab.COLS[column] = "visibility"
    post("sync")
    until(lambda: "Datenbankformat geändert" in " ".join(status()["hints"]), "Hinweis auf neues Format")
    until(idle, "Abschluss")
    assert status()["total"] == 3 and g.copies("neu") == [] and g.copies("geheim") == []
    backup()
    post("sync")
    settled(4, "wieder ein gutes Backup")
    assert status()["hints"] == [] and g.copies("geheim") == []
    fine()
    with open(hidden[0], "rb") as f:
        assert f.read() == hidden[1]
    for name in dumps:
        if os.path.exists(name):
            with open(name, "wb") as f:
                f.write(b"alle kaputt")
    post("sync")
    until(lambda: "Keines der Datenbank-Backups" in " ".join(status()["hints"]), "Hinweis: alle unbrauchbar")
    assert status()["done"] == 4 and status()["total"] == 4
    ok("unvollständige, beschädigte und unbekannte Datenbank-Backups zählen nie als Dateiliste")


def shrunk_list():
    ready(120, 200)
    backup()
    connected()
    settled(120, "120 Dateien")
    everything, before = list(rows), uploads()
    del rows[5:]
    backup()
    post("sync")
    until(lambda: status()["shrink"], "Warnung vor geschrumpfter Liste")
    assert status()["shrink"] == {"known": 120, "lost": 115} and status()["total"] == 120
    rows.clear()
    backup()
    post("sync")
    until(lambda: status()["shrink"]["lost"] == 120, "Warnung vor leerer Liste")
    rows[:] = everything[:5]
    backup()
    post("accept")
    settled(5, "bestätigte kurze Liste")
    assert not status()["shrink"]
    fine()  # in Drive ist trotzdem noch alles da
    rows[:] = everything
    backup()
    post("sync")
    settled(120, "wieder vollständig")
    fine()
    assert uploads() == before
    ok("auffällig kurze Listen gelten erst nach Bestätigung, Drive bleibt vollständig")


def old_dump_copied_back():
    ready(3)
    backup()
    connected()
    settled(3, "drei Dateien")
    everything = list(rows)
    del rows[1:]
    os.rename(backup(), f"{SRC}/backups/immich-db-backup-20250101T020000-v3.0.0-pg14.19.sql.gz")
    rows[:] = everything
    post("sync")
    time.sleep(3)
    assert status()["total"] == 3
    ok("ein altes, neu kopiertes Datenbank-Backup verdrängt das aktuelle nicht")


def nothing_silent():
    ready(2)
    asset("t", "t.jpg", "IMAGE", DAY, "/data/upload/u1/t.jpg", deleted=DAY)
    asset("l", "l.jpg", "IMAGE", DAY, "/data/upload/u1/l.jpg", view="locked")
    asset("a", "a.mp3", "AUDIO", DAY, "/data/upload/u1/a.mp3", b"ton")
    asset("h", "h.jpg", "IMAGE", DAY, "/data/upload/u1/h.jpg", b"archiv" * 9, view="archive")
    del blobs["a"]
    rows.append(["kaputt", "u1"])
    asset("leer", "leer.jpg", "IMAGE", DAY, "/data/upload/u1/leer.jpg", b"")
    asset("ordner", "ordner.jpg", "IMAGE", DAY, "/data/upload/u1/ordner.jpg")
    os.makedirs(SRC + "/upload/u1/ordner.jpg", exist_ok=True)
    asset("rohr", "rohr.jpg", "IMAGE", OLDEST, "/data/upload/u1/rohr.jpg")
    os.mkfifo(SRC + "/upload/u1/rohr.jpg")
    asset("alt", "alt.jpg", "IMAGE", DAY, "/data/upload/u1/alt.jpg", b"original" * 9)
    with open(blobs["alt"][0], "wb") as f:
        f.write(b"verdreht" * 9)  # auf dem Datenträger anders als beim Hinzufügen zu Immich
    blobs["alt"] = (blobs["alt"][0], b"verdreht" * 9)
    del blobs["leer"]
    backup()
    connected()
    until(lambda: status()["done"] == 4 and status()["failed"] == 3 and idle(), "Fehler statt Schweigen")
    s = status()
    assert s["left"] == 2 and len(s["hints"]) == 2, s["hints"]
    errors = dict(s["errors"])
    assert "leer" in errors["leer.jpg"] and "Keine normale Datei" in errors["rohr.jpg"] + errors["ordner.jpg"], errors
    assert s["flagged"] == 1 and s["odd"][0][0] == "alt.jpg" and "Prüfsumme in Immich" in s["odd"][0][1]
    fine()
    os.remove(SRC + "/upload/u1/rohr.jpg")
    ok("Ausgelassenes, Unlesbares und Auffälliges wird gezählt und angezeigt")


OLDEST = "2001-01-01 00:00:00+00"


def lost_replies():
    ready(40, 3000)
    backup()
    g.faults.update(lostreply=12)
    connected()
    settled(40, "40 Dateien trotz 12 verlorener Antworten", 120)
    fine()
    # Google kennt die Upload-Sitzung danach nicht mehr und vergibt keine Kennungen
    ready(6)
    backup()
    g.faults.update(noids=99, lostreply=3)
    answer = g.Google.session

    def forgetful(self, key, body):
        if "*" in self.headers["Content-Range"]:
            g.sessions.pop(key, None)
        return answer(self, key, body)

    g.Google.session = forgetful
    try:
        connected()
        settled(6, "ohne reservierte Kennungen", 120)
    finally:
        g.Google.session = answer
    fine()
    ok("verlorene Antworten von Google: nichts doppelt, nichts fehlt")


def damaged_upload():
    ready(3)
    backup()
    g.faults.update(corrupt=2, patch500=1)  # auch das Wegräumen der falschen Kopie scheitert einmal
    connected()
    settled(3, "nach beschädigten Uploads")
    fine()
    assert sum(1 for x in g.drive.values() if x.get("trashed")) == 2
    # Abgleich, solange die falsche Kopie noch in Drive liegt: Sie ist gleich groß, zählt aber nicht als gesichert
    ready(1)
    backup()
    g.faults.update(corrupt=1, patch500=1)
    connected()
    until(lambda: not g.faults["patch500"], "Wegräumen scheitert")
    post("sync")
    settled(1, "Abgleich mit falscher Kopie")
    fine()
    assert g.copies("p0", "immichFrueher") == [] and sum(1 for x in g.drive.values() if x.get("trashed")) == 1
    ready(2)
    backup()
    g.faults.update(nomd5=5)
    connected()
    settled(2, "ohne Prüfsumme in der Antwort")
    fine()
    assert uploads() == 2
    ok("beschädigt angekommene Dateien werden erkannt und ersetzt, nie endgültig gelöscht")


def changed_while_uploading():
    ready()
    before, after = os.urandom(20_000_000), os.urandom(20_000_000)
    asset("v", "v.mp4", "VIDEO", DAY, "/data/upload/u1/v.mp4", before)
    disk, answer, calls = blobs["v"][0], g.Google.session, []

    def meddling(self, key, body):
        calls.append(key)
        if len(calls) == 2:  # das Original wechselt mitten im Upload
            with open(disk, "wb") as f:
                f.write(after)
        return answer(self, key, body)

    g.Google.session = meddling
    backup()
    try:
        connected()
        settled(1, "Datei ändert sich beim Hochladen", 90)
    finally:
        g.Google.session = answer
    blobs["v"] = (disk, after)
    fine()
    ok("Änderung während des Uploads: am Ende liegt die vollständige neue Fassung in Drive")


def big_file():
    ready()
    asset("gross", "gross.mov", "VIDEO", DAY, "/data/library/admin/gross.mov", os.urandom(150_000_000))
    backup()
    g.faults.update(half=2, mid500=1, query500=1)
    connected()
    settled(1, "große Datei mit Störungen", 120)
    fine()
    assert uploads() == 1, "Der Upload hätte fortgesetzt werden müssen"
    with open(f"/proc/{app.pid}/status") as f:
        peak = next(int(x.split()[1]) // 1024 for x in f if x.startswith("VmHWM"))
    assert peak < 150, peak
    ok(f"150-MB-Datei in Teilen, Störungen setzen fort statt neu zu beginnen, Speicher höchstens {peak} MB")


def killed():
    global app
    ready()
    asset("v", "v.mp4", "VIDEO", DAY, "/data/upload/u1/v.mp4", os.urandom(60_000_000))
    photos(5)
    backup()
    answer, calls = g.Google.session, []

    def slow(self, key, body):
        if len(body) > 1_000_000:
            calls.append(key)
            time.sleep(.3)
        return answer(self, key, body)

    g.Google.session = slow
    try:
        connected()
        until(lambda: len(calls) >= 3, "Upload läuft")
        crash()  # wie bei einem Stromausfall
        app = start()
        settled(6, "Fortsetzung nach Absturz")
        begun = [s for s in g.sessions.values() if s["meta"]["name"] == "v.mp4"]
        assert len(begun) == 1 and len(set(calls)) == 1, "angefangener Upload wurde nicht fortgesetzt"
        fine()
        # Absturz genau zwischen der Bestätigung von Google und dem Speichern
        for n in range(4):
            asset(f"c{n}", f"c{n}.jpg", "IMAGE", DAY, f"/data/upload/u1/c{n}.jpg", os.urandom(5000))
        g.faults["lostreply"] = 4
        backup()
        post("sync")
        until(lambda: g.faults["lostreply"] <= 2, "Datei angekommen")
        crash()
        g.faults["lostreply"] = 0
        app = start()
        settled(10, "nach zweitem Absturz")
        fine()
    finally:
        g.Google.session = answer
    ok("Absturz mitten im Upload und kurz vor dem Speichern: fortgesetzt, nichts doppelt")


def broken_state():
    global app
    ready(5)
    backup()
    connected()
    settled(5, "fünf Dateien")
    stop(app)
    app = start()  # beim Abgleich nach dem Start entsteht die Kopie mit allen fünf Einträgen
    settled(5, "nach Neustart")
    before = uploads()

    def damage(name):
        with open("data/" + name, "r+b") as f:
            f.write(os.urandom(5000))

    crash()
    for extra in ("state.db-wal", "state.db-shm"):
        if os.path.exists("data/" + extra):
            os.remove("data/" + extra)
    damage("state.db")
    app = start()
    r = lab.web.post(lab.URL + "api/login", json={"password": "langes-passwort"}, timeout=30)
    assert r.ok, "Das Passwort gilt nach der Wiederherstellung nicht mehr"
    assert any("beschädigt" in h for h in status()["hints"])
    settled(5, "aus der Kopie wiederhergestellt")
    assert uploads() == before
    fine()
    crash()
    for extra in ("state.db-wal", "state.db-shm"):
        if os.path.exists("data/" + extra):
            os.remove("data/" + extra)
    damage("state.db")
    damage("state-kopie.db")
    app = start()
    lab.web.forget()
    connected()
    settled(5, "Neueinrichtung nach Totalschaden")
    assert uploads() == before
    fine()
    ok("beschädigte eigene Datenbank: Kopie übernimmt, sonst Neueinrichtung ohne erneutes Hochladen")


def google_down():
    ready(30)
    backup()
    begin, calls = g.Google.start_upload, []

    def down(self, m, p, meta):
        calls.append(time.time())
        return self.error(503, "backendError")

    g.Google.start_upload = down
    connected()
    until(lambda: calls, "Ausfall")
    time.sleep(8)
    assert len(calls) <= 6 and status()["failed"] == 0 and "überlastet" in status()["problem"], len(calls)
    g.Google.start_upload = begin
    settled(30, "nach dem Ausfall")
    assert status()["problem"] == ""

    def picky(self, m, p, meta):
        if meta["name"] == "p1.jpg":
            return self.error(403, "numChildrenInNonRootLimitExceeded")
        if random.random() < .3:
            return self.error(*random.choice([(403, "userRateLimitExceeded"), (429, "rateLimitExceeded"), (500, "internalError")]))
        return begin(self, m, p, meta)

    ready(15)
    backup()
    g.Google.start_upload = picky
    connected()

    def rest_done():
        post("ack")
        return status()["done"] == 14
    until(rest_done, "Drosselung", 90)
    until(lambda: dict(status()["errors"]).get("p1.jpg"), "eigener Fehler für die eine Datei")
    g.Google.start_upload = begin
    post("sync")
    settled(15, "nach der Drosselung")
    fine()
    ok("Ausfall und Drosselung bei Google: gebremste Versuche, danach vollständig")


def quota():
    ready(8)
    backup()
    g.faults["quota"] = 99
    connected()
    until(lambda: "Speicher ist voll" in status()["problem"], "Speicher voll")
    time.sleep(2)
    assert g.faults["quota"] >= 90 and status()["failed"] == 0
    g.faults["quota"] = 0
    settled(8, "nach vollem Speicher")
    fine()
    ok("voller Google-Speicher: Pause mit Meldung, danach vollständig")


def source_gone():
    ready(40)
    backup()
    g.faults["quota"] = 1
    connected()
    until(lambda: "voll" in status()["problem"], "Pause")
    os.rename(SRC + "/upload", SRC + "/weg")
    try:
        post("ack")
        until(lambda: "nicht erreichbar" in status()["problem"], "Dataset fehlt")
        assert status()["failed"] == 0
        post("sync")
        until(lambda: status()["hints"], "Hinweis beim Einlesen")
        assert status()["total"] == 40
    finally:
        os.rename(SRC + "/weg", SRC + "/upload")
    post("sync")
    settled(40, "Dataset wieder da")
    fine()
    ok("Dataset fällt aus: Pause statt vieler Fehler, danach vollständig")


def printed_since(at):
    with open("app.log", encoding="utf-8") as f:
        f.seek(at)
        return f.read()


def no_permission():
    """Der Immich-Ordner gehört nach einem Neustart jemand anderem: klare Meldung in Log und Oberfläche, nichts geht verloren."""
    global app
    if os.getuid() == 0:
        return print("--  übersprungen: Root darf alles lesen")
    ready(5)
    backup()
    connected()
    settled(5, "Ausgangslage")
    stop(app)
    before, at = uploads(), os.path.getsize("app.log")
    os.chmod(SRC, 0)
    try:
        app = start()
        until(lambda: any("Kein Leserecht für den Immich-Ordner" in h for h in status()["hints"]), "Hinweis", 20)
        post("sync")
        until(lambda: idle() and status()["problem"] == "", "Abgleich trotz fehlender Rechte")
        s, printed = status(), printed_since(at)
        assert s["done"] == s["total"] == 5 and s["failed"] == 0, s
        assert sum("Kein Leserecht" in h for h in s["hints"]) == 1 and not any("noch kein Datenbank-Backup" in h for h in s["hints"]), s
        assert printed.count("Kein Leserecht für den Immich-Ordner: Zweitalbum läuft als ") == 1, printed
        assert "#leserechte" in printed and "app_mounts" not in printed, printed
        assert app.poll() is None
    finally:
        os.chmod(SRC, 0o755)
    post("ack")  # beendet nur die Wartepause
    until(lambda: not status()["hints"], "Hinweis verschwindet von selbst", 30)
    assert "wieder lesbar" in printed_since(at)
    settled(5, "Rechte wieder da")
    assert uploads() == before
    # Eine einzelne Datei: Nach einem Neustart mit den richtigen Rechten geht es sofort weiter, nicht erst nach der Wartezeit
    photos(1, prefix="zu")
    os.chmod(blobs["zu0"][0], 0)
    try:
        backup()
        post("sync")
        until(lambda: status()["failed"] == 1 and idle(), "Fehler bei der einen Datei")
        assert status()["errors"][0][1].startswith("Kein Leserecht: ") and state("SELECT next>? FROM media WHERE id='zu0'", time.time())[0][0]
        stop(app)
    finally:
        os.chmod(blobs["zu0"][0], 0o644)
    app = start()
    until(lambda: status()["done"] == 6 and idle(), "nach dem Neustart", 15)
    fine()
    ok("kein Leserecht beim Start: Meldung in Log und Oberfläche, danach geht es ohne neue Uploads weiter")


def other_account():
    ready(4)
    backup()
    connected()
    settled(4, "Konto A")
    with g.guard:
        first = dict(g.drive)
        g.drive.clear()
        g.state["account"] = "B"
    post("disconnect")
    assert post("connect").ok
    until(lambda: len(g.media()) == 4, "alles in Konto B")
    settled(4, "Konto B")
    fine()
    with g.guard:
        g.drive.clear()
        g.drive.update(first)
        g.state["account"] = "A"
    before = uploads()
    post("disconnect")
    assert post("connect").ok
    until(lambda: state("SELECT v FROM kv WHERE k='account'") == [("A",)] and idle(), "Kontowechsel")
    settled(4, "zurück zu Konto A")
    fine()
    assert uploads() == before
    ok("Kontowechsel: alles im neuen Konto, das alte bleibt unberührt, zurück ohne erneutes Hochladen")


def other_source():
    ready(6)
    backup()
    connected()
    settled(6, "erster Ordner")
    before, old_rows, second = uploads(), list(rows), "mnt/tank/immich2"
    for d in ("upload/u1", "library", "thumbs", "backups"):
        os.makedirs(f"{second}/{d}", exist_ok=True)
    rows.clear()
    asset("z", "z.jpg", "IMAGE", DAY, "/data/upload/u1/z.jpg")
    with open(second + "/upload/u1/z.jpg", "wb") as f:
        f.write(b"zweites" * 99)
    os.rename(backup(), second + "/backups/immich-db-backup-20260101T020000-v4.0.0-pg14.19.sql.gz")
    assert post("folder", path="/mnt/tank/immich2").ok
    assert setup(password="", secret="", source="/mnt/tank/immich2").ok
    settled(1, "zweiter Ordner")
    fine()  # die Kopien aus dem ersten Ordner sind noch da
    rows[:] = old_rows
    lab.web.get(lab.URL + "api/folders", timeout=60)
    assert setup(password="", secret="", source=PLACE).ok
    settled(6, "zurück zum ersten Ordner")
    fine()
    assert uploads() == before + 1
    ok("Wechsel des Immich-Ordners und zurück: nichts verloren, nichts erneut hochgeladen")


def changes_in_drive():
    ready(30, 500)
    backup()
    connected()
    settled(30, "dreißig Dateien")
    aged()
    with g.guard:
        renamed, moved, edited, trashed = (g.drive[g.copies(f"p{i}")[0]["id"]] for i in range(4))
        renamed["name"] = "Mein Lieblingsbild.jpg"
        g.drive["eigener"] = {"name": "Eigener Ordner", "parents": ["ROOT"], "mimeType": "application/vnd.google-apps.folder"}
        moved["parents"] = ["eigener"]
        edited["data"] = b"von Hand bearbeitet"
        trashed["trashed"] = True
    before = uploads()
    post("sync")
    until(lambda: uploads() == before + 2 and idle(), "nur Verändertes und Gelöschtes neu")
    settled(30, "wieder vollständig")
    assert renamed["name"] == "Mein Lieblingsbild.jpg" and moved["parents"] == ["eigener"]
    copies = [x["data"] for x in g.copies("p2")]
    assert len(copies) == 2 and b"von Hand bearbeitet" in copies and blobs["p2"][1] in copies
    fine(*(i for i in blobs if i != "p2"))
    # Google liefert eine unvollständige Liste: nicht alles neu hochladen
    aged()
    before = uploads()
    g.faults["shortlist"] = 1
    post("sync")
    until(lambda: g.state.get("short") and idle(), "Abgleich mit leerer Liste")
    time.sleep(2)
    assert uploads() == before and status()["done"] == 30
    del g.faults["shortlist"]
    # Der ganze Ordner wurde in den Papierkorb gelegt
    with g.guard:
        next(x for x in g.drive.values() if x["name"] == "Immich Backup")["trashed"] = True
    aged()
    post("sync")
    settled(30, "Ordner im Papierkorb", 90)
    until(lambda: len(g.media()) == 30, "alle Dateien wieder sichtbar", 90)
    ok("Umbenennen, Verschieben, Bearbeiten und Löschen in Drive")


def twin_folders():
    """Drive erlaubt gleichnamige Ordner nebeneinander. Es gilt immer der älteste, egal in welcher Reihenfolge Google sie nennt."""
    kind = "application/vnd.google-apps.folder"
    ready(3, 500)
    backup()
    connected()
    settled(3, "drei Dateien")
    aged()
    before = uploads()
    with g.guard:
        first = next(i for i, x in g.drive.items() if x["name"] == "Fotos")
        top = g.drive[first]["parents"]
        # der jüngere Doppelgänger steht in der Liste hinten, der ältere eines anderen Ordners auch
        g.drive["jung"] = {"name": "Fotos", "parents": top, "mimeType": kind, "createdTime": "2026-02-01T00:00:00.000Z"}
        g.drive["jahr"] = {"name": "2024", "parents": ["jung"], "mimeType": kind, "createdTime": "2020-01-01T00:00:00.000Z"}
        year = next(i for i, x in g.drive.items() if x["name"] == "2024" and x["parents"] == [first])
        g.drive["alt"] = {"name": "03-März", "parents": [year], "mimeType": kind, "createdTime": "2019-01-01T00:00:00.000Z"}
    asset("neu", "neu.jpg", "IMAGE", DAY, "/data/upload/u1/neu.jpg", b"neu" * 99)
    backup()
    post("sync")
    settled(4, "neue Datei trotz doppelter Ordner")
    assert g.copies("neu")[0]["parents"] == ["alt"], g.copies("neu")
    assert uploads() == before + 1, "Doppelte Ordner dürfen nichts erneut hochladen"
    hint = " ".join(status()["hints"])
    assert "Immich Backup/Fotos, Immich Backup/Fotos/2024/03-März" in hint, hint
    fine()
    with g.guard:
        del g.drive["jung"], g.drive["jahr"]
        for x in g.drive.values():
            if x["name"].startswith("p"):
                x["parents"] = ["alt"]
        for i in [i for i, x in g.drive.items() if x["name"] == "03-März" and i != "alt"]:
            del g.drive[i]
    post("sync")
    until(lambda: status()["hints"] == [] and idle(), "Hinweis verschwindet nach dem Aufräumen")
    settled(4, "aufgeräumt")
    assert uploads() == before + 1
    ok("gleichnamige Ordner in Drive: immer der älteste, mit Hinweis und ohne erneutes Hochladen")


def original_changed():
    ready(2)
    asset("ext", "ext.jpg", "IMAGE", DAY, "/mnt/tank/fotos/ext.jpg", b"erste Fassung" * 50, library="L")
    backup()
    connected()
    settled(3, "erste Fassung")
    rows.pop()
    asset("ext", "ext.jpg", "IMAGE", DAY, "/mnt/tank/fotos/ext.jpg", b"zweite Fassung" * 50, library="L", modified=DAY)
    backup()
    before = uploads()
    os.rename(blobs["ext"][0], "weg.jpg")  # im falschen Moment nicht lesbar
    post("sync")
    until(lambda: status()["odd"], "Hinweis auf fehlendes Original")
    assert "Vergleich" in status()["odd"][0][1] and status()["done"] == 3 and len(g.copies("ext")) == 1
    os.rename("weg.jpg", blobs["ext"][0])
    post("sync")
    until(lambda: any(x["data"] == blobs["ext"][1] for x in g.copies("ext")) and idle(), "zweite Fassung")
    settled(3, "beide Fassungen")
    fine()
    earlier = g.copies("ext", "immichFrueher")
    assert status()["odd"] == [] and len(earlier) == 1 and earlier[0]["data"] == b"erste Fassung" * 50 and "frühere Fassung" in earlier[0]["name"]
    assert uploads() == before + 1
    # nur neu gespeichert, Inhalt gleich: kein erneuter Upload
    rows[-1][-1] = lab.OLD
    backup()
    post("sync")
    until(lambda: not state("SELECT 1 FROM media WHERE checked<0") and idle(), "gleicher Inhalt")
    assert uploads() == before + 1
    ok("geändertes Original: neue Fassung zusätzlich gesichert, die frühere bleibt")


def trash_and_restore():
    ready(3)
    backup()
    connected()
    settled(3, "drei Dateien")
    before, deleted = uploads(), lab.COLS.index("deletedAt")
    rows[0][deleted] = DAY
    backup()
    post("sync")
    settled(2, "eine im Papierkorb von Immich")
    fine()
    rows[0][deleted] = "\\N"
    backup()
    assert setup(password="", secret="", layout="{jahr}", prefix=True).ok
    settled(3, "wiederhergestellt, dazu neue Ablage")
    assert g.media()["p0"] == "Immich Backup/2024/2024-03-05_10-00-00_p0.jpg" and uploads() == before
    fine()
    ok("in Immich gelöscht und wiederhergestellt, neue Ablage: nur verschoben")


def update_from_1_1_0():
    """Stand einer Installation mit Version 1.1.0: alte Tabellen, eine Kopie in Drive ist beschädigt."""
    global app
    ready(6)
    backup()
    connected(dbcopy=True)
    settled(6, "Ausgangslage")
    stop(app)
    with g.guard:
        x = next(x for x in g.drive.values() if x.get("appProperties", {}).get("immichId", "").startswith("db"))
        x["appProperties"]["immichId"] = "db"
        g.drive[g.copies("p3")[0]["id"]]["data"] = bytes(2000)
    values = {k: v for k, v in state("SELECT k, v FROM kv") if not k.startswith("sid:")}
    files = state("SELECT CASE WHEN kind='DB' THEN 'db' ELSE id END, name, kind, folder, path, taken, fid, place, done-90000,"
                  " gone, NULL, 0, 0, NULL FROM media")
    for f in os.listdir("data"):
        os.remove("data/" + f)
    for new in ("counts", "source_used", "check_day"):
        values.pop(new, None)
    with sqlite3.connect("data/state.db") as x:
        x.execute("CREATE TABLE media(id TEXT PRIMARY KEY, name TEXT, kind TEXT, folder TEXT, path TEXT, taken TEXT, fid TEXT,"
                  " place TEXT, done REAL, gone INT DEFAULT 0, error TEXT, tries INT DEFAULT 0, next REAL DEFAULT 0, session TEXT)")
        x.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT)")
        x.executemany("INSERT INTO media VALUES(" + ",".join("?" * 14) + ")", files)
        x.executemany("INSERT INTO kv VALUES(?,?)", values.items())
        x.execute("INSERT INTO kv VALUES('sid:alt', ?)", (str(time.time() + 9e6),))
    before, asked = uploads(), len(g.log)
    app = start()
    assert not lab.web.get(lab.URL + "api/status", timeout=9).ok, "Sitzungen von 1.1.0 müssen sich neu anmelden"
    assert post("login", password="langes-passwort").ok
    until(lambda: status()["checked"] == 6 and idle(), "Nachprüfung der alten Sicherungen")
    settled(6, "Update")
    fine()
    assert uploads() == before + 1  # nur die beschädigte Kopie, ohne Neuanmeldung bei Google
    assert not any(p == "/device/code" for _, p in g.log[asked:])
    assert len(g.copies("p3", "immichFrueher")) == 1
    assert sum(k.startswith("db") for k in g.media()) == 1, "Datenbank doppelt"
    ok("Update von 1.1.0: nichts neu hochgeladen, beschädigte alte Kopie gefunden und ersetzt")


OLD_COMMIT = "fa7a41e4c677261d9176d392f4371d5c5336ecb6"  # main bei Version 1.2.0


def old_app():
    """Der Code von Version 1.2.0: im Image über OLD_APP eingebunden, sonst aus dem Git-Verlauf. None, wenn beides fehlt."""
    if os.environ.get("OLD_APP"):
        return os.environ["OLD_APP"]
    os.makedirs("alt", exist_ok=True)
    try:
        for name in ("zweitalbum.py", "page.html", "icon.svg", "icon.png"):
            with open("alt/" + name, "wb") as f:
                subprocess.run(["git", "-C", os.path.join(lab.HERE, ".."), "show", f"{OLD_COMMIT}:app/{name}"], check=True, stdout=f,
                               stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return None
    return os.path.abspath("alt/zweitalbum.py")


def back_to_1_2_0():
    """Zurück auf 1.2.0 und wieder vor: derselbe App-Speicher, ohne Neueinrichtung und ohne doppelte Uploads.
    Den Besitzer des App-Speichers prüft ci/pruefen.sh, dafür braucht es Root."""
    global app
    old = old_app()
    if not old:
        return print("--  übersprungen: Der Code von 1.2.0 ist hier nicht verfügbar (kein Git-Verlauf)")
    ready(5)
    backup()
    connected(dbcopy=True)
    settled(5, "Ausgangslage")
    tables = state("SELECT name, sql FROM sqlite_master ORDER BY name")
    now = status()["version"]
    for step, (code, version) in enumerate(((old, "1.2.0"), (lab.APP, now))):
        stop(app)
        before, asked = uploads(), len(g.log)
        app = start(APP=code)
        s = status()  # die Anmeldung im Browser gilt weiter
        assert s["version"] == version and s["connected"] and s["done"] == 5 + step, s
        post("sync")
        until(lambda n=asked: any(p == "/drive/v3/about" for _, p in g.log[n:]) and status()["problem"] == "" and idle(), "Abgleich")
        assert uploads() == before, "erneut hochgeladen"
        photos(1, prefix=f"neu{step}")
        backup()
        post("sync")
        settled(6 + step, f"neues Foto mit {version}")
        fine()
        assert not any(p == "/device/code" for _, p in g.log[asked:]), "neue Anmeldung bei Google"
        assert state("SELECT name, sql FROM sqlite_master ORDER BY name") == tables, "Aufbau der Datenbank geändert"
    ok("zurück auf 1.2.0 und wieder vor: gleicher Stand, nichts doppelt, keine neue Anmeldung")


def formats():
    ready()
    for ext in "heic heif avif jxl webp png gif tiff dng cr3 nef arw raf insp mov m4v mkv 3gp mts webm avi".split():
        kind = "VIDEO" if ext in "mov m4v mkv 3gp mts webm avi" else "IMAGE"
        asset(ext, f"Bild ü 'x' \\ {ext}.{ext}".replace("\\", "\\\\"), kind, DAY, f"/data/upload/u1/{ext}/a.{ext}", os.urandom(999))
    backup()
    connected()
    settled(21, "alle Formate")
    fine()
    ok("HEIC, HEIF, AVIF, RAW und Videoformate kommen bytegenau an")


def restore():
    """Der Weg zurück: aus Drive und Datenbank-Backup entsteht wieder ein Immich-Ordner."""
    ready(5)
    asset("lib", "Größe ß.heic", "IMAGE", DAY, "/data/library/admin/2024/Größe ß.heic", os.urandom(3000))
    asset("doppelt", "p0-kopie.jpg", "IMAGE", DAY, "/data/upload/u2/kopie.jpg", blobs["p0"][1])
    asset("ext", "ext.jpg", "IMAGE", DAY, "/mnt/tank/fotos/ext.jpg", b"extern" * 99, library="L")
    asset("weg", "weg.jpg", "IMAGE", DAY, "/data/upload/u1/weg.jpg", b"weg" * 99, deleted=DAY)
    asset("kodiert", "kodiert.mp4", "VIDEO", DAY, "/data/encoded-video/u1/aa/kodiert.mp4", os.urandom(3000))
    asset("teil", "PXL.mp4", "VIDEO", DAY, "/data/encoded-video/u1/aa/teil-MP.mp4", b"teil" * 99, view="hidden")
    backup()
    connected(dbcopy=True, prefix=True, layout="{benutzer}/{jahr}")
    settled(9, "Sicherung")
    for x in list(g.drive.values()):  # „In Drive alles auswählen und herunterladen“
        if "data" in x:
            path = "geladen/" + g.path(next(i for i, y in g.drive.items() if y is x))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(x["data"])
    dump = [f"geladen/Immich Backup/Datenbank/{n}" for n in os.listdir("geladen/Immich Backup/Datenbank")][0]
    # In den Download geschmuggelte Verknüpfungen: eine passt sogar zu einem erwarteten Inhalt
    with open("privat.txt", "wb") as f:
        f.write(blobs["weg"][1])
    os.makedirs("privat", exist_ok=True)
    with open("privat/weg.jpg", "wb") as f:
        f.write(blobs["weg"][1])
    os.symlink(os.path.abspath("privat.txt"), "geladen/verknuepft.jpg")
    os.symlink(os.path.abspath("privat"), "geladen/ordner")
    os.symlink("/gibt/es/nicht", "geladen/leer.jpg")
    os.mkfifo("geladen/rohr.jpg")
    tool = [sys.executable, os.path.join(lab.HERE, "..", "tools", "restore.py"), dump, "geladen", "neu"]
    text = subprocess.run(tool, check=True, capture_output=True, text=True).stdout
    assert text.startswith("8 Dateien kopiert, 0 waren schon da."), text
    assert "upload/u1/weg.jpg" in text and "ext.jpg" in text
    missing = text.split("fehlen in der Sicherung:")[1].split("Videoteile")[0]
    assert "encoded-video" not in missing and "1 Videoteile von Android Motion Photos" in text, text
    assert "4 Verknüpfungen oder Sonderdateien übersprungen" in text, text
    assert not os.path.lexists("neu/upload/u1/weg.jpg"), "Verknüpfung wurde gefolgt"
    for i in ("p0", "p1", "p2", "p3", "p4", "lib", "doppelt", "kodiert"):
        with open(blobs[i][0].replace(SRC, "neu"), "rb") as f:
            assert f.read() == blobs[i][1], i
    assert subprocess.run(tool, check=True, capture_output=True, text=True).stdout.startswith("0 Dateien kopiert, 8 waren")
    os.symlink(os.path.abspath(dump), "dump.sql.gz")
    r = subprocess.run([*tool[:2], "dump.sql.gz", *tool[3:]], capture_output=True, text=True)
    assert r.returncode == 1 and "keine normale Datei" in r.stderr and "Traceback" not in r.stderr, r.stderr
    ok("Wiederherstellen: alle Originale liegen wieder dort, wo Immich sie erwartet")


def parser():
    """Der Leser der Datenbank-Backups für sich, mit Zeilen, die Immich so schreiben kann."""
    a = lab.load()
    name = os.path.abspath(lab.SRC + "/backups/tricky.sql.gz")

    def read(text):
        with gzip.open(name, "wb") as f:
            f.write(text.encode() if isinstance(text, str) else text)
        work = sqlite3.connect(":memory:", isolation_level=None)
        work.execute("CREATE TABLE roh(id TEXT PRIMARY KEY, name TEXT, kind TEXT, taken TEXT, path TEXT, owner TEXT, mark TEXT)")
        users, counts = a.immich.read_dump(name, work)
        return users, counts, work.execute("SELECT id, name, path, mark FROM roh ORDER BY id").fetchall()

    head = ('COPY public.asset (id, "ownerId", type, "originalPath", "fileCreatedAt", "localDateTime", "deletedAt",'
            ' "originalFileName", visibility, checksum, "libraryId") FROM stdin;\n')
    user = '\\.\n\nCOPY public."user" (id, name) FROM stdin;\nu\tTab\\there\n\\.\n'
    end = "\n--\n-- PostgreSQL database dump complete\n--\n"
    line = "{}\tu\tIMAGE\t/data/upload/{}\t{d}\t{d}\t\\N\t{}\ttimeline\t\\\\x" + "ab" * 20 + "\t\\N\n"
    text = (line.format("1", "a.jpg", "Zeile\\neins\\ttab\\\\strich.jpg", d=DAY) +
            line.format("2", "b.jpg", "-- PostgreSQL database dump complete", d=DAY) +
            line.format("3", "c.jpg", "COPY public.asset (id) FROM stdin;", d=DAY) +
            line.format("4", "d.jpg", "\u2028\x85\x0b.jpg", d=DAY) + "zu\tkurz\n")
    users, counts, found = read(head + text + user + end)
    assert users == {"u": "Tab\there"} and counts["invalid"] == 1 and len(found) == 4
    assert found[0][1:] == ("Zeile\neins\ttab\\strich.jpg", "/data/upload/a.jpg", "sha1:" + "ab" * 20), found[0]
    _, counts, found = read((head + text + user + end).encode().replace(b"strich", b"\xff\xfe"))
    assert counts["invalid"] == 2 and len(found) == 3, "ungültige Zeichen dürfen nicht das ganze Backup verwerfen"
    for bad in ("", head, head + text, head + text + user, user + end, end, head.replace("COPY public.asset", "COPY anders.asset") + end):
        try:
            read(bad)
        except a.immich.DumpError:
            continue
        raise AssertionError("angenommen: " + bad[-60:])
    ok("Leser der Datenbank-Backups: Sonderzeichen, falsche Zeilen, fehlendes Ende")


ALL = [parser, broken_dumps, shrunk_list, old_dump_copied_back, nothing_silent, lost_replies, damaged_upload,
       changed_while_uploading, big_file, killed, broken_state, google_down, quota, source_gone, no_permission, other_account, other_source,
       changes_in_drive, twin_folders, original_changed, trash_and_restore, update_from_1_1_0, back_to_1_2_0, formats, restore]
try:
    for test in ALL:
        if len(sys.argv) == 1 or test.__name__ in sys.argv[1:]:
            test()
    assert lab.stray == [] and g.broken == [], g.broken
    with open("app.log", "rb") as f:
        printed = f.read()
    for private in (b"GEHEIM-REFRESH", b"langes-passwort", b"Traceback", b".jpg", b"test@example.com"):
        assert private not in printed, private
    print("Alle Sicherungstests bestanden.")
finally:
    if app:
        app.kill()
