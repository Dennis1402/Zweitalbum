#!/usr/bin/env bash
# Baut das Image und prüft es. Bricht beim ersten Fehler ab, dann wird nichts veröffentlicht.
set -euo pipefail
: "${IMAGE:?}"
echo "::group::Keine Zugangsdaten im Repository"
secrets='GOCSPX-[A-Za-z0-9_-]{10}|ya29\.[A-Za-z0-9_-]{20}|1//0[A-Za-z0-9_-]{20}|gh[pousr]_[A-Za-z0-9]{30}|github_pat_[A-Za-z0-9_]{20}'
secrets+='|AIza[A-Za-z0-9_-]{30}|[0-9]{9,}-[a-z0-9]{32}\.apps\.googleusercontent\.com|BEGIN [A-Z ]*PRIVATE KEY'
if git log -p --all | grep -qE "^\+.*($secrets)"; then
  echo "::error::Im Verlauf stehen Zugangsdaten. Sofort bei Google oder GitHub sperren, Löschen genügt nicht."; exit 1
fi
if git log --all --name-only --format= | grep -E '(^|/)(client_secret|credentials).*\.json$|\.sql\.gz$|state.*\.db'; then
  echo "::error::Diese Dateien gehören nicht ins Repository."; exit 1
fi

echo "::endgroup::"; echo "::group::Python auf Sicherheitsfehler prüfen"
# B104: Im Container muss die Seite auf allen Adressen lauschen. B608: Die SQL-Bausteine sind feste Texte aus dem Code.
docker pull -q debian:trixie-slim
docker run --rm -v "$PWD/app:/app:ro" debian:trixie-slim sh -c \
  'apt-get -qq update && apt-get -qq install -y --no-install-recommends bandit > /dev/null 2>&1 && bandit -q -r /app -ll -s B104,B608'

echo "::endgroup::"; echo "::group::Image bauen"
docker build -t "$IMAGE:geprueft" \
  --label "org.opencontainers.image.revision=$(git rev-parse HEAD)" \
  --label "org.opencontainers.image.base.digest=$(docker image inspect -f '{{index .RepoDigests 0}}' debian:trixie-slim)" \
  --label "zweitalbum.code=$(cat app/* | sha256sum | cut -d' ' -f1)" .
docker run --rm --entrypoint python3 "$IMAGE:geprueft" -I -c \
  'import json; x = json.load(open("/usr/share/zweitalbum.cdx.json")); print(len(x["components"]), "Pakete in der Stückliste")'

echo "::endgroup::"; echo "::group::Bekannte Schwachstellen in den Debian-Paketen"
known() { docker run --rm --entrypoint sh "$IMAGE:geprueft" -c \
  'apt-get -qq update && apt-get -qq install -y --no-install-recommends debsecan > /dev/null 2>&1 && debsecan --suite trixie '"$*"; }
if ! open=$(known --only-fixed --format packages); then
  echo "::warning::Der Abgleich mit der Schwachstellenliste von Debian war nicht möglich."
elif [ -n "$open" ]; then
  echo "::warning::Für diese Pakete gibt es Updates, die noch nicht im Image sind: $(tr '\n' ' ' <<< "$open")"
else
  echo "Alle von Debian behobenen Schwachstellen sind im Image behoben."
fi

for test in "test_app.py" "test_backup.py" "test_security.py" "measure.py 10000 100000"; do
  echo "::endgroup::"; echo "::group::$test (im Image, ohne Internet)"
  # shellcheck disable=SC2086
  docker run --rm --network none --memory 1g --entrypoint python3 -e APP=/app/zweitalbum.py \
    -v "$PWD/tests:/tests:ro" -v "$PWD/tools:/tools:ro" "$IMAGE:geprueft" -B /tests/$test
done

echo "::endgroup::"; echo "::group::truenas.yaml starten"
sudo mkdir -p /mnt/pool
sudo mount -t tmpfs tmpfs /mnt/pool
sudo mkdir -p /mnt/pool/immich/{upload,library,thumbs,backups}
sudo chown -R 568:568 /mnt/pool/immich
sudo chmod 700 /mnt/pool/immich
docker tag "$IMAGE:geprueft" "$IMAGE:1"
trap 'docker compose -f truenas.yaml logs --no-color; docker compose -f truenas.yaml down -v' EXIT
docker compose -f truenas.yaml up -d --wait --pull never
jar=$(mktemp)
key=$(curl -fsS -c "$jar" -H "X-App: 1" http://127.0.0.1:30490/api/status | python3 -c 'import json,sys; print(json.load(sys.stdin)["key"])')
curl -fsS -b "$jar" -H "X-App: 1" -H "X-Key: $key" http://127.0.0.1:30490/api/folders | grep '"/mnt/pool/immich"'
app() { docker compose -f truenas.yaml exec -T zweitalbum "$@"; }
app touch /data/test
for place in /host/test /host/pool/test /host/pool/immich/test /app/test /etc/test; do
  if app touch "$place" 2> /dev/null; then echo "::error::$place ist beschreibbar"; exit 1; fi
done
docker compose -f truenas.yaml restart
docker compose -f truenas.yaml up -d --wait --pull never
google-chrome --headless=new --no-sandbox --virtual-time-budget=8000 --dump-dom http://127.0.0.1:30490/ > page.html
grep -o '<form id="setup"[^>]*>' page.html | tee /dev/stderr | grep -qv hidden
echo "::endgroup::"
