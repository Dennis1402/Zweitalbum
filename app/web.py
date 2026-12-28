"""Weboberfläche: Seite, Anmeldung, Ersteinrichtung und die Schnittstelle dahinter."""
import base64, hashlib, hmac, ipaddress, json, os, re, secrets, socket, sqlite3, sys, threading, time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit
from config import ALLOWED_HOSTS, DAY, HOST, SETUP_SECONDS, VERSION
from drive import ApiError, Halt, connect, disconnect
from immich import add_folder, detect, shown, within
from store import PENDING, backup_state, get, live, log, put, q, together, wake
from sync import active, explain, moved, work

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
    access, trouble = live["access"], live.get("trouble")  # der Hintergrund-Thread kann beides jederzeit ändern
    if access:
        out.append(access)
    if trouble and trouble != access:
        out.append(trouble)
    if get("bad"):
        out.append("Das neueste Datenbank-Backup von Immich ist unbrauchbar, deshalb gilt ein älterer Stand. " + get("bad"))
    if live["dump"] and time.time() - live["dump"] > 3 * DAY:
        out.append("Immich hat seit mehr als 3 Tagen kein brauchbares Datenbank-Backup erstellt. Neue Fotos werden deshalb"
                   " nicht erkannt.")
    twins = json.loads(get("twins") or "[]")
    if twins:
        out.append("In Google Drive gibt es Ordner mehrfach unter demselben Namen: " + ", ".join(twins[:5])
                   + (f" und {len(twins) - 5} weitere" if len(twins) > 5 else "") + ". Neue Dateien kommen jeweils in den"
                   " ältesten. Es fehlt nichts. Du kannst die Inhalte in Drive zusammenlegen.")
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
    salt = os.urandom(16)
    hashed = salt.hex() + ":" + hashpw(pw, salt) if pw else ""
    with together():  # ganz oder gar nicht: Ein Passwort ohne Immich-Ordner wäre eine halbe Einrichtung
        if hashed:
            put("pw", hashed)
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
ICONS["/favicon.ico"] = ICONS["/icon.png"]  # fragen Browser und Lesezeichen von selbst ab, auch ohne SVG-Unterstützung

def inline(tag):
    """Prüfsumme des eingebetteten Skripts oder Stils: Der Browser führt nur genau diesen Inhalt aus."""
    text = PAGE.partition(f"<{tag}>")[2].partition(f"</{tag}>")[0]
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
    """Aufruf über eine Heimnetz-Adresse? Schützt vor fremden Webseiten (DNS-Rebinding). Ausnahmen: ALLOWED_HOSTS."""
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

brake, hashing = Brake(), threading.BoundedSemaphore(2)
setup_lock, search_lock = threading.RLock(), threading.Lock()
claim: dict[str, Any] = {"who": None, "seen": 0, "code": ""}  # welcher Browser die Ersteinrichtung begonnen hat und womit

def new_code():
    """Einmalcode für die Ersteinrichtung. Er steht nur im App-Log, das nur Verwalter des TrueNAS sehen, und nie in der
    Datenbank. Ohne verwechselbare Zeichen wie 0 und O, rund 49 Bit."""
    code = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(10))
    claim["code"] = code
    return code[:5] + "-" + code[5:]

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
    server: Server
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

    def foreign(self):
        """Aufruf nicht über eine Heimnetz-Adresse? Dann die Meldung, sonst None."""
        if at_home(self.headers.get("Host", "")) and private(self.client_address[0]):
            return None
        return 403, ("Öffne die Seite über die IP-Adresse deines TrueNAS,"
                     " zum Beispiel http://192.168.1.10:30490.")

    def refusal(self):
        """Grund, warum die Anfrage abgelehnt wird, sonst None."""
        no = self.foreign()
        if no:
            return no
        sid, key = self.session()
        if get("pw"):
            until, _, known = (sid and get(sid) or "0 ").partition(" ")
            return None if float(until) > time.time() and hmac.compare_digest(known, key) else (401, "Bitte anmelden")
        if time.monotonic() - STARTED > SETUP_SECONDS:
            return 403, ("Die Ersteinrichtung ist aus Sicherheitsgründen nur in der ersten Stunde nach dem Start möglich."
                         " Starte die App in TrueNAS neu.")
        with setup_lock:
            if claim["who"] == (sid, key):
                claim["seen"] = time.monotonic()
            elif claim["who"] and time.monotonic() - claim["seen"] < 900:
                return 403, ("Die Einrichtung läuft gerade in einem anderen Browser oder auf einem anderen Gerät. Mach dort"
                             " weiter. Ist dieser Browser nicht mehr offen, warte eine Viertelstunde oder starte die App"
                             " in TrueNAS neu.")
            else:
                return 401, "Bitte gib den Einrichtungscode aus dem App-Log ein."
        return None

    def begin_setup(self, code):
        """Nur wer den Code aus dem App-Log kennt, darf einrichten, und immer nur ein Browser zur selben Zeit."""
        ip = self.client_address[0]
        with setup_lock:
            if get("pw"):
                return self.reply(400, {"error": "Zweitalbum ist schon eingerichtet."})
            no = self.refusal()
            if no and no[0] != 401:  # nicht im Heimnetz, zu spät oder ein anderer Browser ist schon dabei
                return self.reply(no[0], {"error": no[1]})
            left = brake.enter(ip)
            if left:
                return self.reply(429, {"error": f"Zu viele falsche Versuche. Bitte warte {left} Sekunden."})
            given = re.sub(r"[\s-]", "", code).upper()
            if not claim["code"] or not hmac.compare_digest(given.encode(), claim["code"].encode()):
                return self.reply(401, {"error": "Der Einrichtungscode stimmt nicht. Es gilt der neueste im App-Log."})
            brake.leave(ip)
            sid, key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            claim.update(who=("sid:" + digest(sid), digest(key)), seen=time.monotonic())
        self.reply(200, {"key": key}, cookie=sid)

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
        no = self.foreign()
        if no:
            return self.reply(no[0], {"error": no[1], "setup": not get("pw")})
        data: dict[str, Any]
        try:
            no = self.refusal()
            if no:
                code, data = no[0], {"error": no[1], "setup": not get("pw")}
            elif self.path == "/api/folders":
                with search_lock:
                    code, data = 200, detect()
            else:
                code, data = 200, {"configured": bool(get("pw")), "version": VERSION, **status()}
        except Exception as e:  # ohne Antwort sähe es im Browser so aus, als liefe die App nicht
            log(f"Interner Fehler ({type(e).__name__})")
            known = isinstance(e, (OSError, sqlite3.Error))
            code, data = 500, {"error": explain(e) if known else "Interner Fehler. Bitte versuche es noch einmal."}
        self.reply(code, data)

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
        no = self.foreign()
        if no:
            return self.reply(no[0], {"error": no[1]})
        cookie, extra = None, {}
        try:
            body = self.body()
            if body is None:
                return self.reply(413, {"error": "Anfrage zu groß oder ungültig"})
            if self.path == "/api/login":
                return self.login(str(body.get("password"))[:1000])
            if self.path == "/api/code":
                return self.begin_setup(str(body.get("code"))[:100])
            no = self.refusal()
            if no:
                return self.reply(no[0], {"error": no[1]})
            if self.path == "/api/setup":
                with setup_lock:
                    no = self.refusal()  # inzwischen könnte ein anderer die Einrichtung abgeschlossen haben
                    if no:
                        return self.reply(no[0], {"error": no[1]})
                    if save(body):
                        claim.update(who=None, code="")  # der Code gilt nur einmal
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
