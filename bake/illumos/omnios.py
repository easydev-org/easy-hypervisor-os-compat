#!/usr/bin/env python3
"""omnios.py — install OmniOS r151060 (text installer, no desktop) onto a raw disk.

OmniOS's installer is a pure-keyboard TUI at 1024x768: keyboard layout -> main menu -> tick the
virtio disk with space -> ZFS root pool (rpool/UEFI defaults) -> hostname -> time zone -> summary
-> write.  The write (ZFS image + boot archive rebuild) is minutes long; the durable completion
witness is `Installation Complete` on the final TUI page (killing between "100%" and the boot
archive rebuild leaves a disk whose loader says `No rootfs module provided, aborting`).

    python3 -u -m bake.illumos.omnios --iso /work/iso-illumos/omnios-r151060.iso \
        --work /work/bake/omnios --ehyp /work/oscompat/bin/ehyp --disk-gb 25
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys
import time

from bake.common import log
from bake.illumos.common import Installer, new_disk


def install(iso: pathlib.Path, work: pathlib.Path, ehyp_bin: str, disk_gb: int = 25) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = new_disk(work / "disk.raw", disk_gb)
    ins = Installer(work, ehyp_bin, iso, disk, memory_mib=4096, vcpus=4)
    log("booting the OmniOS installer")
    ins.start()
    try:
        ins.wait_for(r"please select a keyboard layout", 420, desc="keyboard layout")
        log("keyboard layout -> US-English")
        ins.key("ret", settle=10)

        ins.wait_for(r"find disks.*install omnios|install omnios straight", 120, desc="main menu")
        ins.key("ret", settle=10)

        ins.wait_for(r"select disks|virtio block", 120, desc="disk page")
        # tick the virtio disk with space, then ret; retry until the pool page appears (the TUI
        # can miss a keystroke sent while the page is still being drawn, and the next page is
        # blank for a few seconds while it redraws)
        for attempt in range(6):
            log(f"ticking the virtio disk with space (attempt {attempt + 1})")
            ins.key("space", settle=3)
            ins.key("ret", settle=6)
            try:
                ins.wait_for(r"root pool|zfs.*pool", 30, poll=3, desc="pool page")
                break
            except Exception:  # noqa: BLE001
                continue
        else:
            raise RuntimeError("OmniOS disk page never advanced to the pool page")
        ins.key("ret", settle=10)  # pool page: Continue

        # OCR of the hostname page sometimes reads the label as "ha et" (the focused field/cursor
        # covers letters on the slower CI runner); accept either spelling.
        ins.wait_for(r"hostname|ha\s*et|host name", 180, desc="hostname page")
        ins.key("ret", settle=10)

        ins.wait_for(r"identify a location|utc", 120, desc="timezone page")
        ins.key("ret", settle=10)

        ins.wait_for(r"above information ok|is the above", 120, desc="summary page")
        log("confirming the summary (starts the write)")
        ins.key("ret", settle=20)

        # The image write reaches 100% then the boot archive is rebuilt; the installer ends with
        # "Installation Complete" and then reboots into the new system, which shows
        # "omnios console login:".  Either witness means the disk is complete and bootable.
        ins.wait_for(r"installation complete|omnios console login|console login", 2400, poll=10,
                     desc="installation complete / installed login")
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
    ap.add_argument("--disk-gb", type=int, default=25)
    args = ap.parse_args()
    disk = install(pathlib.Path(args.iso), pathlib.Path(args.work), args.ehyp, args.disk_gb)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
