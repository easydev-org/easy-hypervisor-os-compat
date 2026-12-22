#!/bin/sh
# pull-artifact.sh <registry> <repository> <tag> <dest> [attempts]
# Resumable single-layer OCI artifact download (Range/`curl -C -`). Mirrors the helper used by
# easyvm-windows/macos; skips a dest that already matches the manifest size.
set -eu
registry=${1:?registry}
repo=${2:?repository}
tag=${3:?tag}
dest=${4:?dest}
attempts=${5:-8}
[ -n "${GITHUB_TOKEN:-}" ] || { echo "::error::GITHUB_TOKEN is empty" >&2; exit 1; }
part="$dest.part"
mkdir -p "$(dirname "$dest")"
token=$(curl -fsS --retry 3 --max-time 120 \
    "https://$registry/token?scope=repository:$repo:pull&service=$registry" \
    -u "x:$GITHUB_TOKEN" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
[ -n "$token" ] || { echo "::error::no registry token for $repo" >&2; exit 1; }
manifest=$(curl -fsS --retry 3 --max-time 120 \
    -H "Authorization: Bearer $token" \
    -H "Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json" \
    "https://$registry/v2/$repo/manifests/$tag") || { echo "::error::no $tag in $repo" >&2; exit 1; }
digest=$(printf '%s' "$manifest" | sed -n 's/.*"digest":[[:space:]]*"\(sha256:[a-f0-9]*\)".*/\1/p' | head -1)
size=$(printf '%s' "$manifest" | sed -n 's/.*"size":[[:space:]]*\([0-9]*\).*/\1/p' | head -1)
[ -n "$digest" ] && [ -n "$size" ] || { echo "::error::manifest for $tag has no digest/size" >&2; exit 1; }
if [ -f "$dest" ] && [ "$(stat -c %s "$dest")" = "$size" ]; then exit 0; fi
rm -f "$dest"
url="https://$registry/v2/$repo/blobs/$digest"
attempt=0
while [ "$attempt" -lt "$attempts" ]; do
    attempt=$((attempt + 1))
    have=0; [ -f "$part" ] && have=$(stat -c %s "$part")
    if [ "$have" = "$size" ]; then mv "$part" "$dest"; exit 0; fi
    if [ "$have" -gt "$size" ]; then rm -f "$part"; have=0; fi
    if curl -fL --retry 2 --retry-delay 5 -H "Authorization: Bearer $token" -C - -o "$part" "$url"; then
        got=$(stat -c %s "$part" 2>/dev/null || echo 0)
        if [ "$got" = "$size" ]; then mv "$part" "$dest"; exit 0; fi
    fi
    sleep 3
done
echo "::error::could not pull $repo:$tag after $attempts attempts" >&2
exit 1
