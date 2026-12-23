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
        "initrd": "/casper/initrd.lz", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "popos": {
        "rootfs": ["/casper_pop-os_26.04_amd64_generic_debug_184/filesystem.squashfs"],
        "kernel": "/casper_pop-os_26.04_amd64_generic_debug_184/vmlinuz.efi",
        "initrd": "/casper_pop-os_26.04_amd64_generic_debug_184/initrd.gz",
        "patch_initrd_casper": False, "cmdline_extra": "",
        # the Pop!_OS installer hook rewrites /etc/greetd/cosmic-greeter.toml on every boot
        # with user = "${username}" from the kernel cmdline; without `username=` that is "" and
        # greetd crashes ("initial session enabled but contained no user"). Disable the hook.
        "initrd_drop": ["var/lib/dracut/hooks/pre-pivot/90-pop-installer.sh",
                        "usr/lib/dracut/hooks/pre-pivot/90-pop-installer.sh",
                        "usr/lib/dracut/modules.d/90pop-installer", "lib/dracut/modules.d/90pop-installer",
                        "etc/dracut.conf.d/90pop-installer.conf"],
    },
    "anduinos": {
        "rootfs": ["/LiveOS/rootfs.squashfs"], "kernel": "/LiveOS/vmlinuz",
        "initrd": "/LiveOS/initrd", "patch_initrd_casper": False, "cmdline_extra": "",
    },
    "zorin": {
        "rootfs": ["/casper/filesystem.squashfs"], "kernel": "/casper/vmlinuz",
        "initrd": "/casper/initrd.zstd", "patch_initrd_casper": True, "cmdline_extra": "",
    },
    "pearos": {
        "rootfs": ["/arch/x86_64/airootfs.sfs"], "kernel": "/arch/boot/x86_64/vmlinuz-linux",
        "initrd": "/arch/boot/x86_64/initramfs-linux.img",
        "patch_initrd_casper": False, "patch_initrd_arch": True, "cmdline_extra": "",
    },
    "mx": {
        "rootfs": ["/antiX/linuxfs"], "kernel": "/antiX/vmlinuz",
        "initrd": "/antiX/initrd.gz", "patch_initrd_casper": False, "cmdline_extra": "",
        # antiX/MX initrd only mounts the live /antiX/linuxfs medium; replace it with a
        # minimal initramfs that insmods ext4 and switch_roots to systemd on the ext4 root.
        "patch_initrd_minimal": True,
        "minimal_init": "/usr/lib/systemd/systemd",
        "minimal_modules": ["usr/lib/modules/6.12.107+deb13-amd64"],
        "minimal_module_order": ["lib/crc16", "lib/libcrc32c", "crypto/crc32c_generic",
                                 "arch/x86/crypto/crc32c-intel",
                                 "fs/mbcache", "fs/jbd2/jbd2", "fs/ext4/ext4",
                                 "drivers/virtio/virtio_ring", "drivers/virtio/virtio",
                                 "drivers/virtio/virtio_pci_modern_dev",
                                 "drivers/virtio/virtio_pci_legacy_dev",
                                 "drivers/virtio/virtio_pci", "drivers/block/virtio_blk"],
        "minimal_extra_init": "",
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
        "rootfs": ["/manjaro/x86_64/rootfs.sfs", "/manjaro/x86_64/desktopfs.sfs",
                   "/manjaro/x86_64/mhwdfs.sfs", "/manjaro/x86_64/livefs.sfs"],
        "kernel": "/boot/vmlinuz-x86_64",
        "initrd": "/boot/initramfs-x86_64.img",
        "patch_initrd_casper": False, "patch_initrd_arch": True, "cmdline_extra": "",
    },
    "fedora-workstation": {
        "rootfs": ["/LiveOS/squashfs.img"],
        "kernel": "/boot/x86_64/loader/linux",
        "initrd": "/boot/x86_64/loader/initrd",
        "patch_initrd_casper": False, "cmdline_extra": "",
    },
    "opensuse-leap-16.1": {
        # the ISO has /LiveOS/squashfs.img -> LiveOS/rootfs.img (a 6.5 GiB ext4 image)
        "rootfs": ["/LiveOS/squashfs.img"],
        "kernel": "/boot/x86_64/loader/linux",
        "initrd": "/boot/x86_64/loader/initrd",
        "patch_initrd_casper": False, "cmdline_extra": "",
        "rootfs_ext4_inner": "/LiveOS/rootfs.img",
        # The Leap 16.1 live root boots into Agama (installer text/web UI on tty1); mask all
        # installer units so graphical.target starts GDM and autologins the desktop instead.
        "mask_services": ["agama*", "live-password.service", "live-root-shell.service",
                          "live-free-space.service", "live-self-update.service",
                          "checkmedia.service", "agama-certificate-issue.path"],
    },
    "nixos": {
        "rootfs": ["/nix-store.squashfs"], "rootfs_is_nix_store": True,
        "kernel": "/boot/nix/store/cya1yc9cwx80ll11scyrilg8ng9n2zab-linux-7.3.7/bzImage",
        "initrd": "/boot/nix/store/nflyz0jkjhnmyjb920mcgdcly02ybcnk-initrd-linux-7.3.7/initrd",
        "patch_initrd_casper": False,
        # the ISO initrd only mounts the live ISO (no ext4/virtio modules, no root=UUID).
        # Replace it with a tiny busybox initramfs that insmods virtio_blk+ext4 and
        # switch_roots to the NixOS Stage-2 prepare-root script.
        "patch_initrd_nixos": True,
        "nixos_init": "/nix/store/6yvk0j04fcym490w9q9wxf11wqsnd441-nixos-system-nixos-26.11.743.3fa8acbc070d/prepare-root",
        "nixos_modules": "s7cygbrg6gq7h671s49cmh6abdyfndca-linux-7.3.7-modules/lib/modules/7.3.7",
        "cmdline_extra": "",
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


def _core_owner(name: str, passwd: str, gid: int = 0) -> tuple[int, int]:
    """uid/gid of an existing account (so files we create stay owned consistently)."""
    m = re.search(rf"^{re.escape(name)}:x:(\d+):(\d+):", passwd, re.M)
    if m:
        return int(m.group(1)), int(m.group(2))
    return 0, gid


def _set_lines(path: pathlib.Path, name: str, line: str, *, header: str) -> None:
    """Replace the `name:` line in a passwd/shadow/group/gshadow file or append it."""
    lines = path.read_text().splitlines() if path.exists() else []
    out = [l for l in lines if l.split(":", 1)[0] != name]
    out.append(line)
    path.write_text("\n".join(out) + "\n")


def mask_systemd_units(root: pathlib.Path, patterns: list[str]) -> None:
    """Mask units matching any glob pattern: remove their *.wants symlinks and link the unit
    name to /dev/null in /etc/systemd/system (systemd's masking convention)."""
    import fnmatch
    etc_sys = root / "etc/systemd/system"
    etc_sys.mkdir(parents=True, exist_ok=True)
    # find candidate unit names in every unit dir
    names: set[str] = set()
    for d in (etc_sys, root / "usr/lib/systemd/system", root / "lib/systemd/system"):
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if any(fnmatch.fnmatch(p.name, pat) for pat in patterns):
                names.add(p.name)
    for d in [etc_sys] + [sub for sub in etc_sys.glob("*.wants") if sub.is_dir()]:
        for p in list(d.iterdir()):
            if p.name in names or any(fnmatch.fnmatch(p.name, pat) for pat in patterns):
                if p.is_symlink() or p.is_file():
                    p.unlink()
                elif p.is_dir():
                    shutil.rmtree(p)
    for name in sorted(names):
        dst = etc_sys / name
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        dst.symlink_to("/dev/null")
    log(f"masked systemd units: {sorted(names)}")


def patch_root(root: pathlib.Path, *, password: str = "admin1", hostname: str = "easyvm-linux",
               username: str = "vmuser") -> None:
    """Offline tweaks applied to the unpacked rootfs directory.

    Makes the disk an actually usable desktop: one normal account (`vmuser`, uid 1000, password
    in /etc/shadow, sudo, home dir), graphical autologin into the distro's own display manager
    (gdm3 / sddm / plasmalogin / lightdm / greetd), no first-login wizard, plus a serial getty.
    """
    h = _hash_pw(password)
    passwd_p = root / "etc/passwd"
    shadow_p = root / "etc/shadow"
    group_p = root / "etc/group"
    gshadow_p = root / "etc/gshadow"
    passwd = passwd_p.read_text()

    # 1. one normal human account: rename the first uid 1000..30000 user, or create uid 1000.
    humans = []
    for line in passwd.splitlines():
        f = line.split(":")
        if len(f) >= 7 and f[2].isdigit() and 1000 <= int(f[2]) < 30000 and f[0] != "nobody":
            humans.append(f)
    uid, gid = 1000, 1000
    old_home = None
    if humans:
        f = humans[0]
        uid, gid, old_name, old_home = int(f[2]), int(f[3]), f[0], f[5]
        for p in (passwd_p, shadow_p, group_p, gshadow_p):
            if not p.exists():
                continue
            lines = []
            for l in p.read_text().splitlines():
                parts = l.split(":")
                if parts[0] == old_name:
                    parts[0] = username
                if p == passwd_p and len(parts) >= 7 and parts[0] == username:
                    parts[5] = f"/home/{username}"
                if p == group_p and len(parts) >= 4 and parts[0] == old_name and parts[2] == str(gid):
                    parts[0] = username
                lines.append(":".join(parts))
            p.write_text("\n".join(lines) + "\n")
        # drop any other human accounts so only one login exists
        for extra in humans[1:]:
            for p in (passwd_p, shadow_p, group_p, gshadow_p):
                if not p.exists():
                    continue
                out = [l for l in p.read_text().splitlines()
                       if l.split(":", 1)[0] not in (extra[0],)]
                p.write_text("\n".join(out) + "\n")
        passwd = passwd_p.read_text()
    else:
        # no human account: create user + group at uid/gid 1000
        if not any(l.split(":")[0] == username for l in passwd_p.read_text().splitlines()):
            passwd_p.write_text(passwd.rstrip("\n") + "\n"
                                f"{username}:x:{uid}:{gid}:{username}:/home/{username}:/bin/bash\n")
        if group_p.exists() and not any(l.split(":")[0] == username
                                        for l in group_p.read_text().splitlines()):
            group_p.write_text(group_p.read_text().rstrip("\n") + f"\n{username}:x:{gid}:\n")
        if gshadow_p.exists() and not any(l.split(":")[0] == username
                                          for l in gshadow_p.read_text().splitlines()):
            gshadow_p.write_text(gshadow_p.read_text().rstrip("\n") + f"\n{username}:!::\n")
        passwd = passwd_p.read_text()

    # 2. passwords (root + vmuser) and unexpired shadow fields
    root_uid, root_gid = _core_owner("root", passwd)
    for who in ("root", username):
        _set_lines(shadow_p, who, f"{who}:{h}:20000:0:99999:7:::", header="")
    # shadow line format: name:passwd:lastchg:min:max:warn:inactive:expire:reserved

    # 3. home directory from /etc/skel, owned by uid:gid
    home = root / "home" / username
    if old_home and old_home != f"/home/{username}":
        old_p = root / old_home.lstrip("/")
        if old_p.exists() and not home.exists():
            old_p.rename(home)
    skel = root / "etc/skel"
    if not home.exists():
        home.mkdir(parents=True, exist_ok=True)
        if skel.exists():
            import shutil as _sh
            for item in skel.iterdir():
                dst = home / item.name
                if item.is_dir() and not item.is_symlink():
                    _sh.copytree(item, dst, symlinks=True, dirs_exist_ok=True)
                else:
                    _sh.copy2(item, dst)
    for p in [home, *home.rglob("*")]:
        try:
            os.lchown(p, uid, gid)
        except Exception:
            pass
    os.chmod(home, 0o755)

    # 4. sudo / wheel membership + NOPASSWD
    for grp in ("sudo", "wheel"):
        if group_p.exists():
            out = []
            for l in group_p.read_text().splitlines():
                f = l.split(":")
                if f[0] == grp and len(f) >= 4:
                    members = [m for m in f[3].split(",") if m]
                    if username not in members:
                        members.append(username)
                    f[3] = ",".join(members)
                    l = ":".join(f)
                out.append(l)
            group_p.write_text("\n".join(out) + "\n")
    sd = root / "etc/sudoers.d"
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "90-easyvm").write_text(f"{username} ALL=(ALL) NOPASSWD: ALL\n")
    os.chmod(sd / "90-easyvm", 0o440)
    sudoers = root / "etc/sudoers"
    if sudoers.exists():
        txt = sudoers.read_text()
        if "includedir /etc/sudoers.d" not in txt:
            sudoers.write_text(txt.rstrip("\n") + "\n@includedir /etc/sudoers.d\n")

    # 5. hostname + serial console getty
    try:
        (root / "etc/hostname").write_text(hostname + "\n")
    except Exception:
        pass
    wants = root / "etc/systemd/system/getty.target.wants"
    wants.mkdir(parents=True, exist_ok=True)
    link = wants / "serial-getty@ttyS0.service"
    if not link.exists() and not link.is_symlink():
        link.symlink_to("/lib/systemd/system/serial-getty@.service")
    try:
        (root / "etc/securetty").write_text((root / "etc/securetty").read_text() + "\nttyS0\n")
    except Exception:
        pass

    # 6. default graphical target (when the distro ships a display manager)
    etc_sys = root / "etc/systemd/system"
    etc_sys.mkdir(parents=True, exist_ok=True)
    def _has_dm() -> bool:
        for cand in ("usr/lib/systemd/system/gdm3.service", "lib/systemd/system/gdm3.service",
                     "usr/lib/systemd/system/gdm.service", "lib/systemd/system/gdm.service",
                     "usr/lib/systemd/system/sddm.service", "usr/lib/systemd/system/plasmalogin.service",
                     "usr/lib/systemd/system/lightdm.service", "usr/lib/systemd/system/greetd.service",
                     "etc/systemd/system/display-manager.service"):
            if (root / cand).exists() or (root / cand).is_symlink():
                return True
        return False
    if _has_dm():
        dt = etc_sys / "default.target"
        # The live ISO often ships default.target -> multi-user.target; switch it to graphical.
        if dt.is_symlink() and "multi-user" in os.readlink(dt):
            dt.unlink()
        if not dt.exists() and not dt.is_symlink():
            dt.symlink_to("/usr/lib/systemd/system/graphical.target")
    # A DM binary installed without the display-manager.service alias (EndeavourOS ships
    # plasmalogin but no alias): wire the alias so graphical.target actually starts it.
    dm_link = etc_sys / "display-manager.service"
    if not dm_link.exists() and not dm_link.is_symlink():
        for unit in ("/usr/lib/systemd/system/plasmalogin.service",
                     "/usr/lib/systemd/system/sddm.service",
                     "/usr/lib/systemd/system/gdm.service",
                     "/usr/lib/systemd/system/gdm3.service",
                     "/usr/lib/systemd/system/lightdm.service",
                     "/usr/lib/systemd/system/ly.service"):
            if (root / unit.lstrip("/")).exists():
                dm_link.symlink_to(unit)
                break

    # 7. autologin, per display manager that exists on the disk
    def _set_kv(path: pathlib.Path, section: str, key: str, val: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text() if path.exists() else ""
        lines = text.splitlines()
        out, insec, wrote, seen = [], False, False, False
        for l in lines:
            if l.startswith("[") and l.endswith("]"):
                if insec and not wrote:
                    out.append(f"{key}={val}")
                    wrote = True
                insec = (l == f"[{section}]")
                seen = seen or insec
                out.append(l)
                continue
            if insec and l.split("=", 1)[0].strip() == key:
                if not wrote:
                    out.append(f"{key}={val}")
                    wrote = True
                continue
            out.append(l)
        if not wrote:
            if not seen:
                out.append(f"[{section}]")
            out.append(f"{key}={val}")
        path.write_text("\n".join(out) + "\n")

    # session name for AccountsService / sddm
    session = ""
    for sdir in ("usr/share/wayland-sessions", "usr/share/xsessions"):
        d = root / sdir
        if d.exists():
            names = sorted(p.name[:-len(".desktop")] for p in d.glob("*.desktop")
                           if not p.name.startswith("gnome-initial-setup"))
            if names:
                if "ubuntu" in names:
                    session = "ubuntu"
                elif "plasma" in names:
                    session = "plasma"
                elif "gnome" in names:
                    session = "gnome"
                else:
                    session = names[0]
                if session:
                    break

    # openSUSE: /etc/sysconfig/displaymanager DISPLAYMANAGER_AUTOLOGIN overrides gdm's custom.conf
    dm_sysconf = root / "etc/sysconfig/displaymanager"
    if dm_sysconf.exists():
        t = dm_sysconf.read_text()
        t = re.sub(r'^DISPLAYMANAGER_AUTOLOGIN=.*$', f'DISPLAYMANAGER_AUTOLOGIN="{username}"', t, flags=re.M)
        t = re.sub(r'^DISPLAYMANAGER_PASSWORD_LESS_LOGIN=.*$', 'DISPLAYMANAGER_PASSWORD_LESS_LOGIN="no"', t, flags=re.M)
        dm_sysconf.write_text(t)
    if (root / "etc/gdm3").exists() or (root / "etc/gdm").exists():
        gdm = root / ("etc/gdm3/custom.conf" if (root / "etc/gdm3").exists() else "etc/gdm/custom.conf")
        _set_kv(gdm, "daemon", "AutomaticLoginEnable", "true")
        _set_kv(gdm, "daemon", "AutomaticLogin", username)
        # AccountsService selects the session for autologin
        acct = root / "var/lib/AccountsService/users" / username
        acct.parent.mkdir(parents=True, exist_ok=True)
        acct.write_text(f"[User]\nSession={session or 'ubuntu'}\nXSession={session or 'ubuntu'}\n"
                        f"SystemAccount=false\n")
        # no GNOME first-login wizard
        for want in (root / "etc/systemd/user").glob("*.wants/gnome-initial-setup-*.service"):
            try:
                want.unlink()
            except Exception:
                pass
        for marker in (root / f"var/lib/gnome-initial-setup-done",
                       home / ".config/gnome-initial-setup-done",
                       home / ".gnome-initial-setup-done"):
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("yes\n")
            try:
                os.lchown(marker, uid, gid)
            except Exception:
                pass
    if (root / "etc/sddm.conf.d").exists() or (root / "etc/sddm.conf").exists() \
            or (root / "usr/lib/sddm").exists():
        sess = "plasma" if session == "plasma" else session
        conf = root / "etc/sddm.conf.d/50-easyvm.conf"
        _set_kv(conf, "Autologin", "User", username)
        if sess:
            _set_kv(conf, "Autologin", "Session", sess)
    # CachyOS uses plasmalogin (sddm fork) with /etc/plasmalogin.conf.d/autologin.conf
    pl = root / "etc/plasmalogin.conf.d/autologin.conf"
    if pl.exists() or (root / "usr/lib/systemd/system/plasmalogin.service").exists() \
            or (root / "etc/plasmalogin.conf").exists():
        _set_kv(pl, "Autologin", "User", username)
        if session:
            _set_kv(pl, "Autologin", "Session", f"{session}.desktop")
    if (root / "etc/lightdm").exists():
        _set_kv(root / "etc/lightdm/lightdm.conf", "Seat:*", "autologin-user", username)
        _set_kv(root / "etc/lightdm/lightdm.conf", "Seat:*", "autologin-user-timeout", "0")
    if (root / "etc/greetd").exists():
        # COSMIC/greetd (Pop!_OS): start the user's session directly instead of the greeter.
        # Pop!_OS boots the greeter through /etc/greetd/cosmic-greeter.toml (greetd --config),
        # whose [default_session] is the greeter; adding [initial_session] (with spaces around `=`
        # as greetd's hand-written TOML parser requires, and user= for the `command`) makes greetd
        # run the session as `username` without a prompt. Also adds the `cosmic-session` wrapper if
        # it is not on PATH; greetd uses command as an argv, so `cosmic-session` must exist.
        session_cmd = "cosmic-session"
        for cfgname in ("config.toml", "cosmic-greeter.toml"):
            cfg = root / "etc/greetd" / cfgname
            if not cfg.exists():
                continue
            text = cfg.read_text()
            if "initial_session" not in text:
                cfg.write_text(text.rstrip("\n") +
                               f'\n\n[initial_session]\ncommand = "{session_cmd}"\nuser = "{username}"\n')
            else:
                # Pop!_OS ships [initial_session] with user = "" (and command = "start-cosmic").
                lines = text.splitlines()
                out, insec = [], False
                for l in lines:
                    st = l.strip()
                    if st.startswith("[") and st.endswith("]"):
                        insec = (st == "[initial_session]")
                        out.append(l)
                        continue
                    if insec and st.split("=", 1)[0].strip() == "user":
                        out.append(f'user = "{username}"')
                        continue
                    out.append(l)
                cfg.write_text("\n".join(out) + "\n")
        # ensure cosmic-session is reachable as a bare command name for greetd
        cs = root / "usr/bin/cosmic-session"
        if cs.exists():
            try:
                cs.chmod(cs.stat().st_mode | 0o111)
            except Exception:
                pass
        # cosmic-session may need the user's groups (video/render/input) and a home; already set.
        # On Pop!_OS, the COSMIC greeter also needs the `cosmic-greeter` user; leave it alone.

    # 7a. SELinux: our extraction drops xattrs (labels), so enforcing SELinux cannot start systemd.
    selinux_cfg = root / "etc/selinux/config"
    if selinux_cfg.exists():
        t = selinux_cfg.read_text()
        t = re.sub(r"^SELINUX=.*$", "SELINUX=disabled", t, flags=re.M)
        selinux_cfg.write_text(t)
    # 7b. make sure the virtio devices are loaded even when the initramfs is hostonly (Pop!_OS):
    # /etc/modules-load.d is read by systemd-modules-load in the real root.
    ml = root / "etc/modules-load.d"
    ml.mkdir(parents=True, exist_ok=True)
    (ml / "99-easyvm-virtio.conf").write_text(
        "virtio_gpu\nvirtio_input\nvirtio_net\nvirtio_blk\nvirtio_scsi\nvirtio_balloon\nvirtio_console\n")
    # 8. keep the session from locking/blanking on the smoke screenshot
    if (root / "usr/share/glib-2.0/schemas").exists():
        dd = root / "etc/dconf/db/local.d"
        dd.mkdir(parents=True, exist_ok=True)
        (dd / "00-easyvm").write_text(
            "[org/gnome/desktop/session]\nidle-delay=uint32 0\n"
            "[org/gnome/desktop/screensaver]\nlock-enabled=false\nidle-activation-enabled=false\n"
            "[org/gnome/settings-daemon/plugins/power]\n"
            "sleep-inactive-ac-type='nothing'\nsleep-inactive-battery-type='nothing'\n")
        prof = root / "etc/dconf/profile/user"
        prof.parent.mkdir(parents=True, exist_ok=True)
        prof.write_text("user-db:user\nsystem-db:local\n")
    if (root / "etc/xdg").exists():
        (root / "etc/xdg/kscreenlockerrc").write_text(
            "[Daemon]\nAutolock=false\nLockOnResume=false\n")
        (root / "etc/xdg/powermanagementprofilesrc").write_text(
            "[AC][DPMSControl]\nidleTime=0\n[AC][SuspendSession]\nidleTime=0\n")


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


def _decompress_tail(tail: bytes) -> tuple[bytes, str]:
    """Decompress a compressed cpio stream; returns (bytes, codec name)."""
    if tail[:4] == b"\x28\xb5\x2f\xfd":
        out = subprocess.run(["zstd", "-d", "-c"], input=tail, capture_output=True)
        if out.returncode != 0:
            raise RuntimeError(f"zstd -d failed: {out.stderr[:200]!r}")
        return out.stdout, "zstd"
    if tail[:6] == b"\xfd7zXZ\x00":
        import lzma
        return lzma.decompress(tail), "xz"
    if tail[:3] == b"\x1f\x8b\x08":
        import gzip
        return gzip.decompress(tail), "gzip"
    return tail, "none"


def _compress_tail(data: bytes, codec: str) -> bytes:
    if codec == "zstd":
        return subprocess.run(["zstd", "-q", "-2", "-c"], input=data, capture_output=True,
                              check=True).stdout
    if codec == "gz" or codec == "gzip":
        import gzip
        return gzip.compress(data, compresslevel=6)
    if codec == "xz":
        import lzma
        return lzma.compress(data, format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32, preset=6)
    return data


def _uncompressed_prefix_end(raw: bytes) -> int:
    """Length of the leading chain of uncompressed newc cpio archives (microcode/firmware).

    Returns the byte offset where the compressed initramfs payload starts (or 0 if the whole
    initrd is a single compressed archive).
    """
    i = 0
    last_end = 0
    while i + 110 <= len(raw):
        if raw[i:i + 6] != b"070701":
            break
        try:
            size = int(raw[i + 54:i + 62], 16)
            namesize = int(raw[i + 94:i + 102], 16)
        except ValueError:
            break
        if namesize == 0 or namesize > 4096:
            break
        name = raw[i + 110:i + 110 + namesize - 1]
        nxt = i + ((110 + namesize + 3) & ~3) + ((size + 3) & ~3)
        if nxt > len(raw):
            break
        if name == b"TRAILER!!!":
            j = nxt
            while j < len(raw) and raw[j] == 0:
                j += 1
            last_end = j
            if j < len(raw) and raw[j:j + 6] == b"070701":
                i = j
                continue
            break
        i = nxt
    return last_end


def _unpack_initrd_tail(raw: bytes, work: pathlib.Path, label: str) -> tuple[bytes, str, pathlib.Path, str]:
    """Split an initrd into (prefix, codec, unpacked dir, tail bytes); shared by all patchers."""
    prefix_end = _uncompressed_prefix_end(raw)
    tail = raw[prefix_end:]
    cpio_bytes, codec = _decompress_tail(tail)
    if cpio_bytes[:6] != b"070701":
        # the whole file may be a gzip-compressed cpio (mint: 82MB of which the first bytes are
        # an uncompressed microcode archive then zstd; but some distros ship plain .lz initrd)
        cpio_bytes, codec = _decompress_tail(raw)
        if cpio_bytes[:6] != b"070701":
            raise RuntimeError(f"{label}: initrd payload is not newc cpio (codec {codec})")
        prefix_end = 0
    unpack = work / f"initrd-dir-{label}"
    _cpio_extract(cpio_bytes, unpack)
    return raw[:prefix_end], codec, unpack, tail


def _repack_initrd(prefix: bytes, codec: str, unpack: pathlib.Path, work: pathlib.Path,
                   label: str) -> pathlib.Path:
    new_cpio = _cpio_pack(unpack)
    comp = _compress_tail(new_cpio, codec)
    out = work / "initrd.patched"
    out.write_bytes(prefix + comp)
    return out


def _set_kv_in(path: pathlib.Path, section: str, key: str, val: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text().splitlines() if path.exists() else []
    out, insec, wrote, seen = [], False, False, False
    for l in lines:
        if l.startswith("[") and l.endswith("]"):
            if insec and not wrote:
                out.append(f"{key}={val}")
                wrote = True
            insec = (l == f"[{section}]")
            seen = seen or insec
            out.append(l)
            continue
        if insec and l.split("=", 1)[0].strip() == key:
            if not wrote:
                out.append(f"{key}={val}")
                wrote = True
            continue
        out.append(l)
    if not wrote:
        if not seen:
            out.append(f"[{section}]")
        out.append(f"{key}={val}")
    path.write_text("\n".join(out) + "\n")


def patch_initrd(initrd: pathlib.Path, work: pathlib.Path, *, drop_casper: bool = True) -> pathlib.Path:
    """Rewrite an Ubuntu/casper-family initrd so it boots a plain root=UUID partition.

    The initrd is a chain of newc cpio archives; the trailing compressed archive (zstd on Ubuntu,
    gzip on Zorin, zstd on Kubuntu/Pop!_OS) carries initramfs-tools + /scripts/casper. Its
    conf/conf.d/default-boot-to-casper.conf sets BOOT=casper, which makes init wait for a live
    medium and drop to a shell / "Unable to find a medium containing a live file system" on a
    normal disk. Drop the casper conf/scripts and repack the same archive with the same codec.
    """
    raw = initrd.read_bytes()
    prefix, codec, unpack, _tail = _unpack_initrd_tail(raw, work, "casper")
    removed = []
    if drop_casper:
        for rel in ("conf/conf.d/default-boot-to-casper.conf",
                    "conf/conf.d/casperize.conf",
                    "conf/conf.d/live-initrd.conf",
                    "scripts/casper", "scripts/casper-helpers", "scripts/casper-functions",
                    "scripts/init-premount/casper", "scripts/casper-premount",
                    "scripts/casper-bottom"):
            target = unpack / rel
            if target.is_dir():
                shutil.rmtree(target)
                removed.append(rel)
            elif target.exists():
                target.unlink()
                removed.append(rel)
    out = _repack_initrd(prefix, codec, unpack, work, "casper")
    log(f"initrd patched ({codec}): dropped {removed}, {len(raw)} -> {len(out.read_bytes())} bytes")
    return out


def patch_initrd_archiso(initrd: pathlib.Path, work: pathlib.Path) -> pathlib.Path:
    """Arch/archiso initrd: drop the archiso hooks so it mounts a plain root=UUID partition.

    Arch's init is initramfs-tools-like (parse_cmdline + default_mount_handler), and /config lists
    the hooks. The archiso hook waits for a live medium / ISO and drops to a shell on a fixed disk;
    setting HOOKS=udev and no early/late hooks turns it into a normal root=UUID boot.
    """
    raw = initrd.read_bytes()
    prefix, codec, unpack, _tail = _unpack_initrd_tail(raw, work, "arch")
    conf = unpack / "config"
    text = conf.read_text()
    out_lines = []
    for line in text.splitlines():
        if line.startswith("EARLYHOOKS="):
            out_lines.append('EARLYHOOKS="udev"')
        elif line.startswith("HOOKS="):
            out_lines.append('HOOKS="udev"')
        elif line.startswith("LATEHOOKS="):
            out_lines.append('LATEHOOKS=""')
        elif line.startswith("CLEANUPHOOKS="):
            out_lines.append('CLEANUPHOOKS="udev"')
        else:
            out_lines.append(line)
    conf.write_text("\n".join(out_lines) + "\n")
    out = _repack_initrd(prefix, codec, unpack, work, "arch")
    log(f"arch initrd patched ({codec}): hooks -> udev, {len(raw)} -> {len(out.read_bytes())} bytes")
    return out


def patch_initrd_minimal(initrd: pathlib.Path, work: pathlib.Path, rootdir: pathlib.Path,
                         root_uuid: str, init_path: str, modules_rel: list[str],
                         module_order: list[str], *, label: str = "minimal",
                         extra_init: str = "") -> pathlib.Path:
    """Build a minimal busybox initramfs that boots a plain root=UUID ext4 disk.

    Used for distros whose stock ISO initrd is live-medium only (NixOS ISO: no ext4/virtio
    modules, no root=UUID; MX/antiX: init only looks for /antiX/linuxfs). We build a tiny
    gzip cpio with a static busybox, the handful of kernel modules needed for virtio-blk +
    ext4 (taken from the module tree already extracted into the rootfs), and an init script
    that insmods them, mounts the ext4 root and hands over to `init_path` (or switch_root).
    """
    busybox = pathlib.Path("/bin/busybox")
    if not busybox.exists():
        busybox = pathlib.Path(shutil.which("busybox") or "/bin/busybox")
    if not busybox.exists():
        raise RuntimeError(f"patch_initrd_{label}: static busybox not found (install busybox-static)")
    mods_dir = None
    for rel in modules_rel:
        for cand in (rootdir / rel, rootdir / "nix" / rel):
            if (cand / "kernel").exists():
                mods_dir = cand / "kernel"
                break
        if mods_dir:
            break
    if mods_dir is None:
        raise RuntimeError(f"patch_initrd_{label}: module tree {modules_rel} not found under {rootdir}")
    stage = work / "min-initrd"
    if stage.exists():
        shutil.rmtree(stage)
    (stage / "bin").mkdir(parents=True)
    (stage / "mods").mkdir()
    (stage / "proc").mkdir(); (stage / "sys").mkdir(); (stage / "dev").mkdir()
    (stage / "sysroot").mkdir()
    shutil.copy2(busybox, stage / "bin/busybox")
    (stage / "bin/busybox").chmod(0o755)
    for name in ("sh", "mount", "umount", "insmod", "sleep", "blkid", "switch_root",
                 "mkdir", "cat", "echo", "ls", "dmesg"):
        os.symlink("busybox", stage / "bin" / name)
    loaded = []
    for rel in module_order:
        found = None
        for ext in (".ko.xz", ".ko.zst", ".ko"):
            cand = mods_dir / (rel + ext)
            if cand.exists():
                found = cand
                break
        if found is None:
            continue
        flat = pathlib.Path(rel).name + ".ko"
        if found.suffix == ".xz":
            with open(stage / "mods" / flat, "wb") as out:
                subprocess.run(["xz", "-dc", str(found)], stdout=out, check=True)
        elif found.suffix == ".zst":
            with open(stage / "mods" / flat, "wb") as out:
                subprocess.run(["zstd", "-dc", str(found)], stdout=out, check=True)
        else:
            shutil.copy2(found, stage / "mods" / flat)
        loaded.append(flat[:-3])
    init_script = f"""#!/bin/busybox sh
/bin/busybox --install -s /bin
mount -t proc none /proc
mount -t sysfs none /sys
mount -t devtmpfs none /dev 2>/dev/null
for m in {' '.join(loaded)}; do insmod /mods/$m.ko 2>/dev/null; done
sleep 2
rootdev=$(blkid -U "{root_uuid}" 2>/dev/null | head -n 1)
[ -z "$rootdev" ] && rootdev=/dev/vda2
echo "{label}-initrd: mounting $rootdev on /sysroot"
mount -t ext4 -o rw "$rootdev" /sysroot || exec sh
mkdir -p /sysroot/proc /sysroot/sys /sysroot/dev /sysroot/run /sysroot/tmp
mount --move /proc /sysroot/proc
mount --move /sys /sysroot/sys
mount --move /dev /sysroot/dev
{extra_init}
if [ -x "/sysroot{init_path}" ]; then
  exec switch_root /sysroot "{init_path}"
fi
echo "{label}-initrd: {init_path} missing on root"
exec sh
"""
    (stage / "init").write_text(init_script)
    (stage / "init").chmod(0o755)
    cpio = _cpio_pack(stage)
    out = work / "initrd.patched"
    out.write_bytes(subprocess.run(["gzip", "-c", "-9"], input=cpio,
                                   capture_output=True, check=True).stdout)
    shutil.rmtree(stage, ignore_errors=True)
    log(f"{label} initrd built: busybox + {len(loaded)} modules ({', '.join(loaded)}), "
        f"{len(out.read_bytes())} bytes")
    return out


def patch_initrd_drop(initrd: pathlib.Path, work: pathlib.Path, drop: list[str]) -> pathlib.Path:
    """Remove listed files/dirs from the initrd archive (same codec on repack)."""
    raw = initrd.read_bytes()
    prefix, codec, unpack, _tail = _unpack_initrd_tail(raw, work, "drop")
    removed = []
    for rel in drop:
        t = unpack / rel
        if t.is_dir():
            shutil.rmtree(t)
            removed.append(rel)
        elif t.exists():
            t.unlink()
            removed.append(rel)
    out = _repack_initrd(prefix, codec, unpack, work, "drop")
    log(f"initrd patched ({codec}): dropped {removed}, {len(raw)} -> {len(out.read_bytes())} bytes")
    return out


def build_grub_efi(work: pathlib.Path, root_uuid: str, *, cmdline_extra: str = "") -> pathlib.Path:
    cfg = work / "grub-standalone.cfg"
    cmdline = ("root=UUID=%s rootfstype=ext4 rw console=tty0 console=ttyS0,115200 loglevel=7 %s"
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
        patch_initrd_casper: bool = False, patch_initrd_arch: bool = False,
        username: str = "vmuser", rootfs_is_nix_store: bool = False,
        initrd_drop: list[str] | None = None,
        rootfs_ext4_inner: str | None = None,
        patch_initrd_nixos_mode: bool = False, nixos_init: str = "",
        nixos_modules: str = "", mask_services: list[str] | None = None,
        patch_initrd_minimal_mode: bool = False, minimal_init: str = "",
        minimal_modules: list[str] | None = None,
        minimal_module_order: list[str] | None = None,
        minimal_extra_init: str = "") -> pathlib.Path:
    work.mkdir(parents=True, exist_ok=True)
    media = work / "media"
    log(f"extracting rootfs/kernel/initrd from {disk_iso.name}")
    candidates = [rootfs_member] if isinstance(rootfs_member, str) else list(rootfs_member)
    rootfs_member = None
    chosen_idx = 0
    for idx, cand in enumerate(candidates):
        try:
            rootfs = extract_from_iso(disk_iso, cand, media / "rootfs.squashfs")
            rootfs_member = cand
            chosen_idx = idx
            break
        except Exception:
            continue
    if rootfs_member is None:
        raise RuntimeError(f"none of the rootfs candidates exist in {disk_iso}: {candidates}")
    # layers only apply to a multi-layer preset whose FIRST candidate exists (e.g. Manjaro);
    # an alternate candidate (e.g. kubuntu's /casper/filesystem.squashfs) is a single-layer rootfs.
    overlay_layers = candidates[1:] if chosen_idx == 0 else []
    kernel = extract_from_iso(disk_iso, kernel_member, media / "vmlinuz")
    initrd = extract_from_iso(disk_iso, initrd_member, media / "initrd")
    esp_mib = ESP_MIB
    disk_bytes = disk_gb * 1024 * 1024 * 1024
    p2_start_bytes = 1024 * 1024 + esp_mib * 1024 * 1024 + 1024 * 1024
    magic = rootfs.read_bytes()[:4]
    rootdir = work / "rootdir"
    cleanup_rootdir(rootdir)
    rootdir.mkdir(parents=True)
    if magic == b"hsqs" and rootfs_ext4_inner:
        # e.g. openSUSE: squashfs.img contains LiveOS/rootfs.img (ext4). Unpack the squashfs, then
        # expand the inner ext4 image with debugfs rdump into the real rootdir.
        tmp = work / "outer-squashfs"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        log(f"unsquashfs outer {rootfs.name} -> {tmp}")
        r = subprocess.run(["unsquashfs", "-no-xattrs", "-f", "-d", str(tmp), str(rootfs)],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if r.returncode not in (0, 2):
            tail = (r.stdout or b"")[-1500:].decode("utf-8", "replace")
            log(f"unsquashfs outer failed rc={r.returncode}:\n{tail}")
            raise RuntimeError(f"unsquashfs outer failed rc={r.returncode}")
        inner = tmp / rootfs_ext4_inner.lstrip("/")
        if not inner.exists():
            raise RuntimeError(f"inner ext4 image {rootfs_ext4_inner} not found under {tmp}")
        rootdir.rmdir()
        rootdir.mkdir(parents=True)
        log(f"debugfs rdump {inner.name} ({inner.stat().st_size} bytes) -> {rootdir}")
        r = subprocess.run(["debugfs", "-R", f"rdump / {rootdir}", str(inner)],
                           capture_output=True, text=True)
        if r.returncode != 0 and not (rootdir / "etc").exists():
            raise RuntimeError(f"debugfs rdump failed: {r.stderr[:300]}")
        # debugfs rdump creates `<rootdir>/<top-level entries>`; it can leave /lost+found etc.
        shutil.rmtree(tmp, ignore_errors=True)
        inner = None
    elif magic == b"hsqs":
        log(f"unsquashfs {rootfs.name} ({rootfs.stat().st_size} bytes) -> {rootdir}")
        r = subprocess.run(["unsquashfs", "-no-xattrs", "-f", "-d", str(rootdir), str(rootfs)],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        # rc 2 = non-fatal (e.g. xattr/ownership warnings when not root); trust the tree instead
        if r.returncode == 2:
            tail = (r.stdout or b"")[-600:].decode("utf-8", "replace")
            log(f"unsquashfs rc=2 (non-fatal): {tail.strip().splitlines()[-1] if tail.strip() else ''}")
        if r.returncode not in (0, 2) or (not (rootdir / "etc").exists() and not rootfs_is_nix_store):
            tail = (r.stdout or b"")[-1500:].decode("utf-8", "replace")
            log(f"unsquashfs failed rc={r.returncode}:\n{tail}")
            raise RuntimeError(f"unsquashfs failed rc={r.returncode}")
    elif magic == b"\xe2\xe1\xf5\xe0" or rootfs.read_bytes()[1024:1028] == b"\xe2\xe1\xf5\xe0":
        # Fedora 45 Workstation ships an EROFS live root (older erofs-utils 1.9.1 cannot decode
        # it; use the locally built 1.9.4 at /tmp/erofs-utils/fsck/fsck.erofs when present).
        erofs_fsck = "/tmp/erofs-utils/fsck/fsck.erofs"
        if not os.path.exists(erofs_fsck):
            erofs_fsck = shutil.which("fsck.erofs") or "fsck.erofs"
        log(f"fsck.erofs --extract {rootfs.name} ({rootfs.stat().st_size} bytes) -> {rootdir}")
        # fsck.erofs locates the superblock at its standard 1024-byte offset on its own
        shr(erofs_fsck, f"--extract={rootdir}", str(rootfs),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not (rootdir / "etc").exists():
            raise RuntimeError("erofs extraction produced no /etc")
    else:
        raise RuntimeError(f"{rootfs_member} is not squashfs/erofs (magic {magic!r})")
    if rootfs_is_nix_store:
        # NixOS ISO's squashfs is only /nix; build a minimal root around it so the NixOS init
        # (init=/nix/store/...-nixos-system-.../init) can boot with root=UUID.
        # the ISO's /nix-store.squashfs is a flat unpack of /nix/store entries; place them at
        # /nix/store/<name> so all /nix/store/... references in the system closure resolve.
        nixdir = rootdir / "nix"
        nixdir.mkdir(exist_ok=True)
        store = nixdir / "store"
        store.mkdir(parents=True)
        for item in list(rootdir.iterdir()):
            if item.name == "nix":
                continue
            item.rename(store / item.name)
        for d in ("etc", "var", "tmp", "run", "root", "home", "bin", "sbin", "usr", "lib", "lib64"):
            (rootdir / d).mkdir(exist_ok=True)
        for name in ("systemd", "bash", "sh", "env"):
            (rootdir / "bin" / name).symlink_to(f"/nix/var/nix/profiles/system/sw/bin/{name}")
        (rootdir / "sbin").rmdir()
        (rootdir / "sbin").symlink_to("bin")
        (rootdir / "lib").rmdir()
        (rootdir / "lib").symlink_to("usr/lib")
        (rootdir / "lib64").rmdir()
        (rootdir / "lib64").symlink_to("usr/lib")
        (rootdir / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
        (rootdir / "etc/group").write_text("root:x:0:\n")
        (rootdir / "etc/shadow").write_text("root::20000:0:99999:7:::\n")
        (rootdir / "etc/hostname").write_text(hostname + "\n")
        (rootdir / "etc/fstab").write_text("")
        (rootdir / "etc/nixos").mkdir(exist_ok=True)
        # the NixOS init expects /etc/nixos and the system closure; keep the ISO's own configuration
        cfg_src = rootdir / "nix/var/nix/profiles/system/etc/nixos/configuration.nix"
        if cfg_src.exists():
            shutil.copyfile(cfg_src, rootdir / "etc/nixos/configuration.nix")
        # Do NOT create a real /etc/systemd/system directory: NixOS's setup-etc.pl must be
        # able to symlink /etc/systemd/system -> /nix/store/...-system-units (the ISO config
        # already has gdm AutomaticLogin=nixos enabled).
        # Strip the live-ISO fstab entries (iso9660 /iso + /nix/.ro-store + overlay /nix/store):
        # on a normal ext4 root they make systemd wait 90s for a missing by-label device.
        # setup-etc.pl (during Stage-2 activation) links /etc/fstab from a store path like
        # /nix/store/<hash>-etc-fstab, so rewrite every fstab candidate in the store.
        fstab_targets = list((rootdir / "nix/store").glob("*-etc-fstab"))
        fstab_targets += list((rootdir / "nix/store").glob("*-fstab"))
        if (rootdir / "etc/fstab").exists():
            fstab_targets.append(rootdir / "etc/fstab")
        for target in fstab_targets:
            if target.is_symlink() or not target.is_file():
                continue
            lines = target.read_text().splitlines()
            keep = [l for l in lines
                    if l.strip() and not l.strip().startswith("#")
                    and "/iso" not in l and "nix/.ro-store" not in l
                    and "nix/.rw-store" not in l and " /nix/store " not in l]
            if any("/iso" in l or "nix/.ro-store" in l or " /nix/store " in l for l in lines):
                target.write_text("# reconfigured by easy-hypervisor-os-compat\n" +
                                  "".join(l + "\n" for l in keep))
                log(f"nixos: stripped live-ISO fstab entries from {target.relative_to(rootdir)}")
        # similar: drop generated mount units for the live ISO / overlay if present in system-units
        for su in (rootdir / "nix/store").glob("*-system-units"):
            if not su.is_dir():
                continue
            for p in su.glob("*"):
                if any(k in p.name for k in ("iso.mount", "nix-.ro-store", "nix-store.mount")):
                    try:
                        p.unlink()
                    except OSError:
                        pass
        log("nixos: built root around /nix store")
    else:
        patch_root(rootdir, password=password, hostname=hostname, username=username)
        if mask_services:
            mask_systemd_units(rootdir, mask_services)
    # multi-layer live rootfs (e.g. Manjaro: rootfs + desktopfs + mhwdfs + livefs): overlay the
    # remaining layers on top of the base rootdir, later layers override earlier files.
    if not rootfs_is_nix_store and overlay_layers:
        for i, extra_member in enumerate(overlay_layers, start=1):
            extra_file = media / f"rootfs-layer{i}.squashfs"
            try:
                extract_from_iso(disk_iso, extra_member, extra_file)
            except Exception as e:  # noqa: BLE001
                log(f"layer {extra_member} not present ({e}); skipping")
                continue
            layer_dir = work / f"rootdir-layer{i}"
            if layer_dir.exists():
                shutil.rmtree(layer_dir)
            layer_dir.mkdir(parents=True)
            log(f"overlay layer {extra_member} ({extra_file.stat().st_size} bytes)")
            shr("unsquashfs", "-no-xattrs", "-f", "-d", str(layer_dir), str(extra_file),
                stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            # overlay: copy over the base, keeping symlinks/permissions; remove files the layer
            # marks as whiteouts (.wh.)
            for item in layer_dir.rglob("*"):
                rel = item.relative_to(layer_dir)
                dst = rootdir / rel
                if item.name.startswith(".wh."):
                    target = dst.parent / item.name[4:]
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target, ignore_errors=True)
                    else:
                        target.unlink(missing_ok=True)
                    continue
                if item.is_dir() and not item.is_symlink():
                    dst.mkdir(parents=True, exist_ok=True)
                elif item.is_symlink():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if dst.exists() or dst.is_symlink():
                        dst.unlink()
                    os.symlink(os.readlink(item), dst)
                else:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if dst.exists() or dst.is_symlink():
                        dst.unlink()
                    shutil.copy2(item, dst)
            shutil.rmtree(layer_dir, ignore_errors=True)
    root_uuid = str(uuid.uuid4())
    # kernel + initrd go into the root partition /boot
    boot = rootdir / "boot"
    boot.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(kernel, boot / "vmlinuz")
    if patch_initrd_casper:
        initrd = patch_initrd(initrd, work)
    elif patch_initrd_arch:
        initrd = patch_initrd_archiso(initrd, work)
    if patch_initrd_minimal_mode:
        initrd = patch_initrd_minimal(
            initrd, work, rootdir, root_uuid, minimal_init,
            minimal_modules or [], minimal_module_order or [],
            label="mx", extra_init=minimal_extra_init)
    elif patch_initrd_nixos_mode:
        initrd = patch_initrd_minimal(
            initrd, work, rootdir, root_uuid, nixos_init,
            [f"nix/store/{nixos_modules}", nixos_modules],
            ["lib/crc/crc16", "fs/mbcache", "fs/jbd2/jbd2", "fs/ext4/ext4",
             "drivers/virtio/virtio_ring", "drivers/virtio/virtio",
             "drivers/virtio/virtio_pci_modern_dev", "drivers/virtio/virtio_pci_legacy_dev",
             "drivers/virtio/virtio_pci", "drivers/block/virtio_blk"],
            label="nixos")
    if initrd_drop:
        initrd = patch_initrd_drop(initrd, work, initrd_drop)
    shutil.copyfile(initrd, boot / "initrd")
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
    # layout intermediates are large and reproducible; keep only the assembled disk
    for name in ("root.img",):
        try:
            (work / name).unlink()
        except OSError:
            pass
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
    ap.add_argument("--user", default="vmuser")
    ap.add_argument("--cmdline-extra", default="")
    ap.add_argument("--patch-initrd-casper", action="store_true",
                    help="drop the live-medium casper boot hook from the initrd")
    ap.add_argument("--patch-initrd-arch", action="store_true",
                    help="drop the archiso live-medium hooks from the initrd")
    ap.add_argument("--publish", action="store_true")
    args = ap.parse_args()
    patch_initrd_nixos = False
    nixos_init = ""
    nixos_modules = ""
    patch_initrd_minimal_flag = False
    minimal_init = ""
    minimal_modules: list[str] = []
    minimal_module_order: list[str] = []
    minimal_extra_init = ""
    if args.distro:
        d = DISTROS[args.distro]
        args.rootfs = args.rootfs or d["rootfs"]
        args.kernel = args.kernel or d["kernel"]
        args.initrd = args.initrd or d["initrd"]
        if not args.cmdline_extra:
            args.cmdline_extra = d.get("cmdline_extra", "")
        if d.get("patch_initrd_casper"):
            args.patch_initrd_casper = True
        if d.get("patch_initrd_arch"):
            args.patch_initrd_arch = True
        nixos_init = d.get("nixos_init", "")
        nixos_modules = d.get("nixos_modules", "")
        patch_initrd_nixos = bool(d.get("patch_initrd_nixos"))
        patch_initrd_minimal_flag = bool(d.get("patch_initrd_minimal"))
        minimal_init = d.get("minimal_init", "")
        minimal_modules = d.get("minimal_modules", [])
        minimal_module_order = d.get("minimal_module_order", [])
        minimal_extra_init = d.get("minimal_extra_init", "")
    if not (args.rootfs and args.kernel and args.initrd):
        ap.error("give --distro or all of --rootfs/--kernel/--initrd")
    disk = run(pathlib.Path(args.iso), pathlib.Path(args.work),
               rootfs_member=args.rootfs, kernel_member=args.kernel, initrd_member=args.initrd,
               disk_gb=args.disk_gb, password=args.password, hostname=args.hostname,
               cmdline_extra=args.cmdline_extra,
               patch_initrd_casper=args.patch_initrd_casper,
               patch_initrd_arch=args.patch_initrd_arch, username=args.user,
               rootfs_is_nix_store=bool(args.distro and DISTROS[args.distro].get("rootfs_is_nix_store")),
               initrd_drop=(DISTROS[args.distro].get("initrd_drop") if args.distro else None),
               rootfs_ext4_inner=(DISTROS[args.distro].get("rootfs_ext4_inner") if args.distro else None),
               patch_initrd_nixos_mode=patch_initrd_nixos, nixos_init=nixos_init,
               nixos_modules=nixos_modules,
               mask_services=(DISTROS[args.distro].get("mask_services") if args.distro else None),
               patch_initrd_minimal_mode=patch_initrd_minimal_flag,
               minimal_init=minimal_init, minimal_modules=minimal_modules,
               minimal_module_order=minimal_module_order,
               minimal_extra_init=minimal_extra_init)
    if args.publish:
        out = pathlib.Path(args.work) / "disk.raw.zst"
        publish_raw_zst(disk, out)
        log(f"published {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
