#!/usr/bin/env python3
"""waydroid.py — build a bootable Debian 13 + Waydroid (LineageOS 20 / Android 13) disk offline.

The guest's screen IS the Android UI: `waydroid show-full-ui` runs as the single client of `cage`
(a Wayland kiosk on the virtio-gpu DRM output).  Waydroid needs the `binder_linux` module, which
Debian's cloud kernel does not build, so the disk boots the GENERIC `linux-image-amd64` kernel.

Everything is done host-side, without a VM or loop mounts:
  * grow the Debian 13 genericcloud raw disk to 16 GiB (GPT partition 1 recreated to fill it);
  * `debugfs rdump` the root filesystem into a directory, chroot into it and apt-install
    `linux-image-amd64`, `waydroid` (trixie-backports), `python3-gbinder`, `cage`, `seatd`, `lxc`,
    `nftables`, `dnsmasq-base`, `dbus`, ...;
  * bake the binder module config, the `cage-waydroid.service` kiosk unit, a first-boot oneshot that
    runs `waydroid init -f` against the PREINSTALLED images in /etc/waydroid-extra/images (no OTA
    network access needed), forces SwiftShader/CPU rendering (`ro.hardware.gralloc=default`,
    `ro.hardware.egl=swiftshader`), regenerates waydroid_base.prop + the LXC config with
    `waydroid upgrade -o`, and patches the LXC config for a cgroup-v2 / AppArmor VM;
  * write /boot/grub/grub.cfg to boot the generic kernel with `root=UUID=<preserved fs uuid>`,
    purge the cloud kernel, and rewrite the fresh ext4 in place with the ORIGINAL filesystem UUID.

    python3 -u -m bake.android.waydroid --cloud /work/iso/debian-13-genericcloud-amd64.raw \
        --images /work/iso/android-waydroid/x --work /work/bake/waydroid --disk-gb 16
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bake.common import log

SECTOR = 512
MIN_TOP_LEVEL = 10
REQUIRED_DIRS = ("bin", "usr", "etc", "var")

MODULES_LOAD = "binder_linux\n"
MODPROBE = "options binder_linux devices=binder,hwbinder,vndbinder\n"

# The kiosk unit: cage owns the DRM output (virtio-gpu) and `waydroid show-full-ui` is its only
# client.  WLR_RENDERER=pixman composites in software (no GL in the VM); the Pulse socket path is
# created because waydroid's config_session binds it (and lxc-start fails if the source is missing).
CAGE_UNIT = """[Unit]
Description=waydroid in cage (the Android UI, full screen)
After=waydroid-container.service waydroid-firstboot.service seatd.service systemd-user-sessions.service
Wants=waydroid-container.service waydroid-firstboot.service
Conflicts=getty@tty1.service
[Service]
Environment=XDG_RUNTIME_DIR=/run/cage
Environment=XDG_SESSION_TYPE=wayland
Environment=WLR_BACKENDS=drm
Environment=WLR_LIBINPUT_NO_DEVICES=1
Environment=WLR_RENDERER=pixman
Environment=WLR_NO_HARDWARE_CURSORS=1
ExecStartPre=/bin/mkdir -p /run/cage
ExecStartPre=/bin/chmod 0700 /run/cage
ExecStartPre=/bin/sh -c 'mkdir -p /run/cage/pulse && touch /run/cage/pulse/native && chmod 0666 /run/cage/pulse/native'
ExecStart=/bin/sh -c 'exec dbus-run-session -- /usr/bin/cage -- /usr/bin/waydroid --details-to-stdout show-full-ui 2>>/var/log/cage.err'
Restart=always
RestartSec=3
StandardInput=tty
TTYPath=/dev/tty1
[Install]
WantedBy=multi-user.target
"""

FIRSTBOOT_UNIT = """[Unit]
Description=Waydroid one-time offline init (preinstalled images + software rendering + LXC fixups)
After=local-fs.target systemd-modules-load.service
Before=waydroid-container.service cage-waydroid.service
ConditionPathExists=!/run/waydroid-baked
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/waydroid-firstboot.sh
StandardOutput=journal+console
StandardError=journal+console
[Install]
WantedBy=multi-user.target
"""

# Runs once at first boot (the disk is baked offline, `/dev` and `/proc` only exist in the guest).
FIRSTBOOT_SH = r"""#!/bin/sh
# Waydroid offline first-boot init. Idempotent; writes /run/waydroid-baked on success.
set -u
LOG=/var/log/waydroid-firstboot.log
mkdir -p /var/log
exec 2>&1
echo "== waydroid-firstboot $(date -u) =="
# 1. binder: the generic kernel's binder_linux module with the three device names Android wants.
modprobe binder_linux devices=binder,hwbinder,vndbinder 2>/dev/null || \
    modprobe binder_linux 2>/dev/null || true
