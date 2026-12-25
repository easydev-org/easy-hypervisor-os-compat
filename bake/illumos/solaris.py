#!/usr/bin/env python3
"""solaris.py — install Oracle Solaris 11.4 (text installer ISO) onto a raw disk.

Solaris 11.4's text ISO boots a text installer on the VGA console (kbd layout -> install type ->
disk -> hostname -> ... -> install -> reboot into "solaris console login:").  The installer is
driven from the 1024x768 VGA screen via OCR + key input (see bake/illumos/common.py).

    python3 -u -m bake.illumos.solaris --iso /work/iso-illumos/sol-11_4-text-x86.iso \
        --work /work/bake/solaris --ehyp /work/oscompat/bin/ehyp --disk-gb 30

STATUS (2026-12-25): the installer runs with `[input] xhci = true` + `virtio-blk-legacy` + stdvga
after the xHCI CRCR/CRR and AHCI SATAPI fixes; the keyboard layout menu is reachable and accepts
USB HID input. `xhci` stays enabled here (no PS/2 fallback).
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


def install(iso: pathlib.Path, work: pathlib.Path, ehyp_bin: str, disk_gb: int = 30) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = new_disk(work / "disk.raw", disk_gb)
    ins = Installer(work, ehyp_bin, iso, disk, memory_mib=4096, vcpus=4, xhci=True)
    log("booting the Oracle Solaris 11.4 text installer")
    ins.start()
    try:
        # 1. keyboard layout: default (US-English) -> F2 (Continue) or ret
        ins.wait_for(r"keyboard layout|select a keyboard", 420, desc="keyboard layout")
        log("keyboard layout")
        ins.key("f2", settle=6)

        # 2. main menu / install choices: the text installer offers "Install" as the first entry
        ins.wait_for(r"install|solaris", 120, desc="installer menu")
        ins.key("ret", settle=8)

        # 3. follow the defaults through the pages: accept licence, disk, hostname, network, etc.
        deadline = time.time() + 1800
        last_txt = ""
        while time.time() < deadline:
            try:
                txt = ins.ocr()
            except Exception:  # noqa: BLE001
                time.sleep(5)
                continue
            last_txt = txt
            if any(k in txt for k in ("installation complete", "reboot now", "solaris console login",
                                      "console login")):
                log("Solaris install reached its final page / login")
                break
            # generic advance: F2 continues most screens; Return accepts a defaulted choice
            if "f2" in txt or "continue" in txt:
                ins.key("f2", settle=4)
            else:
                ins.key("ret", settle=4)
            time.sleep(4)
        else:
            raise StepTimeout(f"Solaris install did not finish; ocr={last_txt[:300]!r}")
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
    ap.add_argument("--disk-gb", type=int, default=30)
    args = ap.parse_args()
    disk = install(pathlib.Path(args.iso), pathlib.Path(args.work), args.ehyp, args.disk_gb)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
