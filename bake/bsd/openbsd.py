#!/usr/bin/env python3
"""openbsd.py — bake a bootable OpenBSD disk from the official 7.8 ISO inside ehyp.

Approach: the official ISO carries base78.tgz + all X sets + bsd + usr/mdec/*, and OpenBSD's own
tools (`fdisk`, `disklabel`, `newfs`, `installboot`) are only available in an OpenBSD kernel. We
therefore boot the small `bsd-bootstrap-openbsd` appliance (ChrootOS, published in this repo) under
ehyp with the 8 GiB target disk attached as the second virtio-blk disk, serve the ISO's sets over
ehyp's `[share]` HTTP server, and drive the mother's single-user shell over the serial console.
The resulting target disk boots on its own (UEFI -> mdec BOOTX64.EFI -> /bsd -> /dev/sd0a) into
xenodm with autologin (vmuser / admin1) and a colourful X session for the desktop smoke.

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
PORT="$1"
FTP="ftp -o"
echo OB_BUILD_START
cd /dev && sh MAKEDEV sd1 >/dev/null 2>&1
fdisk -gy -b 532480 /dev/rsd1c || exit 11
printf "/ *\n" > /tmp/dl
disklabel -w -A -T /tmp/dl /dev/rsd1c auto || exit 12
newfs /dev/rsd1a || exit 13
mkdir -p /mnt/ob
mount /dev/sd1a /mnt/ob || exit 14
cd /mnt/ob
for s in base78 xbase78 xfont78 xserv78 xshare78; do
  $FTP /tmp/$s.tgz http://10.0.2.2:$PORT/shared/$s.tgz || exit 21
  tar -xzf /tmp/$s.tgz -C /mnt/ob || exit 22
  rm -f /tmp/$s.tgz
done
$FTP /mnt/ob/bsd http://10.0.2.2:$PORT/shared/bsd || exit 23
chmod 755 /mnt/ob/bsd
echo OB_SETS_DONE
$FTP /tmp/obsetup.sh http://10.0.2.2:$PORT/shared/obsetup.sh || exit 31
PORT=$PORT sh /tmp/obsetup.sh || exit 32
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
cat > etc/master.passwd <<'PW'
root:__HASH__:0:0:daemon:0:0:Charlie &:/root:/bin/ksh
daemon:*:1:1::0:0:The devil himself:/root:/sbin/nologin
_syspatch:*:0:0::0:0:syspatch:/var/empty:/sbin/nologin
vmuser:__HASH__:1000:1000::0:0:vmuser:/home/vmuser:/bin/ksh
PW
chmod 600 etc/master.passwd
cat > etc/group <<'GR'
wheel:*:0:root
daemon:*:1:daemon
vmuser:*:1000:
GR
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
/usr/X11R6/bin/xsetroot -solid steelblue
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


def extract(iso: pathlib.Path, member: str, out: pathlib.Path) -> pathlib.Path:
    if out.exists() and out.stat().st_size > 0:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", member,
                    str(out)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError(f"could not extract {member} from {iso}")
    return out


def send_slow(serial_in: pathlib.Path, s: str, *, chunk: int = 8, delay: float = 0.15) -> None:
    b = s.encode()
    for i in range(0, len(b), chunk):
        with open(serial_in, "ab", buffering=0) as f:
            f.write(b[i:i + chunk])
        time.sleep(delay)


def bake(iso: pathlib.Path, mother: pathlib.Path, work: pathlib.Path, ehyp_bin: str,
         disk_gb: int = 16) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    share = work / "share"
    share.mkdir(exist_ok=True)
    log("extracting OpenBSD sets from the ISO")
    for name in ("base78", "xbase78", "xfont78", "xserv78", "xshare78"):
        extract(iso, f"/7.8/amd64/{name}.tgz", share / f"{name}.tgz")
    extract(iso, "/7.8/amd64/bsd", share / "bsd")
    (share / "ob_build.sh").write_text(OB_BUILD)
    (share / "obsetup.sh").write_text(OBSETUP.replace("__HASH__", BCRYPT_ADMIN1))
    for f in ("ob_build.sh", "obsetup.sh"):
        (share / f).chmod(0o755)

    target = work / "disk.raw"
    if target.exists():
        target.unlink()
    make_disk(target, disk_gb)
    serial = work / "serial.log"
    serial_in = work / "serial.in"
    for f in (serial, serial_in):
        if f.exists():
            f.unlink()
    import socket
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    cfg = f'''machine = "q35"
firmware = "ovmf"
memory_mib = 2048
vcpus = 2
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{serial}"
serial_in = "{serial_in}"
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
[share]
listen = "127.0.0.1:{port}"
dir = "{share}"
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
        if not wait_for(r"Enter pathname of shell", 180):
            raise RuntimeError("mother never reached the single-user shell prompt")
        time.sleep(1)
        send_slow(serial_in, "\n"); time.sleep(2)
        send_slow(serial_in, "mount -u -w /dev/sd0a /\n"); time.sleep(3)
        send_slow(serial_in, "ifconfig vio0 inet 10.0.2.15 netmask 255.255.255.0 up\n"); time.sleep(3)
        send_slow(serial_in, "route add default 10.0.2.2\n"); time.sleep(3)
        send_slow(serial_in, "cd /tmp\n"); time.sleep(2)
        send_slow(serial_in, f"ftp -o ob_build.sh http://10.0.2.2:{port}/shared/ob_build.sh\n")
        time.sleep(4)
        send_slow(serial_in, f"sh ob_build.sh {port}\n")
        log("building OpenBSD root disk in the mother (sets over HTTP share)")
        if not wait_for(r"OB_BUILD_DONE", 1500):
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
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                args.ehyp, args.disk_gb)
    log(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
