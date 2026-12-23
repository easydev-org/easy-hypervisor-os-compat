#!/usr/bin/env python3
"""probe_serial.py — boot an existing raw disk with serial_in enabled and run shell commands over
the ttyS0 login (root / admin1), collecting output. Diagnostic only."""
import os, pathlib, re, sys, time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from bake.common import log
from scripts.ehypctl import Ehyp


def main() -> int:
    disk = pathlib.Path(sys.argv[1])
    work = pathlib.Path(sys.argv[2])
    cmds = sys.argv[3:]
    work.mkdir(parents=True, exist_ok=True)
    serial = work / "serial.log"
    sin = work / "serial.in"
    for f in (serial, sin):
        if f.exists():
            f.unlink()
    cfg = f'''machine = "q35"
firmware = "ovmf"
memory_mib = 4096
vcpus = 4
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{serial}"
serial_in = "{sin}"
[[disks]]
path = "{disk}"
overlay = false
[storage]
controller = "virtio-blk"
[display]
device = "virtio-gpu"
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
    eh = Ehyp(binary=os.environ.get("EHYP_BIN", str(ROOT / "bin" / "ehyp")), work=work / "ehyp")
    eh.start(cfg)

    def send(text: str) -> None:
        with open(sin, "ab", buffering=0) as f:
            f.write(text.encode())

    def text() -> str:
        if not serial.exists():
            return ""
        t = serial.read_bytes().replace(b"\x00", b"").replace(b"\r", b"\n").decode("utf-8", "replace")
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", t)

    try:
        deadline = time.time() + 180
        while time.time() < deadline and "login:" not in text():
            time.sleep(3)
        log("at login prompt; logging in as root")
        time.sleep(2)
        send("root\n")
        time.sleep(6)
        send("admin1\n")
        time.sleep(8)
        for i, c in enumerate(cmds):
            line = f"{c} > /dev/ttyS0 2>&1; echo ==CMD{i}==DONE > /dev/ttyS0"
            for j in range(0, len(line), 24):
                send(line[j:j + 24])
                time.sleep(0.5)
            send("\n")
            time.sleep(12)
        out = text()
        idx = out.rfind("==CMD0==")
        log("---- probe output ----\n" + out[idx:] if idx >= 0 else out[-4000:])
        eh.screenshot(work / "screen.png")
    finally:
        eh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
