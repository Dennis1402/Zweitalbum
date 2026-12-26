#!/usr/bin/env bash
# Baut das Image und prüft es. Bricht beim ersten Fehler ab, dann wird nichts veröffentlicht.
set -euo pipefail
: "${IMAGE:?}"
echo "::group::Keine Zugangsdaten im Repository"
secrets='GOCSPX-[A-Za-z0-9_-]{10}|ya29\.[A-Za-z0-9_-]{20}|1//0[A-Za-z0-9_-]{20}|gh[pousr]_[A-Za-z0-9]{30}|github_pat_[A-Za-z0-9_]{20}'
secrets+='|AIza[A-Za-z0-9_-]{30}|[0-9]{9,}-[a-z0-9]{32}\.apps\.googleusercontent\.com|BEGIN [A-Z ]*PRIVATE KEY'
# -c statt -q: grep liest bis zum Ende, sonst bricht git ab und pipefail macht aus dem Treffer ein „nichts gefunden“
if git log -p --all | grep -cE "^\+.*($secrets)" > /dev/null; then
  echo "::error::Im Verlauf stehen Zugangsdaten. Sofort bei Google oder GitHub sperren, Löschen genügt nicht."; exit 1
fi
if git log --all --name-only --format= | grep -E '(^|/)(client_secret|credentials).*\.json$|\.sql\.gz$|state.*\.db'; then
  echo "::error::Diese Dateien gehören nicht ins Repository."; exit 1
fi

version=$(sed -n 's/^VERSION = "\([0-9]*\.[0-9]*\.[0-9]*\)"$/\1/p' app/config.py)
base=$(sed -n 's/^FROM \(debian:[^ ]*@sha256:[0-9a-f]\{64\}\)$/\1/p' Dockerfile)
if [ -z "$version" ] || [ -z "$base" ]; then
  echo "::error::In app/config.py fehlt VERSION oder im Dockerfile der Digest des Grundimages."; exit 1
fi
# Beide Dienste nennen dieselbe feste Version: 2.0.0, 2.0.0-20261228 oder eine davon mit Digest
pinned=$(sed -n "s|^ *image: *$IMAGE:||p" truenas.yaml)
if [ "$(wc -l <<< "$pinned")" != 2 ] || [ "$(sort -u <<< "$pinned" | wc -l)" != 1 ] ||
  ! grep -qxE "${version//./\\.}(-[0-9]{8,12})?(@sha256:[0-9a-f]{64})?" <<< "$(head -1 <<< "$pinned")"; then
  echo "::error::truenas.yaml muss in beiden image-Zeilen Version $version nennen."; exit 1
fi

echo "::endgroup::"; echo "::group::Python auf Sicherheitsfehler und Typen prüfen"
# B104: Im Container muss die Seite auf allen Adressen lauschen. B608: Die SQL-Bausteine sind feste Texte aus dem Code.
docker pull -q "$base"
docker run --rm -v "$PWD:/code:ro" -w /code "$base" sh -c \
  'apt-get -qq update && apt-get -qq install -y --no-install-recommends bandit mypy > /dev/null 2>&1 &&
   bandit -r app -ll -s B104,B608 && mypy --cache-dir=/dev/null'

echo "::endgroup::"; echo "::group::Image bauen"
# --no-cache: Der Digest des Grundimages bleibt lange gleich, apt soll trotzdem immer die neuesten Pakete holen
docker build --no-cache -t "$IMAGE:geprueft" \
  --label "org.opencontainers.image.revision=$(git rev-parse HEAD)" \
  --label "org.opencontainers.image.base.digest=debian@${base#*@}" \
  --label "zweitalbum.code=$(cat app/* | sha256sum | cut -d' ' -f1)" .
docker run --rm --entrypoint python3 "$IMAGE:geprueft" -I -c \
  'import json; x = json.load(open("/usr/share/zweitalbum.cdx.json")); print(len(x["components"]), "Pakete in der Stückliste")'

