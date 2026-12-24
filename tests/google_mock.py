"""Kleiner Nachbau von Google Drive und der Google-Anmeldung, samt absichtlicher Störungen."""
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, urlparse

drive, sessions, log, faults, state = {}, {}, [], {}, {"n": 0, "account": "A", "granted": False, "token_ok": True}


def path(i):
    x = drive[i]
    p = x["parents"][0]
    return x["name"] if p == "ROOT" else path(p) + "/" + x["name"]


def trashed(i):
    x = drive.get(i)
    return bool(x) and (x.get("trashed") or trashed(x["parents"][0]))


def media():
    return {x["appProperties"]["immichId"]: path(i) for i, x in drive.items() if "appProperties" in x and not trashed(i)}


def content(aid):
    return next(x["data"] for i, x in drive.items()
                if x.get("appProperties", {}).get("immichId") == aid and not trashed(i))


def fault(name):
    if faults.get(name, 0) > 0:
        faults[name] -= 1
        return True
    return False


def new_id():
    state["n"] += 1
    return f"id{state['n']}"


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
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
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
        i = p.split("/")[-1]
        x = drive[i]
        if m == "PATCH":
            x.update(json.loads(body))
            if "addParents" in a:
                assert a["removeParents"] == x["parents"][0]
                x["parents"] = [a["addParents"]]
            return self.out(200, {"id": i})
        if m == "GET":
            return self.out(200, {"parents": x["parents"]})
        drive.pop(i)
        self.out(204)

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
        r = self.headers["Content-Range"]
        total = int(r.split("/")[1])
        if "*" not in r:
            start = int(r.split()[1].split("-")[0])
            if start and fault("mid500"):
                return self.out(500)
            assert start == len(s["buf"])
            s["buf"] += body
        if len(s["buf"]) < total:
            return self.out(308, b"", {"Range": f"bytes=0-{len(s['buf']) - 1}"} if s["buf"] else {})
        i = s["id"] if s["id"] in drive else new_id()
        s["id"] = i
        drive[i] = {**drive.get(i, {"mimeType": "x"}), **s["meta"], "data": bytes(s["buf"])}
        if fault("lostreply"):
            self.close_connection = True
            return self.connection.close()
        self.out(200, {"id": i, "md5Checksum": hashlib.md5(drive[i]["data"]).hexdigest()})

    def start_upload(self, m, p, meta):
        if fault("quota"):
            return self.error(403, "storageQuotaExceeded")
        if fault("badhost"):
            return self.out(200, {}, {"Location": "https://www.googleapis.com.boese.example/session/1"})
        if m == "PATCH":
            assert "parents" not in meta
            i = p.split("/")[-1]
        else:
            assert all(x in drive for x in meta["parents"])
            i = None
        key = str(len(sessions))
        sessions[key] = {"meta": meta, "buf": bytearray(), "id": i}
        self.out(200, {}, {"Location": "https://www.googleapis.com/session/" + key})

    def create_folder(self, x):
        i = new_id()
        x["parents"] = ["ROOT" if y == "root" else y for y in x["parents"]]
        drive[i] = x
        self.out(200, {"id": i})

    def list_files(self, a):
        ids = [i for i in drive if not trashed(i)]
        by_id = re.search(r"key='immichId' and value='(.+?)' }", a["q"])
        by_name = re.search(r"name='(.+?)' and '(\w+)' in parents", a["q"])
        if by_id:
            ids = [i for i in ids if drive[i].get("appProperties", {}).get("immichId") == by_id[1]]
        elif by_name:
            name, parent = by_name[1].replace("\\'", "'"), by_name[2].replace("root", "ROOT")
            ids = [i for i in ids if drive[i]["name"] == name and drive[i]["parents"] == [parent]]
        start = int(a.get("pageToken", 0))
        result = {"files": [{"id": i, **{k: v for k, v in drive[i].items() if k != "data"}} for i in ids[start:start + 3]]}
        if len(ids) > start + 3:
            result["nextPageToken"] = str(start + 3)
        self.out(200, result)


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 9999), Google)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