echo "binder: $(lsmod 2>/dev/null | grep -c binder_linux) loaded; nodes: $(ls /dev/binder* 2>/dev/null | tr '\n' ' ')"
# binderfs fallback: if no /dev/binder node appeared, mount binderfs and create them.
if [ ! -e /dev/binder ] && [ -d /dev/binderfs ]; then
    mount -t binder binder /dev/binderfs 2>/dev/null || true
fi

CFGP=/var/lib/waydroid/waydroid.cfg
if [ ! -f "$CFGP" ]; then
    echo "running waydroid init -f (preinstalled images in /etc/waydroid-extra/images)"
    waydroid init -f || true
    echo "waydroid init rc=$? cfg=$([ -f "$CFGP" ] && echo yes || echo no)"
fi
: > /var/log/cage.err 2>/dev/null || true

if [ -f "$CFGP" ]; then
    # 2. force CPU rendering (gralloc=default + egl=swiftshader) in [properties].
    #    Edited with configparser (not sed) so duplicate/whitespace variants of a key cannot be
    #    created: waydroid's cfg parser aborts on DuplicateOptionError.
    python3 - "$CFGP" <<'PY' || true
import configparser, sys
p = sys.argv[1]
cfg = configparser.ConfigParser(interpolation=None)
cfg.optionxform = str
cfg.read(p)
if "properties" not in cfg:
    cfg["properties"] = {}
cfg["properties"]["ro.hardware.gralloc"] = "default"
cfg["properties"]["ro.hardware.egl"] = "swiftshader"
with open(p, "w") as f:
    cfg.write(f)
PY
    # 3. regenerate waydroid_base.prop + LXC config from waydroid.cfg (offline).
    waydroid upgrade -o || true
fi

# 4. patch the generated LXC config for a cgroup-v2 / AppArmor VM.
CFG=/var/lib/waydroid/lxc/waydroid/config
if [ -f "$CFG" ]; then
    sed -i '/^lxc\.hook\.post-stop/d' "$CFG" 2>/dev/null || true
    sed -i 's/^lxc\.apparmor\.profile.*/lxc.apparmor.profile = unconfined/' "$CFG" 2>/dev/null || true
    sed -i 's/^lxc\.mount\.auto.*/lxc.mount.auto = proc:mixed sys:mixed cgroup:rw:force/' "$CFG" 2>/dev/null || true
fi
for sub in "$CFG" /var/lib/waydroid/lxc/waydroid/config_session \
           /var/lib/waydroid/lxc/waydroid/config_nodes; do
    [ -f "$sub" ] || continue
    sed -i '/pulse/d' "$sub" 2>/dev/null || true
    sed -i '/run\/xdg/d' "$sub" 2>/dev/null || true
done
mkdir -p /run/cage/pulse 2>/dev/null && touch /run/cage/pulse/native 2>/dev/null && \
    chmod 0666 /run/cage/pulse/native 2>/dev/null || true
