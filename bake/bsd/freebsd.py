#!/usr/bin/env python3
"""freebsd.py — bake a bootable FreeBSD 15.1 disk (auto-login root shell) from the official disc1 ISO.

The disc1 ISO is a complete live FreeBSD tree; it carries no X11 packages, so the smoke target is the
auto-login root shell.  Baked with the shared bsdlike driver (UFS2 GPT root + loader.efi ESP, gettytab
al.115200/auto-login, rc.local FBSHELL_READY).

Usage:
    python3 -u -m bake.bsd.freebsd --iso /work/iso/freebsd.iso --mother /work/mother-freebsd.img \
        --work /work/bake/freebsd --ehyp /work/oscompat/bin/ehyp [--disk-gb 16]
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

from bake.bsd import bsdlike


def bake(iso: pathlib.Path, mother: pathlib.Path, work: pathlib.Path, ehyp_bin: str,
         disk_gb: int = 16) -> pathlib.Path:
    return bsdlike.bake(iso, mother, work, ehyp_bin, disk_gb, name="freebsd", marker="FBSHELL_READY")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--mother", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--ehyp", default=os.environ.get("EHYP_BIN", "/work/oscompat/bin/ehyp"))
    ap.add_argument("--disk-gb", type=int, default=16)
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                args.ehyp, args.disk_gb)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
