#!/usr/bin/env bash
# Veröffentlicht genau das geprüfte Image. Eine Versionsnummer wird nie ein zweites Mal vergeben, auch keine mit Datum.
# Bewegt werden nur der Haupt-Tag der eigenen Version, zum Beispiel :2, und latest. :1 bleibt für immer auf Version 1 stehen.
set -euo pipefail
: "${IMAGE:?}" "${TOKEN:?}" "${GITHUB_ACTOR:?}"
label() { docker image inspect -f "{{index .Config.Labels \"$2\"}}" "$IMAGE:$1"; }
exists() {
  local answer
  if answer=$(docker manifest inspect "$IMAGE:$1" 2>&1); then return 0; fi
  if grep -qiE 'manifest unknown|not found|no such manifest' <<< "$answer"; then return 1; fi
  echo "::error::Die Registry antwortet nicht wie erwartet: $answer"; exit 1
}
version=$(sed -n 's/^VERSION = "\([0-9]*\.[0-9]*\.[0-9]*\)"$/\1/p' app/config.py)
major=${version%%.*}
if [ -z "$version" ] || [ "$major" -lt 2 ]; then
  echo "::error::VERSION in app/config.py ist '$version'. Von hier erscheint nur Version 2 oder neuer, :1 wird nie überschrieben."; exit 1
fi
if [ "$(label geprueft org.opencontainers.image.version)" != "$version" ]; then
  echo "::error::Das geprüfte Image ist nicht Version $version. Bitte ci/pruefen.sh neu ausführen."; exit 1
fi
echo "$TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
trap 'docker logout ghcr.io' EXIT
dated="$version-$(date -u +%Y%m%d)"
if exists "$dated"; then dated="$version-$(date -u +%Y%m%d%H%M)"; fi  # zweiter Lauf am selben Tag
if exists "$dated"; then echo "::error::$dated gibt es schon. Bitte in einer Minute noch einmal starten."; exit 1; fi
# Ein alter Lauf, der noch einmal gestartet wird, darf :2 und latest nicht zurückdrehen: Alle Apps mit :2 bekämen den alten Stand
for tag in "$major" latest; do  # beide, falls ein Lauf zwischen den beiden Tags abgebrochen ist
  if exists "$tag"; then
    docker pull -q "$IMAGE:$tag"
    current=$(label "$tag" org.opencontainers.image.version)  # leer bei Version 1
    if [ "$(printf '%s\n' "$current" "$version" | sort -V | tail -1)" != "$version" ]; then
      echo "::error::Unter :$tag ist schon die neuere Version $current veröffentlicht. $version wird nicht darübergelegt."; exit 1
    fi
  fi
done
tags=("$dated" "$major" latest)
if exists "$version"; then
  docker pull -q "$IMAGE:$version"
  if [ "$(label "$version" zweitalbum.code)" != "$(label geprueft zweitalbum.code)" ]; then
    echo "::error::Der Code hat sich geändert, die Versionsnummer aber nicht. Bitte VERSION in app/config.py erhöhen."; exit 1
  fi
  echo "Version $version gibt es schon. Neu gebaut werden nur die Debian-Pakete darunter."
else
  tags=("$version" "${tags[@]}")
fi
for tag in "${tags[@]}"; do
  docker tag "$IMAGE:geprueft" "$IMAGE:$tag"
  docker push -q "$IMAGE:$tag"
done
digest=$(docker image inspect -f '{{index .RepoDigests 0}}' "$IMAGE:geprueft")
{
  echo "Veröffentlicht: ${tags[*]}"
  echo
  echo "Wer den Stand in truenas.yaml festlegen will: \`$IMAGE:$dated@${digest#*@}\`"
} | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
