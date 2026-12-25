#!/usr/bin/env bash
# Veröffentlicht genau das geprüfte Image. Eine Versionsnummer wird nie ein zweites Mal vergeben.
set -euo pipefail
: "${IMAGE:?}" "${TOKEN:?}" "${GITHUB_ACTOR:?}"
code() { docker image inspect -f '{{index .Config.Labels "zweitalbum.code"}}' "$1"; }
version=$(sed -n 's/^VERSION = "\([0-9]*\.[0-9]*\.[0-9]*\)"$/\1/p' app/zweitalbum.py)
test -n "$version"
echo "$TOKEN" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
trap 'docker logout ghcr.io' EXIT
tags=("$version-$(date -u +%Y%m%d)" "${version%%.*}" latest)
if answer=$(docker manifest inspect "$IMAGE:$version" 2>&1); then
  docker pull -q "$IMAGE:$version"
  if [ "$(code "$IMAGE:$version")" != "$(code "$IMAGE:geprueft")" ]; then
    echo "::error::Der Code hat sich geändert, die Versionsnummer aber nicht. Bitte VERSION in app/zweitalbum.py erhöhen."; exit 1
  fi
  echo "Version $version gibt es schon. Neu gebaut werden nur die Debian-Pakete darunter."
elif grep -qiE 'manifest unknown|not found|no such manifest' <<< "$answer"; then
  tags=("$version" "${tags[@]}")
else
  echo "::error::Die Registry antwortet nicht wie erwartet: $answer"; exit 1
fi
for tag in "${tags[@]}"; do
  docker tag "$IMAGE:geprueft" "$IMAGE:$tag"
  docker push -q "$IMAGE:$tag"
done
echo "Veröffentlicht: ${tags[*]}" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
docker image inspect -f '{{index .RepoDigests 0}}' "$IMAGE:$version" 2> /dev/null | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}" || true
