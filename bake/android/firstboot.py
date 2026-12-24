#!/usr/bin/env python3
"""firstboot.py — first-boot configuration pass for a freshly baked BlissOS disk.

A newly baked BlissOS 16.9.7 disk boots straight into Android, but Android's first run puts a
"Select a Home app" chooser in front of the launcher (Taskbar for Bliss OS / Launcher3 / Smart Dock)
and the idle screen turns off after ~30s.  This pass boots the disk once under ehyp with the same
machine shape the smoke stage uses, waits for the chooser by its frame signature (a dark screen with
a small bright dialog: nonblack 0.05..0.35, colorful < 0.03), clicks "Taskbar for Bliss OS" and
"Always" immediately, waits for the launcher, and stops the VM (disk changed in place).

    python3 -u -m bake.android.firstboot --disk /work/bake/blissos/disk.raw --work /work/bake/blissos-fb
"""
from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.android.blissos import machine_cfg
from bake.common import log
from scripts.ehypctl import Ehyp, StepTimeout


def ocr(im) -> str:
    tmp = pathlib.Path("/tmp/bliss-fb-ocr.png")
    im.save(tmp)
    r = subprocess.run(["tesseract", str(tmp), "stdout", "--psm", "6"],
                       capture_output=True, text=True)
    return " ".join(r.stdout.lower().split())


def stats(im):
    import numpy as np
    a = np.asarray(im.convert("RGB")).astype(int)
    nonblack = float((a.sum(2) > 30).mean())
    sat = a.max(2) - a.min(2)
    colorful = float(((sat > 30) & (a.sum(2) > 60)).mean())
    q = (a // 32).reshape(-1, 3)
    uniq = len(np.unique(q[:, 0] * 64 + q[:, 1] * 8 + q[:, 2]))
    return nonblack, colorful, uniq, float(a.mean())


def firstboot(disk: pathlib.Path, work: pathlib.Path, ehyp_bin: str) -> None:
    work.mkdir(parents=True, exist_ok=True)
    eh = Ehyp(binary=ehyp_bin, work=work / "ehyp")
    log("booting the BlissOS disk for first-boot configuration")
    eh.start(machine_cfg(work, disk))
    try:
        from PIL import Image
        import io
        deadline = time.time() + 180
        chooser_clicked = False
        n = 0
        while time.time() < deadline:
            try:
                fr = eh.screenshot()
                im = Image.open(io.BytesIO(fr.png))
                nb, col, uniq, mean = stats(im)
            except Exception as e:  # noqa: BLE001
                log(f"  screenshot error: {e}")
                time.sleep(2)
                continue
            n += 1
            if n % 3 == 0:
                log(f"  [{n*2}s] {fr.width}x{fr.height} nonblack={nb:.3f} col={col:.3f} uniq={uniq}")
            # chooser frame: dark screen + small centred dialog; OCR confirms it (the lockscreen
            # early in boot also has a bright clock, but not the chooser words)
            txt = ocr(im) if nb > 0.01 else ""
            if not chooser_clicked and ("home app" in txt or "taskbar" in txt or "launcher3" in txt):
                log(f"home-app chooser detected; clicking Taskbar + Always ({txt[:60]!r})")
                eh.click(int(666 * fr.width / 1920), int(722 * fr.height / 1088))
                time.sleep(2)
                eh.click(int(1238 * fr.width / 1920), int(986 * fr.height / 1088))
                chooser_clicked = True
                time.sleep(8)
                continue
            if chooser_clicked and nb >= 0.50 and col >= 0.02 and uniq >= 64:
                im.save(work / "desktop.png")
                log(f"desktop reached: nonblack={nb:.3f} colorful={col:.3f} uniq={uniq}")
                time.sleep(4)
                break
            time.sleep(2)
        else:
            eh.screenshot(work / "timeout.png")
            raise StepTimeout("Android desktop never appeared during firstboot")
        log("first boot configured; stopping the VM (disk written in place)")
        try:
            eh.cmd({"command": "stop"})
        except Exception:  # noqa: BLE001
            pass
        time.sleep(4)
    finally:
        try:
            eh.screenshot(work / "last.png")
        except Exception:  # noqa: BLE001
            pass
        eh.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--disk", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--ehyp", default=os.environ.get("EHYP_BIN", "/work/oscompat/bin/ehyp"))
    args = ap.parse_args()
    firstboot(pathlib.Path(args.disk), pathlib.Path(args.work), args.ehyp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
