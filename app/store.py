"""Speicher: eigene SQLite-Datenbank, gemeinsamer Zustand der Threads und das App-Log."""
import os, re, shutil, sqlite3, sys, threading, time
from contextlib import contextmanager
from typing import Any
from config import DATA

os.umask(0o077)  # Token und Datenbank nur für diesen Dienst lesbar
os.makedirs(DATA, exist_ok=True)
os.environ["SQLITE_TMPDIR"] = DATA  # große Sortierungen nicht im kleinen /tmp des Containers
STATE, COPY, BROKEN, WORK = (DATA + n for n in ("/state.db", "/state-kopie.db", "/state-defekt.db", "/liste.db"))
if not os.access(DATA, os.R_OK | os.W_OK | os.X_OK) or os.path.exists(STATE) and not os.access(STATE, os.R_OK | os.W_OK):
    sys.exit(f"Der App-Speicher {DATA} gehört nicht dem Benutzer {os.getuid()}:{os.getgid()}, unter dem Zweitalbum läuft."
             " In der YAML muss bei beiden Diensten derselbe Benutzer stehen, bei „rechte“ in der Zeile mit chown. Fehlt dieser"
             " Dienst, bitte die ganze App-Konfiguration in TrueNAS durch die aktuelle truenas.yaml ersetzen.")

def healthy(path):
    """Prüft eine Datenbankdatei. Nur echte Schäden zählen, keine vorübergehenden Lesefehler."""
    con = sqlite3.connect(path)
    try:
        return con.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError:
        return False
    finally:
        con.close()

def rescue():
    """Beschädigte Datenbank beiseitelegen und mit der letzten Kopie weitermachen."""
    if not os.path.exists(STATE) or healthy(STATE):
        return False
    os.replace(STATE, BROKEN)
    for extra in ("-wal", "-shm"):
        if os.path.exists(STATE + extra):
            os.remove(STATE + extra)
    if os.path.exists(COPY) and healthy(COPY):
        shutil.copyfile(COPY, STATE)
    return True

rescued = rescue()
db = sqlite3.connect(STATE, check_same_thread=False, isolation_level=None)
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA synchronous=FULL")  # auch nach einem Stromausfall gilt nur, was wirklich gespeichert ist
db.execute("PRAGMA secure_delete=ON")  # gelöschte Token auch auf dem Datenträger überschreiben
lock, wake = threading.RLock(), threading.Event()

def log(text):
    """Meldungen für das App-Log: nur Zahlen und Fehlerarten, nie Namen, Adressen oder Zugangsdaten.
    Einzige Ausnahme ist der Einmalcode für die Ersteinrichtung."""
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + text, flush=True)

live: dict[str, Any] = {"current": "", "login": None, "problem": "", "dump": None, "token": "", "exp": 0, "folders": [], "quota": None,
        "strikes": 0, "counts": None, "ids": [], "access": None}

def q(sql, *a):
    with lock:
        return db.execute(sql, a).fetchall()

@contextmanager
def together():
    """Mehrere Änderungen auf einmal speichern: ganz oder gar nicht."""
    with lock:
        db.execute("BEGIN")
        try:
            yield
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise

# folder/name: Soll-Ablage, place: tatsächliche Ablage in Drive, gone: in Immich gelöscht
q("CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY, name TEXT, kind TEXT, folder TEXT, path TEXT, taken TEXT,"
  " fid TEXT, place TEXT, done REAL, gone INT DEFAULT 0, error TEXT, tries INT DEFAULT 0, next REAL DEFAULT 0,"
  " session TEXT)")
q("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
# Neu seit 1.2.0, ältere Versionen ignorieren diese Spalten:
# md5/size: Inhalt der Kopie in Drive, mark: Prüfsumme oder Änderungszeit laut Immich, warn: Auffälligkeit,
# checked: Original und Kopie verglichen (leer: noch nicht, -1: Original hat sich geändert), newid: reservierte Drive-ID
for column in ("md5 TEXT", "size INT", "mark TEXT", "warn TEXT", "checked REAL", "newid TEXT"):
    if column.split()[0] not in {c[1] for c in q("PRAGMA table_info(media)")}:
        q("ALTER TABLE media ADD COLUMN " + column)

def in_photo(path):
    """Von Immich aus einem Android-Motion-Photo kopiertes Video: steckt bereits im Originalfoto."""
    return bool(re.search(r"(?:^|/)encoded-video/(?:.*/)?[^/]*-MP\.mp4\Z", path))

PENDING = "gone=0 AND (done IS NULL OR place<>folder||'/'||name)"
UNCHECKED = "gone=0 AND done IS NOT NULL AND md5 IS NOT NULL AND kind<>'DB' AND "
q("CREATE INDEX IF NOT EXISTS pending ON media(tries, taken) WHERE " + PENDING)
q("CREATE INDEX IF NOT EXISTS errors ON media(id) WHERE error IS NOT NULL")
q("CREATE INDEX IF NOT EXISTS flagged ON media(id) WHERE warn IS NOT NULL")
q("CREATE INDEX IF NOT EXISTS changed ON media(checked) WHERE checked<0")
q("CREATE INDEX IF NOT EXISTS unchecked ON media(id) WHERE checked IS NULL AND done IS NOT NULL")

def get(k):
    r = q("SELECT v FROM kv WHERE k=?", k)
    return r[0][0] if r else None

def put(k, v):
    q("REPLACE INTO kv VALUES(?,?)", k, v)

def backup_state():
    """Kopie der eigenen Datenbank, damit ein Schaden nicht zur Neueinrichtung zwingt."""
    try:
        with lock:  # auch das Umbenennen: Sonst könnte nach dem Trennen eine Kopie mit dem alten Token auftauchen
            copy = sqlite3.connect(COPY + ".neu")
            try:
                db.backup(copy, pages=2000)
            finally:
                copy.close()
            os.replace(COPY + ".neu", COPY)
    except (sqlite3.Error, OSError) as e:
        log(f"Kopie der eigenen Datenbank nicht möglich ({type(e).__name__})")

def again():
    """Versucht bisher nicht lesbare Dateien sofort noch einmal, statt bis zu sechs Stunden zu warten."""
    q("UPDATE media SET next=0 WHERE error LIKE 'Kein Leserecht%'")

def tidy():
    """Räumt nach einem Update falsche Fehlereinträge früherer Versionen auf."""
    wrong = [i for i, p in q("SELECT id, path FROM media WHERE done IS NULL AND path LIKE '%encoded-video/%'") if in_photo(p)]
    for i in wrong:
        q("DELETE FROM media WHERE id=?", i)
    if wrong:
        put("skipped", str(len(wrong)))
    q("UPDATE media SET error=NULL, tries=0, next=0 WHERE error LIKE 'Externe Bibliothek ist unter diesem Pfad%'")

tidy()
again()  # vielleicht wurde die App gerade mit anderen Rechten neu gestartet
if rescued:
    log("Die eigene Datenbank war beschädigt. " + ("Weiter mit der letzten Kopie." if get("pw") else "Neue Einrichtung nötig."))
    q("DELETE FROM kv WHERE k LIKE 'sid:%'")  # die Kopie könnte abgemeldete Sitzungen enthalten
    put("rescued", "1")
    put("rescan", "1")
