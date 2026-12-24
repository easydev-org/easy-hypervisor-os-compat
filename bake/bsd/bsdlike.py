#!/usr/bin/env python3
"""bsdlike.py — shared baker for FreeBSD-derived live ISOs (FreeBSD, MidnightBSD, HardenedBSD).

Each of these official ISOs is a complete live tree (bin/sbin/lib/usr/boot/kernel/etc); there are no
installer sets.  The UFS2 filesystem, GPT layout and boot loader can only be created with FreeBSD's
own tools, so we boot the `bsd-bootstrap-freebsd` appliance (ChrootOS) under ehyp with the target
disk as a second virtio-blk disk and a data CD carrying a tar of the ISO tree (host-side patched with
an auto-login getty, rc.conf/rc.local/fstab/ttys/loader.conf).  In the mother:

    gpart create -s gpt vtbd1 ; gpart add -t efi ; gpart add -t freebsd-ufs -l rootfs
    newfs_msdos /dev/vtbd1p1 ; newfs -U /dev/vtbd1p2
    tar -xzpf rootfs.tar.gz -C /mnt/root
    cp /mnt/root/boot/loader.efi -> ESP /EFI/BOOT/BOOTX64.EFI
    set root password (pw usermod root -h 0) and rebuild pwd.db (pwd_mkdb)

The target boots on its own: UEFI -> loader.efi -> kernel -> UFS2 root -> getty auto-logs root in on
the serial console (`gettytab` `al.115200`) and `/etc/rc.local` prints `<NAME>_SHELL_READY`.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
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

RC_CONF = '''hostname="easyvm-{name}"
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
echo "{marker} $(uname -sr) console=$(sysctl -n kern.consdev 2>/dev/null)" > /dev/console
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
         disk_gb: int = 16, name: str = "freebsd", marker: str = "FBSHELL_READY",
         tree_hook=None, rc_conf: str | None = None, vmuser: bool = False) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    tree = work / "root"
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)
    log(f"extracting the {name} ISO live tree (host side)")
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", "/", str(tree)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # the offline package repository is optional content and only inflates the image
    for rel in ("usr/freebsd-packages",):
        shutil.rmtree(tree / rel, ignore_errors=True)
    # host-side configuration overlay (resolv.conf/motd are dangling symlinks on the ISO)
    etc = tree / "etc"
    def w(name: str, text: str, mode: int = 0o644) -> None:
        path = etc / name
        if path.is_symlink():
            path.unlink()
        path.write_text(text)
        path.chmod(mode)
    w("rc.conf", rc_conf if rc_conf is not None else RC_CONF.format(name=name))
    w("rc.local", RC_LOCAL.format(marker=marker), 0o755)
    w("fstab", FSTAB)
    w("ttys", TTYS)
    w("hostname", f"easyvm-{name}\n")
    w("resolv.conf", "nameserver 10.0.2.3\n")
    w("motd", f"Welcome to {name} (easyvm auto-login shell)\n")
    if name == "midnightbsd":
        # FirstBoot Configuration reads the mport mirror from stdin; mark it done so the disk boots
        # straight to the auto-login root shell.
        w("fbreceipt", "")
        fb = etc / "rc.d" / "firstboot"
        if fb.exists():
            fb.unlink()
    (tree / "boot" / "loader.conf").write_text(LOADER_CONF)
    if vmuser:
        # the desktop targets (MidnightBSD) log in as vmuser; the account is added here on the host
        # because pw(8) inside the mother is not reliable across the FreeBSD family
        hash_pw = subprocess.run(["openssl", "passwd", "-6", "admin1"], capture_output=True,
                                 text=True, check=True).stdout.strip()
        mp = etc / "master.passwd"
        mp_text = mp.read_text() if mp.exists() else ""
        if "\nvmuser:" not in "\n" + mp_text:
            if not mp_text.endswith("\n"):
                mp_text += "\n"
            mp_text += f"vmuser:{hash_pw}:1001:1001::0:0:vmuser:/home/vmuser:/bin/sh\n"
            mp.write_text(mp_text)
        grp = etc / "group"
        gr_text = grp.read_text() if grp.exists() else ""
        if "\nvmuser:" not in "\n" + gr_text:
            if not gr_text.endswith("\n"):
                gr_text += "\n"
            gr_text += "vmuser:*:1001:\n"
            grp.write_text(gr_text)
        for root_dir, dirs, files in os.walk(tree / "home" / "vmuser"):
            os.chown(root_dir, 1001, 1001)
            for fn in files:
                try:
                    os.chown(os.path.join(root_dir, fn), 1001, 1001)
                except OSError:
                    pass
    if tree_hook is not None:
        tree_hook(tree)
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
        if not wait_for(r"\n# |# $", 900):
            raise RuntimeError("FreeBSD mother never reached the shell prompt; serial tail:\n" + text()[-2500:])
        time.sleep(1)
        # the first write after the prompt can be lost on a busy host (the serial RX queue is
        # drained on guest exits and the prompt is a one-shot read); resend until the build starts
        for attempt in range(1, 6):
            send_slow(serial_in, "\n"); time.sleep(1)
            send_slow(serial_in, "mount -u -w /; mkdir -p /mnt/cd; mount -t cd9660 /dev/cd0 /mnt/cd\n")
            time.sleep(3)
            send_slow(serial_in, "sh /mnt/cd/fb_build.sh\n")
            log(f"building {name} UFS root disk in the mother (rootfs from the CD) attempt {attempt}")
            if wait_for(r"FB_BUILD_START|FB_BUILD_DONE", 40):
                break
            log("  no FB_BUILD_START seen, resending")
        else:
            raise RuntimeError("serial input never reached the mother shell; serial tail:\n" + text()[-2000:])
        if not wait_for(r"FB_BUILD_DONE", 2400):
            tail = text()[-3000:]
            raise RuntimeError(f"{name} build did not finish:\n{tail}")
        log(f"{name} build completed")
    finally:
        try:
            eh.screenshot(work / "mother-last.png")
        except Exception:
            pass
        eh.close()
    return target
