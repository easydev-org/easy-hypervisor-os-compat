#!/usr/bin/env python3
"""ubuntu — unattended install of Ubuntu 26.04 (Desktop) via subiquity autoinstall.

No GUI clicking, no OCR, no manual disk edits:
  * take the official Ubuntu Server ISO and remaster it with xorriso (`-boot_image any replay`
    keeps the El Torito UEFI entry intact) adding:
      /boot/grub/grub.cfg   -> `autoinstall ds=nocloud;s=/cdrom/ console=ttyS0`
      /autoinstall.yaml     -> the cloud-config (mirror, direct disk layout, ubuntu-desktop, ssh,
                               shutdown: poweroff)
      /user-data, /meta-data
  * boot it on ehyp (q35/OVMF/stdvga, virtio-blk disk, virtio-net on a real TAP provided by
    scripts/net_up.sh: bridge + dnsmasq DHCP/DNS + iptables MASQUERADE) so subiquity can reach the
    package mirror;
  * watch the serial console until the install completes and the guest powers off.

    python3 -m bake.linux.ubuntu --iso /work/iso/ubuntu-server.iso --work /work/bake/ubuntu
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.common import allocated_mib, log, make_disk, publish_raw_zst
from scripts.ehypctl import Ehyp, EhypError, StepTimeout

DISK_GB = 128

AUTOINSTALL = """#cloud-config
autoinstall:
  version: 1
  interactive-sections: []
  locale: en_US.UTF-8
  keyboard:
    layout: us
  identity:
    hostname: {hostname}
    username: {username}
    password: "{password}"
  ssh:
    install-server: true
    allow-pw: true
  storage:
    layout:
      name: direct
      match:
        path: /dev/vda
  shutdown: poweroff
  updates: security
  mirror: http://mirrors.aliyun.com/ubuntu
  packages:
    - ubuntu-desktop
    - openssh-server
  apt:
    # ubuntu-desktop only *recommends* firefox/thunderbird, which in 26.04 are snap-transition
    # stub debs whose preinst calls snapd inside the installer chroot and times out (dpkg rc=100).
    # Dropping recommends keeps the metapackage's real Depends (GNOME shell, gdm3, nautilus, ...).
    conf: |
      APT::Install-Recommends "false";
  late-commands:
    - curtin in-target -- systemctl enable ssh
    - curtin in-target -- systemctl set-default graphical.target
