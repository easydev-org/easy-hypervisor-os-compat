#!/usr/bin/env python3
"""Shared helpers for the hand-driven ehyp bake scripts (no walk engine, no easyvm).

Page identity is OCR text (tesseract reads the screen at whatever resolution the guest picked),
clicks use coordinates measured at 1920x1080 and scaled to the live framebuffer.
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import time

from scripts.ehypctl import Ehyp, EhypError, Frame, StepTimeout

PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15
DESIGN = (1920, 1080)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def make_disk(path: pathlib.Path, gib: int) -> None:
    if not path.exists():
        subprocess.run(["truncate", "-s", f"{gib}G", str(path)], check=True)


def ocr(fr: Frame, rect=None) -> str:
    """Tesseract text of the frame (optionally a crop, in 1920x1080 design space)."""
    img = fr.image
    if rect is not None:
        sx, sy = fr.width / DESIGN[0], fr.height / DESIGN[1]
        x1, y1, x2, y2 = rect
        img = img.crop((int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy)))
    img = img.resize((img.width * 2, img.height * 2))
    tmp = pathlib.Path("/tmp") / "ocr.png"
    img.save(tmp)
    r = subprocess.run(["tesseract", str(tmp), "stdout", "--psm", "6"],
                       capture_output=True, text=True)
    return " ".join(r.stdout.lower().split())


def click_d(eh: Ehyp, x: int, y: int) -> None:
    """Click a point measured at 1920x1080, scaled to the guest's current framebuffer."""
    fr = eh.screenshot()
    eh.click(int(x * fr.width / DESIGN[0]), int(y * fr.height / DESIGN[1]))


def type_d(eh: Ehyp, x: int, y: int, text: str, *, clear: bool = True, settle: float = 1.0) -> None:
    click_d(eh, x, y)
    time.sleep(0.4)
    if clear:
        eh.key("ctrl+a")
        time.sleep(0.3)
        eh.key("backspace")
        time.sleep(0.3)
    eh.type(text)
    time.sleep(settle)


def wait_page(eh: Ehyp, patterns, work: pathlib.Path, *, timeout: float = 180,
              poll: float = 3.0, desc: str = "") -> str:
    """Wait until the OCR text matches any of `patterns` (regex, case-insensitive)."""
    deadline = time.time() + timeout
    rx = [re.compile(p, re.I) for p in patterns]
    last = ""
    while time.time() < deadline:
        fr = eh.screenshot()
        eh.move(fr.width // 2, 6)
        time.sleep(0.6)
        fr = eh.screenshot()
        txt = ocr(fr)
        last = txt
        for r in rx:
            if r.search(txt):
                (work / "last-ocr.txt").write_text(txt)
                return txt
        time.sleep(poll)
    (work / f"timeout-{desc or 'page'}.png").write_bytes(fr.png)
    (work / f"timeout-{desc or 'page'}.txt").write_text(last)
    raise StepTimeout(f"page {desc or patterns} not matched in {timeout}s; ocr={last[:200]!r}")


def allocated_mib(path: pathlib.Path) -> int:
    return (path.stat().st_blocks * 512) // (1 << 20)


def publish_raw_zst(disk: pathlib.Path, out: pathlib.Path) -> None:
    """Sparse raw disk -> zstd, keeping the holes."""
    if out.exists():
        out.unlink()
    subprocess.run(["zstd", "-T0", "-3", "--sparse", "-f", "-q", str(disk), "-o", str(out)],
                   check=True)
