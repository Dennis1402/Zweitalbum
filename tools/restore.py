#!/usr/bin/env python3
"""Baut aus einer Zweitalbum-Sicherung wieder einen Immich-Ordner auf.

Nötig sind das mitgesicherte Datenbank-Backup und die aus Google Drive heruntergeladenen Fotos. Jede Datei wird an ihrer
SHA-1-Prüfsumme erkannt und an den Platz kopiert, den Immich erwartet. Vorhandenes wird nie überschrieben.

  python3 restore.py immich-db-backup-….sql.gz "Immich Backup" /mnt/tank/immich-neu
"""
import gzip
import hashlib
import os
import re
import shutil
import sys

ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}


def assets(dump):
    """Liest id, Pfad, Name und Prüfsumme aller Dateien aus dem Datenbank-Backup."""
    cols, found, complete = None, [], False
    with gzip.open(dump, "rt", encoding="utf-8", errors="replace", newline="\n") as f:
        for line in f:
            if cols:
                if line == "\\.\n":
                    cols = None
                    continue
                x = dict(zip(cols, line.rstrip("\n").split("\t"), strict=False))
                found.append({k: None if v == "\\N" else re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[1]), v)
                              for k, v in x.items()})
            elif m := re.match(r'COPY public\."?assets?"? \((.*)\) FROM stdin;', line):
                cols = [c.strip(' "') for c in m[1].split(",")]
            elif line.startswith("-- PostgreSQL database dump complete"):
                complete = True
    if not complete or not found:
        sys.exit("Dieses Datenbank-Backup ist unvollständig oder enthält keine Dateien.")
    return found


def place(path):
    """Der Platz im Immich-Ordner, ohne /data oder /usr/src/app/upload davor. None bei externen Bibliotheken."""
    m = re.search(r"(?:^|/)((?:library|upload)/(?!(?:library|upload)/).*)", path)
    return m[1] if m and ".." not in path.split("/") else None


def main(dump, source, target):
    wanted = {}
    for x in assets(dump):
        if not x.get("libraryId") and x.get("checksum") and place(x.get("originalPath") or ""):
            wanted.setdefault(x["checksum"].removeprefix("\\x"), []).append(place(x["originalPath"]))
    copied = there = 0
    unknown, open_places = [], dict(wanted)
    for folder, _, names in os.walk(source):
        for name in sorted(names):
            path = os.path.join(folder, name)
            with open(path, "rb") as f:
                sha = hashlib.file_digest(f, "sha1").hexdigest()
            if sha not in wanted:
                unknown.append(path)
                continue
            for p in open_places.pop(sha, []):
                goal = os.path.join(target, p)
                if os.path.exists(goal):
                    there += 1
                    continue
                os.makedirs(os.path.dirname(goal), exist_ok=True)
                shutil.copy2(path, goal + ".teil")
                os.replace(goal + ".teil", goal)
                copied += 1
    print(f"{copied} Dateien kopiert, {there} waren schon da.")
    if open_places:
        print(f"{sum(map(len, open_places.values()))} Dateien aus der Datenbank fehlen in der Sicherung:")
        print("\n".join("  " + p for places in open_places.values() for p in places))
    if unknown:
        print(f"{len(unknown)} Dateien gehören zu keinem Eintrag (zum Beispiel externe Bibliotheken oder frühere Fassungen):")
        print("\n".join("  " + p for p in unknown))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
