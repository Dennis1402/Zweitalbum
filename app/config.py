"""Feste Werte und Einstellungen aus der Umgebung."""
import mimetypes, os

VERSION = "2.1.0"
HOST = os.environ.get("HOST_DIR", "/host")
DATA = os.environ.get("DATA_DIR", "/data")
PORT = int(os.environ.get("PORT", "8090"))
OAUTH = "https://oauth2.googleapis.com"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
MONTHS = "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()
HELP = "https://github.com/Dennis1402/Zweitalbum#leserechte"  # Lösungen für fehlende Leserechte
CHUNK = 8 * 1024 * 1024
DAY = 86400
UPLOADS = 3  # so viele Dateien werden gleichzeitig hochgeladen
CHECK_BYTES = 100 * 10**9  # so viel wird höchstens pro Tag nachgeprüft
SETUP_SECONDS = 3600  # so lange nach dem Start ist die Ersteinrichtung ohne Passwort möglich
ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "").lower().split()
for ext, mime in (("heic", "image/heic"), ("heif", "image/heif"), ("avif", "image/avif"), ("webp", "image/webp"),
                  ("jxl", "image/jxl"), ("dng", "image/x-adobe-dng"), ("mkv", "video/x-matroska"),
                  ("3gp", "video/3gpp"), ("mts", "video/mp2t"), ("m4v", "video/x-m4v")):
    mimetypes.add_type(mime, "." + ext)