touch /run/waydroid-baked
echo "== waydroid-firstboot done =="
"""


def run(argv, **kw):
    kw.setdefault("check", True)
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    kw.setdefault("errors", "replace")
    return subprocess.run([str(a) for a in argv], **kw)


def log_tag(text: str) -> None:
    for line in (text or "").splitlines()[-6:]:
        print("[waydroid]   " + line, flush=True)


# --------------------------------------------------------------------------- raw partition helpers

def read_at(f, off: int, n: int) -> bytes:
    f.seek(off)
    return f.read(n)


def find_root(raw: pathlib.Path):
    """Largest ext4 partition in the GPT: (first_sector, last_sector)."""
    with open(raw, "rb") as f:
        hdr = read_at(f, SECTOR, 92)
        if hdr[0:8] != b"EFI PART":
            raise SystemExit("[waydroid] no GPT at LBA 1")
        lba, count, esize = struct.unpack("<QII", hdr[72:88])
        table = read_at(f, lba * SECTOR, count * esize)
        found = []
        for i in range(count):
            e = table[i * esize:(i + 1) * esize]
            if e[0:16] == b"\x00" * 16:
                continue
            first, last = struct.unpack("<QQ", e[32:48])
            sb = read_at(f, first * SECTOR + 1024 + 0x38, 2)
            if len(sb) == 2 and struct.unpack("<H", sb)[0] == 0xEF53:
                found.append((first, last))
    if not found:
        raise SystemExit("[waydroid] no ext4 partition in GPT")
    root = max(found, key=lambda r: r[1] - r[0])
    log("root ext4 partition sectors %d..%d (%d MiB)" % (root[0], root[1], (root[1] - root[0] + 1) * SECTOR >> 20))
    return root


def slice_out(base: pathlib.Path, root, work: pathlib.Path) -> pathlib.Path:
    part = work / "part.img"
    run(["dd", f"if={base}", f"of={part}", "bs=1M",
         f"skip={root[0] * SECTOR // 1048576}",
         f"count={(root[1] - root[0] + 1) * SECTOR // 1048576}",
         "conv=sparse", "status=none"])
    return part


def extract_tree(part: pathlib.Path, tree: pathlib.Path, work: pathlib.Path) -> None:
    def once() -> bool:
        if tree.exists():
            shutil.rmtree(tree)
        tree.mkdir(parents=True)
        cmds = work / "rd.cmd"
        cmds.write_text("rdump / %s\n" % tree)
        r = run(["debugfs", part, "-f", cmds], check=False)
        text = (r.stdout or "") + (r.stderr or "")
        bad = any(k in text.lower() for k in
                  ("filesystem not open", "short read", "block bitmap checksum", "free blocks count"))
        if bad:
            log_tag(text)
            return False
        return (tree / "bin/sh").exists() or (tree / "usr/bin/env").exists()

    if not once():
        log("rdump failed; repairing the COPY with e2fsck and retrying")
        run(["e2fsck", "-fy", part], check=False)
        if not once():
            raise SystemExit("[waydroid] debugfs rdump failed after repair")
    top = list(tree.iterdir())
    if len(top) < MIN_TOP_LEVEL:
        raise SystemExit("[waydroid] extract produced only %d top-level entries" % len(top))
    for d in REQUIRED_DIRS:
        if not (tree / d).is_dir():
            raise SystemExit("[waydroid] extract has no /%s" % d)
    log("extracted root tree")


def prepare_chroot(tree: pathlib.Path) -> None:
    for d in ("dev", "proc", "sys", "tmp", "dev/pts"):
        (tree / d).mkdir(parents=True, exist_ok=True)
    nodes = [("null", 1, 3), ("zero", 1, 5), ("random", 1, 8), ("urandom", 1, 9),
             ("tty", 5, 0), ("console", 5, 1), ("ptmx", 5, 2)]
    for name, major, minor in nodes:
        node = tree / "dev" / name
        if node.exists() or node.is_symlink():
            node.unlink()
        r = run(["mknod", node, "c", str(major), str(minor)], check=False)
        if r.returncode == 0:
            node.chmod(0o666)
    (tree / "tmp").chmod(0o1777)
    resolv = tree / "etc/resolv.conf"
    if resolv.exists() or resolv.is_symlink():
        resolv.unlink()
    resolv.parent.mkdir(parents=True, exist_ok=True)
    if pathlib.Path("/etc/resolv.conf").exists():
        shutil.copyfile("/etc/resolv.conf", resolv)
    else:
        resolv.write_text("nameserver 1.1.1.1\n")
    log("chroot resolv.conf: %s" % resolv.read_text().splitlines()[:2])


def chroot_env() -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.lower() not in ("http_proxy", "https_proxy", "ftp_proxy", "all_proxy")}
    env["no_proxy"] = "*"
    env["NO_PROXY"] = "*"
    env["DEBIAN_FRONTEND"] = "noninteractive"
    # keep the proxy when the host has one (CI has none; a sandbox may need it)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        if os.environ.get(k):
            env[k] = os.environ[k]
            env.pop("no_proxy", None)
            env.pop("NO_PROXY", None)
    return env


def chroot_run(tree: pathlib.Path, script: str):
    return subprocess.run(["chroot", str(tree), "/bin/sh", "-c", script],
                          capture_output=True, text=True, errors="replace", env=chroot_env())


def write(path: pathlib.Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mode is not None:
        path.chmod(mode)


def symlink_want(tree: pathlib.Path, target: str, unit: str) -> None:
    w = tree / "etc/systemd/system" / target
    w.mkdir(parents=True, exist_ok=True)
    link = w / unit
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to("/etc/systemd/system/" + unit if not unit.startswith("/") else unit)


# --------------------------------------------------------------------------- the bake

def bake(cloud: pathlib.Path, images: pathlib.Path, work: pathlib.Path,
         disk_gb: int = 16) -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    base = work / "base.raw"
    tree = work / "rootfs"
    log("copying the Debian cloud raw image (sparse)")
    run(["cp", "--sparse=always", "--reflink=auto", cloud, base])

    log(f"growing the disk to {disk_gb} GiB and the root partition to fill it")
    run(["truncate", "-s", f"{disk_gb}G", base])
    root0 = find_root(base)
    run(["sgdisk", "-e", base], check=False)
    run(["sgdisk", "-d", "1", "-n", f"1:{root0[0]}:0", "-t", "1:8304", base])
    root = find_root(base)
    log("root partition now %d MiB" % ((root[1] - root[0] + 1) * SECTOR >> 20))

    part = slice_out(base, root, work)
    extract_tree(part, tree, work)
    prepare_chroot(tree)

    # ---- 1. generic kernel (binder) + waydroid + cage --------------------------------
    script = r"""
