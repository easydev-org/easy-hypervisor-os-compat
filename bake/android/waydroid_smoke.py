#!/usr/bin/env python3
"""waydroid_smoke.py — desktop screenshot smoke for a baked Debian 13 + Waydroid disk.

Boots the disk with the machine shape in `bake/android/waydroid.py: machine_cfg()` (virtio-gpu
1920x1080), waits for cage + waydroid to draw the LineageOS/Android system UI on the framebuffer,
and asserts the frame is a real Android screen (non-black fraction >= 0.50, colorful >= 0.02,
>= 64 distinct 5-bit colours — the same desktop bar as Linux).  A failed boot that leaves the
serial console or a black frame never passes.
"""
from __future__ import annotations

import argparse
import io
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.android.waydroid import machine_cfg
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
    ap.add_argument("--timeout-sec", type=int, default=900)
    ap.add_argument("--poll-sec", type=int, default=10)
    args = ap.parse_args()
    work = pathlib.Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    # First boot runs waydroid init offline and writes /var/lib/waydroid; smoke a SPARSE COPY so the
    # published disk stays pristine (a fresh disk initializes itself on the user's first boot too).
    src = pathlib.Path(args.disk)
    boot_disk = work / "smoke-disk.raw"
    if boot_disk.exists():
        boot_disk.unlink()
    subprocess.run(["cp", "--sparse=always", "--reflink=auto", str(src), str(boot_disk)], check=True)
    eh = Ehyp(binary=args.ehyp, work=work / "ehyp")
    log(f"waydroid_smoke: boot {src} via {boot_disk} (virtio-gpu 1920x1080)")
    eh.start(machine_cfg(work, boot_disk))
    ok = False
    last = ""
    stable = 0
    try:
        from PIL import Image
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
                    log(f"  [{n * args.poll_sec}s] {fr.width}x{fr.height} {last}")
                if nb >= 0.50 and col >= 0.02 and uniq >= 64:
                    stable += 1
                    if stable >= 2:
                        im.save(work / "desktop.png")
                        log(f"  ANDROID UI reached at {n * args.poll_sec}s: {last}")
                        ok = True
                        break
                else:
                    stable = 0
            except Exception as e:  # noqa: BLE001
                log(f"  screenshot/stat error: {e}")
            n += 1
            time.sleep(args.poll_sec)
        if not ok:
            try:
                eh.screenshot(work / "desktop.png")
            except Exception:  # noqa: BLE001
                pass
            raise StepTimeout(f"Android UI never appeared ({last})")
        log("waydroid_smoke: PASS")
        return 0
    finally:
        eh.close()
        boot_disk.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
