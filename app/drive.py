"""Google Drive: Anmeldung, geprüfte Verbindungen und die Aufrufe der Schnittstelle."""
import os, re, threading, time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit
import requests
from config import DRIVE, FOLDER, OAUTH
from store import BROKEN, COPY, db, get, live, lock, put, q, wake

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
            refresh = get("refresh")
            if not refresh:  # getrennt oder abgelaufen, während diese Datei noch unterwegs war: kein Fehler der Datei
                raise Paused()
            r = http.post(OAUTH + "/token", timeout=30, data={
                "client_id": get("cid"), "client_secret": get("secret"),
                "refresh_token": refresh, "grant_type": "refresh_token"})
            if r.status_code in (400, 401) and re.search("invalid_grant|unauthorized_client", r.text):
                q("DELETE FROM kv WHERE k='refresh' AND v=?", refresh)  # nie eine inzwischen neue Anmeldung
                raise Halt("Die Google-Anmeldung ist abgelaufen. Bitte neu verbinden.", 5)
            if r.status_code in (400, 401) and "invalid_client" in r.text:
                raise Halt("Google lehnt den Client-Schlüssel ab. Bitte in den Einstellungen prüfen.", 600)
            t = check(r).json()
            with lock:
                if get("refresh") != refresh:  # inzwischen getrennt oder neu verbunden
                    raise Halt("Die Google-Anmeldung hat sich geändert. Es geht automatisch weiter.", 5)
                live.update(token=t["access_token"], exp=time.time() + int(t["expires_in"]) - 120)
        return {"Authorization": "Bearer " + live["token"]}

def quoted(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

def find(query, md5=None):
    """Sucht eine eigene Datei in Drive, auf Wunsch nur mit genau diesem Inhalt. Bei mehreren gilt immer die älteste."""
    found = [f for page in pages(query, "id,md5Checksum,createdTime") for f in page
             if md5 is None or f.get("md5Checksum") == md5]
    return min(found, key=age)["id"] if found else None

def age(f):
    """Reihenfolge gleichnamiger Dateien und Ordner: die älteste zuerst, bei gleicher Zeit entscheidet die ID."""
    return f.get("createdTime") or "", f["id"]

def paths(folders: dict[str, dict[str, Any]]) -> tuple[dict[str, str], list[str]]:
    """Ordnet jedem Pfad genau einen Ordner zu, von oben nach unten, so wie folder() sucht. Drive erlaubt mehrere gleichnamige
    Ordner nebeneinander: Dann gilt der älteste. Gibt auch die Pfade zurück, die es mehrfach gibt."""
    children: dict[str, list[dict[str, Any]]] = {}
    for f in folders.values():
        parent = (f.get("parents") or [""])[0]
        children.setdefault(parent if parent in folders else "", []).append(f)
    chosen: dict[str, str] = {}
    twins, todo = set(), [("", "")]
    while todo:
        parent, path = todo.pop()
        for f in sorted(children.get(parent, []), key=age):
            full = path + "/" + f["name"] if path else f["name"]
            if full in chosen:
                twins.add(full)
            else:
                chosen[full] = f["id"]
                todo.append((f["id"], full))
    return chosen, sorted(twins)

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

def pages(query: str, fields: str) -> Iterator[list[dict[str, Any]]]:
    page = None
    while True:
        r = check(http.get(DRIVE + "/files", headers=token(), timeout=120, params={
            "q": query + " and trashed=false", "pageSize": 1000, "pageToken": page,
            "fields": f"nextPageToken,files({fields})"})).json()
        yield r["files"]
        page = r.get("nextPageToken")
        if not page:
            return

def move(fid, target, name):
    old = info(fid)
    if not old:
        raise Lost()
    parent, old = folder(target), old.get("parents", [])
    change(fid, {"name": name}, **({} if parent in old else {"addParents": parent, "removeParents": ",".join(old)}))

# ---------- Google-Anmeldung ----------

attempt = 0  # Nummer der laufenden Anmeldung. Trennen oder neu Verbinden zählt weiter und macht ältere damit ungültig

def supersede():
    """Beendet jede laufende Anmeldung und gibt die Nummer für eine neue zurück."""
    global attempt
    with lock:
        attempt += 1
        live["login"] = None
        return attempt

def connect():
    with lock:
        if live["login"] or get("refresh"):
            return
        mine = supersede()
    r = Google().post(OAUTH + "/device/code", timeout=30, data={
        "client_id": get("cid"), "scope": "https://www.googleapis.com/auth/drive.file"})
    if r.status_code in (400, 401):
        raise ValueError("Google kennt diese Client-ID nicht. Prüfe sie in den Einstellungen und achte auf den"
                         " Client-Typ „TVs and Limited Input devices“.")
    d = check(r).json()
    u = urlsplit(d["verification_url"])
    if u.scheme != "https" or u.netloc not in ("www.google.com", "google.com", "accounts.google.com"):
        raise ValueError("Google hat eine unerwartete Anmeldeseite genannt. Bitte später erneut versuchen.")
    with lock:
        if attempt != mine:  # inzwischen getrennt oder noch einmal verbunden
            return
        live.update(login={"url": d["verification_url"], "code": d["user_code"]}, problem="")
    threading.Thread(target=poll, args=(d, mine), daemon=True).start()

def poll(d, mine):
    """Wartet auf die Bestätigung bei Google. Nach dem Trennen darf hier nichts mehr gespeichert werden."""
    wait, end = d.get("interval", 5), time.time() + d["expires_in"]
    problem = "Der Code ist abgelaufen. Bitte neu verbinden."
    try:
        while time.time() < end:
            time.sleep(wait)
            if attempt != mine:
                return
            try:
                answer = Google().post(OAUTH + "/token", timeout=30, data={
                    "client_id": get("cid"), "client_secret": get("secret"), "device_code": d["device_code"],
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
                if answer.status_code >= 500:
                    continue  # Störung bei Google: Der Code gilt weiter
                r = answer.json()
            except (requests.RequestException, ValueError):
                continue  # kurz kein Netz: weiter warten
            if "refresh_token" in r:
                if "drive.file" not in r.get("scope", "drive.file"):
                    problem = "Der Zugriff auf Google Drive wurde nicht erlaubt. Bitte neu verbinden und den Haken setzen."
                    break
                with lock:  # Prüfen und Speichern gehören zusammen, disconnect() wartet so lange
                    current = attempt == mine
                    if current:
                        problem = ""
                        live["exp"] = 0
                        put("rescan", "1")
                        put("refresh", r["refresh_token"])
                if not current:  # während der Anfrage getrennt: Das neue Token wird nicht gebraucht
                    if not revoke(r["refresh_token"]):
                        put("notice", "1")
                    return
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
        with lock:
            if attempt == mine:
                live.update(login=None, problem=problem)

def revoke(refresh):
    """Macht ein Token bei Google ungültig. False, wenn Google das nicht bestätigt hat."""
    try:
        r = Google().post(OAUTH + "/revoke", data={"token": refresh}, timeout=15)
        return r.status_code == 200 or "invalid_token" in r.text  # oder war schon ungültig
    except requests.RequestException:
        return False

def disconnect():
    with lock:
        supersede()
        refresh = get("refresh")
        q("DELETE FROM kv WHERE k IN ('refresh','email')")
        live.update(exp=0, token="", quota=None)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for old in (COPY, COPY + ".neu", BROKEN):  # auch dort steht das Token
            if os.path.exists(old):
                os.remove(old)
    if refresh and not revoke(refresh):
        put("notice", "1")
