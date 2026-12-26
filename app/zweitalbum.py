#!/usr/bin/env python3
"""Zweitalbum: sichert Immich-Originale direkt vom Datenträger nach Google Drive. Die Quelle wird nur gelesen.

config  feste Werte und Umgebung        immich  Datenordner, Datenbank-Backups, Originale
store   eigene Datenbank, Zustand, Log  sync    Abgleich, Hochladen, Nachprüfen
drive   Google-Anmeldung und Drive      web     Weboberfläche
"""
import os, signal, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I sucht sonst nicht neben dieser Datei
from config import PORT, VERSION
from store import get, log
from sync import work
from web import Server, Web, new_code

def main():
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    log(f"Zweitalbum {VERSION} läuft auf Port {PORT}")
    if not get("pw"):
        log(f"Einrichtungscode: {new_code()} (gilt für eine Einrichtung und bis zum nächsten Start)")
    work.start()  # prüft als Erstes die Leserechte und meldet Probleme im Log
    Server(("0.0.0.0", PORT), Web).serve_forever()  # Container: erreichbar über den freigegebenen Port

if __name__ == "__main__":
    main()
