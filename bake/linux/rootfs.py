#!/usr/bin/env python3
"""rootfs.py — build a bootable Linux disk straight from an installer ISO's live rootfs.

Instead of driving an installer (autoinstall / pacstrap / ...), this extracts the root filesystem
image that already exists inside the ISO, unpacks it into an ext4 root partition, installs the
ISO's vmlinuz + initrd into /boot, and writes a small UEFI ESP whose BOOTX64.EFI is a
self-contained GRUB (grub-mkstandalone) with an embedded grub.cfg that boots `root=UUID=<p2>`.

Everything is done with plain file tools (no loop mount, no CAP_SYS_ADMIN):
    xorriso -osirrox -extract    (pull rootfs.squashfs / vmlinuz / initrd out of the ISO)
    unsquashfs -d <dir>          (unpack squashfs as root, preserving owners/perms)
    mke2fs -d <dir> root.img     (populate a fresh ext4 image from the directory tree)
    mkfs.vfat + mcopy            (ESP image with EFI/BOOT/BOOTX64.EFI)
    sgdisk + dd conv=sparse      (GPT + assemble the 64 GiB sparse raw disk)

The result is verified with scripts/smoke_raw.sh before publishing.

    python3 -m bake.linux.rootfs --iso /work/iso/ubuntu.iso --work /work/bake/ubuntu-rootfs \
        --rootfs /casper/minimal.standard.squashfs --kernel /casper/vmlinuz --initrd /casper/initrd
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
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.common import allocated_mib, log, publish_raw_zst

DISK_GB = 64


def _hash_pw(password: str) -> str:
    """SHA-512 crypt hash without the stdlib crypt module (removed in Python 3.13)."""
    import secrets, string
    salt = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
    out = subprocess.run(
        ["openssl", "passwd", "-6", "-salt", salt, password],
        check=True, capture_output=True, text=True).stdout.strip()
    return out
ESP_MIB = 512

# Per-distro ISO layout (paths inside the ISO): rootfs squashfs, kernel, initrd, initrd patching.
DISTROS = {
    "ubuntu": {
        "rootfs": ["/casper/minimal.squashfs"], "kernel": "/casper/vmlinuz",
        "initrd": "/casper/initrd", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "kubuntu": {
        "rootfs": ["/casper/minimal.squashfs", "/casper/filesystem.squashfs"],
        "kernel": "/casper/vmlinuz", "initrd": "/casper/initrd",
        "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "mint": {
        "rootfs": ["/casper/filesystem.squashfs"], "kernel": "/casper/vmlinuz",
        "initrd": "/casper/initrd", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "popos": {
        "rootfs": ["/casper/filesystem.squashfs"], "kernel": "/casper/vmlinuz",
        "initrd": "/casper/initrd", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "anduinos": {
        "rootfs": ["/casper/filesystem.squashfs"], "kernel": "/casper/vmlinuz",
        "initrd": "/casper/initrd", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "zorin": {
        "rootfs": ["/casper/filesystem.squashfs"], "kernel": "/casper/vmlinuz",
        "initrd": "/casper/initrd", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "pearos": {
        "rootfs": ["/casper/filesystem.squashfs"], "kernel": "/casper/vmlinuz",
        "initrd": "/casper/initrd", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "mx": {
        "rootfs": ["/live/linuxfs"], "kernel": "/live/vmlinuz",
        "initrd": "/live/initrd.gz", "patch_initrd_casper": False, "cmdline_extra": "",
    },
    "cachyos": {
        "rootfs": ["/arch/x86_64/airootfs.sfs"], "kernel": "/arch/boot/x86_64/vmlinuz-linux-cachyos",
        "initrd": "/arch/boot/x86_64/initramfs-linux-cachyos.img",
        "patch_initrd_casper": False, "patch_initrd_arch": True, "cmdline_extra": "",
    },
    "endeavour": {
        "rootfs": ["/arch/x86_64/airootfs.sfs"], "kernel": "/arch/boot/x86_64/vmlinuz-linux",
        "initrd": "/arch/boot/x86_64/initramfs-linux.img",
        "patch_initrd_casper": False, "patch_initrd_arch": True, "cmdline_extra": "",
    },
    "manjaro": {
        "rootfs": ["/manjaro/x86_64/rootfs.sfs"], "kernel": "/boot/vmlinuz-x86_64",
        "initrd": "/boot/initramfs-x86_64.img",
        "patch_initrd_casper": False, "patch_initrd_arch": True, "cmdline_extra": "",
    },
    "fedora-workstation": {
        "rootfs": ["/LiveOS/squashfs.img"], "kernel": "/images/pxeboot/vmlinuz",
        "initrd": "/images/pxeboot/initrd.img", "patch_initrd_casper": False, "cmdline_extra": "",
    },
    "opensuse-leap-16.1": {
        "rootfs": ["/LiveOS/rootfs.img"], "kernel": "/boot/x86_64/loader/linux",
        "initrd": "/boot/x86_64/loader/initrd", "patch_initrd_casper": False, "cmdline_extra": "",
    },
    "nixos": {
        "rootfs": ["/nix-store.squashfs"], "kernel": "/boot/bzImage",
        "initrd": "/boot/initrd", "patch_initrd_casper": False, "cmdline_extra": "",
    },
}



def shr(*argv: str, check: bool = True, **kw) -> subprocess.CompletedProcess:
    log("$ " + " ".join(str(a) for a in argv[:6]) + (" ..." if len(argv) > 6 else ""))
    return subprocess.run([str(a) for a in argv], check=check, **kw)


def extract_from_iso(iso: pathlib.Path, member: str, out: pathlib.Path) -> pathlib.Path:
    if out.exists() and out.stat().st_size > 0:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    shr("xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", member, str(out),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # xorriso returns 32 for benign "tolerated" warnings; trust the output file instead
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError(f"could not extract {member} from {iso}")
    return out


def patch_root(root: pathlib.Path, *, password: str = "admin1", hostname: str = "easyvm-linux") -> None:
    """Offline tweaks applied to the unpacked rootfs directory."""
    # 1. passwords: root + first uid>=1000 user
    h = _hash_pw(password)
    shadow = root / "etc/shadow"
    if shadow.exists():
        out = []
        for line in shadow.read_text().splitlines():
            f = line.split(":")
            if len(f) >= 2:
                if f[0] == "root":
                    f[1] = h
                else:
                    try:
                        pw = (root / "etc/passwd").read_text()
                        m = re.search(rf"^{re.escape(f[0])}:x:(\d+):", pw, re.M)
                        if m and int(m.group(1)) >= 1000 and int(m.group(1)) < 65534:
                            f[1] = h
                    except Exception:
                        pass
            out.append(":".join(f))
        shadow.write_text("\n".join(out) + "\n")
    # 2. serial console getty so `login:` appears on ttyS0 for smoke
    wants = root / "etc/systemd/system/getty.target.wants"
    wants.mkdir(parents=True, exist_ok=True)
    link = wants / "serial-getty@ttyS0.service"
    if not link.exists() and not link.is_symlink():
        link.symlink_to("/lib/systemd/system/serial-getty@.service")
    # 3. hostname
    try:
        (root / "etc/hostname").write_text(hostname + "\n")
    except Exception:
        pass
    # 4. keep root login usable on serial without a password prompt loop issue
    try:
        (root / "etc/securetty").write_text((root / "etc/securetty").read_text() + "\nttyS0\n")
    except Exception:
        pass


def patch_initrd(initrd: pathlib.Path, work: pathlib.Path, *, drop_casper: bool = True) -> pathlib.Path:
    """Rewrite the Ubuntu live initrd so it boots a plain root=UUID partition.

    The ISO's initrd is a chain of concatenated newc cpio archives, the last zstd-compressed one
    carrying /scripts + /conf (initramfs-tools). Its conf/conf.d/default-boot-to-casper.conf sets
    BOOT=casper, which makes init wait for a live medium and fail with "Unable to find a medium
    containing a live file system" on a normal disk. Drop that conf (and the casper scripts) and
    repack the last archive; earlier microcode/firmware archives are copied verbatim.
    """
    import gzip
    raw = initrd.read_bytes()
    # find the last newc archive (the zstd-compressed initramfs-tools payload)
    # locate the zstd frame whose decompressed result ends with the TRAILER cpio archive
    pos = -1
    search = 0
    while True:
        j = raw.find(b"\x28\xb5\x2f\xfd", search)
        if j < 0:
            break
        pos = j
        search = j + 4
    if pos < 0:
        raise RuntimeError("no zstd-compressed archive found in initrd")
    # walk back: the frame starts right after the previous cpio TRAILER
    zframe = raw[pos:]
    import tempfile
    with tempfile.NamedTemporaryFile(dir=work, suffix=".zst", delete=False) as tf:
        tf.write(zframe)
        zpath = pathlib.Path(tf.name)
    try:
        cpio_bytes = subprocess.run(["zstd", "-d", "-c", str(zpath)], check=True,
                                    capture_output=True).stdout
    finally:
        zpath.unlink(missing_ok=True)
    if b"070701" != cpio_bytes[:6]:
        raise RuntimeError("decompressed trailer archive is not cpio")
    unpack = work / "initrd-dir"
    if unpack.exists():
        shutil.rmtree(unpack)
    unpack.mkdir(parents=True)
    subprocess.run(["cpio", "-idm", "--quiet"], cwd=unpack, input=cpio_bytes, check=True)
    removed = []
    if drop_casper:
        for rel in ("conf/conf.d/default-boot-to-casper.conf",
                    "conf/conf.d/casperize.conf",
                    "scripts/casper", "scripts/casper-helpers", "scripts/casper-functions",
                    "scripts/init-premount/casper", "scripts/casper-premount"):
            target = unpack / rel
            if target.is_dir():
                shutil.rmtree(target)
                removed.append(rel)
            elif target.exists():
                target.unlink()
                removed.append(rel)
    # rebuild newc cpio from the modified tree with the real cpio tool (keeps owners/modes)
    find = subprocess.Popen(["find", ".", "-print0"], cwd=unpack, stdout=subprocess.PIPE)
    cpio_proc = subprocess.run(["cpio", "--null", "-o", "-H", "newc", "--quiet"], cwd=unpack,
                               stdin=find.stdout, capture_output=True, check=True)
    find.wait()
    new_cpio = cpio_proc.stdout
    # uncompressed prefix ends right before the zstd frame that carried the trailer archive
    # (the last zstd frame start is at raw[pos]; everything before it is firmware/microcode cpio)
    head_end = pos
    # rewind to the start of the zstd frame: `pos` is the *last* zstd magic, not necessarily frame start.
    # Parse the uncompressed newc archives from the beginning to find where the first non-cpio byte is.
    prev_end = 0
    i = 0
    while i + 110 <= len(raw):
        if raw[i:i + 6] != b"070701":
            break
        size = int(raw[i + 54:i + 62], 16)
        namesize = int(raw[i + 94:i + 102], 16)
        name = raw[i + 110:i + 110 + namesize - 1]
        nxt = i + ((110 + namesize + 3) & ~3) + ((size + 3) & ~3)
        if name == b"TRAILER!!!":
            j = nxt
            while j < len(raw) and raw[j] == 0:
                j += 1
            if j < len(raw) and raw[j:j + 6] == b"070701":
                i = j
                continue
            prev_end = j
            break
        i = nxt
    import tempfile
    with tempfile.NamedTemporaryFile(dir=work, suffix=".cpio", delete=False) as tf:
        tf.write(new_cpio)
        cpath = pathlib.Path(tf.name)
    try:
        comp = subprocess.run(["zstd", "-q", "-2", "-c", str(cpath)], check=True,
                              capture_output=True).stdout
    finally:
        cpath.unlink(missing_ok=True)
    out = work / "initrd.patched"
    out.write_bytes(raw[:prev_end] + comp)
    log(f"initrd patched: dropped {removed}, {len(raw)} -> {len(out.read_bytes())} bytes")
    return out



def _cpio_extract(cpio_bytes: bytes, dest: pathlib.Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    subprocess.run(["cpio", "-idm", "--quiet"], cwd=dest, input=cpio_bytes, check=True)


def _cpio_pack(root: pathlib.Path) -> bytes:
    find = subprocess.Popen(["find", ".", "-print0"], cwd=root, stdout=subprocess.PIPE)
    out = subprocess.run(["cpio", "--null", "-o", "-H", "newc", "--quiet"], cwd=root,
                         stdin=find.stdout, capture_output=True, check=True).stdout
    find.wait()
    return out


def _last_magic(raw: bytes, magic: bytes) -> int:
    pos = -1
    search = 0
    while True:
        j = raw.find(magic, search)
        if j < 0:
            return pos
        pos = j
        search = j + 1


def patch_initrd_archiso(initrd: pathlib.Path, work: pathlib.Path) -> pathlib.Path:
    """Arch/archiso initrd: drop the archiso hooks so it mounts a plain root=UUID partition.

    Arch's init is initramfs-tools-like (parse_cmdline + default_mount_handler), and /config lists
    the hooks. The archiso hook waits for a live medium / ISO and drops to a shell on a fixed disk;
    setting HOOKS=udev and no early/late hooks turns it into a normal root=UUID boot.
    """
    raw = initrd.read_bytes()
    pos = _last_magic(raw, b"\xfd7zXZ\x00")
    if pos < 0:
        raise RuntimeError("initrd: no xz archive found")
    import lzma
    cpio_bytes = lzma.decompress(raw[pos:])
    unpack = work / "initrd-dir-arch"
    _cpio_extract(cpio_bytes, unpack)
    conf = unpack / "config"
    text = conf.read_text()
    out = []
    for line in text.splitlines():
        if line.startswith("EARLYHOOKS="):
            out.append("EARLYHOOKS=\"udev\"")
        elif line.startswith("HOOKS="):
            out.append("HOOKS=\"udev\"")
        elif line.startswith("LATEHOOKS="):
            out.append("LATEHOOKS=\"\"")
        elif line.startswith("CLEANUPHOOKS="):
            out.append("CLEANUPHOOKS=\"udev\"")
        else:
            out.append(line)
    conf.write_text("\n".join(out) + "\n")
    new_cpio = _cpio_pack(unpack)
    comp = lzma.compress(new_cpio, format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32, preset=6)
    out_path = work / "initrd.patched"
    out_path.write_bytes(raw[:pos] + comp)
    log(f"arch initrd patched: hooks -> udev, {len(raw)} -> {len(out_path.read_bytes())} bytes")
    return out_path


def build_grub_efi(work: pathlib.Path, root_uuid: str, *, cmdline_extra: str = "") -> pathlib.Path:
    cfg = work / "grub-standalone.cfg"
    cmdline = ("root=UUID=%s rootfstype=ext4 ro console=tty0 console=ttyS0,115200 loglevel=7 %s"
               % (root_uuid, cmdline_extra)).strip()
    cfg.write_text(f"""insmod part_gpt
