#!/usr/bin/env python3
"""ubuntu — install Ubuntu Desktop 26.04 through subiquity, driven by ehyp mouse/keyboard.

Every page is recognised by OCR text (resolution independent), every click is a coordinate measured
at 1920x1080 and scaled to the guest's live framebuffer.

    python3 -m bake.linux.ubuntu --iso /work/iso/ubuntu.iso --work /work/bake/ubuntu
"""
from __future__ import annotations

import argparse
import re
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.common import (allocated_mib, click_d, log, make_disk, publish_raw_zst, type_d,
                         wait_page)
from scripts.ehypctl import Ehyp, EhypError, StepTimeout

NEXT = (1355, 848)
SKIP = (1357, 854)
ERASE_DISK = (935, 522)
DISK_GB = 128


def machine_toml(work: pathlib.Path, disk: pathlib.Path, iso: pathlib.Path) -> str:
    return f'''machine = "q35"
firmware = "ovmf"
memory_mib = 4096
vcpus = 4
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{work}/serial.log"
cdroms = ["{iso}"]
[[disks]]
path = "{disk}"
overlay = false
[storage]
controller = "virtio-blk"
[display]
device = "stdvga"
width = 1920
height = 1080
[network]
device = "virtio-net"
mac = "52:54:00:56:4d:01"
[input]
xhci = true
[irq]
allow_msi = true
allow_intx_fallback = true
'''


PAGES = [
    ("language", [r"choose your language|welcome"]),
    ("accessibility", [r"accessibility"]),
    ("keyboard", [r"keyboard layout|keyboard"]),
    ("internet", [r"internet connection|network"]),
    ("welcome", [r"try or install ubuntu|install ubuntu"]),
    ("type", [r"installation type|interactive installation"]),
    ("apps", [r"applications|third-party"]),
    ("software", [r"software|additional"]),
    ("disk", [r"disk setup|erase disk|how do you want to install"]),
    ("account", [r"create your account|your name"]),
]


def run(iso: pathlib.Path, work: pathlib.Path, *, disk_gb: int = DISK_GB, user: str = "vmuser",
        password: str = "admin1") -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = work / "disk.raw"
    make_disk(disk, disk_gb)
    eh = Ehyp(binary=os.environ.get("EHYP_BIN", str(ROOT / "bin" / "ehyp")), work=work / "ehyp")
    log(f"boot installer {iso.name} -> {disk.name}")
    eh.start(machine_toml(work, disk, iso))
    try:
        log("1 - language")
        wait_page(eh, [r"choose your language"], work, timeout=20 * 60, desc="language")
        click_d(eh, *NEXT)
        log("2 - accessibility")
        wait_page(eh, [r"accessibility"], work, timeout=180, desc="accessibility")
        click_d(eh, *NEXT)
        log("3 - keyboard")
        wait_page(eh, [r"keyboard layout", r"keyboard"], work, timeout=180, desc="keyboard")
        click_d(eh, *NEXT)
        log("4 - internet")
        wait_page(eh, [r"internet connection", r"network"], work, timeout=300, desc="internet")
        click_d(eh, *NEXT)
        log("5 - update available (skip it)")
        try:
            wait_page(eh, [r"update is available", r"update now"], work, timeout=120, desc="update")
            click_d(eh, *SKIP)
        except StepTimeout:
            log("  no update page")
        log("6 - try or install")
        wait_page(eh, [r"try or install", r"install ubuntu"], work, timeout=180, desc="welcome")
        click_d(eh, *NEXT)
        log("7 - installation type")
        wait_page(eh, [r"installation type", r"interactive"], work, timeout=300, desc="type")
        click_d(eh, *NEXT)
        log("8 - applications")
        wait_page(eh, [r"applications", r"third-party"], work, timeout=300, desc="apps")
        click_d(eh, *NEXT)
        log("9 - software")
        wait_page(eh, [r"software", r"additional"], work, timeout=300, desc="software")
        click_d(eh, *NEXT)
        log("10 - disk setup: erase disk and install")
        wait_page(eh, [r"disk setup", r"erase disk", r"how do you want to install"], work,
                  timeout=300, desc="disk")
        click_d(eh, *ERASE_DISK)
        time.sleep(3)
        click_d(eh, *NEXT)
        log("11 - encryption (none, keep default)")
        try:
            wait_page(eh, [r"encryption"], work, timeout=180, desc="encryption")
        except StepTimeout:
            pass
        click_d(eh, *NEXT)
        log("12 - create your account")
        wait_page(eh, [r"create your account", r"your name"], work, timeout=300, desc="account")
        type_d(eh, 1139, 391, user)
        type_d(eh, 1139, 443, f"{user}-desktop")
        type_d(eh, 1139, 495, user)
        type_d(eh, 1100, 555, password)
        type_d(eh, 1100, 615, password)
        click_d(eh, *NEXT)
        log("13 - time zone")
        wait_page(eh, [r"select your timezone", r"timezone"], work, timeout=300, desc="timezone")
        click_d(eh, *NEXT)
        log("14 - summary: install")
        wait_page(eh, [r"ready to install", r"summary"], work, timeout=300, desc="summary")
        click_d(eh, *NEXT)
        log("15 - installing")
        wait_page(eh, [r"installing", r"install(ing)? system"], work, timeout=300, desc="installing")
        deadline = time.time() + 90 * 60
        while time.time() < deadline:
            time.sleep(20)
            fr = eh.screenshot()
            eh.move(fr.width // 2, 8)
            from bake.common import ocr
            txt = ocr(fr)
            if re.search(r"installation complete|restart now|install(ation)? is complete", txt):
                mib = allocated_mib(disk)
                log(f"  complete page (disk {mib} MiB)")
                if mib >= 512:
                    break
            else:
                log(f"  installing (disk {allocated_mib(disk)} MiB)")
        else:
            raise StepTimeout("install did not complete")
        time.sleep(20)
    finally:
        try:
            eh.screenshot(work / "final-screen.png")
        except Exception:
            pass
        eh.close()
    if allocated_mib(disk) < 512:
        raise EhypError("disk too small after install")
    log(f"done: {disk} ({allocated_mib(disk)} MiB allocated)")
    return disk


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--disk-gb", type=int, default=DISK_GB)
    ap.add_argument("--user", default="vmuser")
    ap.add_argument("--password", default="admin1")
    ap.add_argument("--publish", action="store_true")
    args = ap.parse_args()
    disk = run(pathlib.Path(args.iso), pathlib.Path(args.work), disk_gb=args.disk_gb,
               user=args.user, password=args.password)
    if args.publish:
        out = pathlib.Path(args.work) / "disk.raw.zst"
        publish_raw_zst(disk, out)
        log(f"published {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    import re
    sys.exit(main())
