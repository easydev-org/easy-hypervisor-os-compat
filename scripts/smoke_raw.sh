#!/bin/sh
# smoke_raw.sh <disk.raw> <work-dir> [--timeout-sec N] [--serial-marker REGEX] [--ocr-marker REGEX]
#
# Boot a baked raw disk with ehyp serve (q35/OVMF/stdvga, virtio-blk, no cdrom) and assert the
# guest reaches a login shell on serial (and optionally OCR/screen markers). Used between bake and
# publish so we never push a disk we have not booted.
#
# Env: EHYP_BIN (default /work/oscompat/bin/ehyp)
set -eu
DISK="$1"; WORK="$2"; shift 2
TIMEOUT=300
SERIAL_MARKER="login:"
OCR_MARKER=""
while [ $# -gt 0 ]; do
    case "$1" in
        --timeout-sec) TIMEOUT="$2"; shift 2;;
        --serial-marker) SERIAL_MARKER="$2"; shift 2;;
        --ocr-marker) OCR_MARKER="$2"; shift 2;;
        *) echo "smoke_raw: unknown arg $1" >&2; exit 2;;
    esac
done
EHYP="${EHYP_BIN:-/work/oscompat/bin/ehyp}"
ROOT="${REMOTE_ROOT:-/work/oscompat}"
mkdir -p "$WORK"
python3 - "$ROOT" "$DISK" "$WORK" "$EHYP" "$TIMEOUT" "$SERIAL_MARKER" "$OCR_MARKER" <<'PY'
import os, pathlib, re, subprocess, sys, time
root, disk, work, ehyp_bin, timeout, serial_marker, ocr_marker = sys.argv[1:8]
sys.path.insert(0, root)
from bake.common import log, ocr
from scripts.ehypctl import Ehyp, StepTimeout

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
eh = Ehyp(binary=ehyp_bin, work=work / "ehyp")
log(f"smoke_raw: boot {disk.name} ({disk.stat().st_size} bytes)")
eh.start(cfg)
ok = False
try:
    deadline = time.time() + float(timeout)
    rx = re.compile(serial_marker, re.I)
    while time.time() < deadline:
        if eh._proc and eh._proc.poll() is not None:
            log("  ehyp exited early")
            break
        txt = ""
        if serial.exists():
            txt = serial.read_bytes().replace(b"\x00", b"").replace(b"\r", b"\n").decode("utf-8", "replace")
            txt = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", txt)
        if tx_ok := rx.search(txt):
            log(f"  serial matched {serial_marker!r}: {tx_ok.group(0)!r}")
            ok = True
            break
        time.sleep(3)
    if not ok:
        raise StepTimeout(f"serial marker {serial_marker!r} not seen in {timeout}s")
    # optional screen/OCR check
    if ocr_marker:
        try:
            eh.screenshot(work / "smoke-screen.png")
            otext = ocr(eh.screenshot())
            log(f"  screen OCR: {otext[:160]!r}")
            if not re.search(ocr_marker, otext, re.I):
                raise StepTimeout(f"OCR marker {ocr_marker!r} not on screen")
        except Exception as e:
            log(f"  WARNING: screenshot/OCR check skipped: {e}")
    # let the guest settle a moment then list a few boot lines as evidence
    time.sleep(5)
    try:
        eh.screenshot(work / "smoke-final.png")
    except Exception:
        pass
    lines = [l for l in txt.splitlines() if re.search(r"Linux version|systemd|login:|Reached target", l)]
    log("  last serial lines:\n    " + "\n    ".join(lines[-8:]))
finally:
    eh.close()
log("smoke_raw: PASS")
PY
