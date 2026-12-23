#!/usr/bin/env python3
"""cachyos — install CachyOS (Calamares) driven by ehyp mouse/keyboard.

Usage: python3 -m bake.linux.cachyos --iso /work/iso/cachyos.iso --work /work/bake/cachyos
Reference pages: systems/linux/cachyos/reference/page-*.png
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.common import (PAGE_THRESHOLD, PIXEL_THRESHOLD, allocated_mib, log, make_disk,
                         publish_raw_zst, wait_for_page)
from scripts.ehypctl import Ehyp, EhypError, StepTimeout

REF = ROOT / "systems" / "linux" / "cachyos" / "reference"

LAUNCH_INSTALLER = (960, 747)
LANGUAGE_COMBO = (976, 698)
HELLO_CLOSE = ((1339, 100), (1337, 270))
NEXT = (1360, 790)
SUMMARY_INSTALL = (1364, 882)
INSTALL_NOW = (1061, 629)
ERASE_DISK_RADIO = (444, 366)
LOCALE_CHANGE = (1450, 746)
FULL_NAME_FIELD = (580, 336)
REFERENCE_WINDOW_TOP = 311
PAGE_RECT = (380, 210, 1900, 900)
CONTENT_RECT = (410, 460, 1510, 780)
CONFIRM_RECT = (720, 470, 1145, 705)
LOCATION_RECT = (410, 695, 1400, 775)
PARTITIONS_RECT = (410, 340, 1200, 460)
COMPLETE_RECT = (400, 220, 1520, 880)
DISK = 128


def machine_toml(work: pathlib.Path, disk: pathlib.Path, iso: pathlib.Path, mem=4096, vcpus=4) -> str:
    return f'''machine = "q35"
firmware = "ovmf"
memory_mib = {mem}
vcpus = {vcpus}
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


def _window_top(image) -> int:
    import numpy as np
    a = np.asarray(image.convert("L"), dtype=float)
    band = (a > 200)[:, 560:1360]
    rows = np.where(band.sum(axis=1) > 600)[0]
    return int(rows.min()) if len(rows) else REFERENCE_WINDOW_TOP


def press(eh: Ehyp, point) -> None:
    fr = eh.screenshot()
    top = _window_top(fr.image)
    eh.click(point[0], point[1] + (top - REFERENCE_WINDOW_TOP))


def _bright_fraction(fr) -> float:
    import numpy as np
    a = np.asarray(fr.image.convert("L"), dtype=float)
    return float((a > 200).mean())


def _sidebar_of(image, rect):
    import numpy as np
    a = np.asarray(image.convert("L"), dtype=float)
    return a[rect[1]:rect[3], rect[0]:rect[2]]


def advance(eh: Ehyp, point, sidebar_rect=(410, 780, 1520, 860)) -> None:
    import numpy as np
    for attempt in (1, 2, 3):
        before = _sidebar_of(eh.screenshot().image, sidebar_rect)
        eh.click(*point)
        time.sleep(3)
        now = _sidebar_of(eh.screenshot().image, sidebar_rect)
        if float((np.abs(now - before) > 0.15 * 255).mean()) > 0.01:
            return
        log(f"  sidebar did not move after click {attempt}")
        if attempt >= 2:
            eh.key("alt+n")
            time.sleep(3)
            now = _sidebar_of(eh.screenshot().image, sidebar_rect)
            if float((np.abs(now - before) > 0.15 * 255).mean()) > 0.01:
                return
    log("  sidebar never moved")


def diff_from(name: str):
    rects = {"confirm": CONFIRM_RECT, "location": LOCATION_RECT,
             "partitions": PARTITIONS_RECT, "complete": COMPLETE_RECT}
    rect = rects.get(name, CONTENT_RECT)

    def _d(fr):
        return fr.differs_from(REF / f"page-{name}.png", rect, threshold=PIXEL_THRESHOLD)
    return _d


def run(iso: pathlib.Path, work: pathlib.Path, *, disk_gb: int = DISK, user: str = "vmuser",
        password: str = "admin1") -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = work / "disk.raw"
    make_disk(disk, disk_gb)
    eh = Ehyp(binary=__import__("os").environ.get("EHYP_BIN", str(ROOT / "bin" / "ehyp")),
              work=work / "ehyp")
    log(f"boot installer {iso} -> {disk}")
    eh.start(machine_toml(work, disk, iso))
    try:
        log("wait for the live desktop")
        deadline = time.time() + 15 * 60
        steady = 0
        while time.time() < deadline:
            fr = eh.screenshot()
            lit = _bright_fraction(fr)
            if fr.width == 1920 and lit > 0.006:
                steady += 1
                if steady >= 3:
                    break
            else:
                steady = 0
            time.sleep(3)
        else:
            raise StepTimeout("live desktop not up in 15 minutes")

        log("open installer from CachyOS Hello")
        opened = False
        for attempt in (1, 2, 3):
            press(eh, LAUNCH_INSTALLER)
            for p in HELLO_CLOSE:
                press(eh, p)
            time.sleep(2)
            try:
                wait_for_page(eh, "welcome", diff_from("welcome"), work, timeout=180)
                opened = True
                break
            except StepTimeout:
                log(f"  installer not open yet (attempt {attempt})")
        if not opened:
            raise EhypError("CachyOS installer did not open")

        log("welcome - language to English")
        click_d(eh, *LANGUAGE_COMBO)
        eh.key("home")
        time.sleep(1)
        eh.type("E")
        time.sleep(2)
        eh.key("up"); time.sleep(0.6)
        eh.key("up"); time.sleep(0.6)
        eh.key("ret")
        time.sleep(4)

        log("2 - location")
        advance(eh, NEXT)
        wait_for_page(eh, "location", diff_from("location"), work, timeout=120)
        click_d(eh, *LOCALE_CHANGE)
        time.sleep(3)
        eh.type("en_US")
        time.sleep(2)
        eh.key("ret")
        time.sleep(2)
        advance(eh, NEXT)

        log("3 - keyboard")
        wait_for_page(eh, "keyboard", diff_from("keyboard"), work, timeout=120)
        advance(eh, NEXT)

        log("4 - bootloader")
        wait_for_page(eh, "bootloader", diff_from("bootloader"), work, timeout=120)
        advance(eh, NEXT)

        log("5 - partitions")
        wait_for_page(eh, "partitions", diff_from("partitions"), work, timeout=120)
        click_d(eh, *ERASE_DISK_RADIO)
        advance(eh, NEXT)

        log("6 - desktop")
        wait_for_page(eh, "desktop", diff_from("desktop"), work, timeout=120)
        advance(eh, NEXT)

        log("7 - packages")
        wait_for_page(eh, "packages", diff_from("packages"), work, timeout=120)
        advance(eh, NEXT)

        log("8 - users")
        wait_for_page(eh, "users", diff_from("users"), work, timeout=120)
        click_d(eh, *FULL_NAME_FIELD)
        time.sleep(1)
        eh.type("VM User")
        time.sleep(1)
        for value in (user, f"{user}-desktop", password, password):
            eh.key("tab")
            time.sleep(0.6)
            eh.key("ctrl+a")
            eh.key("backspace")
            eh.type(value)
            time.sleep(1.2)
        advance(eh, NEXT)

        log("9 - summary")
        wait_for_page(eh, "summary", diff_from("summary"), work, timeout=120)
        click_d(eh, *SUMMARY_INSTALL)
        wait_for_page(eh, "confirm", diff_from("confirm"), work, timeout=120)
        click_d(eh, *INSTALL_NOW)

        log("10 - installing")
        deadline = time.time() + 90 * 60
        while time.time() < deadline:
            time.sleep(20)
            eh.move(700, 400)
            eh.move(1200, 520)
            fr = eh.screenshot()
            try:
                score = fr.differs_from(REF / "page-complete.png", COMPLETE_RECT,
                                        threshold=PIXEL_THRESHOLD)
            except Exception:
                score = 9.9
            mib = allocated_mib(disk)
            if score <= PAGE_THRESHOLD and mib >= 512:
                log(f"  complete page, disk {mib} MiB")
                break
            log(f"  installing ({score:.4f} differs, disk {mib} MiB)")
        else:
            raise StepTimeout("install did not complete in 90 minutes")
        time.sleep(25)
    finally:
        try:
            eh.screenshot(work / "final-screen.png")
        except Exception:
            pass
        eh.close()
    if allocated_mib(disk) < 512:
        raise EhypError("disk too small after install")
    return disk


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--disk-gb", type=int, default=DISK)
    ap.add_argument("--user", default="vmuser")
    ap.add_argument("--password", default="admin1")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--tag", default="linux-cachyos-raw")
    args = ap.parse_args()
    disk = run(pathlib.Path(args.iso), pathlib.Path(args.work), disk_gb=args.disk_gb,
               user=args.user, password=args.password)
    if args.publish:
        out = pathlib.Path(args.work) / "disk.raw.zst"
        publish_raw_zst(disk, out)
        log(f"published {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
