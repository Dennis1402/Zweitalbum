"""Prüft ci/veroeffentlichen.sh mit einer nachgebauten Registry, ohne Docker und ohne Internet. Aufruf: python3 tests/test_ci.py"""
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
IMAGE = "ghcr.io/dennis1402/zweitalbum"

# Steht für das Programm docker. Die Registry ist eine JSON-Datei: Tag -> Kennzeichen des Images
DOCKER = f'''#!{sys.executable}
import json, os, re, sys
path, args = os.environ["REGISTRY"], sys.argv[1:]
with open(path) as f:
    x = json.load(f)
tag = args[-1].rpartition(":")[2]
if args[:2] == ["manifest", "inspect"]:
    if x["down"] or tag not in x["remote"]:
        sys.exit("connection refused" if x["down"] else "manifest unknown")
elif args[0] == "pull":
    x["local"][tag] = x["remote"][tag]
elif args[0] == "tag":
    x["local"][tag] = x["local"][args[1].rpartition(":")[2]]
elif args[0] == "push":
    x["remote"][tag] = x["local"][tag]
    x["pushed"].append(tag)
elif args[:2] == ["image", "inspect"]:
    label = re.search('Labels "(.+)"', args[3])
    print(x["local"][tag].get(label[1], "") if label else "{IMAGE}@sha256:" + "a" * 64)
elif args[0] == "login":
    sys.stdin.read()
elif args[0] != "logout":
    sys.exit("unbekannt: " + " ".join(args))
with open(path, "w") as f:
    json.dump(x, f)
'''
# Eine feste Uhr, damit auch der zweite Lauf in derselben Minute geprüft werden kann
DATE = '#!/bin/sh\ncase "$*" in *%H%M*) echo 202612281530;; *) echo 20261228;; esac\n'
DAY, MINUTE = "20261228", "202612281530"


def image(version, code="neu"):
    """Version 1 trug noch keine Versionsnummer als Kennzeichen."""
    label = {} if version.startswith("1.") else {"org.opencontainers.image.version": version}
    return {"zweitalbum.code": code, **label}


def publish(version, remote, built=None, down=False):
    """Führt das Skript aus. Gibt Erfolg, veröffentlichte Tags, Registry und Ausgabe zurück."""
    with tempfile.TemporaryDirectory() as d:
        for name, text in (("docker", DOCKER), ("date", DATE)):
            with open(f"{d}/{name}", "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(f"{d}/{name}", 0o755)
        os.mkdir(d + "/app")
        with open(d + "/app/config.py", "w", encoding="utf-8") as f:
            f.write(f'VERSION = "{version}"\n')
        with open(d + "/registry", "w", encoding="utf-8") as f:
            json.dump({"remote": remote, "local": {"geprueft": built or image(version)}, "pushed": [], "down": down}, f)
        env = {"PATH": d + ":" + os.environ["PATH"], "REGISTRY": d + "/registry", "IMAGE": IMAGE, "TOKEN": "t", "GITHUB_ACTOR": "a"}
        r = subprocess.run(["bash", ROOT + "/ci/veroeffentlichen.sh"], cwd=d, env=env, capture_output=True, text=True, timeout=30)
        with open(d + "/registry", encoding="utf-8") as f:
            x = json.load(f)
        return r.returncode == 0, x["pushed"], x["remote"], r.stdout + r.stderr


def ok(text):
    print("OK ", text, flush=True)


one = image("1.2.0", "alt")
V1 = {"1.2.0": one, "1.2.0-20261221": one, "1": one, "latest": one}

good, pushed, remote, text = publish("2.0.0", V1)
assert good and pushed == ["2.0.0", "2.0.0-" + DAY, "2", "latest"], text
assert all(remote[t] == one for t in ("1", "1.2.0", "1.2.0-20261221")) and remote["2"] == remote["latest"] == image("2.0.0")
ok("2.0.0 bewegt nur :2 und latest, :1 bleibt auf Version 1")

published = remote
good, pushed, remote, text = publish("2.0.0", published)
assert good and pushed == ["2.0.0-" + MINUTE, "2", "latest"], text
good, pushed, _, text = publish("2.0.0", remote)
assert not good and not pushed and "gibt es schon" in text, text
ok("Neubau derselben Version: Tags mit Version oder Datum werden nie überschrieben")

good, pushed, _, text = publish("2.0.0", published, image("2.0.0", "anders"))
assert not good and not pushed and "VERSION in app/config.py erhöhen" in text, text
ok("geänderter Code ohne neue Versionsnummer wird abgelehnt")

for version in ("1.2.0", "1.3.0", "0.9.0", "kaputt"):
    good, pushed, _, text = publish(version, V1)
    assert not good and not pushed and ":1 wird nie überschrieben" in text, (version, text)
ok("Version 1 lässt sich von hier nicht mehr veröffentlichen")

good, pushed, remote, text = publish("2.10.0", published)
assert good and pushed[0] == "2.10.0" and remote["1"] == one, text
good, pushed, _, text = publish("2.9.0", remote)
assert not good and not pushed and "neuere Version 2.10.0" in text, text
good, pushed, _, text = publish("2.0.0", remote)  # ein alter Lauf wird noch einmal gestartet
assert not good and not pushed, text
half = {**published, "2.1.0": image("2.1.0"), "2": image("2.1.0")}  # Lauf von 2.1.0 vor dem Verschieben von latest abgebrochen
good, pushed, _, text = publish("2.0.0", half)
assert not good and not pushed and "Unter :2 ist schon die neuere Version 2.1.0" in text, text
good, pushed, remote, text = publish("2.1.0", half)
assert good and pushed == ["2.1.0-" + DAY, "2", "latest"] and remote["latest"] == image("2.1.0"), text
ok("ein älterer Stand legt sich nicht über einen neueren")

good, pushed, remote, text = publish("3.0.0", published)
assert good and pushed == ["3.0.0", "3.0.0-" + DAY, "3", "latest"] and remote["2"] == image("2.0.0") and remote["1"] == one, text
ok("Version 3 lässt :2 stehen")

good, pushed, _, text = publish("2.1.0", published, image("2.0.0"))
assert not good and not pushed and "nicht Version 2.1.0" in text, text
good, pushed, _, text = publish("2.0.0", V1, down=True)
assert not good and not pushed and "nicht wie erwartet" in text, text
ok("falsches Image oder gestörte Registry: nichts wird veröffentlicht")

with open(ROOT + "/app/config.py", encoding="utf-8") as f:
    now = re.search(r'^VERSION = "(\d+)\.\d+\.\d+"$', f.read(), re.M)
with open(ROOT + "/truenas.yaml", encoding="utf-8") as f:
    yaml = f.read()
assert now and re.findall(r"^ +image: (\S+)$", yaml, re.M) == [f"{IMAGE}:{now[1]}"] * 2, yaml
assert re.findall(r"^ +pull_policy: (\w+)", yaml, re.M) == ["always"] * 2, yaml
ok("truenas.yaml folgt bei beiden Diensten dem Haupt-Tag der Version")
print("Alle Veröffentlichungstests bestanden.")
