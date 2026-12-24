#!/usr/bin/env python3
"""ghostbsd.py — bake a bootable GhostBSD 26.3 desktop disk from the official ISO inside ehyp.

The GhostBSD ISO carries a complete ZFS root dataset as a `zfs send` stream at /data/system.img
(pool name `ghostbsd`, full MATE desktop included). Linux has no ZFS, so we boot the
`bsd-bootstrap-freebsd` appliance (ChrootOS) under ehyp with the target disk as the second
virtio-blk disk, mount a data CD carrying /data/system.img and a helper script, and in the mother:

    gpart create -s gpt vtbd1
    gpart add -t efi -s 260M vtbd1 ; gpart add -t freebsd-zfs vtbd1
    newfs_msdos -F 16 -L EFI /dev/vtbd1p1
    zpool create -R /mnt -O compression=zstd ghostbsd /dev/vtbd1p2
    dd if=/cdrom/system.img | zfs recv -F ghostbsd
    cp <pool>/boot/loader.efi -> ESP /EFI/BOOT/BOOTX64.EFI
    write a loader.conf asking for zfs root and the received pool's dataset

The target disk then boots on its own via UEFI -> loader.efi -> ZFS `ghostbsd` -> MATE.

Usage:
    python3 -u -m bake.bsd.ghostbsd --iso /work/iso/ghostbsd.iso --mother /work/mother-freebsd.img \
        --work /work/bake/ghostbsd --ehyp /work/oscompat/bin/ehyp [--disk-gb 32]
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

from bake.common import log, make_disk
from scripts.ehypctl import Ehyp

GB_BUILD = r'''#!/bin/sh
set -x
echo GB_BUILD_START
kldload zfs 2>/dev/null || true
sleep 2
gpart create -s gpt vtbd1 || exit 11
gpart add -t efi -s 260M vtbd1 || exit 12
gpart add -t freebsd-zfs vtbd1 || exit 13
newfs_msdos -F 16 -L EFI /dev/vtbd1p1 || exit 16
mkdir -p /mnt/esp /zroot
zpool create -f -R /zroot -O compression=zstd ghostbsd /dev/vtbd1p2 || exit 17
zfs set mountpoint=/ ghostbsd || exit 18
dd if=/mnt/cd/system.img bs=1M status=none | zfs recv -F ghostbsd || exit 19
echo GB_RECV_DONE
# the stream carries its build-time mountpoint (/usr/local/ghostbsd-build/release); because the
# pool was created with -R /zroot it is mounted at /zroot/usr/local/ghostbsd-build/release
TREE=/zroot/usr/local/ghostbsd-build/release
ls $TREE/boot | head
mount_msdosfs /dev/vtbd1p1 /mnt/esp || exit 20
mkdir -p /mnt/esp/EFI/BOOT
cp $TREE/boot/loader.efi /mnt/esp/EFI/BOOT/BOOTX64.EFI || exit 21
# kernel console + root pool for the standalone disk
cat >> $TREE/boot/loader.conf <<'LC'
autoboot_delay="1"
beastie_disable="YES"
console="comconsole"
boot_serial="YES"
zfs_load="YES"
vfs.root.mountfrom="zfs:ghostbsd"
LC
sync
umount /mnt/esp || exit 22
echo GB_ESP_DONE
zfs unmount ghostbsd 2>/dev/null || true
zfs set mountpoint=/ ghostbsd || exit 24
zpool set bootfs=ghostbsd ghostbsd || exit 25
zpool export ghostbsd || exit 26
echo GB_BUILD_DONE_$?
'''


def send_slow(serial_in: pathlib.Path, s: str, *, chunk: int = 8, delay: float = 0.1) -> None:
    b = s.encode()
    for i in range(0, len(b), chunk):
        with open(serial_in, "ab", buffering=0) as f:
            f.write(b[i:i + chunk])
        time.sleep(delay)


def bake(iso: pathlib.Path, mother: pathlib.Path, work: pathlib.Path, ehyp_bin: str,
         disk_gb: int = 32) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    cddir = work / "cd"
    if cddir.exists():
        shutil.rmtree(cddir)
    cddir.mkdir(parents=True)
    log("extracting GhostBSD system.img from the ISO")
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                    "/data/system.img", str(cddir / "system.img")],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (cddir / "gb_build.sh").write_text(GB_BUILD)
    (cddir / "gb_build.sh").chmod(0o755)
    data_iso = work / "cd.iso"
    if data_iso.exists():
        data_iso.unlink()
    log("building the data CD")
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-R", "-J", "-V", "GBMEDIA",
                    "-o", str(data_iso), str(cddir)], check=True)

    target = work / "disk.raw"
    if target.exists():
        target.unlink()
    make_disk(target, disk_gb)
    serial = work / "serial.log"
    serial_in = work / "serial.in"
    for f in (serial, serial_in):
        if f.exists():
            f.unlink()
    cfg = f'''machine = "q35"
firmware = "ovmf"
memory_mib = 3072
vcpus = 2
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{serial}"
serial_in = "{serial_in}"
cdroms = ["{data_iso}"]
[[disks]]
path = "{mother}"
overlay = true
[[disks]]
path = "{target}"
overlay = false
[storage]
controller = "virtio-blk"
second_disk = "virtio-blk"
[display]
device = "stdvga"
width = 1024
height = 768
[network]
device = "virtio-net"
mac = "52:54:00:56:4d:01"
[input]
xhci = false
[irq]
allow_msi = true
allow_intx_fallback = true
'''
    eh = Ehyp(binary=ehyp_bin, work=work / "ehyp")
    log("booting the FreeBSD mother appliance")
    eh.start(cfg)

    def text() -> str:
        if not serial.exists():
            return ""
        t = serial.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
        return re.sub(r"[|\-/\\]\x08?", "", t)

    def wait_for(pat: str, timeout: float = 180) -> bool:
        d = time.time() + timeout
        rx = re.compile(pat)
        while time.time() < d:
            if rx.search(text()):
                return True
            time.sleep(1.5)
        return False

    try:
        if not wait_for(r"\n# |# $", 420):
            raise RuntimeError("FreeBSD mother never reached the shell prompt; serial tail:\n" + text()[-2500:])
        time.sleep(1)
        send_slow(serial_in, "\n"); time.sleep(2)
        send_slow(serial_in, "mount -u -w /; mkdir -p /mnt/cd; mount -t cd9660 /dev/cd0 /mnt/cd\n")
        time.sleep(4)
        send_slow(serial_in, "sh /mnt/cd/gb_build.sh\n")
        log("building GhostBSD ZFS root disk in the mother (system.img from the CD)")
        if not wait_for(r"GB_BUILD_DONE", 3000):
            tail = text()[-3000:]
            raise RuntimeError(f"GhostBSD build did not finish:\n{tail}")
        log("GhostBSD build completed")
    finally:
        try:
            eh.screenshot(work / "mother-last.png")
        except Exception:
            pass
        eh.close()
    return target


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--mother", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--ehyp", default=os.environ.get("EHYP_BIN", "/work/oscompat/bin/ehyp"))
    ap.add_argument("--disk-gb", type=int, default=32)
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                args.ehyp, args.disk_gb)
    log(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
