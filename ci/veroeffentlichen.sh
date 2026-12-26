#!/usr/bin/env bash
# Veröffentlicht genau das geprüfte Image. Eine Versionsnummer wird nie ein zweites Mal vergeben, auch keine mit Datum.
set -euo pipefail
: "${IMAGE:?}" "${TOKEN:?}" "${GITHUB_ACTOR:?}"
code() { docker image inspect -f '{{index .Config.Labels "zweitalbum.code"}}' "$1"; }
exists() {
  local answer
  if answer=$(docker manifest inspect "$IMAGE:$1" 2>&1); then return 0; fi
  if grep -qiE 'manifest unknown|not found|no such manifest' <<< "$answer"; then return 1; fi
  echo "::error::Die Registry antwortet nicht wie erwartet: $answer"; exit 1
}
version=$(sed -n 's/^VERSION = "\([0-9]*\.[0-9]*\.[0-9]*\)"$/\1/p' app/config.py)
test -n "$version"
echo "$TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
trap 'docker logout ghcr.io' EXIT
dated="$version-$(date -u +%Y%m%d)"
if exists "$dated"; then dated="$version-$(date -u +%Y%m%d%H%M)"; fi  # zweiter Lauf am selben Tag
tags=("$dated" "${version%%.*}" latest)
if exists "$version"; then
  docker pull -q "$IMAGE:$version"
  if [ "$(code "$IMAGE:$version")" != "$(code "$IMAGE:geprueft")" ]; then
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
  echo "Für truenas.yaml: \`$IMAGE:$dated@${digest#*@}\`"
} | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
