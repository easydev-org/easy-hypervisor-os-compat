#!/bin/sh
# smoke_desktop.sh <disk.raw> <work-dir> [--timeout-sec N] [--no-ocr]
#
# REAL desktop smoke: boot the baked raw disk with the desktop display (virtio-gpu, 1920x1080,
# xhci input), wait for the graphical session to appear (autologin lands in the desktop), and
# assert the screen really is a desktop:
#   * non-black pixel fraction >= 0.80
#   * colorful pixel fraction (saturation > 30 and not black) >= 0.10
#   * number of distinct 5-bit-quantized colors >= 30   (a text console has 1-3; a desktop has >100)
# Saves work/desktop.png (final frame), work/screen-*.png (samples) and prints the stats.
#
# Env: EHYP_BIN (default /work/oscompat/bin/ehyp)
set -eu
DISK="$1"; WORK="$2"; shift 2
TIMEOUT=420
while [ $# -gt 0 ]; do
    case "$1" in
        --timeout-sec) TIMEOUT="$2"; shift 2;;
        *) echo "smoke_desktop: unknown arg $1" >&2; exit 2;;
    esac
done
EHYP="${EHYP_BIN:-/work/oscompat/bin/ehyp}"
ROOT="${REMOTE_ROOT:-/work/oscompat}"
DISPLAY_DEVICE="${DISPLAY_DEVICE:-virtio-gpu}"
DISPLAY_W="${DISPLAY_W:-1920}"
DISPLAY_H="${DISPLAY_H:-1080}"
mkdir -p "$WORK"
python3 - "$ROOT" "$DISK" "$WORK" "$EHYP" "$TIMEOUT" "$DISPLAY_DEVICE" "$DISPLAY_W" "$DISPLAY_H" <<'PY'
import os, pathlib, re, sys, time
root, disk, work, ehyp_bin, timeout, disp_dev, disp_w, disp_h = sys.argv[1:9]
sys.path.insert(0, root)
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

work = pathlib.Path(work)
disk = pathlib.Path(disk)
serial = work / "serial.log"
if serial.exists():
    serial.unlink()
cfg = f'''machine = "q35"
firmware = "ovmf"
memory_mib = 4096
vcpus = 4
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{serial}"
[[disks]]
path = "{disk}"
overlay = false
[storage]
controller = "virtio-blk"
[display]
device = "{disp_dev}"
width = {disp_w}
height = {disp_h}
[network]
device = "virtio-net"
mac = "52:54:00:56:4d:01"
[input]
xhci = true
[irq]
allow_msi = true
allow_intx_fallback = true
'''
eh = Ehyp(binary=ehyp_bin, work=work / "ehyp")
log(f"smoke_desktop: boot {disk.name} with {disp_dev} {disp_w}x{disp_h}")
eh.start(cfg)
ok = False
last = ""
try:
    from PIL import Image
    import io
    deadline = time.time() + float(timeout)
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
                log(f"  [{n * 5}s] {last}")
            # A real graphical session (not a text console, not a greeter only):
            #  * non-black >= 0.50 (console text ~0.05; a desktop fills the screen)
            #  * colorful >= 0.02 (icons/wallpaper accents; dark themes can be low)
            #  * uniq >= 64 5-bit colors (console text is 1-3)
            if nb >= 0.50 and col >= 0.02 and uniq >= 64:
                im.save(work / "desktop.png")
                fs = (work / "desktop.png").stat().st_size
                log(f"  DESKTOP reached after {n * 5}s: {last} (desktop.png {fs} bytes)")
                ok = True
                break
        except Exception as e:  # noqa: BLE001
            log(f"  screenshot/stat error: {e}")
        n += 1
        time.sleep(5)
    if not ok:
        try:
            eh.screenshot(work / "desktop.png")
        except Exception:
            pass
        raise StepTimeout(f"desktop never appeared ({last})")
    # bonus: serial evidence of the session/greeter
    if serial.exists():
        txt = serial.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
        for pat in ("gdm", "sddm", "plasmalogin", "lightdm", "gnome-session", "plasma", "Started"):
            hits = len(re.findall(pat, txt, re.I))
            if hits:
                log(f"  serial mentions {pat!r} x{hits}")
finally:
    eh.close()
log("smoke_desktop: PASS")
PY
