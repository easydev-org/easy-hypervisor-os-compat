#!/usr/bin/env python3
"""blissos.py — build a bootable BlissOS 16.9.7 (Android 13 x86_64) disk straight from the ISO.

BlissOS (Android-x86) is not a Linux live rootfs: the ISO carries a Linux kernel, an initrd that
looks for a *directory* holding `kernel`, `initrd.img` and `system.img` (or `system.efs`, an EROFS
image that contains the ext4 `system.img`), and an EFI GRUB that boots that directory with
`root=/dev/ram0 SRC=/android-2024-10-11`.

The installed layout (what BlissOS's own installer produces and what the initrd expects):

    ESP (FAT32)  /EFI/BOOT/BOOTX64.EFI  -> monolithic GRUB (grub-mkstandalone) with embedded config
    ext4 root    /android-2024-10-11/kernel
                 /android-2024-10-11/initrd.img
                 /android-2024-10-11/system.img     (ext4 image, extracted from system.efs)
                 /android-2024-10-11/data/          (writable userdata directory, bind-mounted)

All host side and offline: xorriso extracts the ISO members, fsck.erofs unpacks system.efs to get
the real ext4 system.img, mke2fs -d populates the ext4 root, grub-mkstandalone builds the ESP
loader, sgdisk + dd assemble a sparse raw disk.

The disk needs `legacy_pci_config = true` (BlissOS's initrd, running before the kernel's modern
PCIe ECAM setup, only finds the virtio-blk disk when the config space is at legacy CF8).  On its
first boot Android shows the "Select a Home app" chooser; see `bake/android/firstboot.py` which
boots the disk once, picks Taskbar for Bliss OS and skips the lockscreen, so the published disk
goes straight to the Android desktop.

    python3 -u -m bake.android.blissos --iso /work/iso-android/BlissOS-16.9.7.iso \
        --work /work/bake/blissos --disk-gb 24
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.common import log
from bake.linux import rootfs as lr

ANDROID_DIR = "android-2024-10-11"
ESP_MIB = 512


def shr(*argv: str, check: bool = True, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), check=check, **kw)


def extract_from_iso(iso: pathlib.Path, member: str, out: pathlib.Path) -> pathlib.Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    shr("xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", member, str(out),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError(f"xorriso did not extract {member} from {iso}")
    return out


def build_efi(work: pathlib.Path, root_uuid: str, extra_cmdline: str = "") -> pathlib.Path:
    cfg = work / "grub-standalone.cfg"
    cfg.write_text(f"""insmod part_gpt
