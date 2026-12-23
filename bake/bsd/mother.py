#!/usr/bin/env python3
"""mother.py — drive a booted BSD "mother" appliance through ehyp's serial console.

The BSDs cannot be assembled offline on Linux: OpenBSD FFS needs a disklabel + installboot,
FreeBSD UFS2 needs its bootstrap makefs / bootcode, and NetBSD's bootblocks are written by its own
tools. Each BSD therefore has a small bootable "mother" disk (the ChrootOS appliance, published in
this repo as `bsd-bootstrap-<os>`). Under ehyp we boot the mother, attach the target disk as a
second virtio-blk disk, serve the distro's sets over ehyp's `[share]` HTTP server, and run the
native tools (fdisk/disklabel/newfs/tar/installboot, or gpart/newfs/tar/boot0cfg) through the
serial console. The target disk is then booted on its own for the desktop smoke (see
`scripts/smoke_bsd_desktop.sh`).

Serial-input notes measured in this sandbox:
  * ehyp `serial_in` is a plain file the VMM tails into the UART RX queue; the UART FIFO is 16
    bytes, so bursts must be paced (8-byte chunks, ~0.15 s apart) or characters are dropped.
  * OpenBSD's mother lands in single-user with `Enter pathname of shell or RETURN for sh:` because
    its /etc/fstab is missing; the root fs is read-only until `mount -u -w /dev/sd0a /`.
  * The host share is reachable at 10.0.2.2:<share port> once the guest NIC is configured.
"""
from __future__ import annotations

import pathlib
import re
import socket
import time

from bake.common import log
from scripts.ehypctl import Ehyp


class Mother:
    def __init__(self, *, binary: str, mother_img: pathlib.Path, target_img: pathlib.Path,
                 share_dir: pathlib.Path, work: pathlib.Path, firmware: str = "ovmf",
                 memory_mib: int = 2048, display: str = "stdvga",
                 second_disk: str = "virtio-blk", extra_toml: str = "",
                 serial_baud_delay: float = 0.15, chunk: int = 8):
        self.work = work
        self.work.mkdir(parents=True, exist_ok=True)
        self.serial = work / "serial.log"
        self.serial_in = work / "serial.in"
        for f in (self.serial, self.serial_in):
            if f.exists():
                f.unlink()
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        cfg = f'''machine = "q35"
firmware = "{firmware}"
memory_mib = {memory_mib}
vcpus = 2
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{self.serial}"
serial_in = "{self.serial_in}"
[[disks]]
path = "{mother_img}"
overlay = true
[[disks]]
path = "{target_img}"
overlay = false
[storage]
controller = "virtio-blk"
second_disk = "{second_disk}"
[display]
device = "{display}"
width = 1024
height = 768
[network]
device = "virtio-net"
mac = "52:54:00:56:4d:01"
[share]
listen = "127.0.0.1:{self.port}"
dir = "{share_dir}"
[input]
xhci = true
[irq]
allow_msi = true
allow_intx_fallback = true
{extra_toml}
'''
        self.cfg = cfg
        self.eh = Ehyp(binary=binary, work=work / "ehyp")
        self.chunk = chunk
        self.delay = serial_baud_delay
        self._started = False

    def start(self) -> None:
        log("mother: booting")
        self.eh.start(self.cfg)
        self._started = True

    def close(self) -> None:
        try:
            self.eh.close()
        except Exception:
            pass

    def text(self) -> str:
        if not self.serial.exists():
            return ""
        t = self.serial.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
        # strip the spinner backspaces from the BSD boot loader
        return re.sub(r"[|\-/\\]\x08", "", t)

    def send(self, s: str, *, delay: float | None = None) -> None:
        d = self.delay if delay is None else delay
        for i in range(0, len(s), self.chunk):
            with open(self.serial_in, "ab", buffering=0) as f:
                f.write(s[i:i + self.chunk].encode())
            time.sleep(d)

    def wait(self, pattern: str, timeout: float = 180, *, poll: float = 1.5) -> bool:
        d = time.time() + timeout
        rx = re.compile(pattern)
        while time.time() < d:
            if rx.search(self.text()):
                return True
            time.sleep(poll)
        return False

    def run(self, cmd: str, *, wait: float = 4.0, echo: bool = True) -> None:
        if echo:
            log(f"mother$ {cmd[:120]}")
        self.send(cmd + "\n")
        time.sleep(wait)

    def run_marker(self, cmd: str, marker: str, *, timeout: float = 120, sleep: float = 1.0) -> str:
        before = self.text()
        self.run(cmd, wait=0.3)
        _ = before
        self.wait(marker, timeout=timeout)
        time.sleep(sleep)
        return self.text()

    def shot(self, path: pathlib.Path) -> None:
        try:
            self.eh.screenshot(path)
        except Exception:
            pass
