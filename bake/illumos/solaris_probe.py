#!/usr/bin/env python3
"""solaris_probe.py — boot the Oracle Solaris 11.4 text-installer ISO in ehyp (OVMF/q35) and
report what the first screen / serial says. Used to decide how to drive the installer.
"""
from __future__ import annotations

import os, pathlib, subprocess, sys, time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from bake.common import log, make_disk
from scripts.ehypctl import Ehyp


def main() -> int:
    iso = pathlib.Path(sys.argv[1])
    work = pathlib.Path(sys.argv[2])
    disk_gb = int(sys.argv[3]) if len(sys.argv) > 3 else 32
    work.mkdir(parents=True, exist_ok=True)
    disk = work / "disk.raw"
    make_disk(disk, disk_gb)
    serial = work / "serial.log"
    if serial.exists():
        serial.unlink()
    xhci = os.environ.get("PROBE_XHCI", "false")
    storage_controller = os.environ.get("PROBE_STORAGE", "virtio-blk-legacy")
    cfg = f'''machine = "q35"
firmware = "ovmf"
memory_mib = 4096
vcpus = 4
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{serial}"
cdroms = ["{iso}"]
[[disks]]
path = "{disk}"
overlay = false
[storage]
controller = "{storage_controller}"
[display]
device = "stdvga"
width = 1024
height = 768
[network]
device = "virtio-net"
mac = "52:54:00:56:4d:01"
[input]
xhci = {xhci}
[irq]
allow_msi = true
allow_intx_fallback = true
'''
    eh = Ehyp(binary=os.environ.get("EHYP_BIN", str(ROOT / "bin" / "ehyp")), work=work / "ehyp")
    log("boot solaris installer")
    eh.start(cfg)
    try:
        for i in range(int(os.environ.get('PROBE_ITERS','90'))):
            time.sleep(5)
            try:
                fr = eh.screenshot(work / f"screen-{i:02d}.png")
            except Exception as e:
                log(f"  screenshot error {e}")
            txt = ""
            if serial.exists():
                txt = serial.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
            log(f"  [{i*5}s] serial={len(txt)}B tail={txt[-120:]!r}")
        try:
            eh.screenshot(work / "final.png")
        except Exception:
            pass
    finally:
        eh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