"""

GRUB_CFG = """set timeout=5
set default=0
menuentry "Autoinstall Ubuntu" {
    set gfxpayload=keep
    linux /casper/vmlinuz autoinstall ds=nocloud\\;s=/cdrom/ --- quiet console=ttyS0
    initrd /casper/initrd
}
"""


def remaster_autoinstall(src: pathlib.Path, out: pathlib.Path, *, hostname: str = "easyvm-ubuntu",
                         username: str = "vmuser", password: str = "admin1") -> pathlib.Path:
    """Copy the ISO with GRUB + autoinstall files swapped in (xorriso, no mount / no root)."""
    work = out.parent / "remaster"
    work.mkdir(parents=True, exist_ok=True)
    (work / "grub.cfg").write_text(GRUB_CFG)
    (work / "autoinstall.yaml").write_text(AUTOINSTALL.format(
        hostname=hostname, username=username, password=password))
    (work / "meta-data").write_text(f"instance-id: {hostname}\nlocal-hostname: {hostname}\n")
    if out.exists():
        out.unlink()
    subprocess.run([
        "xorriso", "-indev", str(src), "-outdev", str(out),
        "-boot_image", "any", "replay",
        "-map", str(work / "grub.cfg"), "/boot/grub/grub.cfg",
        "-map", str(work / "autoinstall.yaml"), "/autoinstall.yaml",
        "-map", str(work / "autoinstall.yaml"), "/user-data",
        "-map", str(work / "meta-data"), "/meta-data",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out


def machine_toml(work: pathlib.Path, disk: pathlib.Path, iso: pathlib.Path,
                 net_id: str = "0") -> str:
    return f'''machine = "q35"
firmware = "ovmf"
memory_mib = 4096
vcpus = 4
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{work}/serial.log"
serial_in = "{work}/serial.in"
cdroms = ["{iso}"]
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
tap = "ee{net_id}tap"
up = true
mac = ""
[input]
xhci = true
[irq]
allow_msi = true
allow_intx_fallback = true
'''


def strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)


def serial_text(serial: pathlib.Path) -> str:
    if not serial.exists():
        return ""
    raw = serial.read_bytes().replace(b"\x00", b"").replace(b"\r", b"\n")
    return strip_ansi(raw.decode("utf-8", "replace"))


def serial_send(work: pathlib.Path, text: str) -> None:
    """Write raw bytes into the guest COM1 RX queue via the serial_in file (ehyp tails it)."""
    with open(work / "serial.in", "ab", buffering=0) as f:
        f.write(text.encode())


def run(iso: pathlib.Path, work: pathlib.Path, *, disk_gb: int = DISK_GB,
        hostname: str = "easyvm-ubuntu", username: str = "vmuser",
        password: str = "admin1") -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = work / "disk.raw"
    make_disk(disk, disk_gb)
    auto_iso = work / "ubuntu-auto.iso"
    log(f"remastering {iso.name} -> {auto_iso.name}")
    remaster_autoinstall(iso, auto_iso, hostname=hostname, username=username, password=password)
    serial = work / "serial.log"
    for f in (serial, work / "serial.in"):
        if f.exists():
            f.unlink()
    net_id = os.environ.get("BAKE_NET_ID", "0")
    subprocess.run(["sh", str(ROOT / "scripts" / "net_up.sh"), net_id], check=True)
    eh = Ehyp(binary=os.environ.get("EHYP_BIN", str(ROOT / "bin" / "ehyp")), work=work / "ehyp")
    log(f"boot {auto_iso.name} -> {disk.name} (unattended autoinstall)")
    eh.start(machine_toml(work, disk, auto_iso, net_id))
    try:
        deadline = time.time() + 120 * 60
        finished = False
        dumped = False
        last_log = 0.0
        while time.time() < deadline:
            if eh._proc and eh._proc.poll() is not None:
                log("  ehyp exited (guest powered off)")
                finished = True
                break
            txt = serial_text(serial)
            if re.search(r"An error occurred\. Press enter to start a shell", txt) and not dumped:
                log("  subiquity error screen; collecting logs over the serial shell")
                dumped = True
                time.sleep(2)
                serial_send(work, "\r")
                time.sleep(3)
                for cmd in (
                    "ls /var/log/installer /var/log/installer/subiquity* > /dev/ttyS0 2>&1\r",
                    "grep -iE 'error|fail|E:|returned non-zero|exit status|Unable|not found' /var/log/installer/subiquity-server-debug.log /var/log/installer/curtin-install.log 2>&1 | tail -60 > /dev/ttyS0\r",
                    "tail -80 /var/log/installer/curtin-install.log > /dev/ttyS0 2>&1\r",
                    "echo ==DBG-DONE== > /dev/ttyS0\r",
                ):
                    serial_send(work, cmd)
                    time.sleep(3)
                time.sleep(5)
                tail = serial_text(serial)
                i = tail.rfind("==DBG-DONE==")
                log("  ---- guest debug log ----\n" + tail[max(0, i - 12000):i + 20] + "\n  ---- end guest debug log ----")
            if re.search(r"Power down|reboot: Power down|system is going down|Reached target.*(Power-Off|Shutdown)", txt, re.I):
                log("  serial reports the install finished / powered down")
                finished = True
                time.sleep(10)
                break
            if time.time() - last_log > 30:
                tail = txt[-200:].replace("\n", " | ")
                log(f"  installing... ({allocated_mib(disk)} MiB on disk) serial: {tail[-120:]}")
                last_log = time.time()
            time.sleep(5)
        if not finished:
            raise StepTimeout("unattended install did not finish in 120 minutes")
    finally:
        try:
            eh.screenshot(work / "final-screen.png")
        except Exception:
            pass
        eh.close()
    log(f"done: {disk} ({allocated_mib(disk)} MiB allocated)")
    if allocated_mib(disk) < 512:
        raise EhypError("disk too small after install")
    return disk


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--disk-gb", type=int, default=DISK_GB)
    ap.add_argument("--hostname", default="easyvm-ubuntu")
    ap.add_argument("--user", default="vmuser")
    ap.add_argument("--password", default="admin1")
    ap.add_argument("--publish", action="store_true")
    args = ap.parse_args()
    disk = run(pathlib.Path(args.iso), pathlib.Path(args.work), disk_gb=args.disk_gb,
               hostname=args.hostname, username=args.user, password=args.password)
    if args.publish:
        out = pathlib.Path(args.work) / "disk.raw.zst"
        publish_raw_zst(disk, out)
        log(f"published {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
