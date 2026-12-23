#!/usr/bin/env python3
"""push_artifact.py <file> <repository> <tag> [title]

Publish one local file to GHCR as a single-layer OCI artifact (the same shape `pull-artifact.sh`
and `run_one.py` read: one layer whose blob is the file, title in its annotation).

Repository is `easydev-org/easy-hypervisor-os-compat` by default. Needs GITHUB_TOKEN with
`write:packages`. Re-pushing an identical digest is skipped when the tag already points at it.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import sys

REGISTRY = "ghcr.io"
EMPTY_CONFIG = "sha256:44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
LAYER_MEDIA = "application/vnd.oci.image.layer.v1.tar"
CHUNK = 4 << 20


def digest_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for piece in iter(lambda: f.read(1 << 20), b""):
            h.update(piece)
    return "sha256:" + h.hexdigest()


def _token(repo: str, scope: str) -> str:
    cred = base64.b64encode(("x:" + os.environ["GITHUB_TOKEN"]).encode()).decode()
    conn = http.client.HTTPSConnection(REGISTRY, timeout=120)
    conn.request("GET", "/token?scope=repository:%s:%s&service=%s" % (repo, scope, REGISTRY),
                 headers={"Authorization": "Basic " + cred})
    body = json.loads(conn.getresponse().read())
    conn.close()
    return body["token"]


def _manifest_digest(repo: str, tag: str, token: str) -> tuple[str, str] | None:
    conn = http.client.HTTPSConnection(REGISTRY, timeout=60)
    conn.request("GET", "/v2/%s/manifests/%s" % (repo, tag), headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.oci.image.manifest.v1+json"})
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    if r.status != 200:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    layers = doc.get("layers") or []
    if not layers:
        return None
    return layers[0].get("digest", ""), str(layers[0].get("size", 0))


def _blob_exists(repo: str, digest: str, token: str) -> bool:
    conn = http.client.HTTPSConnection(REGISTRY, timeout=60)
    conn.request("HEAD", "/v2/%s/blobs/%s" % (repo, digest),
                 headers={"Authorization": "Bearer " + token})
    r = conn.getresponse()
    r.read()
    conn.close()
    return r.status == 200


def _upload(repo: str, path: str, digest: str, size: int, token: str) -> None:
    if _blob_exists(repo, digest, token):
        print("  blob already present", digest)
        return
    conn = http.client.HTTPSConnection(REGISTRY, timeout=3600)
    conn.request("POST", "/v2/%s/blobs/uploads/" % repo,
                 headers={"Authorization": "Bearer " + token, "Content-Length": "0"})
    r = conn.getresponse()
    r.read()
    if r.status not in (201, 202):
        sys.exit("starting the upload answered %d" % r.status)
    location = r.getheader("Location")
    conn.close()
    sep = "&" if "?" in location else "?"
    conn = http.client.HTTPSConnection(REGISTRY, timeout=3600)
    conn.putrequest("PUT", location + sep + "digest=" + digest)
    conn.putheader("Authorization", "Bearer " + token)
    conn.putheader("Content-Type", "application/octet-stream")
    conn.putheader("Content-Length", str(size))
    conn.endheaders()
    sent = 0
    with open(path, "rb") as f:
        while True:
            piece = f.read(CHUNK)
            if not piece:
                break
            conn.send(piece)
            sent += len(piece)
            if sent % (128 << 20) < CHUNK:
                print("  %d of %d bytes" % (sent, size), flush=True)
    r = conn.getresponse()
    body = r.read()
    conn.close()
    if r.status // 100 != 2:
        sys.exit("uploading the blob answered %d: %s" % (r.status, body[:200]))


def _put_manifest(repo: str, tag: str, manifest: bytes, token: str) -> None:
    conn = http.client.HTTPSConnection(REGISTRY, timeout=120)
    conn.request("PUT", "/v2/%s/manifests/%s" % (repo, tag), body=manifest, headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "application/vnd.oci.image.manifest.v1+json",
        "Content-Length": str(len(manifest))})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    if r.status // 100 != 2:
        sys.exit("putting the manifest answered %d: %s" % (r.status, body[:400]))


def main() -> None:
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    path, repo, tag = sys.argv[1], sys.argv[2], sys.argv[3]
    title = sys.argv[4] if len(sys.argv) > 4 else os.path.basename(path)
    if not os.environ.get("GITHUB_TOKEN"):
        sys.exit("GITHUB_TOKEN is empty")
    size = os.path.getsize(path)
    digest = digest_of(path)
    token = _token(repo, "pull,push")
    existing = _manifest_digest(repo, tag, token)
    if existing == (digest, str(size)):
        print("%s:%s already at %s (%d bytes)" % (repo, tag, digest, size))
        return
    print("%s -> %s:%s (%d bytes, %s)" % (path, repo, tag, size, digest), flush=True)
    _upload(repo, path, digest, size, token)
    manifest = json.dumps({
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {"mediaType": "application/vnd.oci.empty.v1+json",
                   "digest": EMPTY_CONFIG, "size": 2, "data": "e30="},
        "layers": [{"mediaType": LAYER_MEDIA, "digest": digest, "size": size,
                    "annotations": {"org.opencontainers.image.title": title}}],
    }, separators=(",", ":")).encode()
    _put_manifest(repo, tag, manifest, token)
    print("pushed %s:%s" % (repo, tag))


if __name__ == "__main__":
    main()
