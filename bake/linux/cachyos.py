#!/usr/bin/env python3
"""cachyos — unattended console install of CachyOS (Arch-based), no Calamares / no GUI.

Boots the live ISO to a serial console (`console=ttyS0 systemd.unit=multi-user.target`) and drives
a shell script over the serial console (typed with ehyp's keyboard): partition /dev/vda (ESP + ext4
root), mkfs, `pacstrap` the CachyOS base + KDE desktop from the live medium's package cache (or the
network), write fstab/locale/users/GRUB, and poweroff.

Run with ehyp `serve` (console=ttyS0) on q35/OVMF/stdvga; writes disk.raw.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.common import allocated_mib, log, make_disk, publish_raw_zst
from scripts.ehypctl import Ehyp, EhypError, StepTimeout

DISK_GB = 128

GRUB_CFG = """set timeout=5
set default=0
menuentry "CachyOS live (serial console)" {
    set gfxpayload=keep
    linux /arch/boot/x86_64/vmlinuz-linux-cachyos archisobasedir=arch archisosearchuuid=2026-11-23-00-22-34-00 cow_spacesize=10G copytoram=auto module_blacklist=pcspkr console=ttyS0 systemd.unit=multi-user.target
    initrd /arch/boot/x86_64/initramfs-linux-cachyos.img
}
"""

INSTALL_SCRIPT = r"""#!/bin/sh
set -e
echo "== CACHYOS-INSTALL: start"
# partition: GPT, 512M ESP, rest root
sgdisk -Z /dev/vda
sgdisk -n1:0:+512M -t1:ef00 -n2:0:0 -t2:8300 /dev/vda
partprobe /dev/vda; sleep 2
mkfs.fat -F32 /dev/vda1
mkfs.ext4 -F -L cachyos /dev/vda2
mount /dev/vda2 /mnt
mkdir -p /mnt/boot/efi
mount /dev/vda1 /mnt/boot/efi
# install base + KDE desktop (online; the live medium's cache is used when present)
pacstrap -K /mnt base base-devel linux-cachyos linux-firmware cachyos-keyring cachyos-mirrorlist \
  cachyos-v3-mirrorlist cachyos-core-mirrorlist cachyos-extra-v3-mirrorlist \
  networkmanager sudo grub efibootmgr os-prober plasma-meta sddm konsole dolphin git vim \
  openssh dhcpcd
genfstab -U /mnt >> /mnt/etc/fstab
cat > /tmp/chroot.sh <<'CH'
set -e
ln -sf /usr/share/zoneinfo/UTC /etc/localtime
hwclock --systohc
echo en_US.UTF-8 > /etc/locale.gen
echo LANG=en_US.UTF-8 > /etc/locale.conf
echo easyvm-cachyos > /etc/hostname
useradd -m -G wheel -s /bin/bash vmuser
echo 'vmuser:admin1' | chpasswd
echo 'root:admin1' | chpasswd
echo '%wheel ALL=(ALL:ALL) ALL' >> /etc/sudoers
systemctl enable NetworkManager sshd sddm
grub-install --target=x86_64-efi --efi-directory=/boot/efi --bootloader-id=CachyOS
grub-mkconfig -o /boot/grub/grub.cfg
CH
cp /tmp/chroot.sh /mnt/chroot.sh
arch-chroot /mnt sh /mnt/chroot.sh
rm -f /mnt/chroot.sh
sync
umount -R /mnt
echo "== CACHYOS-INSTALL: done"
poweroff -f
"""


def remaster_live(src: pathlib.Path, out: pathlib.Path) -> pathlib.Path:
    work = out.parent / "remaster"
    work.mkdir(parents=True, exist_ok=True)
    (work / "grub.cfg").write_text(GRUB_CFG)
    (work / "install.sh").write_text(INSTALL_SCRIPT)
    if out.exists():
        out.unlink()
    import subprocess
    subprocess.run([
        "xorriso", "-indev", str(src), "-outdev", str(out),
        "-boot_image", "any", "keep",
        "-map", str(work / "grub.cfg"), "/boot/grub/grub.cfg",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out


def machine_toml(work: pathlib.Path, disk: pathlib.Path, iso: pathlib.Path) -> str:
    return f'''machine = "q35"
firmware = "ovmf"
memory_mib = 4096
vcpus = 4
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{work}/serial.log"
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
mac = "52:54:00:56:4d:01"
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


def run(iso: pathlib.Path, work: pathlib.Path, *, disk_gb: int = DISK_GB) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    disk = work / "disk.raw"
    make_disk(disk, disk_gb)
    iso = remaster_live(iso, work / "cachyos-live.iso")
    serial = work / "serial.log"
    if serial.exists():
        serial.unlink()
    eh = Ehyp(binary=os.environ.get("EHYP_BIN", str(ROOT / "bin" / "ehyp")), work=work / "ehyp")
    log(f"boot {iso.name} -> {disk.name} (serial console install)")
    eh.start(machine_toml(work, disk, iso))
    try:
        log("wait for the live root shell prompt on serial")
        deadline = time.time() + 15 * 60
        while time.time() < deadline:
            if re.search(r"root@cachyos|\[root@.*\]#|login:", serial_text(serial)):
                break
            time.sleep(3)
        else:
            raise StepTimeout("live console prompt not seen")
        log("type the installer script over the serial console")
        script = INSTALL_SCRIPT.replace("\n", " ; ")
        # send in chunks to avoid dropping characters
        for i in range(0, len(script), 200):
            chunk = script[i:i + 200]
            eh.type(chunk, gap_ms=10)
            time.sleep(0.3)
        eh.key("ret")
        log("waiting for CACHYOS-INSTALL: done")
        deadline = time.time() + 90 * 60
        while time.time() < deadline:
            txt = serial_text(serial)
            if "CACHYOS-INSTALL: done" in txt or re.search(r"Power down|reboot: Power down", txt, re.I):
                log("  install script finished")
                break
            if eh._proc and eh._proc.poll() is not None:
                break
            time.sleep(5)
        else:
            raise StepTimeout("console install did not finish")
        time.sleep(5)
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
    ap.add_argument("--publish", action="store_true")
    args = ap.parse_args()
    disk = run(pathlib.Path(args.iso), pathlib.Path(args.work), disk_gb=args.disk_gb)
    if args.publish:
        out = pathlib.Path(args.work) / "disk.raw.zst"
        publish_raw_zst(disk, out)
        log(f"published {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
