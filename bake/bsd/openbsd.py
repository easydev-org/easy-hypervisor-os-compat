#!/usr/bin/env python3
"""openbsd.py — bake a bootable OpenBSD disk from the official 7.8 ISO inside ehyp.

Approach: the official ISO carries base78.tgz + all X sets + bsd + usr/mdec/*, and OpenBSD's own
tools (`fdisk`, `disklabel`, `newfs`, `installboot`) are only available in an OpenBSD kernel. We
therefore boot the small `bsd-bootstrap-openbsd` appliance (ChrootOS, published in this repo) under
ehyp with the 16 GiB target disk attached as the second virtio-blk disk and two CD-ROMs (the
official ISO and a tiny helper ISO with the setup script). Sets are read straight from the mounted
CD (no network, no host share OOM). The resulting target disk boots on its own (UEFI -> mdec
BOOTX64.EFI -> /bsd -> /dev/sd0a) into xenodm with autologin (vmuser / admin1) and a colourful X
session for the desktop smoke.

Usage:
    python3 -u -m bake.bsd.openbsd --iso /work/iso/openbsd.iso --mother /work/mother-openbsd.img \
        --work /work/bake/openbsd --ehyp /work/oscompat/bin/ehyp [--disk-gb 16]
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

BCRYPT_ADMIN1 = "$2y$10$h3VCwshTWT6zf5FFZb0Vd.QSTWzvkRm92xLooNJ/U4EI88nT7lUwe"

OB_BUILD = r'''#!/bin/sh
set -x
echo OB_BUILD_START
cd /dev && sh MAKEDEV sd1 >/dev/null 2>&1
fdisk -gy -b 532480 /dev/rsd1c || exit 11
printf "/ *\n" > /tmp/dl
disklabel -w -A -T /tmp/dl /dev/rsd1c auto || exit 12
newfs /dev/rsd1a || exit 13
mkdir -p /mnt/ob /mnt/cd
mount /dev/sd1a /mnt/ob || exit 14
for s in base78 xbase78 xfont78 xserv78 xshare78; do
  tar -xzf /mnt/cd/7.8/amd64/$s.tgz -C /mnt/ob || exit 22
done
cp /mnt/cd/7.8/amd64/bsd /mnt/ob/bsd || exit 23
chmod 755 /mnt/ob/bsd
echo OB_SETS_DONE
sh /mnt/cd/obsetup.sh || exit 32
sync
umount /mnt/ob || exit 41
installboot -p /dev/rsd1c || exit 42
installboot /dev/rsd1c /usr/mdec/biosboot /usr/mdec/boot || exit 43
sync
echo OB_BUILD_DONE_$?
'''

OBSETUP = r'''#!/bin/sh
set -x
R=/mnt/ob
cd $R
mkdir -p etc/X11/xenodm home/vmuser root var/log var/run var/db tmp mnt dev proc sys
chmod 1777 tmp
printf "/dev/sd0a / ffs rw 1 1\n" > etc/fstab
printf "easyvm-openbsd\n" > etc/myname
printf "easyvm-openbsd\n" > etc/hostname
printf "127.0.0.1 localhost\n::1 localhost\n" > etc/hosts
printf "nameserver 10.0.2.3\n" > etc/resolv.conf
printf "set tty com0\n" > etc/boot.conf
cp /mnt/cd/bg.xpm etc/X11/bg.xpm 2>/dev/null || true
cp /mnt/cd/master.passwd etc/master.passwd
cp /mnt/cd/group etc/group
chmod 600 etc/master.passwd
chmod 644 etc/group
# default OpenBSD seed files that base78.tgz does not ship
cp /mnt/cd/dot.profile root/.profile 2>/dev/null || true
printf '/etc/motd\n' > /dev/null
printf 'Welcome to OpenBSD\n' > etc/motd
cp /mnt/cd/skel* etc/skel/ 2>/dev/null || true
cp /mnt/cd/login.conf etc/login.conf 2>/dev/null || true
printf 'files\n' > etc/host.conf
printf '::1 localhost\n127.0.0.1 localhost\n' > etc/hosts.block
printf 'ff02::3 ip6-allhosts\n' > etc/hosts.lpd
printf 'localhost\n' > etc/myname.tmp && rm -f etc/myname.tmp
cat > etc/shells <<'SH'
/bin/sh
/bin/ksh
/bin/csh
SH
cat > etc/ttys <<'TT'
console "/usr/libexec/getty std.9600" vt220 on secure
ttyC0 "/usr/libexec/getty std.9600" vt220 on secure
ttyC1 "/usr/libexec/getty std.9600" vt220 on secure
tty00 "/usr/libexec/getty std.9600" vt100 off secure
tty01 "/usr/libexec/getty std.9600" vt100 off secure
TT
cat > etc/rc.conf.local <<'RC'
sshd_flags=NO
sendmail_flags=NO
xenodm_flags=YES
RC
cat > etc/X11/xenodm/xenodm-config <<'XD'
DisplayManager.servers:      /etc/X11/xenodm/Xservers
DisplayManager.errorLogFile: /var/log/xenodm.log
DisplayManager*resources:    /etc/X11/xenodm/Xresources
DisplayManager*startup:      /etc/X11/xenodm/Xstartup
DisplayManager*session:      /etc/X11/xenodm/Xsession
DisplayManager._0.authorize: true
DisplayManager*authorize:    false
DisplayManager._0.autoLogin: vmuser
XD
printf ":0 local /usr/X11R6/bin/X :0\n" > etc/X11/xenodm/Xservers
printf "xlogin*borderWidth: 3\nxlogin*greeting: easyvm\n" > etc/X11/xenodm/Xresources
cat > etc/X11/xenodm/Xstartup <<'XS'
#!/bin/sh
/usr/X11R6/bin/xsetroot -solid steelblue
XS
chmod 755 etc/X11/xenodm/Xstartup
cat > etc/X11/xenodm/Xsession <<'XS'
#!/bin/sh
exec /home/vmuser/.xsession
XS
chmod 755 etc/X11/xenodm/Xsession
cat > home/vmuser/.xsession <<'XS'
#!/bin/sh
/usr/X11R6/bin/xpmroot /etc/X11/bg.xpm 2>/dev/null || /usr/X11R6/bin/xsetroot -solid steelblue
/usr/X11R6/bin/xterm -fa Monospace -fs 12 -geometry 110x34+30+30 -bg white -fg black &
/usr/X11R6/bin/xterm -fa Monospace -fs 12 -geometry 110x34+420+260 -bg yellow -fg black &
/usr/X11R6/bin/xclock -geometry 260x260+1580+40 -bg white -fg black &
/usr/X11R6/bin/xeyes -geometry 200x200+1580+400 &
/usr/X11R6/bin/xlogo -geometry 200x200+1580+700 &
/usr/X11R6/bin/fvwm &
sleep 300
XS
chmod 755 home/vmuser/.xsession
chown -R 1000:1000 home/vmuser
cd $R/dev && sh MAKEDEV all >/dev/null 2>&1
cd /
chroot $R /usr/sbin/pwd_mkdb -p /etc/master.passwd || true
ls -l $R/etc/pwd.db $R/etc/spwd.db $R/dev/console $R/bsd
echo OBSETUP_DONE
'''


def _default_bg_xpm() -> str:
    """A 16x16, 64-colour XPM so xpmroot paints a colourful root window (64 distinct 5-bit colour cells)."""
    chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+-"
    # 4x4x4 RGB grid with each channel at 16/80/144/208 -> every cell lands in a different 5-bit bin
    colors = [(r, g, b) for r in (16, 80, 144, 208) for g in (16, 80, 144, 208)
              for b in (16, 80, 144, 208)]
    lines = ["/* XPM */", "static char * bg[] = {", '"16 16 64 1",']
    for ch, (r, g, b) in zip(chars, colors):
        lines.append(f'"{ch} c #{r:02x}{g:02x}{b:02x}",')
    rows = ['"' + "".join(chars[(y * 5 + x * 3 + (x * y) % 7) % 64] for x in range(16)) + '"'
            for y in range(16)]
    lines.append(",".join(rows) + "};")
    return "\n".join(lines) + "\n"


def send_slow(serial_in: pathlib.Path, s: str, *, chunk: int = 8, delay: float = 0.15) -> None:
    b = s.encode()
    for i in range(0, len(b), chunk):
        with open(serial_in, "ab", buffering=0) as f:
            f.write(b[i:i + chunk])
        time.sleep(delay)


def bake(iso: pathlib.Path, mother: pathlib.Path, work: pathlib.Path, ehyp_bin: str,
         disk_gb: int = 16, bg_xpm: pathlib.Path | None = None) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    cddir = work / "cd"
    if cddir.exists():
        shutil.rmtree(cddir)
    amd = cddir / "7.8" / "amd64"
    amd.mkdir(parents=True)
    log("extracting OpenBSD sets from the ISO into the data CD")
    for name in ("base78", "xbase78", "xfont78", "xserv78", "xshare78"):
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                        f"/7.8/amd64/{name}.tgz", str(amd / f"{name}.tgz")],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                    "/7.8/amd64/bsd", str(amd / "bsd")],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # full account/group databases and seed files: fetch from the OpenBSD source tree if not cached
    seed_dir = work / "seed"
    seed_dir.mkdir(exist_ok=True)
    for name in ("master.passwd", "group"):
        target = seed_dir / name
        if not target.exists():
            subprocess.run(["curl", "-fsSL", "--max-time", "30", "-o", str(target),
                            f"https://raw.githubusercontent.com/openbsd/src/master/etc/{name}"],
                           check=False)
        if target.exists() and target.stat().st_size > 0:
            shutil.copy2(target, cddir / name)
    # root and the desktop user both get the admin1 hash; vmuser is a normal uid-1000 account in wheel
    mp = cddir / "master.passwd"
    if mp.exists():
        lines = mp.read_text().splitlines()
        out = []
        for l in lines:
            if l.startswith("root::"):
                l = "root:" + BCRYPT_ADMIN1 + ":" + l[len("root::"):]
            out.append(l)
        out.append("vmuser:" + BCRYPT_ADMIN1 + ":1000:1000::0:0:vmuser:/home/vmuser:/bin/ksh")
        mp.write_text("\n".join(out) + "\n")
        grp = cddir / "group"
        g = grp.read_text() if grp.exists() else ""
        g += "vmuser:*:1000:\n"
        g = g.replace("wheel:*:0:root", "wheel:*:0:root,vmuser")
        grp.write_text(g)
    if bg_xpm and bg_xpm.exists():
        shutil.copy2(bg_xpm, cddir / "bg.xpm")
    else:
        (cddir / "bg.xpm").write_text(_default_bg_xpm())
        log("generated the default 64-colour bg.xpm")
    (cddir / "ob_build.sh").write_text(OB_BUILD)
    (cddir / "obsetup.sh").write_text(OBSETUP.replace("__HASH__", BCRYPT_ADMIN1))
    for f in ("ob_build.sh", "obsetup.sh"):
        (cddir / f).chmod(0o755)
    data_iso = work / "cd.iso"
    if data_iso.exists():
        data_iso.unlink()
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-R", "-J", "-V", "OBMEDIA",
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
memory_mib = 2048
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
xhci = true
[irq]
allow_msi = true
allow_intx_fallback = true
'''
    eh = Ehyp(binary=ehyp_bin, work=work / "ehyp")
    log("booting the OpenBSD mother appliance")
    eh.start(cfg)

    def text() -> str:
        if not serial.exists():
            return ""
        t = serial.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
        return re.sub(r"[|\-/\\]\x08", "", t)

    def wait_for(pat: str, timeout: float = 180) -> bool:
        d = time.time() + timeout
        rx = re.compile(pat)
        while time.time() < d:
            if rx.search(text()):
                return True
            time.sleep(1.5)
        return False

    try:
        if not wait_for(r"Enter pathname of shell", 900):
            raise RuntimeError("mother never reached the single-user shell prompt; serial tail:\n" + text()[-2500:])
        time.sleep(1)
        send_slow(serial_in, "\n"); time.sleep(2)
        send_slow(serial_in, "mount -u -w /dev/sd0a /\n"); time.sleep(3)
        send_slow(serial_in, "mkdir -p /mnt/cd\n"); time.sleep(2)
        send_slow(serial_in, "mount -t cd9660 /dev/cd0a /mnt/cd\n"); time.sleep(3)
        send_slow(serial_in, "sh /mnt/cd/ob_build.sh\n")
        log("building OpenBSD root disk in the mother (sets from the CD)")
        if not wait_for(r"OB_BUILD_DONE", 2400):
            tail = text()[-2500:]
            raise RuntimeError(f"OpenBSD build did not finish:\n{tail}")
        log("OpenBSD build completed")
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
    ap.add_argument("--bg-xpm", default="")
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                args.ehyp, args.disk_gb,
                pathlib.Path(args.bg_xpm) if args.bg_xpm else None)
    log(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
