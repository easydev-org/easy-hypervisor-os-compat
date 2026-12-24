#!/usr/bin/env python3
"""freebsd.py — bake a bootable FreeBSD 15.1 disk (auto-login root shell) from the official disc1 ISO.

The FreeBSD disc1 ISO is a complete live FreeBSD tree (bin/sbin/lib/usr/boot/kernel/etc) rather than
installer sets, and its UFS2 filesystem + GPT layout + boot loader can only be created by FreeBSD's
own tools. So we boot the `bsd-bootstrap-freebsd` appliance (ChrootOS) under ehyp with the target disk
as the second virtio-blk disk, mount a data CD carrying a tar of the ISO tree (host-side patched with
an auto-login getty, rc.conf/rc.local/fstab/loader.conf), and in the mother:

    gpart create -s gpt vtbd1 ; gpart add -t efi ; gpart add -t freebsd-ufs -l rootfs
    newfs_msdos /dev/vtbd1p1 ; newfs -U /dev/vtbd1p2
    tar -xzpf rootfs.tar.gz -C /mnt/root
    cp /mnt/root/boot/loader.efi -> ESP /EFI/BOOT/BOOTX64.EFI
    set root password (pw usermod root -h 0) and rebuild pwd.db (pwd_mkdb)

The target then boots on its own: UEFI -> loader.efi -> kernel -> UFS2 root -> getty auto-logs root
in on the serial console (`gettytab` `al.115200` entry) and `/etc/rc.local` prints FBSHELL_READY.

Usage:
    python3 -u -m bake.bsd.freebsd --iso /work/iso/freebsd.iso --mother /work/mother-freebsd.img \
        --work /work/bake/freebsd --ehyp /work/oscompat/bin/ehyp [--disk-gb 16]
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

FB_BUILD = r'''#!/bin/sh
set -x
echo FB_BUILD_START
gpart create -s gpt vtbd1 || exit 11
gpart add -t efi -s 260M vtbd1 || exit 12
gpart add -t freebsd-ufs -l rootfs vtbd1 || exit 13
newfs_msdos -F 16 -L EFI /dev/vtbd1p1 || exit 16
newfs -U /dev/vtbd1p2 || exit 17
mkdir -p /mnt/esp /mnt/root
mount /dev/vtbd1p2 /mnt/root || exit 18
tar -xzpf /mnt/cd/rootfs.tar.gz -C /mnt/root || exit 19
echo FB_TAR_DONE
# root password: admin1 (pw(8) hashes with libcrypt for the target's master.passwd)
echo admin1 | chroot /mnt/root /usr/sbin/pw usermod root -h 0 || exit 20
chroot /mnt/root /usr/sbin/pwd_mkdb -p /etc/master.passwd || exit 21
chroot /mnt/root /bin/sh -c 'echo FB_CHROOT_OK; id' || exit 22
sync
umount /mnt/root || exit 23
mount_msdosfs /dev/vtbd1p1 /mnt/esp || exit 24
mkdir -p /mnt/esp/EFI/BOOT
# loader.efi from the baked root tree
mount /dev/vtbd1p2 /mnt/root || exit 25
cp /mnt/root/boot/loader.efi /mnt/esp/EFI/BOOT/BOOTX64.EFI || exit 26
sync
umount /mnt/root || exit 27
umount /mnt/esp || exit 28
sync
echo FB_BUILD_DONE_$?
'''

RC_CONF = '''hostname="easyvm-freebsd"
sshd_enable="NO"
sendmail_enable="NONE"
sendmail_submit_enable="NO"
sendmail_outbound_enable="NO"
sendmail_msp_queue_enable="NO"
dumpdev="NO"
syslogd_enable="NO"
cron_enable="NO"
'''

RC_LOCAL = '''#!/bin/sh
# auto-login root shell on the serial console (ttyu0, gettytab al.115200) / VGA (ttyv0, al.Pc)
echo "FBSHELL_READY $(uname -sr) console=$(sysctl -n kern.consdev 2>/dev/null)" > /dev/console
'''

FSTAB = '''/dev/gpt/rootfs / ufs rw 1 1
'''

TTYS = r'''console	none				unknown	off secure
ttyv0	"/usr/libexec/getty al.Pc"	xterm	onifexists secure
ttyv1	"/usr/libexec/getty Pc"		xterm	onifexists secure
ttyv2	"/usr/libexec/getty Pc"		xterm	onifexists secure
ttyv3	"/usr/libexec/getty Pc"		xterm	onifexists secure
ttyv4	"/usr/libexec/getty Pc"		xterm	onifexists secure
ttyv5	"/usr/libexec/getty Pc"		xterm	onifexists secure
ttyv6	"/usr/libexec/getty Pc"		xterm	onifexists secure
ttyv7	"/usr/libexec/getty Pc"		xterm	onifexists secure
ttyv8	"/usr/local/bin/xdm -nodaemon"	xterm	off secure
ttyu0	"/usr/libexec/getty al.115200"	vt100	onifconsole secure
ttyu1	"/usr/libexec/getty 3wire"	vt100	onifconsole secure
ttyu2	"/usr/libexec/getty 3wire"	vt100	onifconsole secure
ttyu3	"/usr/libexec/getty 3wire"	vt100	onifconsole secure
dcons	"/usr/libexec/getty std.115200"	vt100	off secure
xc0	"/usr/libexec/getty Pc"		xterm	onifconsole secure
rcons	"/usr/libexec/getty std.115200"	vt100	onifconsole secure
'''

LOADER_CONF = '''autoboot_delay="1"
beastie_disable="YES"
console="comconsole,vidconsole"
boot_serial="YES"
'''


def send_slow(serial_in: pathlib.Path, s: str, *, chunk: int = 8, delay: float = 0.1) -> None:
    b = s.encode()
    for i in range(0, len(b), chunk):
        with open(serial_in, "ab", buffering=0) as f:
            f.write(b[i:i + chunk])
        time.sleep(delay)


def bake(iso: pathlib.Path, mother: pathlib.Path, work: pathlib.Path, ehyp_bin: str,
         disk_gb: int = 16) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    tree = work / "root"
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)
    log("extracting the FreeBSD ISO live tree (host side)")
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", "/", str(tree)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # the offline package repository is optional content and only inflates the image
    shutil.rmtree(tree / "usr/freebsd-packages", ignore_errors=True)
    # host-side configuration overlay (resolv.conf/motd are dangling symlinks on the ISO)
    etc = tree / "etc"
    def w(name: str, text: str, mode: int = 0o644) -> None:
        path = etc / name
        if path.is_symlink():
            path.unlink()
        path.write_text(text)
        path.chmod(mode)
    w("rc.conf", RC_CONF)
    w("rc.local", RC_LOCAL, 0o755)
    w("fstab", FSTAB)
    w("ttys", TTYS)
    w("hostname", "easyvm-freebsd\n")
    w("resolv.conf", "nameserver 10.0.2.3\n")
    w("motd", "Welcome to FreeBSD (easyvm auto-login shell)\n")
    (tree / "boot" / "loader.conf").write_text(LOADER_CONF)
    tarball = work / "rootfs.tar.gz"
    log("packing rootfs.tar.gz")
    subprocess.run(["tar", "-czpf", str(tarball), "-C", str(tree), "."], check=True)
    shutil.rmtree(tree, ignore_errors=True)

    cddir = work / "cd"
    if cddir.exists():
        shutil.rmtree(cddir)
    cddir.mkdir(parents=True)
    os.link(tarball, cddir / "rootfs.tar.gz")
    (cddir / "fb_build.sh").write_text(FB_BUILD)
    (cddir / "fb_build.sh").chmod(0o755)
    data_iso = work / "cd.iso"
    if data_iso.exists():
        data_iso.unlink()
    log("building the data CD")
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-R", "-J", "-V", "FBMEDIA",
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
        send_slow(serial_in, "sh /mnt/cd/fb_build.sh\n")
        log("building FreeBSD UFS root disk in the mother (rootfs from the CD)")
        if not wait_for(r"FB_BUILD_DONE", 2400):
            tail = text()[-3000:]
            raise RuntimeError(f"FreeBSD build did not finish:\n{tail}")
        log("FreeBSD build completed")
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
    ap.add_argument("--disk-gb", type=int, default=16)
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                args.ehyp, args.disk_gb)
    log(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
