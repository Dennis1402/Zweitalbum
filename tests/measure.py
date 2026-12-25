"""Misst Zeit und Speicher bei großen Mediatheken, ohne Netz. Aufruf: python3 tests/measure.py 10000 100000 500000"""
import gzip
import json
import os
import random
import resource
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.environ.get("APP") or os.path.join(HERE, "..", "app", "zweitalbum.py")
STEPS = {"Einlesen": "erste Liste", "Erneut": "unveränderte Liste", "Neu gemerkt": "Abgleich mit Drive, erstmals",
         "Abgleich": "Abgleich mit Drive, täglich", "Abfragen": "Statusseite und Warteschlange"}
MAX_MB, MAX_STATUS_MS = 300, 1000  # weit unter der Grenze von 1 GB aus truenas.yaml


def key(i):
    return f"{i:08}-1111-2222-3333-444455556666"


def library(work, n):
    """Legt ein Datenbank-Backup mit n Dateien an, wie Immich mit den Suchvektoren drumherum."""
    root = work + "/mnt/p/immich"
    for d in ("backups", "upload/u", "library", "thumbs"):
        os.makedirs(f"{root}/{d}")
    with open(f"{root}/upload/u/{n - 1}.jpg", "w") as f:
        f.write("x")
    vector = "[" + ",".join(f"{random.random():.6f}" for _ in range(512)) + "]"
    name = root + time.strftime("/backups/immich-db-backup-%Y%m%dT%H%M%S-v4.0.0-pg14.19.sql.gz")
    with gzip.open(name, "wt", compresslevel=1) as f:
        f.write('COPY public.asset (id, "ownerId", type, "originalPath", "fileCreatedAt", "localDateTime", "fileModifiedAt",'
                ' "deletedAt", "originalFileName", "libraryId", "isExternal", visibility, checksum) FROM stdin;\n')
        for i in range(n):
            f.write(f"{key(i)}\tu1\tIMAGE\t/data/upload/u/{i}.jpg\t2024-01-01 00:00:00+00\t20{i % 25:02}-0{i % 9 + 1}-01"
                    f" 00:00:00+00\t2024-01-01 00:00:00+00\t\\N\tIMG_{i:08}.jpg\t\\N\tf\ttimeline\t\\\\x{i:040x}\n")
        f.write("\\.\n\nCOPY public.smart_search (id, embedding) FROM stdin;\n")
        for i in range(n):
            f.write(f"{i}\t{vector}\n")
        f.write('\\.\n\nCOPY public."user" (id, name) FROM stdin;\nu1\tAnna\n\\.\n\n--\n-- PostgreSQL database dump complete\n')


class Answer:
    status_code, headers, text = 200, {}, ""

    def __init__(self, body):
        self.body = json.dumps(body)

    def json(self):
        return json.loads(self.body)


class Drive:
    """Antwortet wie Google mit Seiten zu je 1000 Dateien."""
    def __init__(self, n, folder):
        self.n = n
        self.folders = [{"id": "f0", "name": "Immich Backup", "parents": ["ROOT"]}, {"id": "f1", "name": "Fotos", "parents": ["f0"]}]
        self.folders += [{"id": f"y{y}", "name": f"20{y:02}", "parents": ["f1"]} for y in range(25)]
        self.is_folder = f"mimeType='{folder}'"

    def get(self, url, params=None, **_):
        if url.endswith("/about"):
            return Answer({"user": {"emailAddress": "t@example.com", "permissionId": "A"}, "storageQuota": {}})
        if self.is_folder in params["q"]:
            return Answer({"files": self.folders})
        a = int(params.get("pageToken") or 0)
        files = [{"id": f"drive-file-id-{i:020}", "name": f"IMG_{i:08}.jpg", "parents": [f"y{i % 25}"], "size": "1",
                  "md5Checksum": f"{i:032x}", "appProperties": {"immichId": key(i)}} for i in range(a, min(a + 1000, self.n))]
        return Answer({"files": files, **({"nextPageToken": str(a + 1000)} if a + 1000 < self.n else {})})


def step(work, n, name):
    """Läuft in einem eigenen Prozess, damit der Spitzenwert des Speichers stimmt."""
    os.environ.update(HOST_DIR=work + "/mnt", DATA_DIR=work + "/data")
    app = {"__file__": APP, "__name__": "messung"}
    with open(APP, encoding="utf-8") as f:
        exec(compile(f.read().split("signal.signal(")[0], APP, "exec"), app)
    app["live"].update(token="t", exp=9e12)
    app["http"] = Drive(n, app["FOLDER"])
    for k, v in (("source", work + "/mnt/p/immich"), ("layout", "{typ}/{jahr}"), ("refresh", "r"), ("account", "A")):
        app["put"](k, v)
    begin, value = time.time(), None
    if name in ("Einlesen", "Erneut"):
        app["scan"](app["newest_dump"]())
        if name == "Einlesen":  # alles als vor einem Tag gesichert eintragen, wie nach einem Update von 1.1.0
            begin -= time.time()
            app["q"]("UPDATE media SET done=?, fid='drive-file-id-'||printf('%020d', CAST(substr(id,1,8) AS INT)),"
                     " place=folder||'/'||name", time.time() - 90000)
            begin += time.time()
    elif name in ("Neu gemerkt", "Abgleich"):
        app["index"]()
    else:
        app["status"]()
        app["live"]["counts"] = None
        begin = time.time()
        app["status"]()
        value = (time.time() - begin) * 1000
        begin = time.time()
        for query in (app["PENDING"] + " AND next<9e12 ORDER BY tries, taken LIMIT 60", app["UNCHECKED"] + "checked<0 LIMIT 20"):
            app["q"]("SELECT id FROM media WHERE " + query)
    total, done, known = app["q"]("SELECT COUNT(*), COUNT(done), COUNT(md5) FROM media")[0]
    assert (total, done) == (n, n) and known == (0 if name in ("Einlesen", "Erneut") else n), (total, done, known)
    print(json.dumps({"s": round(time.time() - begin, 2), "mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
                      "status": value, "db": os.path.getsize(work + "/data/state.db") // 2**20}))


def main():
    if len(sys.argv) == 4 and sys.argv[3] in STEPS:
        return step(sys.argv[1], int(sys.argv[2]), sys.argv[3])
    for n in map(int, sys.argv[1:] or ["10000"]):
        with tempfile.TemporaryDirectory(prefix="zweitalbum-messung-") as work:
            library(work, n)
            for name, about in STEPS.items():
                r = subprocess.run([sys.executable, __file__, work, str(n), name], check=True, capture_output=True, text=True)
                r = json.loads(r.stdout.splitlines()[-1])
                extra = f", Statusseite {r['status']:.0f} ms, state.db {r['db']} MB" if r["status"] else ""
                print(f"{n:>7} Dateien  {about:<30} {r['s']:6.2f} s  höchstens {r['mb']:4} MB{extra}", flush=True)
                assert r["mb"] < MAX_MB and (r["status"] or 0) < MAX_STATUS_MS, "Grenzwert überschritten"


main()
