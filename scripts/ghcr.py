#!/usr/bin/env python3
"""ghcr.py — tiny stdlib GHCR helper used by the bake/ISO workflows.

  ghcr.py push <file> <tag> <title>   publish one file as a single-layer OCI artifact
  ghcr.py exists <tag>                exit 0 if the tag exists in this repo
  ghcr.py digest <tag>                print the layer digest of the tag
  ghcr.py pull <tag> <dest>           resumable download of the layer blob to dest

Repository: easydev-org/easy-hypervisor-os-compat (override with GHCR_REPO).
Token: GITHUB_TOKEN.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import pathlib
import sys
import urllib.request

REGISTRY = "ghcr.io"
REPO = os.environ.get("GHCR_REPO", "easydev-org/easy-hypervisor-os-compat")
EMPTY_CONFIG = "sha256:44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
LAYER_MEDIA = "application/vnd.oci.image.layer.v1.tar"


def _token(scope: str) -> str:
    cred = base64.b64encode(("x:" + os.environ["GITHUB_TOKEN"]).encode()).decode()
    conn = http.client.HTTPSConnection(REGISTRY, timeout=120)
    conn.request("GET", f"/token?scope=repository:{REPO}:{scope}&service={REGISTRY}",
                 headers={"Authorization": "Basic " + cred})
    body = json.loads(conn.getresponse().read())
    conn.close()
    return body["token"]


def _manifest(tag: str, tok: str) -> dict | None:
    conn = http.client.HTTPSConnection(REGISTRY, timeout=60)
    conn.request("GET", f"/v2/{REPO}/manifests/{tag}", headers={
        "Authorization": "Bearer " + tok,
        "Accept": "application/vnd.oci.image.manifest.v1+json"})
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    if r.status != 200:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def digest_of(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for piece in iter(lambda: f.read(1 << 20), b""):
            h.update(piece)
    return "sha256:" + h.hexdigest()


def push(path: pathlib.Path, tag: str, title: str) -> None:
    tok = _token("pull,push")
    size = path.stat().st_size
    digest = digest_of(path)
    cur = _manifest(tag, tok)
    if cur and cur.get("layers") and cur["layers"][0].get("digest") == digest \
            and str(cur["layers"][0].get("size")) == str(size):
        print(f"{REPO}:{tag} already at {digest} ({size} bytes)")
        return
    # blob exists?
    conn = http.client.HTTPSConnection(REGISTRY, timeout=60)
    conn.request("HEAD", f"/v2/{REPO}/blobs/{digest}", headers={"Authorization": "Bearer " + tok})
    r = conn.getresponse()
    r.read()
    conn.close()
    if r.status != 200:
        loc = None
        for _try in range(3):
            conn = http.client.HTTPSConnection(REGISTRY, timeout=3600)
            conn.request("POST", f"/v2/{REPO}/blobs/uploads/",
                         headers={"Authorization": "Bearer " + tok, "Content-Length": "0"})
            r = conn.getresponse()
            body = r.read()
            loc = r.getheader("Location") or r.getheader("location")
            uuid = r.getheader("docker-upload-uuid")
            status = r.status
            conn.close()
            if status // 100 != 2 or not loc:
                print(f"upload init status={status} loc={loc!r} body={body[:300]!r}", flush=True)
            if not loc and uuid:
                loc = f"/v2/{REPO}/blobs/uploads/{uuid}"
            if loc and status // 100 == 2:
                break
            import time as _t
            _t.sleep(2)
        if not loc:
            sys.exit(f"upload init failed {status}: no Location header")
        sep = "&" if "?" in loc else "?"
        conn = http.client.HTTPSConnection(REGISTRY, timeout=3600)
        conn.putrequest("PUT", loc + sep + "digest=" + digest)
        conn.putheader("Authorization", "Bearer " + tok)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(size))
        conn.endheaders()
        sent = 0
        with open(path, "rb") as f:
            while True:
                piece = f.read(4 << 20)
                if not piece:
                    break
                conn.send(piece)
                sent += len(piece)
                if sent % (128 << 20) < (4 << 20):
                    print(f"  {sent} of {size} bytes", flush=True)
        r = conn.getresponse()
        body = r.read()
        conn.close()
        if r.status // 100 != 2:
            sys.exit(f"upload failed {r.status}: {body[:300]}")
    manifest = json.dumps({
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "annotations": {"org.opencontainers.image.source": f"https://github.com/{REPO}",
                        "org.opencontainers.image.title": title},
        "config": {"mediaType": "application/vnd.oci.empty.v1+json",
                   "digest": EMPTY_CONFIG, "size": 2, "data": "e30="},
        "layers": [{"mediaType": LAYER_MEDIA, "digest": digest, "size": size,
                    "annotations": {"org.opencontainers.image.title": title}}],
    }, separators=(",", ":")).encode()
    conn = http.client.HTTPSConnection(REGISTRY, timeout=120)
    conn.request("PUT", f"/v2/{REPO}/manifests/{tag}", body=manifest, headers={
        "Authorization": "Bearer " + tok,
        "Content-Type": "application/vnd.oci.image.manifest.v1+json",
        "Content-Length": str(len(manifest))})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    if r.status // 100 != 2:
        sys.exit(f"manifest put failed {r.status}: {body[:200]}")
    print(f"pushed {REPO}:{tag} ({size} bytes, {digest})")


def pull(tag: str, dest: pathlib.Path) -> None:
    tok = _token("pull")
    m = _manifest(tag, tok)
    if not m:
        sys.exit(f"{REPO}:{tag} not found")
    layer = m["layers"][0]
    digest, size = layer["digest"], int(layer["size"])
    if dest.exists() and dest.stat().st_size == size:
        print(f"{dest} already complete ({size} bytes)")
        return
    part = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://{REGISTRY}/v2/{REPO}/blobs/{digest}"
    tries = 0
    while tries < 8:
        tries += 1
        have = part.stat().st_size if part.exists() else 0
        if have == size:
            part.replace(dest)
            print(f"pulled {dest} ({size} bytes)")
            return
        if have > size:
            part.unlink()
            have = 0
        req = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + tok, "Range": f"bytes={have}-"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r, open(part, "ab") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
        except Exception as e:  # noqa: BLE001
            print(f"  retry {tries}: {e}", flush=True)
            import time
            time.sleep(3)
    sys.exit(f"pull failed after {tries} attempts")


def main() -> int:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if not os.environ.get("GITHUB_TOKEN"):
        sys.exit("GITHUB_TOKEN is empty")
    if cmd == "push":
        push(pathlib.Path(sys.argv[2]), sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else sys.argv[3])
    elif cmd == "exists":
        tok = _token("pull")
        sys.exit(0 if _manifest(sys.argv[2], tok) else 1)
    elif cmd == "digest":
        tok = _token("pull")
        m = _manifest(sys.argv[2], tok)
        if not m:
            sys.exit(1)
        print(m["layers"][0]["digest"], m["layers"][0]["size"])
    elif cmd == "pull":
        pull(sys.argv[2], pathlib.Path(sys.argv[3]))
    else:
        sys.exit(f"unknown command {cmd}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