insmod ext2
search --no-floppy --fs-uuid --set=root {root_uuid}
set timeout=1
menuentry "BlissOS 16.9.7 (Android 13)" {{
    linux /{ANDROID_DIR}/kernel root=/dev/ram0 console=tty0 console=ttyS0,115200 SRC=/{ANDROID_DIR} SETUPWIZARD=0 {extra_cmdline}
    initrd /{ANDROID_DIR}/initrd.img
}}
""")
    out = work / "BOOTX64.EFI"
    modules = ("part_gpt part_msdos ext2 fat normal linux search search_fs_uuid search_fs_file "
               "configfile echo all_video gfxterm serial terminal")
    shr("grub-mkstandalone", "-O", "x86_64-efi", "-o", str(out),
        "--modules=" + modules, "--locales=", "--themes=", "--fonts=",
        f"boot/grub/grub.cfg={cfg}", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out


def bake(iso: pathlib.Path, work: pathlib.Path, disk_gb: int = 24, extra_cmdline: str = "") -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    media = work / "media"
    log("extracting kernel / initrd / system.efs from the BlissOS ISO")
    kernel = extract_from_iso(iso, "/kernel", media / "kernel")
    initrd = extract_from_iso(iso, "/initrd.img", media / "initrd.img")
    efs = extract_from_iso(iso, "/system.efs", media / "system.efs")

    log(f"unpacking {efs.name} (EROFS) to reach the inner ext4 system.img")
    erofs_dir = work / "erofs"
    if erofs_dir.exists():
        shutil.rmtree(erofs_dir)
    erofs_dir.mkdir(parents=True)
    fsck = shutil.which("fsck.erofs") or "/tmp/erofs-utils/fsck/fsck.erofs"
    r = subprocess.run([fsck, f"--extract={erofs_dir}", str(efs)],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    system_img = erofs_dir / "system.img"
    if not system_img.exists():
        raise RuntimeError(f"fsck.erofs failed ({r.returncode}): {r.stdout[-400:]!r}")
    log(f"system.img: {system_img.stat().st_size} bytes")
    efs.unlink()  # the 2.2G EROFS wrapper is no longer needed

    log("populating the ext4 root tree")
    rootdir = work / "rootdir"
    if rootdir.exists():
        shutil.rmtree(rootdir)
    tree = rootdir / ANDROID_DIR
    tree.mkdir(parents=True)
    shutil.copy2(kernel, tree / "kernel")
    shutil.copy2(initrd, tree / "initrd.img")
    (tree / "data").mkdir()
    # sparse-aware copy of system.img keeps its holes
    shr("cp", "--sparse=always", str(system_img), str(tree / "system.img"))
    shutil.rmtree(erofs_dir, ignore_errors=True)

    disk_bytes = disk_gb * 1024 * 1024 * 1024
    p2_start = 1024 * 1024 + ESP_MIB * 1024 * 1024 + 1024 * 1024
    p2_size = disk_bytes - p2_start - 2048 * 512
    root_uuid = str(uuid.uuid4())
    log(f"mke2fs -d ext4 root ({p2_size >> 30} GiB, UUID {root_uuid})")
    root_img = work / "root.img"
    if root_img.exists():
        root_img.unlink()
    shr("truncate", "-s", str(p2_size), str(root_img))
    shr("mke2fs", "-q", "-t", "ext4", "-F", "-L", "blissos-root", "-U", root_uuid, "-m", "0",
        "-E", "lazy_itable_init=1,lazy_journal_init=1,nodiscard", "-d", str(rootdir), str(root_img),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    efi = build_efi(work, root_uuid, extra_cmdline)
    esp = lr.make_esp(work, efi)

    disk = work / "disk.raw"
    if disk.exists():
        disk.unlink()
    shr("truncate", "-s", f"{disk_gb}G", str(disk))
    shr("sgdisk", "-Z", str(disk), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shr("sgdisk", "-n1:0:+512M", "-t1:ef00", "-n2:0:0", "-t2:8300", str(disk),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    parts = lr.parse_partitions(disk)
    if len(parts) != 2:
        raise RuntimeError(f"expected 2 GPT partitions, got {parts}")
    _, p1_start, _ = parts[0]
    _, p2_start_sector, _ = parts[1]
    log("writing ESP + ext4 root into the raw disk")
    shr("dd", f"if={esp}", f"of={disk}", "bs=4M", f"seek={p1_start * 512}",
        "oflag=seek_bytes", "conv=notrunc,sparse", "status=none")
    shr("dd", f"if={root_img}", f"of={disk}", "bs=4M", f"seek={p2_start_sector * 512}",
        "oflag=seek_bytes", "conv=notrunc,sparse", "status=none")
    shutil.rmtree(rootdir, ignore_errors=True)
    for f in (root_img, esp, efi, kernel, initrd):
        try:
            pathlib.Path(f).unlink()
        except OSError:
            pass
    log(f"blissos disk ready: {disk} ({disk.stat().st_size} bytes)")
    return disk


def machine_cfg(work: pathlib.Path, disk: pathlib.Path) -> str:
    return f'''machine = "q35"
firmware = "ovmf"
memory_mib = 3072
vcpus = 4
cpu = "skylake-client-v4"
legacy_pci_config = true
work_dir = "{work}/wd"
serial_log = "{work}/serial.log"
[[disks]]
path = "{disk}"
overlay = false
[storage]
controller = "virtio-blk"
[display]
device = "virtio-gpu"
vga_compat = true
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--disk-gb", type=int, default=24)
    ap.add_argument("--extra-cmdline", default="")
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.work), args.disk_gb, args.extra_cmdline)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
