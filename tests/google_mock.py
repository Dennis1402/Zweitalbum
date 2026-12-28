"""Kleiner Nachbau von Google Drive und der Google-Anmeldung, samt absichtlicher Störungen."""
import hashlib
import json
import re
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, urlparse

guard, broken = threading.RLock(), []
drive, sessions, log, faults, state = {}, {}, [], {}, {"n": 0, "account": "A", "granted": False, "token_ok": True}


def path(i):
    x = drive[i]
    p = x["parents"][0]
    return x["name"] if p == "ROOT" else path(p) + "/" + x["name"]


def trashed(i):
    x = drive.get(i)
    return bool(x) and (x.get("trashed") or trashed(x["parents"][0]))


def media():
    with guard:
        return {x["appProperties"]["immichId"]: path(i) for i, x in drive.items()
                if x.get("appProperties", {}).get("immichId") and not trashed(i)}


def content(aid):
    return copies(aid)[0]["data"]


def copies(aid, key="immichId"):
    """Alle sichtbaren Kopien einer Datei. Mehr als eine wäre ein Duplikat."""
    with guard:
        return [{**x, "path": path(i), "id": i} for i, x in drive.items()
                if x.get("appProperties", {}).get(key) == aid and not trashed(i)]


def fault(name):
    with guard:
        if faults.get(name, 0) > 0:
            faults[name] -= 1
            return True
        return False


def new_id():
    with guard:
        state["n"] += 1
        return f"id{state['n']}"


def shown(i):
    """Eine Datei, wie Google sie beschreibt."""
    x = drive[i]
    about = {"id": i, "trashed": trashed(i), **{k: v for k, v in x.items() if k not in ("data", "trashed")}}
    if "data" in x:
        about.update(md5Checksum=hashlib.md5(x["data"]).hexdigest(), size=str(len(x["data"])))
    return about