set -x
export DEBIAN_FRONTEND=noninteractive
printf 'Acquire::ForceIPv4 "true";\nAcquire::http::Timeout "60";\nAcquire::https::Timeout "60";\nAcquire::Retries "3";\n' > /etc/apt/apt.conf.d/99-waydroid-net
# Debian 13 trixie is already in sources.list; add backports for waydroid + python3-gbinder
echo 'deb http://deb.debian.org/debian trixie-backports main' > /etc/apt/sources.list.d/backports.list
# grub-probe cannot identify / inside a chroot ("is /dev mounted?"), so the kernel package's
# update-grub hook fails and leaves dpkg half-configured; grub.cfg is written by hand below.
rm -f /etc/kernel/postinst.d/zz-update-grub /etc/kernel/postrm.d/zz-update-grub
apt-get update -o Acquire::Retries=3 >> /tmp/apt.log 2>&1 || true
apt-get install -y --no-install-recommends \
    linux-image-amd64 linux-headers-amd64 firmware-linux-free \
    cage seatd lxc nftables dnsmasq-base iproute2 iptables curl ca-certificates \
    dbus dbus-x11 unzip python3-gbinder >> /tmp/apt.log 2>&1 || true
apt-get install -y --no-install-recommends -t trixie-backports waydroid >> /tmp/apt.log 2>&1 || true
if ! command -v waydroid >/dev/null 2>&1; then
    apt-get install -y --no-install-recommends waydroid >> /tmp/apt.log 2>&1 || true