echo "::endgroup::"; echo "::group::Bekannte Schwachstellen in den Debian-Paketen"
# Debian bewertet fast keine Schwachstelle, "high" kommt bei behobenen praktisch nicht vor. Deshalb zählt alles, was Debian
# nicht ausdrücklich als "low" oder "medium" einstuft, als möglicherweise hoch oder kritisch und verhindert das Veröffentlichen.
known() { docker run --rm --user 0 --entrypoint sh "$IMAGE:geprueft" -c \
  'apt-get -qq update && apt-get -qq install -y --no-install-recommends debsecan > /dev/null 2>&1 &&
   debsecan --suite trixie --only-fixed --format summary'; }
compared=
for wait in 0 20 60; do
  sleep "$wait"
  if open=$(known); then compared=1; break; fi
done
if [ -z "$compared" ]; then
  message="Der Abgleich mit der Schwachstellenliste von Debian war nicht möglich."
  if [ -n "${CI:-}" ]; then echo "::error::$message Ohne ihn wird nichts veröffentlicht."; exit 1; fi
  echo "::warning::$message"  # auf dem eigenen Rechner, zum Beispiel ohne Internet, geht es weiter
elif severe=$(grep -vE '(low|medium) urgency' <<< "$open" | grep .); then
  echo "$severe"
  echo "::error::Für diese Schwachstellen gibt es Updates, die nicht im Image sind."; exit 1
elif [ -n "$open" ]; then
  echo "$open"
  echo "::warning::Für diese weniger schweren Schwachstellen gibt es Updates, die noch nicht im Image sind."
else
  echo "Alle von Debian behobenen Schwachstellen sind im Image behoben."
fi

for test in "test_units.py" "test_app.py" "test_backup.py" "test_security.py" "measure.py 10000 100000"; do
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
# Dieselbe Datei, nur mit dem eben gebauten Image statt der veröffentlichten Version
file=$(mktemp --suffix=.yaml)
sed "s|image: $IMAGE:.*|image: $IMAGE:geprueft|" truenas.yaml > "$file"
compose() { docker compose -p zweitalbum -f "$file" "$@"; }
trap 'compose logs --no-color; compose down -v' EXIT
# App-Speicher wie von Version 1, die noch als Root lief
compose create --pull never
docker run --rm --user 0 --entrypoint sh -v zweitalbum_data:/data "$IMAGE:geprueft" -c \
  'chown 0:0 /data && chmod 755 /data && touch /data/alt && chmod 600 /data/alt'
compose up -d --wait --pull never
code() { compose logs --no-color zweitalbum | sed -n 's/.*Einrichtungscode: \([A-Z0-9-]*\) .*/\1/p' | tail -1; }
for path in status folders; do
  test "$(curl -s -o /dev/null -w '%{http_code}' -H "X-App: 1" "http://127.0.0.1:30490/api/$path")" = 401
done
jar=$(mktemp)
key=$(curl -fsS -c "$jar" -H "X-App: 1" -d "{\"code\": \"$(code)\"}" http://127.0.0.1:30490/api/code | python3 -c 'import json,sys; print(json.load(sys.stdin)["key"])')
curl -fsS -b "$jar" -H "X-App: 1" -H "X-Key: $key" http://127.0.0.1:30490/api/folders | grep '"/mnt/pool/immich"'
app() { compose exec -T zweitalbum "$@"; }
test "$(app id -u):$(app id -g)" = 568:568
app grep -q '^CapEff:[[:space:]]*0*$' /proc/1/status  # keine Sonderrechte
app cat /data/alt
app touch /data/test
for place in /host/test /host/pool/test /host/pool/immich/test /app/test /etc/test; do
  if app touch "$place" 2> /dev/null; then echo "::error::$place ist beschreibbar"; exit 1; fi
done
compose restart
compose up -d --wait --pull never
google-chrome --headless=new --no-sandbox --virtual-time-budget=8000 --dump-dom http://127.0.0.1:30490/ > page.html
grep -o '<form id="first"[^>]*>' page.html | tee /dev/stderr | grep -cv hidden > /dev/null
echo "::endgroup::"
