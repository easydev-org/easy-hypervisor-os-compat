#!/usr/bin/env python3
"""common.py — shared ehyp installer driver for the illumos family (OpenIndiana, OmniOS, Tribblix,
SmartOS) and Oracle Solaris.

These distributions have no Linux-style live rootfs to copy: each one boots its own installer
(OpenIndiana/OmniOS/Solaris text or GUI installer, Tribblix live `live_install.sh`, SmartOS
unattended answers module) and writes a whole-disk ZFS pool with its own boot loader.  The disks
therefore have to be produced by running the installer under ehyp on a scratch raw disk.

Everything here goes through `scripts/ehypctl.py` (ehyp serve HTTP API): screenshots + tesseract OCR
for page identity, `click`/`key`/`type` for input.  Screens are the installer's own 1024x768 VGA
frames (stdvga), so coordinates are literal pixel positions.
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import time

from bake.common import log, make_disk
from scripts.ehypctl import Ehyp, EhypError, StepTimeout


def ocr_frame(fr, rect=None) -> str:
    """Tesseract text of a frame; `rect` is in the frame's own pixels (x1,y1,x2,y2)."""
    img = fr.image
    if rect is not None:
        img = img.crop(tuple(int(v) for v in rect))
    img = img.resize((img.width * 2, img.height * 2))
    tmp = pathlib.Path("/tmp/illumos-ocr.png")
    img.save(tmp)
    r = subprocess.run(["tesseract", str(tmp), "stdout", "--psm", "6"], capture_output=True, text=True)
    return " ".join(r.stdout.lower().split())


class Installer:
    """One installer VM (ISO at bootindex 0, target raw disk as virtio-blk)."""

    def __init__(self, work: pathlib.Path, ehyp_bin: str, iso: pathlib.Path, disk: pathlib.Path,
                 *, memory_mib: int = 4096, vcpus: int = 4, cpu: str = "x86-64-v3",
                 extra_disks: list[pathlib.Path] | None = None,
                 cdroms: list[pathlib.Path] | None = None, width: int = 1024, height: int = 768,
                 net_mac: str = "52:54:00:56:4d:01", xhci: bool = True,
                 storage: str = "virtio-blk-legacy", ramfb: bool = False):
        self.work = work
        self.work.mkdir(parents=True, exist_ok=True)
        self.serial = work / "serial.log"
        if self.serial.exists():
            self.serial.unlink()
        self.iso = iso
        self.disk = disk
        self.width, self.height = width, height
        cds = []
        if iso is not None:
            cds.append(f'"{iso}"')
        for c in (cdroms or []):
            cds.append(f'"{c}"')
        disks = [f'path = "{disk}"\noverlay = false']
        for d in (extra_disks or []):
            disks.append(f'path = "{d}"\noverlay = false')
        cfg = f'''machine = "q35"
firmware = "ovmf"
memory_mib = {memory_mib}
vcpus = {vcpus}
cpu = "{cpu}"
work_dir = "{work}/wd"
serial_log = "{self.serial}"
'''
        if cds:
            cfg += "cdroms = [" + ", ".join(cds) + "]\n"
        cfg += "[[disks]]\n" + disks[0] + "\n"
        for d in disks[1:]:
            cfg += "[[disks]]\n" + d + "\n"
        cfg += f'''[storage]
controller = "{storage}"
[display]
device = "stdvga"
{"ramfb = true" if ramfb else ""}
width = {width}
height = {height}
[network]
device = "virtio-net"
mac = "{net_mac}"
[input]
xhci = {str(xhci).lower()}
[irq]
allow_msi = true
allow_intx_fallback = true
'''
        self.cfg = cfg
        self.eh = Ehyp(binary=ehyp_bin, work=work / "ehyp")
        self._last_txt = ""

    def start(self):
        self.eh.start(self.cfg)

    def close(self):
        try:
            self.eh.close()
        except Exception:
            pass

    # ---- screen -----------------------------------------------------------------------------
    def shot(self, name: str | None = None):
        if name:
            return self.eh.screenshot(self.work / name)
        return self.eh.screenshot()

    def ocr(self, rect=None, *, wake: bool = True, save: str | None = None) -> str:
        fr = self.eh.screenshot()
        if save:
            (self.work / save).write_bytes(fr.png)
        if wake:
            # move the pointer over an inert spot to wake a blank screensaver/DPMS
            self.eh.move(self.width // 2, 6)
            time.sleep(0.5)
            fr = self.eh.screenshot()
        return ocr_frame(fr, rect)

    def wait_for(self, patterns, timeout: float = 300, *, poll: float = 4.0, desc: str = "",
                 wake: bool = True) -> str:
        rx = re.compile(patterns, re.I)
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            try:
                txt = self.ocr(wake=wake)
            except Exception as e:  # noqa: BLE001
                last = str(e)
                time.sleep(poll)
                continue
            last = txt
            if rx.search(txt):
                (self.work / "last-ocr.txt").write_text(txt)
                return txt
            time.sleep(poll)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", desc or "page")[:60].strip("_") or "page"
        try:
            (self.work / f"timeout-{safe}.png").write_bytes(self.eh.screenshot().png)
        except Exception:  # noqa: BLE001
            pass
        (self.work / f"timeout-{safe}.txt").write_text(last)
        raise StepTimeout(f"page {patterns!r} not matched in {timeout}s ({desc}); ocr={last[:300]!r}")

    # ---- input ------------------------------------------------------------------------------
    def click(self, x: int, y: int, settle: float = 1.0):
        self.eh.click(int(x), int(y))
        time.sleep(settle)

    def move(self, x: int, y: int, settle: float = 0.3):
        self.eh.move(int(x), int(y))
        time.sleep(settle)

    def key(self, k: str, settle: float = 0.4):
        self.eh.key(k)
        time.sleep(settle)

    def type(self, text: str, settle: float = 1.0, gap_ms: int = 40):
        self.eh.type(text, gap_ms=gap_ms)
        time.sleep(settle)

    def type_field(self, x: int, y: int, text: str, *, clear: bool = False, settle: float = 1.0):
        self.click(x, y, 0.4)
        if clear:
            self.key("ctrl+a")
            self.key("backspace")
        self.type(text, settle=settle)

    # ---- serial (loader proof) --------------------------------------------------------------
    def serial_text(self) -> str:
        if not self.serial.exists():
            return ""
        t = self.serial.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
        t = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", t)
        # the illumos loader redraws its spinner with backspaces: collapse "x\b" pairs
        while "\b" in t or "\r" in t:
            t2 = re.sub(r"[^\n]\x08", "", t).replace("\r", "")
            if t2 == t:
                break
            t = t2
        return t

    def wait_serial(self, pattern: str, timeout: float = 300, *, poll: float = 2.0) -> str:
        rx = re.compile(pattern, re.I)
        deadline = time.time() + timeout
        while time.time() < deadline:
            txt = self.serial_text()
            if rx.search(txt):
                return txt
            time.sleep(poll)
        raise StepTimeout(f"serial {pattern!r} not seen in {timeout}s; tail={self.serial_text()[-400:]!r}")


def new_disk(path: pathlib.Path, gib: int) -> pathlib.Path:
    if path.exists():
        path.unlink()
    make_disk(path, gib)
    return path


def active_alloc_gib(disk: pathlib.Path) -> float:
    return disk.stat().st_blocks * 512 / (1 << 30)
