#!/usr/bin/env python3
"""netbsd.py — bake a bootable NetBSD 11.1 desktop disk from the official ISO inside ehyp.

NetBSD's boot blocks, partition layouts and account databases need NetBSD's own tools, so we boot
the `bsd-bootstrap-netbsd` appliance (ChrootOS) under ehyp with the target disk as the second
virtio-blk disk, mount a CD carrying the official ISO's sets and a setup script, and drive the
mother shell over the serial console:

    gpt create/add (ESP + FFS root) -> newfs -V2 root -> tar the sets -> configure rc.conf/fstab/
    ttys/hostname + user account -> MAKEDEV -> install bootx64.efi on the ESP

The target boots UEFI -> ESP bootx64.efi -> /netbsd on the FFS root, and brings up an X session
(X wsdisplay via wsfb on stdvga) with a colourful background for the desktop smoke.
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

NB_SETS = ["base", "etc", "comp", "xbase", "xserver", "xfont", "xetc"]

NB_BUILD = r'''#!/bin/sh
set -x
echo NB_BUILD_START
gpt create ld1 || exit 11
gpt add -a 2048 -s 131072 -t efi -l EFI ld1 || exit 12
gpt add -a 2048 -t ffs -l root ld1 || exit 13
sleep 2
gpt show ld1 | head -20
dkctl ld1 listwedges || exit 14
# the two wedges created above are named dkN: the first (smaller) is EFI, the second is root.
DK=$(dkctl ld1 listwedges | sed -n 's/^\(dk[0-9]*\):.*/\1/p')
EP=""; RP=""
for d in $DK; do
  if [ -z "$EP" ]; then EP="/dev/$d"; else RP="/dev/$d"; fi
done
echo "ESP=$EP ROOT=$RP"
# newfs wants the raw character device (/dev/rdkN); mount uses the block device (/dev/dkN)
mkdir -p /mnt/esp /mnt/root
newfs_msdos -F 16 -L EFI /dev/r${EP#/dev/} || exit 16
newfs -O2 /dev/r${RP#/dev/} || exit 17
mount -t msdos $EP /mnt/esp || exit 18
mount -t ffs $RP /mnt/root || exit 19
cd /mnt/root
for s in base etc comp xbase xserver xfont xetc; do
  tar -xzf /mnt/cd/sets/$s.tar.xz -C /mnt/root || exit 22
done
cp /mnt/cd/kernel/netbsd-GENERIC /mnt/root/netbsd || exit 23
chmod 755 /mnt/root/netbsd
echo NB_SETS_DONE
sh /mnt/cd/nbsetup.sh || exit 32
cd /
sync
umount /mnt/esp || exit 40
umount /mnt/root || exit 41
# mark the fresh FFS clean so the first boot does not stop at the fsck prompt
fsck_ffs -y /dev/r${RP#/dev/} >/dev/null 2>&1 || true
# UEFI boot loader on the ESP
mount -t msdos $EP /mnt/esp || exit 42
mkdir -p /mnt/esp/EFI/BOOT
cp /mnt/cd/BOOTX64.EFI /mnt/esp/EFI/BOOT/BOOTX64.EFI || exit 43
sync
umount /mnt/esp || exit 44
sync
echo NB_BUILD_DONE_$?
'''

NBSETUP = r'''#!/bin/sh
set -x
R=/mnt/root
cd $R
mkdir -p etc/X11/xenodm home/vmuser root var/log var/run var/db tmp mnt dev proc sys kern usr/local/bin
chmod 1777 tmp
rm -rf tmp/.X11-unix tmp/.X*-lock
# standalone the target is ld0 with dk0=EFI, dk1=root (a GPT wedge is used whole)
cat > etc/fstab <<'FS'
/dev/dk1 / ffs rw 1 1
FS
printf "easyvm-netbsd\n" > etc/myname
printf "easyvm-netbsd\n" > etc/hostname
printf "127.0.0.1 localhost\n::1 localhost\n" > etc/hosts
printf "nameserver 10.0.2.3\n" > etc/resolv.conf
mkdir -p etc/X11; cp /mnt/cd/bg.png etc/X11/bg.png 2>/dev/null || true
cat > etc/rc.conf <<'RC'
hostname=easyvm-netbsd
rc_configured=YES
wscons=YES
sshd=NO
dhcpcd=NO
xdm=NO
fsck_flags="-y"
RC
# no getty on the wsdisplay screens: X (started from rc.local) owns the console VT,
# and a login prompt on ttyE0/ttyE1 races with X for the keyboard.
cat > etc/ttys <<'TT'
console "/usr/libexec/getty std.9600" vt100 on secure
tty00 "/usr/libexec/getty std.9600" vt100 off secure
ttyE0 "/usr/libexec/getty Pc" wsvt25 off secure
ttyE1 "/usr/libexec/getty Pc" wsvt25 off secure
TT
# account databases ship in etc.tar.xz; the host added vmuser and the hash
cp /mnt/cd/master.passwd etc/master.passwd
cp /mnt/cd/group etc/group
cp /mnt/cd/passwd etc/passwd
chmod 600 etc/master.passwd
chmod 644 etc/group etc/passwd
chown -R 1000:1000 home/vmuser 2>/dev/null || true
# X session: NetBSD's X is modular Xorg (X11R7). The xorg.conf below pins wsfb onto /dev/ttyE1
# (the wsdisplay console screen; /dev/ttyE0 was not openable in this guest) and leaves input to
# X's wscons autoconfig (explicit kbd/mouse InputDevice sections break keyboard raw mode here).
# xdm has no autologin and the greeter is not a desktop, so /etc/rc.local starts X on the console.
mkdir -p var/db/xdm var/run var/log
cat > home/vmuser/showcolors.sh <<'SC'
#!/bin/sh
printf '\033[H\033[2J'
i=16
while [ $i -lt 232 ]; do
  printf '\033[48;5;%dm   ' $i
  i=$((i+1))
  if [ $(( (i-16) % 18 )) -eq 0 ]; then printf '\033[0m\n'; fi
done
printf '\033[0m\n'
sleep 300
SC
chmod 755 home/vmuser/showcolors.sh
mkdir -p etc/X11
cat > etc/X11/xorg.conf <<'XC'
Section "ServerLayout"
    Identifier "Layout0"
    Screen 0 "Screen0"
EndSection
Section "Device"
    Identifier "Card0"
    Driver "wsfb"
    Option "device" "/dev/ttyE1"
EndSection
Section "Monitor"
    Identifier "Monitor0"
EndSection
Section "Screen"
    Identifier "Screen0"
    Device "Card0"
    Monitor "Monitor0"
    DefaultDepth 24
    SubSection "Display"
        Depth 24
        Modes "1024x768"
    EndSubSection
EndSection
XC
cat > home/vmuser/.xinitrc <<'XS'
#!/bin/sh
/usr/X11R7/bin/xsetroot -solid steelblue
/usr/X11R7/bin/xclock -geometry 110x150+8+8 -bg "#ff0000" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+135+8 -bg "#ff8000" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+262+8 -bg "#ffff00" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+389+8 -bg "#80ff00" -fg black &
/usr/X11R7/bin/xclock -geometry 110x150+516+8 -bg "#00ff00" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+643+8 -bg "#00ff80" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+770+8 -bg "#00ffff" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+897+8 -bg "#0080ff" -fg black &
/usr/X11R7/bin/xclock -geometry 110x150+8+188 -bg "#0000ff" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+135+188 -bg "#8000ff" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+262+188 -bg "#ff00ff" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+389+188 -bg "#ff0080" -fg black &
/usr/X11R7/bin/xclock -geometry 110x150+516+188 -bg "#c00000" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+643+188 -bg "#c06000" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+770+188 -bg "#c0c000" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+897+188 -bg "#60c000" -fg black &
/usr/X11R7/bin/xclock -geometry 110x150+8+368 -bg "#00c000" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+135+368 -bg "#00c060" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+262+368 -bg "#00c0c0" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+389+368 -bg "#0060c0" -fg black &
/usr/X11R7/bin/xclock -geometry 110x150+516+368 -bg "#0000c0" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+643+368 -bg "#6000c0" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+770+368 -bg "#c000c0" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+897+368 -bg "#c00060" -fg black &
/usr/X11R7/bin/xclock -geometry 110x150+8+548 -bg "#ffc0c0" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+135+548 -bg "#c0ffc0" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+262+548 -bg "#c0c0ff" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+389+548 -bg "#ffffc0" -fg black &
/usr/X11R7/bin/xclock -geometry 110x150+516+548 -bg "#ffc0ff" -fg black &
/usr/X11R7/bin/xeyes -geometry 110x150+643+548 -bg "#c0ffff" -fg black &
/usr/X11R7/bin/xlogo -geometry 110x150+770+548 -bg "#804000" -fg black &
/usr/X11R7/bin/xcalc -geometry 110x150+897+548 -bg "#008040" -fg black &
/usr/X11R7/bin/twm &
sleep 600
XS
chmod 755 home/vmuser/.xinitrc
cp home/vmuser/.xinitrc root/.xinitrc
chmod 755 root/.xinitrc
cat > usr/local/bin/session.sh <<'SS'
#!/bin/sh
# netbsd desktop session: run Xorg directly on :0 (startx refuses: no controlling VT in rc.local),
# wait for the socket, then hand over to the user's .xinitrc (colour-chart clients + twm).
export PATH=/usr/X11R7/bin:/usr/bin:/bin
export DISPLAY=:0
rm -rf /tmp/.X11-unix /tmp/.X0-lock /tmp/.X*-lock
Xorg :0 -noreset -logfile /tmp/xorg.log -config /etc/X11/xorg.conf > /tmp/xorg.out 2>&1 &
i=0
while [ ! -S /tmp/.X11-unix/X0 ] && [ $i -lt 40 ]; do sleep 1; i=$((i+1)); done
sleep 1
exec /usr/bin/env DISPLAY=:0 HOME=/root sh /root/.xinitrc
SS
chmod 755 usr/local/bin/session.sh
cat > etc/rc.local <<'RL'
#!/bin/sh
/usr/local/bin/session.sh > /tmp/session.log 2>&1 &
RL
chmod 755 etc/rc.local
chown -R 1000:1000 home/vmuser 2>/dev/null || true
# UEFI boot config on the root FFS
cat > boot.cfg <<'BC'
menu=Boot NetBSD:boot
timeout=1
default=0
consdev=com0
BC
# device nodes
cd $R/dev && sh MAKEDEV all >/dev/null 2>&1
cd /
chroot $R /usr/sbin/pwd_mkdb -p /etc/master.passwd || true
ls -l $R/etc/pwd.db $R/etc/spwd.db $R/dev/console $R/netbsd $R/boot.cfg
echo NBSETUP_DONE
'''


def _default_bg_png(work: pathlib.Path) -> pathlib.Path:
    """A 64x64 rainbow gradient PNG so xsetwallpaper paints a colourful root window."""
    from PIL import Image
    import colorsys
    W = H = 64
    im = Image.new("RGB", (W, H))
    px = im.load()
    for y in range(H):
        for x in range(W):
            h = ((x / W) + (y / H) * 0.3) % 1.0
            v = 0.55 + 0.4 * ((x + y) % 16) / 15.0
            r, g, b = colorsys.hsv_to_rgb(h, 0.85, v)
            px[x, y] = (int(r * 255), int(g * 255), int(b * 255))
    out = work / "bg.png"
    im.save(out)
    return out


def send_slow(serial_in: pathlib.Path, s: str, *, chunk: int = 8, delay: float = 0.12) -> None:
    b = s.encode()
    for i in range(0, len(b), chunk):
        with open(serial_in, "ab", buffering=0) as f:
            f.write(b[i:i + chunk])
        time.sleep(delay)


def bake(iso: pathlib.Path, mother: pathlib.Path, work: pathlib.Path, ehyp_bin: str,
         disk_gb: int = 16, bg_png: pathlib.Path | None = None) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    cddir = work / "cd"
    if cddir.exists():
        shutil.rmtree(cddir)
    sets = cddir / "sets"
    kern = cddir / "kernel"
    sets.mkdir(parents=True)
    kern.mkdir(parents=True)
    log("extracting NetBSD sets from the ISO into the data CD")
    for name in NB_SETS:
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                        f"/amd64/binary/sets/{name}.tar.xz", str(sets / f"{name}.tar.xz")],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                    "/amd64/binary/kernel/netbsd-GENERIC.gz", str(kern / "netbsd-GENERIC.gz")],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["gzip", "-dc", str(kern / "netbsd-GENERIC.gz")],
                   stdout=open(kern / "netbsd-GENERIC", "wb"), check=True)
    # seed files from the mother's own /usr/mdec (bootx64.efi) are extracted from the ISO's mdec too
    subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                    "/usr/mdec/bootx64.efi", str(cddir / "BOOTX64.EFI")],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # account DBs from the etc set: give root the admin1 hash and add vmuser (uid 1000, wheel)
    etcdir = work / "etcseed"
    if etcdir.exists():
        shutil.rmtree(etcdir)
    etcdir.mkdir()
    subprocess.run(["tar", "-xJf", str(sets / "etc.tar.xz"), "-C", str(etcdir),
                    "./etc/master.passwd", "./etc/group", "./etc/passwd"], check=True)
    hash_ = "$2a$10$h3VCwshTWT6zf5FFZb0Vd.QSTWzvkRm92xLooNJ/U4EI88nT7lUwe"
    mp = (etcdir / "etc/master.passwd").read_text().splitlines()
    out = []
    for l in mp:
        if l.startswith("root::"):
            l = "root:" + hash_ + ":" + l[len("root::"):]
        if l.startswith("toor:*:"):
            l = "toor:" + hash_ + ":" + l[len("toor:*:"):]
        out.append(l)
    out.append("vmuser:" + hash_ + ":1000:1000::0:0:vmuser:/home/vmuser:/bin/sh")
    (cddir / "master.passwd").write_text("\n".join(out) + "\n")
    gp = (etcdir / "etc/group").read_text()
    gp = gp.replace("wheel:*:0:root", "wheel:*:0:root,vmuser") + "vmuser:*:1000:\n"
    (cddir / "group").write_text(gp)
    pp = (etcdir / "etc/passwd").read_text().splitlines()
    pp = [("vmuser:x:1000:1000::0:0:vmuser:/home/vmuser:/bin/sh" if False else l) for l in pp]
    pp.append("vmuser:x:1000:1000::0:0:vmuser:/home/vmuser:/bin/sh")
    (cddir / "passwd").write_text("\n".join(pp) + "\n")
    if bg_png and bg_png.exists():
        shutil.copy2(bg_png, cddir / "bg.png")
    else:
        _default_bg_png(work)
        shutil.copy2(work / "bg.png", cddir / "bg.png")
        log("generated the default bg.png")
    (cddir / "nb_build.sh").write_text(NB_BUILD)
    (cddir / "nbsetup.sh").write_text(NBSETUP.replace("__HASH__", "$2a$10$h3VCwshTWT6zf5FFZb0Vd.QSTWzvkRm92xLooNJ/U4EI88nT7lUwe"))
    for f in ("nb_build.sh", "nbsetup.sh"):
        (cddir / f).chmod(0o755)
    data_iso = work / "cd.iso"
    if data_iso.exists():
        data_iso.unlink()
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-R", "-J", "-V", "NBMEDIA",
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
xhci = false
[irq]
allow_msi = true
allow_intx_fallback = true
'''
    eh = Ehyp(binary=ehyp_bin, work=work / "ehyp")
    log("booting the NetBSD mother appliance")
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
            raise RuntimeError("NetBSD mother never reached the shell prompt; serial tail:\n" + text()[-2500:])
        time.sleep(1)
        send_slow(serial_in, "\n"); time.sleep(2)
        send_slow(serial_in, "mount -u -w / ; mkdir -p /mnt/cd\n"); time.sleep(3)
        send_slow(serial_in, "mount -t cd9660 /dev/cd0a /mnt/cd\n"); time.sleep(3)
        send_slow(serial_in, "sh /mnt/cd/nb_build.sh\n")
        log("building NetBSD root disk in the mother (sets from the CD)")
        if not wait_for(r"NB_BUILD_DONE", 2400):
            tail = text()[-3000:]
            raise RuntimeError(f"NetBSD build did not finish:\n{tail}")
        log("NetBSD build completed")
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
    ap.add_argument("--bg-png", default="")
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                args.ehyp, args.disk_gb,
                pathlib.Path(args.bg_png) if args.bg_png else None)
    log(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
