#!/usr/bin/env python3
"""hardenedbsd.py — bake a bootable HardenedBSD 15-stable disk (auto-login root shell) from disc1.

HardenedBSD's disc1 is a FreeBSD 15-stable live tree (the ISO also carries /usr/freebsd-dist sets,
but the live root is complete).  It ships no X11 packages, so the smoke target is the auto-login root
shell.  Baked with the shared bsdlike driver (FreeBSD mother, UFS2 GPT root + loader.efi ESP).
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

from bake.bsd import bsdlike


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--mother", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--ehyp", default=os.environ.get("EHYP_BIN", "/work/oscompat/bin/ehyp"))
    ap.add_argument("--disk-gb", type=int, default=16)
    args = ap.parse_args()
    disk = bsdlike.bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                        args.ehyp, args.disk_gb, name="hardenedbsd", marker="HBSHELL_READY")
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
