#!/usr/bin/env python3
"""openindiana.py — install OpenIndiana Hipster 2026.10 (GUI ISO, MATE desktop) onto a raw disk.

The GUI ISO boots a live MATE desktop with its own GTK installer, `gui-install`, which copies the
1368 packages (including MATE + lightdm) off the medium with no network.  Driver: `bake/illumos/common.py`.

    python3 -u -m bake.illumos.openindiana --iso /work/iso-illumos/OI-hipster-gui-20261030.iso \
        --work /work/bake/openindiana --ehyp /work/oscompat/bin/ehyp [--disk-gb 32]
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


def install(iso: pathlib.Path, work: pathlib.Path, ehyp_bin: str, disk_gb: int = 32,
            password: str = "admin1", user: str = "vmuser") -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = new_disk(work / "disk.raw", disk_gb)
    ins = Installer(work, ehyp_bin, iso, disk, memory_mib=8192, vcpus=4, ramfb=True)
    log("booting the OpenIndiana GUI live medium")
    ins.start()
    try:
        # 1. the text language menu (after "preparing live image for use"): 3 (English) + return.
        #    The menu repaints while booting; send 3+return once the prompt is stable, then wait
        #    until the live system shows either the MATE desktop or the text console login (if the
        #    live desktop's graphical login service fails, the live root is unusable that boot).
        ins.wait_for(r"to select the language you wish to use|default is 3", 600, desc="language menu")
        time.sleep(5)
        ins.type("3", settle=2)
        ins.key("ret", settle=8)
        for attempt in range(10):
            time.sleep(8)
            txt = ins.ocr()
            if "user selected: english" in txt or "configuring devices" in txt or \
               "applications" in txt or "console login" in txt:
                break
            if "chinese" in txt or "to select the language" in txt:
                ins.type("3", settle=2)
                ins.key("ret", settle=8)
        # wait for the live MATE desktop (the live image can take ~11 min to unpack itself); if
        # the live root fills up, the text console login appears instead
        d = time.time() + 1500
        while time.time() < d:
            txt = ins.ocr()
            if "applications" in txt and "places" in txt:
                break
            if "console login" in txt and "user selected: english" in txt:
                # The GUI live root (a fixed-size ramdisk) can run out of space before lightdm
                # starts; the installer is NOT reachable then.  Fail loudly with the evidence.
                raise RuntimeError(
                    "OpenIndiana live desktop did not start (lightdm in maintenance; the live root "
                    "filesystem is full) - ocr=" + txt[-200:])
            time.sleep(10)
        else:
            raise StepTimeout("live MATE desktop never appeared")

        # 2. live MATE desktop
        ins.wait_for(r"applications.*places|places.*system", 600, desc="live desktop")

        # 3. Applications menu -> Run Application (fixed panel left end)
        for _ in range(12):
            ins.click(40, 12, settle=4)
            try:
                ins.wait_for(r"run application", 10, poll=2, desc="run menu")
                break
            except StepTimeout:
                continue
        else:
            raise StepTimeout("Applications -> Run Application menu never appeared")
        ins.click(55, 295, settle=4)
        ins.wait_for(r"run application.*cancel|cancel.*run", 60, desc="run dialog")
        ins.click(500, 355, settle=2)
        ins.type("sudo /usr/bin/gui-install", settle=3)
        ins.click(645, 465, settle=12)

        # 4. wizard: welcome -> disk -> time zone -> locale -> users -> summary -> install
        ins.wait_for(r"welcome.*next|next.*openindiana", 120, desc="wizard welcome")
        log("wizard welcome page")
        ins.click(895, 708, settle=6)

        ins.wait_for(r"where should|disk", 60, desc="disk page")
        ins.click(267, 297, settle=3)       # "Use the whole disk" radio
        ins.click(895, 708, settle=6)

        ins.wait_for(r"time zone|region", 60, desc="time zone page")
        ins.click(895, 708, settle=6)

        ins.wait_for(r"locale.*language|language", 60, desc="locale page")
        ins.click(895, 708, settle=6)

        ins.wait_for(r"root password|your real name", 60, desc="users page")
        log("users page: filling the seven fields")
        ins.type_field(460, 208, password, settle=1)
        ins.type_field(460, 243, password, settle=1)
        ins.type_field(460, 326, user, settle=1)
        ins.type_field(460, 362, user, settle=1)
        ins.type_field(460, 397, password, settle=1)
        ins.type_field(460, 432, password, settle=1)
        ins.click(895, 708, settle=8)

        ins.wait_for(r"review the settings|installation.*summary", 60, desc="summary page")
        log("summary page: starting the install")
        ins.click(895, 708, settle=20)

        # 5. wait for the wizard to finish.  The final page ("installation is complete") shows
        #    only seconds; the disk's own loader ("Boot Multi User" / "Chainload disk0") or the
        #    live image restarting (language list) are equally final witnesses.  A click on the
        #    empty desktop centre wakes a blank screensaver without touching the wizard's buttons.
        deadline = time.time() + 2400
        while time.time() < deadline:
            ins.click(512, 400, settle=6)
            try:
                txt = ins.ocr(wake=False, save=None)
            except Exception:  # noqa: BLE001
                time.sleep(8)
                continue
            if any(k in txt for k in ("installation is complete", "boot multi user",
                                      "chainload disk0", "chinese", "swedish")):
                log("install finished (wizard complete / disk loader / live reboot)")
                break
            time.sleep(4)
        else:
            raise StepTimeout("OpenIndiana install never finished in 40min")
        ins.shot("install-done.png")
        time.sleep(5)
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
    ap.add_argument("--disk-gb", type=int, default=32)
    args = ap.parse_args()
    disk = install(pathlib.Path(args.iso), pathlib.Path(args.work), args.ehyp, args.disk_gb)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