insmod ext2
search --no-floppy --fs-uuid --set=root {root_uuid}
linux /boot/vmlinuz {cmdline}
initrd /boot/initrd
boot
""")
    out = work / "BOOTX64.EFI"
    modules = ("part_gpt part_msdos ext2 fat normal linux search search_fs_uuid search_fs_file "
               "configfile echo all_video gfxterm serial terminal")
    shr("grub-mkstandalone", "-O", "x86_64-efi", "-o", str(out),
        "--modules=" + modules, "--locales=", "--themes=", "--fonts=",
        f"boot/grub/grub.cfg={cfg}",
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out


def make_esp(work: pathlib.Path, efi: pathlib.Path) -> pathlib.Path:
    esp = work / "esp.img"
    if esp.exists():
        esp.unlink()
    shr("truncate", "-s", f"{ESP_MIB}M", str(esp))
    shr("mkfs.vfat", "-F", "32", "-n", "EFI", str(esp), stdout=subprocess.DEVNULL)
    shr("mmd", "-i", str(esp), "::/EFI", "::/EFI/BOOT")
    shr("mcopy", "-i", str(esp), str(efi), "::/EFI/BOOT/BOOTX64.EFI")
    return esp


def parse_partitions(disk: pathlib.Path) -> list[tuple[int, int, int]]:
    """Return [(index, first_lba, last_lba)] from a GPT disk."""
    import struct
    with open(disk, "rb") as f:
        f.seek(512)
        h = f.read(92)
        pe_lba, num, esz = struct.unpack("<QII", h[72:88])
        f.seek(pe_lba * 512)
        parts = []
        for i in range(num):
            e = f.read(esz)
            if e[:16] == b"\0" * 16:
                continue
            first, last = struct.unpack("<QQ", e[32:48])
            parts.append((i + 1, first, last))
    return sorted(parts)


def assemble_disk(work: pathlib.Path, esp: pathlib.Path, root_img: pathlib.Path,
                  disk: pathlib.Path, disk_gb: int) -> pathlib.Path:
    if disk.exists():
        disk.unlink()
    shr("truncate", "-s", f"{disk_gb}G", str(disk))
    shr("sgdisk", "-Z", str(disk), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shr("sgdisk", "-n1:0:+512M", "-t1:ef00", "-n2:0:0", "-t2:8300", str(disk),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    parts = parse_partitions(disk)
    if len(parts) != 2:
        raise RuntimeError(f"expected 2 GPT partitions, got {parts}")
    _, p1_start, p1_end = parts[0]
    _, p2_start, _ = parts[1]
    esp_sectors = p1_end - p1_start + 1
    root_sectors = (disk_gb * 1024 * 1024 * 1024 // 512) - p2_start - 2048
    # copy partition images with sparse holes preserved
    shr("dd", f"if={esp}", f"of={disk}", "bs=4M", f"seek={p1_start * 512}", "oflag=seek_bytes",
        "conv=notrunc,sparse", "status=none")
    shr("dd", f"if={root_img}", f"of={disk}", "bs=4M", f"seek={p2_start * 512}",
        "oflag=seek_bytes", "conv=notrunc,sparse", "status=none")
    log(f"partitions: esp@{p1_start} ({esp_sectors} sec), root@{p2_start} ({root_sectors} sec)")
    return disk


def make_root_image(work: pathlib.Path, rootdir: pathlib.Path, root_uuid: str,
                    size_bytes: int) -> pathlib.Path:
    img = work / "root.img"
    if img.exists():
        img.unlink()
    shr("truncate", "-s", str(size_bytes), str(img))
    t0 = time.time()
    shr("mke2fs", "-q", "-t", "ext4", "-F", "-L", "linux-root", "-U", root_uuid, "-m", "0",
        "-E", "lazy_itable_init=1,lazy_journal_init=1,nodiscard", "-d", str(rootdir), str(img),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log(f"mke2fs -d done in {time.time() - t0:.1f}s")
    return img


def cleanup_rootdir(rootdir: pathlib.Path) -> None:
    if rootdir.exists():
        shutil.rmtree(rootdir, ignore_errors=True)


def run(disk_iso: pathlib.Path, work: pathlib.Path, *, rootfs_member: str, kernel_member: str,
        initrd_member: str, disk_gb: int = DISK_GB, password: str = "admin1",
        hostname: str = "easyvm-linux", cmdline_extra: str = "",
        patch_initrd_casper: bool = False, patch_initrd_arch: bool = False) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    media = work / "media"
    log(f"extracting rootfs/kernel/initrd from {disk_iso.name}")
    candidates = [rootfs_member] if isinstance(rootfs_member, str) else list(rootfs_member)
    rootfs_member = None
    for cand in candidates:
        try:
            rootfs = extract_from_iso(disk_iso, cand, media / "rootfs.squashfs")
            rootfs_member = cand
            break
        except Exception:
            continue
    if rootfs_member is None:
        raise RuntimeError(f"none of the rootfs candidates exist in {disk_iso}: {candidates}")
    kernel = extract_from_iso(disk_iso, kernel_member, media / "vmlinuz")
    initrd = extract_from_iso(disk_iso, initrd_member, media / "initrd")
    esp_mib = ESP_MIB
    disk_bytes = disk_gb * 1024 * 1024 * 1024
    p2_start_bytes = 1024 * 1024 + esp_mib * 1024 * 1024 + 1024 * 1024
    if rootfs.read_bytes()[:4] == b"hsqs":
        rootdir = work / "rootdir"
        cleanup_rootdir(rootdir)
        rootdir.mkdir(parents=True)
        log(f"unsquashfs {rootfs.name} ({rootfs.stat().st_size} bytes) -> {rootdir}")
        shr("unsquashfs", "-no-xattrs", "-f", "-d", str(rootdir), str(rootfs),
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    else:
        raise RuntimeError(f"{rootfs_member} is not squashfs (magic {rootfs.read_bytes()[:4]!r})")
    # kernel + initrd go into the root partition /boot
    boot = rootdir / "boot"
    boot.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(kernel, boot / "vmlinuz")
    if patch_initrd_casper:
        initrd = patch_initrd(initrd, work)
    elif patch_initrd_arch:
        initrd = patch_initrd_archiso(initrd, work)
    shutil.copyfile(initrd, boot / "initrd")
    patch_root(rootdir, password=password, hostname=hostname)
    root_uuid = str(uuid.uuid4())
    esp_mib = ESP_MIB
    disk_bytes = disk_gb * 1024 * 1024 * 1024
    # GPT: 1 MiB before p1, 1 MiB after p1, 1 MiB backup GPT at end
    # Size the ext4 image to the unpacked tree (+ headroom) instead of the whole partition:
    # assembling is then a ~10 GiB copy instead of 64 GiB, and ext4 simply uses what it has.
    content = int(subprocess.run(["du", "-sb", str(rootdir)], capture_output=True, text=True,
                                check=True).stdout.split()[0])
    root_size = max(int(content * 1.35) + 2 * 1024 ** 3, 4 * 1024 ** 3)
    root_size = min(root_size, disk_gb * 1024 ** 3 - p2_start_bytes - 16 * 1024 ** 2)
    root_size &= ~((1024 * 1024) - 1)
    root_img = make_root_image(work, rootdir, root_uuid, root_size)
    efi = build_grub_efi(work, root_uuid, cmdline_extra=cmdline_extra)
    esp = make_esp(work, efi)
    disk = work / "disk.raw"
    assemble_disk(work, esp, root_img, disk, disk_gb)
    cleanup_rootdir(rootdir)
    log(f"done: {disk} ({allocated_mib(disk)} MiB allocated)")
    return disk


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--distro", choices=sorted(DISTROS), help="use the ISO layout preset for this distro")
    ap.add_argument("--rootfs", default="", help="ISO member path of the rootfs squashfs")
    ap.add_argument("--kernel", default="")
    ap.add_argument("--initrd", default="")
    ap.add_argument("--disk-gb", type=int, default=DISK_GB)
    ap.add_argument("--password", default="admin1")
    ap.add_argument("--hostname", default="easyvm-linux")
    ap.add_argument("--cmdline-extra", default="")
    ap.add_argument("--patch-initrd-casper", action="store_true",
                    help="drop the live-medium casper boot hook from the initrd")
    ap.add_argument("--patch-initrd-arch", action="store_true",
                    help="drop the archiso live-medium hooks from the initrd")
    ap.add_argument("--publish", action="store_true")
    args = ap.parse_args()
    if args.distro:
        d = DISTROS[args.distro]
        args.rootfs = args.rootfs or d["rootfs"][0]
        args.kernel = args.kernel or d["kernel"]
        args.initrd = args.initrd or d["initrd"]
        if not args.cmdline_extra:
            args.cmdline_extra = d.get("cmdline_extra", "")
        if d.get("patch_initrd_casper"):
            args.patch_initrd_casper = True
        if d.get("patch_initrd_arch"):
            args.patch_initrd_arch = True
    if not (args.rootfs and args.kernel and args.initrd):
        ap.error("give --distro or all of --rootfs/--kernel/--initrd")
    disk = run(pathlib.Path(args.iso), pathlib.Path(args.work),
               rootfs_member=args.rootfs, kernel_member=args.kernel, initrd_member=args.initrd,
               disk_gb=args.disk_gb, password=args.password, hostname=args.hostname,
               cmdline_extra=args.cmdline_extra,
               patch_initrd_casper=args.patch_initrd_casper,
               patch_initrd_arch=args.patch_initrd_arch)
    if args.publish:
        out = pathlib.Path(args.work) / "disk.raw.zst"
        publish_raw_zst(disk, out)
        log(f"published {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
