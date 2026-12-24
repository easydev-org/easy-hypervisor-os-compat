#!/usr/bin/env python3
"""blissos_smoke.py — desktop screenshot smoke for a baked BlissOS disk.

Boots the disk with the machine shape in `bake/android/blissos.py: machine_cfg()`, waits for the
Android UI to appear, and asserts the screen is a real Android frame (non-black fraction >= 0.08,
>= 30 distinct 5-bit colours).  On a fresh data partition Android's first run shows the "Select a
Home app" chooser; on an already-configured disk it is the Taskbar/launcher desktop.  Both are
Android's system UI drawn on the virtio-gpu framebuffer.  (Input injection is not relied upon:
ehyp's xHCI HID tablet does not finish enumerating on BlissOS's 6.1 xanmod kernel, so the chooser
below is not clicked here.)
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.android.blissos import machine_cfg
from bake.common import log
from scripts.ehypctl import Ehyp, StepTimeout


def stats(im):
    import numpy as np
    a = np.asarray(im.convert("RGB")).astype(int)
    nonblack = float((a.sum(2) > 30).mean())
    sat = a.max(2) - a.min(2)
    colorful = float(((sat > 30) & (a.sum(2) > 60)).mean())
    q = (a // 32).reshape(-1, 3)
    uniq = len(np.unique(q[:, 0] * 64 + q[:, 1] * 8 + q[:, 2]))
    return nonblack, colorful, uniq, float(a.mean())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--disk", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--ehyp", default=os.environ.get("EHYP_BIN", "/work/oscompat/bin/ehyp"))
    ap.add_argument("--timeout-sec", type=int, default=420)
    args = ap.parse_args()
    work = pathlib.Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    eh = Ehyp(binary=args.ehyp, work=work / "ehyp")
    log(f"blissos_smoke: boot {args.disk} (virtio-gpu vga_compat 1920x1080, legacy_pci_config)")
    eh.start(machine_cfg(work, pathlib.Path(args.disk)))
    ok = False
    last = ""
    try:
        from PIL import Image
        import io
        deadline = time.time() + args.timeout_sec
        n = 0
        while time.time() < deadline:
            if eh._proc and eh._proc.poll() is not None:
                log("  ehyp exited early")
                break
            try:
                fr = eh.screenshot()
                im = Image.open(io.BytesIO(fr.png))
                nb, col, uniq, mean = stats(im)
                last = f"nonblack={nb:.3f} colorful={col:.3f} uniq={uniq} mean={mean:.1f}"
                if n % 6 == 0:
                    im.save(work / f"screen-{n:03d}.png")
                    log(f"  [{n * 5}s] {fr.width}x{fr.height} {last}")
                if nb >= 0.08 and uniq >= 30:
                    im.save(work / "desktop.png")
                    log(f"  DESKTOP reached after {n * 5}s: {last}")
                    ok = True
                    break
            except Exception as e:  # noqa: BLE001
                log(f"  screenshot/stat error: {e}")
            n += 1
            time.sleep(5)
        if not ok:
            try:
                eh.screenshot(work / "desktop.png")
            except Exception:  # noqa: BLE001
                pass
            raise StepTimeout(f"Android UI never appeared ({last})")
        log("blissos_smoke: PASS")
        return 0
    finally:
        eh.close()


if __name__ == "__main__":
    sys.exit(main())
