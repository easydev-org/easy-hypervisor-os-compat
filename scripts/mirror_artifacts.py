#!/usr/bin/env python3
"""mirror_artifacts.py — copy the OS artifacts this repository's smoke matrix uses from the
upstream `easydev-org/easyvm-*` / `easy-vm-filemod` GHCR packages into
`ghcr.io/easydev-org/easy-hypervisor-os-compat` WITHOUT downloading the blobs.

Registry-to-registry cross-repository mount (`POST /v2/<to>/blobs/uploads/?mount=<digest>&from=<from>`)
makes GHCR link the already-stored layer; only a manifest (and, if ever needed, a blob) is written.
The source package must be public (all easyvm-* packages are) and the token needs `write:packages`
on the destination.

Usage:
  GITHUB_TOKEN=... python3 scripts/mirror_artifacts.py [--dry-run] [--only linux/ubuntu ...]
  GITHUB_TOKEN=... python3 scripts/mirror_artifacts.py --apply-manifests

For every ref in systems/*/*/system.toml:
  1. read the source manifest (digest/size/title of its single layer),
  2. mount that blob into the destination repository (201 = mounted, otherwise upload via
     blob URL copy),
  3. PUT a manifest under the same tag, with the title annotation preserved,
  4. read the destination manifest back and verify digest+size.

Writes `asset-mirror/<tag>.manifest.json` so `--apply-manifests` can push later without re-reading
sources, and `assets.lock.json` recording every {tag: digest, size, title}.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import pathlib
import sys
import time

REGISTRY = "ghcr.io"
OWNER = "easydev-org"
DEST_REPO = f"{OWNER}/easy-hypervisor-os-compat"
EMPTY_CONFIG = "sha256:44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
LAYER_MEDIA = "application/vnd.oci.image.layer.v1.tar"
ROOT = pathlib.Path(__file__).resolve().parent.parent


def token(repo: str, scope: str) -> str:
    cred = base64.b64encode(("x:" + os.environ["GITHUB_TOKEN"]).encode()).decode()
    conn = http.client.HTTPSConnection(REGISTRY, timeout=120)
    conn.request("GET", f"/token?scope=repository:{repo}:{scope}&service={REGISTRY}",
                 headers={"Authorization": "Basic " + cred})
    body = json.loads(conn.getresponse().read())
    conn.close()
    return body["token"]


def get_manifest(repo: str, tag: str, tok: str) -> dict:
    conn = http.client.HTTPSConnection(REGISTRY, timeout=120)
    conn.request("GET", f"/v2/{repo}/manifests/{tag}", headers={
        "Authorization": "Bearer " + tok,
        "Accept": "application/vnd.oci.image.manifest.v1+json,application/vnd.oci.image.index.v1+json"})
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    if r.status != 200:
        raise RuntimeError(f"{repo}:{tag} -> {r.status}: {raw[:200]!r}")
    return json.loads(raw)


def mount_or_copy(src_repo: str, digest: str, tok: str) -> None:
    conn = http.client.HTTPSConnection(REGISTRY, timeout=600)
    conn.request("POST", f"/v2/{DEST_REPO}/blobs/uploads/?mount={digest}&from={src_repo}",
                 headers={"Authorization": "Bearer " + tok, "Content-Length": "0"})
    r = conn.getresponse()
    r.read()
    conn.close()
    if r.status == 201:
        return
    # Fall back to a direct blob copy (stream through this process, no disk).
    src_tok = token(src_repo, "pull")
    conn = http.client.HTTPSConnection(REGISTRY, timeout=3600)
    conn.request("POST", f"/v2/{DEST_REPO}/blobs/uploads/",
                 headers={"Authorization": "Bearer " + tok, "Content-Length": "0"})
    r = conn.getresponse()
    r.read()
    loc = r.getheader("Location")
    conn.close()
    sep = "&" if "?" in loc else "?"
    conn = http.client.HTTPSConnection(REGISTRY, timeout=3600)
    conn.request("GET", f"/v2/{src_repo}/blobs/{digest}",
                 headers={"Authorization": "Bearer " + src_tok})
    r = conn.getresponse()
    if r.status != 200:
        raise RuntimeError(f"copy blob {src_repo}@{digest} -> {r.status}")
    data = r.read()
    conn.close()
    conn = http.client.HTTPSConnection(REGISTRY, timeout=3600)
    conn.request("PUT", loc + sep + "digest=" + digest, body=data, headers={
        "Authorization": "Bearer " + tok,
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(data))})
    r = conn.getresponse()
    r.read()
    conn.close()
    if r.status // 100 != 2:
        raise RuntimeError(f"blob upload {digest} -> {r.status}")


def put_manifest(tag: str, manifest: dict, tok: str) -> None:
    body = json.dumps(manifest, separators=(",", ":")).encode()
    conn = http.client.HTTPSConnection(REGISTRY, timeout=120)
    conn.request("PUT", f"/v2/{DEST_REPO}/manifests/{tag}", body=body, headers={
        "Authorization": "Bearer " + tok,
        "Content-Type": "application/vnd.oci.image.manifest.v1+json",
        "Content-Length": str(len(body))})
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    if r.status // 100 != 2:
        raise RuntimeError(f"put manifest {tag} -> {r.status}: {raw[:300]}")


def refs() -> list[tuple[str, str, str]]:
    sys.path.insert(0, str(ROOT / "scripts"))
    import tomllib
    out = []
    for p in sorted((ROOT / "systems").rglob("system.toml")):
        d = tomllib.loads(p.read_text())
        if "artifact" in d:
            out.append((str(p.parent.relative_to(ROOT / "systems")), "artifact", d["artifact"]["ghcr"]))
        for e in d.get("extra", []):
            out.append((str(p.parent.relative_to(ROOT / "systems")), e.get("key", "extra"), e["ghcr"]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", nargs="*", default=[])
    args = ap.parse_args()
    if not os.environ.get("GITHUB_TOKEN"):
        sys.exit("GITHUB_TOKEN is empty")
    todo = refs()
    if args.only:
        todo = [r for r in todo if any(r[0].startswith(o) for o in args.only)]
    dst_tok = token(DEST_REPO, "pull,push")
    src_tokens: dict[str, str] = {}
    lock_path = ROOT / "assets.lock.json"
    lock = json.loads(lock_path.read_text()) if lock_path.exists() else {}
    out_dir = ROOT / "asset-mirror"
    out_dir.mkdir(exist_ok=True)
    seen = {}
    ok = 0
    for sid, key, ref in todo:
        repo, tag = ref.rsplit(":", 1)
        repo = repo.removeprefix("ghcr.io/")
        if tag in seen:
            print(f"skip duplicate tag {tag} ({sid})")
            continue
        seen[tag] = ref
        if repo not in src_tokens:
            src_tokens[repo] = token(repo, "pull")
        try:
            src = get_manifest(repo, tag, src_tokens[repo])
        except Exception as e:  # noqa: BLE001
            print(f"FAIL source {ref}: {e}")
            continue
        layers = src.get("layers") or []
        if not layers:
            print(f"FAIL source {ref}: no layers")
            continue
        layer = layers[0]
        digest = layer["digest"]
        size = layer["size"]
        title = (layer.get("annotations") or {}).get("org.opencontainers.image.title") or tag
        entry = {"source": ref, "tag": tag, "digest": digest, "size": size, "title": title}
        # A tag that already points at the same digest in the destination is finished.
        try:
            cur = get_manifest(DEST_REPO, tag, dst_tok)
            cl = (cur.get("layers") or [{}])
            if cl and cl[0].get("digest") == digest and str(cl[0].get("size")) == str(size):
                print(f"ok {tag} (already mirrored)")
                lock[tag] = entry
                ok += 1
                continue
        except Exception:  # noqa: BLE001
            pass
        if args.dry_run:
            print(f"would mirror {tag} <- {repo} ({digest}, {size} bytes)")
            lock[tag] = entry
            continue
        try:
            mount_or_copy(repo, digest, dst_tok)
            manifest = {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": {"mediaType": "application/vnd.oci.empty.v1+json",
                           "digest": EMPTY_CONFIG, "size": 2, "data": "e30="},
                "layers": [{"mediaType": layer.get("mediaType", LAYER_MEDIA),
                            "digest": digest, "size": size,
                            "annotations": {"org.opencontainers.image.title": title}}],
            }
            put_manifest(tag, manifest, dst_tok)
            back = get_manifest(DEST_REPO, tag, dst_tok)
            bl = back["layers"][0]
            assert bl["digest"] == digest and str(bl["size"]) == str(size), "manifest readback mismatch"
            lock[tag] = entry
            print(f"mirrored {tag} <- {repo} ({size} bytes)")
            ok += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL mirror {tag}: {e}")
        time.sleep(0.1)
    if not args.dry_run:
        lock_path.write_text(json.dumps(lock, indent=1, sort_keys=True) + "\n")
    print(f"done: {ok}/{len(todo)}")
    return 0 if ok == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
