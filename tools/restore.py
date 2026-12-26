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
import stat
import sys
from io import BufferedReader
from typing import Any

ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}


class Refused(Exception):
    """Verknüpfung oder Sonderdatei statt einer heruntergeladenen Datei."""


def open_plain(path: str) -> BufferedReader:
    """Öffnet nur echte Dateien. Einer Verknüpfung im heruntergeladenen Ordner wird nie gefolgt: Sie könnte auf private
    Dateien dieses Rechners zeigen."""
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise Refused(path)
    # Windows kennt O_NOFOLLOW nicht und braucht dafür O_BINARY
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        if os.path.islink(path):
            raise Refused(path) from e
        raise
    after = os.fstat(fd)
    if not stat.S_ISREG(after.st_mode) or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        os.close(fd)  # zwischen Prüfen und Öffnen ausgetauscht
        raise Refused(path)
    return os.fdopen(fd, "rb")


def copy(f: BufferedReader, goal: str) -> None:
    """Kopiert aus der schon geprüften, offenen Datei. Der Pfad wird nicht noch einmal aufgelöst."""
    part = goal + ".teil"
    if os.path.lexists(part):  # Rest eines abgebrochenen Laufs
        os.remove(part)
    f.seek(0)
    with open(part, "xb") as out:
        shutil.copyfileobj(f, out, 1 << 20)
    st = os.fstat(f.fileno())
    os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(part, goal)


def assets(dump: str) -> list[dict[str, Any]]:
    """Liest id, Pfad, Name und Prüfsumme aller Dateien aus dem Datenbank-Backup."""
    cols: list[str] | None = None
    found: list[dict[str, Any]] = []
    complete = False
    with open_plain(dump) as raw, gzip.open(raw, "rt", encoding="utf-8", errors="replace", newline="\n") as f:
        for line in f:
            if cols:
                if line == "\\.\n":
                    cols = None
                    continue
                x = dict(zip(cols, line.rstrip("\n").split("\t"), strict=False))
                found.append({k: None if v == "\\N" else re.sub(r"\\(.)", lambda m: ESCAPES.get(str(m[1]), str(m[1])), v)
                              for k, v in x.items()})
            elif m := re.match(r'COPY public\."?assets?"? \((.*)\) FROM stdin;', line):
                cols = [c.strip(' "') for c in m[1].split(",")]
            elif line.startswith("-- PostgreSQL database dump complete"):
                complete = True
    if not complete or not found:
        sys.exit("Dieses Datenbank-Backup ist unvollständig oder enthält keine Dateien.")
    return found


def place(path: str) -> str | None:
    """Der Platz im Immich-Ordner, ohne /data oder /usr/src/app/upload davor. None bei externen Bibliotheken."""
    own = "library|upload|encoded-video"  # dieselben Ordner, aus denen Zweitalbum sichert
    m = re.search(rf"(?:^|/)((?:{own})/(?!(?:{own})/).*)", path)
    return m[1] if m and ".." not in path.split("/") else None


def in_photo(path: str) -> bool:
    """Videoteil eines Android Motion Photos: Zweitalbum sichert ihn nicht, weil er schon im Foto steckt."""
    return bool(re.search(r"(?:^|/)encoded-video/(?:.*/)?[^/]*-MP\.mp4\Z", path))


def main(dump: str, source: str, target: str) -> None:
    wanted: dict[str, list[str]] = {}
    optional = set()
    try:
        listed = assets(dump)
    except Refused:
        sys.exit("Das Datenbank-Backup ist keine normale Datei, sondern eine Verknüpfung oder Sonderdatei.")
    for x in listed:
        path = x.get("originalPath") or ""
        p = place(path)
        if p and not x.get("libraryId") and x.get("checksum"):
            wanted.setdefault(x["checksum"].removeprefix("\\x"), []).append(p)
            if in_photo(path):
                optional.add(p)
    copied = there = 0
    unknown, refused, open_places = [], [], dict(wanted)
    for folder, folders, names in os.walk(source):  # folgt Verknüpfungen auf Ordner nicht
        refused += [d for d in (os.path.join(folder, n) for n in sorted(folders)) if os.path.islink(d)]
        for name in sorted(names):
            path = os.path.join(folder, name)
            try:
                f = open_plain(path)
            except Refused:
                refused.append(path)
                continue
            with f:
                sha = hashlib.file_digest(f, "sha1").hexdigest()
                if sha not in wanted:
                    unknown.append(path)
                    continue
                for p in open_places.pop(sha, []):
                    goal = os.path.join(target, p)
                    if os.path.lexists(goal):
                        there += 1
                        continue
                    os.makedirs(os.path.dirname(goal), exist_ok=True)
                    copy(f, goal)
                    copied += 1
    print(f"{copied} Dateien kopiert, {there} waren schon da.")
    lacking = [p for places in open_places.values() for p in places]
    missing = [p for p in lacking if p not in optional]
    if missing:
        print(f"{len(missing)} Dateien aus der Datenbank fehlen in der Sicherung:")
        print("\n".join("  " + p for p in missing))
    if len(lacking) > len(missing):
        print(f"{len(lacking) - len(missing)} Videoteile von Android Motion Photos wurden nicht einzeln gesichert."
              " Sie stecken in den Fotos.")
    if refused:
        print(f"{len(refused)} Verknüpfungen oder Sonderdateien übersprungen, ihnen wird nie gefolgt:")
        print("\n".join("  " + p for p in refused))
    if unknown:
        print(f"{len(unknown)} Dateien gehören zu keinem Eintrag (zum Beispiel externe Bibliotheken oder frühere Fassungen):")
        print("\n".join("  " + p for p in unknown))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
