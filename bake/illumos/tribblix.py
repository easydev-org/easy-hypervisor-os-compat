#!/usr/bin/env python3
"""tribblix.py — install Tribblix 0m41.1 (live system + desktop overlay) onto a raw disk.

Tribblix is not an installer image: its live illumos system boots to a keyboard-layout question and
then `tribblix console login:` (root / tribblix).  The full ISO carries the desktop overlay, so
`/root/live_install.sh -G c1t0d0 desktop` installs to the whole virtio disk with an EFI System
partition and ZFS root, and installs Xfce/SLiM from the medium with no network.

The install ends with `unable to remount` (documented as success) and then `Welcome to Tribblix`.
Messages are read from the VGA console via OCR; the login prompt / shell are driven by the USB
keyboard (xhci) on that console.

    python3 -u -m bake.illumos.tribblix --iso /work/iso-illumos/tribblix-0m41.1.iso \
        --work /work/bake/tribblix --ehyp /work/oscompat/bin/ehyp --disk-gb 25
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys
import time

from bake.common import log
from bake.illumos.common import Installer, new_disk
from scripts.ehypctl import StepTimeout


def install(iso: pathlib.Path, work: pathlib.Path, ehyp_bin: str, disk_gb: int = 25) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = new_disk(work / "disk.raw", disk_gb)
    ins = Installer(work, ehyp_bin, iso, disk, memory_mib=8192, vcpus=4)
    log("booting the Tribblix live image")
    ins.start()
    try:
        ins.wait_for(r"to select the keyboard layout, enter a number", 420, desc="keyboard layout")

        # ret at the login prompt is harmless; retry until the live system's login prompt appears
        deadline = time.time() + 300
        while time.time() < deadline:
            ins.key("ret", settle=8)
            try:
                txt = ins.wait_for(r"tribblix console login", 12, poll=3, desc="login")
                break
            except StepTimeout:
                continue
        else:
            raise StepTimeout("Tribblix live console login never appeared")

        ins.type("root", settle=2)
        ins.key("ret", settle=6)
        ins.type("tribblix", settle=2)
        ins.key("ret", settle=8)

        # verify the disk name the installer expects, then run the whole-disk install
        ins.type("format < /dev/null | grep c1t0d0", settle=4)
        ins.key("ret", settle=6)
        log("running live_install.sh -G c1t0d0 desktop")
        ins.type("cd /root && ./live_install.sh -G c1t0d0 desktop", settle=4)
        ins.key("ret", settle=20)

        ins.wait_for(r"welcome to tribblix|root@tribblix", 3000, poll=20, desc="Welcome to Tribblix")
        time.sleep(10)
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