fi
dpkg --configure -a >> /tmp/apt.log 2>&1 || true
apt-get clean
rm -rf /var/lib/apt/lists/*
echo "=== WAYDROID_BIN: $(command -v waydroid || echo MISSING) ==="
echo "=== CAGE_BIN: $(command -v cage || echo MISSING) ==="
ls -la /boot/vmlinuz-* /boot/initrd.img-* 2>/dev/null || true
"""
    log("chroot: apt install generic kernel + waydroid + cage (long step)")
    r = chroot_run(tree, script)
    log("chroot output tail:\n" + ((r.stdout or "") + (r.stderr or ""))[-2500:])
    if not (tree / "usr/bin/cage").exists():
        raise SystemExit("[waydroid] cage did not install")
    if not (tree / "usr/bin/waydroid").exists():
        tail = ""
        p = tree / "tmp/apt.log"
        if p.exists():
            tail = p.read_text(errors="replace")[-1200:]
        raise SystemExit("[waydroid] waydroid did not install\n" + tail)
    gens = sorted(p for p in (tree / "boot").glob("vmlinuz-*") if "cloud" not in p.name)
    if not gens:
        raise SystemExit("[waydroid] no generic kernel in /boot")
    genver = gens[0].name.replace("vmlinuz-", "")
    if not (tree / "boot" / ("initrd.img-" + genver)).exists():
        log(f"initrd for {genver} missing after apt; regenerating with update-initramfs")
        r2 = chroot_run(tree, f"update-initramfs -c -k {genver} >> /tmp/apt.log 2>&1 || true; "
                             f"ls -la /boot/initrd.img-* >> /tmp/apt.log 2>&1")
        log_tag(r2.stdout + r2.stderr)
        if not (tree / "boot" / ("initrd.img-" + genver)).exists():
            raise SystemExit(f"[waydroid] no initrd for generic kernel {genver}")

    # ---- 2. binder config + cage / first-boot units -----------------------------------
    write(tree / "etc/modules-load.d/binder.conf", MODULES_LOAD)
    write(tree / "etc/modprobe.d/binder.conf", MODPROBE)
    unitd = tree / "etc/systemd/system"
    unitd.mkdir(parents=True, exist_ok=True)
    write(unitd / "cage-waydroid.service", CAGE_UNIT)
    write(unitd / "waydroid-firstboot.service", FIRSTBOOT_UNIT)
    write(tree / "usr/local/sbin/waydroid-firstboot.sh", FIRSTBOOT_SH, 0o755)
    symlink_want(tree, "multi-user.target.wants", "cage-waydroid.service")
    symlink_want(tree, "multi-user.target.wants", "waydroid-firstboot.service")
    # mask getty@tty1 (cage owns tty1)
    g = unitd / "getty@tty1.service"
    if g.exists() or g.is_symlink():
        g.unlink()
    g.symlink_to("/dev/null")
    for svc in ("seatd", "waydroid-container"):
        for d in ("usr/lib/systemd/system", "lib/systemd/system"):
            src = tree / d / (svc + ".service")
            if src.exists():
                symlink_want(tree, "multi-user.target.wants", "/" + d + "/" + svc + ".service")
                break
    # disable cloud-init (no metadata service; it only delays boot)
    write(tree / "etc/cloud/cloud-init.disabled", "baked offline by bake/android/waydroid.py\n")

    # networkd DHCP config (cloud-init normally writes it)
    write(tree / "etc/systemd/network/20-wired.network",
          "[Match]\nName=en* eth*\n[Network]\nDHCP=yes\n")

    # ---- 3. preinstall the Waydroid system + vendor images ----------------------------
    imgdir = tree / "etc/waydroid-extra/images"
    imgdir.mkdir(parents=True, exist_ok=True)
    for name in ("system.img", "vendor.img"):
        src = images / name
        if not src.exists():
            raise SystemExit(f"[waydroid] missing preinstalled image {src}")
        log(f"installing preinstalled Waydroid image {name} ({src.stat().st_size} bytes)")
        run(["cp", "--sparse=always", src, imgdir / name])
    log("preinstalled images in place: " + ", ".join(
        f"{p.name}={p.stat().st_size}" for p in sorted(imgdir.iterdir())))

    # ---- 4. grub.cfg -> the generic kernel + preserved fs UUID; fstab too -------------
    r = run(["debugfs", "-R", "show_super_stats", f"{base}?offset={root[0] * SECTOR}"], check=False)
    m = re.search(r"Filesystem UUID:\s*([0-9a-fA-F-]{36})", r.stdout or "")
    if not m:
        raise SystemExit("[waydroid] could not read the root filesystem UUID")
    fsuuid = m.group(1)
    grub = (
        "# waydroid: boot the GENERIC Debian kernel (its binder_linux module is required by waydroid).\n"
        'set default="0"\nset timeout=3\n'
        "menuentry 'Debian GNU/Linux (Waydroid LineageOS 20)' --class debian --class gnu-linux "
        "--class gnu --class os {\n"
        "    load_video\n    insmod gzio\n    insmod part_gpt\n    insmod ext2\n"
        f"    search --no-floppy --fs-uuid --set=root {fsuuid}\n"
        f"    linux /boot/vmlinuz-{genver} root=UUID={fsuuid} rw console=tty0 "
        "console=ttyS0,115200 consoleblank=0\n"
        f"    initrd /boot/initrd.img-{genver}\n}}\n"
    )
    write(tree / "boot/grub/grub.cfg", grub)
    log(f"grub.cfg -> generic kernel {genver}, root=UUID={fsuuid}")
    fstab = tree / "etc/fstab"
    if fstab.exists():
        lines = fstab.read_text().splitlines()
        out = []
        for ln in lines:
            parts = ln.split()
            if len(parts) >= 2 and parts[1] == "/" and parts[0].startswith("PARTUUID="):
                parts[0] = f"UUID={fsuuid}"
                ln = " ".join(parts)
            out.append(ln)
        fstab.write_text("\n".join(out) + "\n")
        log("/etc/fstab root entry now UUID=%s" % fsuuid)

    # ---- 5. purge the cloud kernel packages -------------------------------------------
    script2 = r"""
set -x
for p in $(dpkg-query -W -f='${Package}\n' 'linux-image-cloud-*' 2>/dev/null); do
    apt-get purge -y "$p" 2>&1 | tail -2 || true
done
rm -f /boot/vmlinuz-*cloud* /boot/initrd.img-*cloud* /boot/config-*cloud* /boot/System.map-*cloud* || true
ls -la /boot/vmlinuz-* /boot/initrd.img-* 2>/dev/null || true
"""
    r2 = chroot_run(tree, script2)
    log("purge-cloud tail:\n" + ((r2.stdout or "") + (r2.stderr or ""))[-600:])
    if not (tree / "boot" / ("vmlinuz-" + genver)).exists():
        raise SystemExit("[waydroid] generic vmlinuz vanished")

    # ---- 6. rewrite the ext4 in place, preserving the UUID ----------------------------
    fs_size_1k = (root[1] - root[0] + 1) * SECTOR // 1024
    log("writing a new ext4 of %d MiB at byte %d (UUID %s)" % (fs_size_1k // 1024, root[0] * SECTOR, fsuuid))
    run(["mke2fs", "-q", "-F", "-t", "ext4", "-U", fsuuid,
         "-E", f"offset={root[0] * SECTOR},lazy_itable_init=1,lazy_journal_init=1,nodiscard",
         "-d", tree, base, str(fs_size_1k)])
    for probe in ("/usr/bin/waydroid", "/usr/bin/cage", "/boot/vmlinuz-" + genver,
                  "/etc/waydroid-extra/images/system.img", "/etc/waydroid-extra/images/vendor.img"):
        rr = run(["debugfs", "-R", f"stat {probe}", f"{base}?offset={root[0] * SECTOR}"], check=False)
        if "Type:" not in (rr.stdout or ""):
            raise SystemExit(f"[waydroid] composed image is missing {probe}")

    disk = work / "disk.raw"
    log("writing the sparse raw disk")
    run(["cp", "--sparse=always", "--reflink=auto", base, disk])
    base.unlink(missing_ok=True)
    part.unlink(missing_ok=True)
    shutil.rmtree(tree, ignore_errors=True)
    log(f"waydroid disk ready: {disk} ({disk.stat().st_size} bytes)")
    return disk


def machine_cfg(work: pathlib.Path, disk: pathlib.Path) -> str:
    return f'''machine = "q35"
firmware = "ovmf"
memory_mib = 4096
vcpus = 4
cpu = "skylake-client-v4"
work_dir = "{work}/wd"
serial_log = "{work}/serial.log"
[[disks]]
path = "{disk}"
overlay = false
[storage]
controller = "virtio-blk"
[display]
device = "virtio-gpu"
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
    ap.add_argument("--cloud", required=True, help="Debian 13 genericcloud raw image")
    ap.add_argument("--images", required=True, help="dir with preinstalled system.img + vendor.img")
    ap.add_argument("--work", required=True)
    ap.add_argument("--disk-gb", type=int, default=16)
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.cloud), pathlib.Path(args.images), pathlib.Path(args.work), args.disk_gb)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
