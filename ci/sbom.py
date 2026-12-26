"""Schreibt beim Bauen des Images die Stückliste (SBOM, CycloneDX): alle enthaltenen Debian-Pakete mit genauer Version."""
import json
import re
import subprocess
import sys

with open("/app/config.py", encoding="utf-8") as f:
    found = re.search(r'^VERSION = "(.+?)"', f.read(), re.M)
if not found:
    sys.exit("In app/config.py fehlt VERSION.")
listed = subprocess.run(["dpkg-query", "-W", "-f", "${Package}\t${Version}\t${Architecture}\t${source:Package}\n"],
                        check=True, capture_output=True, text=True).stdout
packages = [line.split("\t") for line in listed.splitlines()]
json.dump({"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
           "metadata": {"component": {"type": "application", "name": "zweitalbum", "version": found[1]}},
           "components": [{"type": "library", "name": name, "version": v,
                           "purl": f"pkg:deb/debian/{name}@{v.replace('+', '%2B').replace(':', '%3A')}?arch={arch}&distro=debian-13",
                           "properties": [{"name": "debian:source", "value": source}]} for name, v, arch, source in packages]},
          sys.stdout, indent=1)
