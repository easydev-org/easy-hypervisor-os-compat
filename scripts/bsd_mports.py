#!/usr/bin/env python3
"""bsd_mports.py — offline fetch + unpack of the MidnightBSD `midnightbsd-desktop` mport closure.

MidnightBSD's disc1 ISO ships no X11: its own firstboot installs the `midnightbsd-desktop` mport
(Xorg + mlogind + Xfce) from the project's mports mirror.  This script does the same download
offline on the build host:

  1. fetch the mports index `index.db.zst` (amd64 / 4.0) from index.mport.midnightbsd.org,
  2. compute the transitive dependency closure of `midnightbsd-desktop` (sqlite3),
  3. batch-download every `<pkg>-<version>.mport` (xz tar archives) from the official mirror,
  4. unpack them into a `/usr/local` overlay directory (`--local-dir`, default /work/bake/mb-local)
     that bake/bsd/midnightbsd.py overlays into the baked root tree.

Usage:
    python3 scripts/bsd_mports.py [--mports-dir DIR] [--local-dir DIR] [--root midnightbsd-desktop]
"""
from __future__ import annotations

import argparse
import concurrent.futures
import html
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

BASE = "https://www.midnightbsd.org/ftp/MidnightBSD/mports/packages/amd64/4.0"
INDEX = "https://index.mport.midnightbsd.org/amd64/4.0/index.db.zst"
PROXY = os.environ.get("MORTS_PROXY", "http://mihomo.infra.svc.cluster.local:7890")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def fetch_index(path: pathlib.Path) -> pathlib.Path:
    if path.exists() and path.stat().st_size > 1000:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    zst = path.with_suffix(".zst")
    env = dict(os.environ)
    if PROXY:
        env["https_proxy"] = PROXY
        env["http_proxy"] = PROXY
    subprocess.run(["curl", "-fsSL", "--retry", "4", "-o", str(zst), INDEX], check=True, env=env)
    subprocess.run(["zstd", "-d", "-q", "-f", str(zst), "-o", str(path)], check=True)
    return path


def closure(db: sqlite3.Connection, roots: list[str]) -> list[str]:
    pk = {r[0]: r[1] for r in db.execute("select pkg,version from packages")}
    deps: dict[str, set[str]] = {}
    for p, d in db.execute("select pkg,d_pkg from depends"):
        deps.setdefault(p, set()).add(d)
    seen: set[str] = set()
    st = list(roots)
    while st:
        p = st.pop()
        if p in seen:
            continue
        seen.add(p)
        st.extend(deps.get(p, ()))
    return sorted(f"{p}-{pk[p]}.mport" for p in seen if p in pk)


def download(names: list[str], dest: pathlib.Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if PROXY:
        env["https_proxy"] = PROXY
        env["http_proxy"] = PROXY
    log(f"fetching the mports directory listing")
    lister = subprocess.run(["curl", "-fsSL", "--retry", "4", BASE + "/"],
                            capture_output=True, text=True, env=env).stdout
    avail = set(html.unescape(m.group(1)) for m in re.finditer(r'href="([^"]+\.mport)">', lister))
    missing = [n for n in names if n not in avail]
    if missing:
        log(f"WARNING: {len(missing)} packages not in the mirror listing: {missing[:8]}")
    want = [n for n in names if n in avail]
    cfg = dest / "curl.cfg"
    with open(cfg, "w") as f:
        if PROXY:
            f.write(f'proxy = "{PROXY}"\n')
        f.write("--location\n--fail\n--retry 3\n--retry-delay 2\n--silent\n--show-error\n")
        f.write("--parallel\n--parallel-max 12\n--create-dirs\n")
        for n in want:
            out = dest / n
            if out.exists() and out.stat().st_size > 0:
                continue
            f.write(f'url = "{BASE}/{n}"\noutput = "{out}"\n')
    t0 = time.time()
    subprocess.run(["curl", "-K", str(cfg)], env=env)
    have = list(dest.glob("*.mport"))
    log(f"download done in {time.time() - t0:.0f}s: {len(have)} files, "
        f"{sum(p.stat().st_size for p in have) / 1e6:.1f} MB")


def unpack(mports_dir: pathlib.Path, local_dir: pathlib.Path) -> None:
    local_dir.mkdir(parents=True, exist_ok=True)
    if (local_dir / "usr/local/bin/startxfce4").exists():
        log(f"{local_dir} already populated")
        return

    def one(m: pathlib.Path) -> int:
        r = subprocess.run(["tar", "-xJf", str(m), "-C", str(local_dir)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return 0 if r.returncode == 0 else 1

    files = sorted(mports_dir.glob("*.mport"))
    log(f"unpacking {len(files)} mport archives into {local_dir}")
    bad = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for rc in ex.map(one, files):
            bad += rc
    # +CONTENTS.db is metadata, not part of the overlay
    for p in local_dir.glob("+CONTENTS.db*"):
        p.unlink()
    log(f"unpack done ({bad} failed archives); {local_dir} ready")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mports-dir", default="/work/bake/mb-mports")
    ap.add_argument("--local-dir", default="/work/bake/mb-local")
    ap.add_argument("--root", default="midnightbsd-desktop")
    args = ap.parse_args()
    mports_dir = pathlib.Path(args.mports_dir)
    local_dir = pathlib.Path(args.local_dir)
    if (local_dir / "usr/local/bin/startxfce4").exists() or (local_dir / "bin/startxfce4").exists():
        log(f"{local_dir} already populated; nothing to do")
        return 0
    idx = fetch_index(pathlib.Path("/tmp/mp-index/index.db"))
    db = sqlite3.connect(str(idx))
    names = closure(db, args.root.split(","))
    log(f"{len(names)} packages in the {args.root} closure")
    download(names, mports_dir)
    unpack(mports_dir, local_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