class Google(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def out(self, code, body=b"", headers=None):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error(self, code, reason):
        self.out(code, {"error": {"code": code, "message": "Nachbau", "errors": [{"reason": reason}]}})

    def handle_any(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        if len(body) < length:  # ein Test hat die App mitten in der Anfrage beendet
            self.close_connection = True
            return
        with guard:
            try:
                self.answer(body)
            except OSError:
                raise
            except Exception:  # die App hat sich nicht an die Regeln von Google gehalten
                broken.append(traceback.format_exc())
                raise

    def answer(self, body):
        url = urlparse(self.path)
        p, a, m = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}, self.command
        log.append((m, p))
        if p in ("/token", "/device/code", "/revoke"):
            return self.oauth(p, dict(parse_qsl(body.decode())))
        if p.startswith("/session/"):
            return self.session(p.split("/")[-1], body)
        assert self.headers["Authorization"] == "Bearer t"
        if p.startswith("/upload/drive/v3/files"):
            return self.start_upload(m, p, json.loads(body))
        if p == "/drive/v3/about":
            return self.out(200, {"user": {"emailAddress": "test@example.com", "permissionId": state["account"]},
                                  "storageQuota": {"limit": "107374182400", "usage": "32212254720"}})
        if p == "/drive/v3/files":
            return self.create_folder(json.loads(body)) if m == "POST" else self.list_files(a)
        if p == "/drive/v3/files/generateIds":
            if fault("noids"):
                return self.error(403, "insufficientFilePermissions")
            return self.out(200, {"ids": [new_id() for _ in range(int(a["count"]))]})
        i = p.split("/")[-1]
        x = drive.get(i)
        if not x:
            return self.error(404, "notFound")
        if m == "PATCH":
            if fault("patch500"):
                return self.error(500, "backendError")
            new = json.loads(body)
            if "appProperties" in new:  # wie bei Google: Einträge ergänzen, null löscht
                both = {**x.get("appProperties", {}), **new.pop("appProperties")}
                x["appProperties"] = {k: v for k, v in both.items() if v is not None}
            x.update(new)
            if "addParents" in a:
                if a["addParents"] not in drive:
                    return self.error(404, "notFound")
                assert a["removeParents"] == x["parents"][0]
                x["parents"] = [a["addParents"]]
            return self.out(200, {"id": i})
        assert m == "GET", "Die App darf in Drive nie endgültig löschen"
        self.out(200, shown(i))

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

    def oauth(self, p, form):
        if p != "/revoke" and fault("redirect"):
            return self.out(307, b"", {"Location": "http://127.0.0.1:9998/fremd"})
        if p == "/revoke":
            return self.out(503 if fault("revoke") else 200, {})
        if p == "/device/code":
            assert form["scope"] == "https://www.googleapis.com/auth/drive.file"
            if not form["client_id"].startswith("good"):
                return self.out(401, {"error": "invalid_client"})
            page = "https://boese.example/device" if fault("badpage") else "https://www.google.com/device"
            return self.out(200, {"device_code": "d", "user_code": "ABCD-EFGH", "verification_url": page,
                                  "interval": 1, "expires_in": 60})
        assert form["client_secret"] == "sec"
        if "device_code" in form:
            if not state["granted"]:
                return self.out(428, {"error": "authorization_pending"})
            return self.out(200, {"refresh_token": "GEHEIM-REFRESH", "access_token": "t", "expires_in": 3600,
                                  "scope": "https://www.googleapis.com/auth/drive.file"})
        assert form["refresh_token"] == "GEHEIM-REFRESH"
        if state["token_ok"]:
            return self.out(200, {"access_token": "t", "expires_in": 3600})
        self.out(400, {"error": "invalid_grant"})

    def session(self, key, body):
        s = sessions.get(key)
        if fault("session404"):
            sessions.pop(key, None)
            return self.out(404)
        if not s:
            return self.out(404)
        if s["done"]:
            return self.uploaded(s)
        if fault("query500") and "*" in self.headers["Content-Range"]:
            return self.out(500)
        r = self.headers["Content-Range"]
        total = int(r.split("/")[1])
        if "*" not in r:
            start = int(r.split()[1].split("-")[0])
            if start and fault("mid500"):
                return self.out(500)
            assert start == len(s["buf"])
            if fault("half"):  # Google nimmt nur einen Teil an
                body = body[:len(body) // 2 // 262144 * 262144]
            s["buf"] += body
        if len(s["buf"]) < total:
            return self.out(308, b"", {"Range": f"bytes=0-{len(s['buf']) - 1}"} if s["buf"] else {})
        i = s["id"] or new_id()
        s.update(id=i, done=True)
        data = bytes(s["buf"])
        if fault("corrupt"):
            data = data[:-1] + bytes([data[-1] ^ 1])  # immer ein anderes Byte, nicht nur meistens
        drive[i] = {**drive.get(i, {"mimeType": "x"}), **s["meta"], "data": data}
        if fault("lostreply"):
            self.close_connection = True
            return self.connection.close()
        self.uploaded(s)

    def uploaded(self, s):
        about = shown(s["id"])
        if fault("nomd5"):
            del about["md5Checksum"]
        self.out(200, about)

    def start_upload(self, m, p, meta):
        if fault("quota"):
            return self.error(403, "storageQuotaExceeded")
        if fault("badhost"):
            return self.out(200, {}, {"Location": "https://www.googleapis.com.boese.example/session/1"})
        if m == "PATCH":
            assert "parents" not in meta
            i = p.split("/")[-1]
            if i not in drive:
                return self.error(404, "notFound")
        else:
            if not all(x in drive for x in meta["parents"]):
                return self.error(404, "notFound")
            i = meta.pop("id", None)
            if i in drive:
                return self.error(409, "fileIdInUse")
        key = new_id()  # nie zweimal, auch wenn Tests Sitzungen vergessen
        sessions[key] = {"meta": meta, "buf": bytearray(), "id": i, "done": False}
        self.out(200, {}, {"Location": "https://www.googleapis.com/session/" + key})

    def create_folder(self, x):
        i = new_id()
        state["folders"] = state.get("folders", 0) + 1
        x["parents"] = ["ROOT" if y == "root" else y for y in x["parents"]]
        x["createdTime"] = f"2026-01-01T00:00:00.{state['n']:06}Z"
        drive[i] = x
        self.out(200, {"id": i})

    def list_files(self, a):
        assert "trashed=false" in a["q"]
        ids = [i for i in drive if not trashed(i)]
        kind = re.search(r"mimeType(!?=)'(.+?)'", a["q"])
        if kind:
            ids = [i for i in ids if (drive[i]["mimeType"] == kind[2]) == (kind[1] == "=")]
        if faults.get("shortlist") and kind and kind[1] == "!=":
            state["short"] = state.get("short", 0) + 1
            ids = []
        by_id = re.search(r"key='immichId' and value='(.+?)' }", a["q"])
        by_name = re.search(r"name='(.+?)' and '(\w+)' in parents", a["q"])
        if by_id:
            ids = [i for i in ids if drive[i].get("appProperties", {}).get("immichId") == by_id[1]]
        elif by_name:
            name, parent = by_name[1].replace("\\'", "'"), by_name[2].replace("root", "ROOT")
            ids = [i for i in ids if drive[i]["name"] == name and drive[i]["parents"] == [parent]]
        start, step = int(a.get("pageToken") or 0), state.get("page", 3)
        result = {"files": [shown(i) for i in ids[start:start + step]]}
        if len(ids) > start + step:
            result["nextPageToken"] = str(start + step)
        self.out(200, result)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # abgebrochene Verbindungen gehören zu den Tests, Regelverstöße stehen in broken


def serve():
    server = Server(("127.0.0.1", 9999), Google)
    threading.Thread(target=server.serve_forever, daemon=True).start()
