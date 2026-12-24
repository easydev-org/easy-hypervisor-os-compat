#!/usr/bin/env python3
"""smartos.py — install SmartOS (unattended, via the boot-module answers file) onto a raw disk.

SmartOS has no installer binary: the media boots a live hypervisor image whose `SmartOS Setup` reads
its answers from a loader boot module (`/local/answers.json`, loaded by `/boot/loader.conf.local`).
The ISO published as `iso-smartos-20261121T172607Z` is already remastered with those two files (the
answers set `"bootpool": "zones"` + `"pisource": "media"`, which makes `piadm bootable` write a
bootable pool with an ESP; `root_password` is `admin`, `hostname` is `smartos`).  Setup creates the
zones pool on the only virtio disk, installs the platform image, makes the pool bootable and reboots
into it; the installed system then prints `smartos uscons login:` on the console.

    python3 -u -m bake.illumos.smartos --iso /work/iso-illumos/smartos-20261121T172607Z.iso \
        --work /work/bake/smartos --ehyp /work/oscompat/bin/ehyp --disk-gb 20
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys
import time

from bake.common import log
from bake.illumos.common import Installer, new_disk


def install(iso: pathlib.Path, work: pathlib.Path, ehyp_bin: str, disk_gb: int = 20) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = new_disk(work / "disk.raw", disk_gb)
    # the remastered answers name admin_mac 52:54:00:56:4d:04
    ins = Installer(work, ehyp_bin, iso, disk, memory_mib=6144, vcpus=4,
                    net_mac="52:54:00:56:4d:04")
    log("booting the SmartOS setup medium")
    ins.start()
    try:
        ins.wait_serial(r"Loading /local/answers\.json", 420)
        log("answer module loaded; SmartOS Setup is installing (unattended, ~8 min)")
        # setup reboots itself into the installed pool once piadm has made it bootable; the durable
        # witness is the console login prompt on the VGA screen.
        ins.wait_for(r"uscons login|ttya login", 1800, poll=15, desc="installed login")
        ins.shot("install-done.png")
    finally:
        try:
            ins.shot("last.png")
        except Exception:  # noqa: BLE001
            pass
        ins.close()
    return disk


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--ehyp", default=os.environ.get("EHYP_BIN", "/work/oscompat/bin/ehyp"))
    ap.add_argument("--disk-gb", type=int, default=20)
    args = ap.parse_args()
    disk = install(pathlib.Path(args.iso), pathlib.Path(args.work), args.ehyp, args.disk_gb)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
