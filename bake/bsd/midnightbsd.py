#!/usr/bin/env python3
"""midnightbsd.py — bake a bootable MidnightBSD 4.0.9 desktop disk from disc1.

MidnightBSD is built around its desktop (MidnightBSD Workspace / Xfce): the disc1 ISO itself carries
no X11 — its own `firstboot` script installs `midnightbsd-desktop` (Xorg + mlogind + Xfce) from the
project's mports mirror on first boot.  This baker does what that script does, offline:

  * the `midnightbsd-desktop` mport dependency closure (488 packages, ~870 MB) is unpacked on the host
    into a `/usr/local` tree (`--mports-dir`, or downloaded from the official mirror when absent), and
    overlaid into the baked root tree;
  * the target disk (UFS2 GPT + loader.efi ESP, FreeBSD mother appliance) is built like FreeBSD's;
  * mlogind is configured for auto-login (vmuser / admin1) into the Xfce session on the console,
    with dbus enabled; firstboot's `/etc/fbreceipt` is pre-seeded so its network wizard never runs.

The disk boots UEFI -> loader.efi -> UFS2 root -> mlogind -> Xfce on stdvga (scfb/efifb).

Usage:
    python3 -u -m bake.bsd.midnightbsd --iso /work/iso/midnightbsd.iso --mother /work/mother-freebsd.img \
        --work /work/bake/midnightbsd --ehyp /work/oscompat/bin/ehyp [--mports-dir /work/bake/mb-local]
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import sys

from bake.bsd import bsdlike

MIRROR_BASE = "https://www.midnightbsd.org/ftp/MidnightBSD/mports/packages/amd64/4.0"
XINITRC = '''#!/bin/sh
exec /usr/local/bin/startxfce4
'''

XORG_CONF = '''Section "ServerLayout"
    Identifier "Layout0"
    Screen "Screen0"
EndSection
Section "Device"
    Identifier "Card0"
    Driver "scfb"
EndSection
Section "Monitor"
    Identifier "Monitor0"
    HorizSync 31.5-48.5
    VertRefresh 50-90
EndSection
Section "Screen"
    Identifier "Screen0"
    Device "Card0"
    Monitor "Monitor0"
    SubSection "Display"
        Depth 24
        Modes "1280x800"
    EndSubSection
EndSection
'''

# mports packages create these system accounts in their +INSTALL scripts, which we skip when
# unpacking the closure on the host; dbus/avahi/polkit/colord refuse to start without them.
ACCOUNTS = [
    (555, "messagebus", "D-Bus Message Bus"),
    (558, "avahi", "Avahi"),
    (560, "haldaemon", "HAL"),
    (562, "polkitd", "PolicyKit"),
    (563, "colord", "Colord"),
]

MLOGIND_CONF = '''default_path        /sbin:/bin:/usr/sbin:/usr/bin:/usr/games:/usr/local/sbin:/usr/local/bin
default_xserver     /usr/local/bin/X
xserver_arguments   -nolisten tcp vt09
halt_cmd            /sbin/shutdown -p now
reboot_cmd          /sbin/shutdown -r now
console_cmd         /usr/local/bin/xterm -C -fg white -bg black +sb -T "Console login" -e /bin/sh -c "/bin/cat /etc/motd; exec /usr/bin/login"
suspend_cmd         /usr/sbin/acpiconf -s 3
xauth_path          /usr/local/bin/xauth
authfile            /var/run/mlogind.auth
login_cmd           exec /bin/sh - ~/.xinitrc %session
dbus_launch         auto
sessiondir          /usr/local/share/xsessions/
welcome_msg         Welcome to %host
shutdown_msg        The system is powering down...
reboot_msg          The system is rebooting...
default_user        vmuser
focus_password      no
auto_login          yes
current_theme       default
lockfile            /var/run/mlogind.pid
logfile             /var/log/mlogind.log
'''

RC_CONF = '''hostname="easyvm-midnightbsd"
sshd_enable="NO"
sendmail_enable="NONE"
sendmail_submit_enable="NO"
sendmail_outbound_enable="NO"
sendmail_msp_queue_enable="NO"
dumpdev="NO"
syslogd_enable="NO"
cron_enable="NO"
dbus_enable="YES"
dbus_flags="--system"
mlogind_enable="YES"
hald_enable="YES"
consolekit_enable="YES"
'''


def ensure_mports(mports_dir: pathlib.Path) -> pathlib.Path:
    """Return a host-side `/usr/local` overlay dir containing the midnightbsd-desktop closure."""
    if (mports_dir / "usr/local/bin/startxfce4").exists() or (mports_dir / "bin/startxfce4").exists():
        return mports_dir
    raise RuntimeError(
        f"mports overlay {mports_dir} not found; fetch the midnightbsd-desktop package closure "
        f"from {MIRROR_BASE}/ into it first (see scripts/bsd_mports.py)")


def _hook_factory(mports: pathlib.Path, tree_work: pathlib.Path):
    def hook(tree: pathlib.Path) -> None:
        log = bsdlike.log
        log(f"overlaying the mports desktop tree ({mports}) into usr/local")
        # mports extraction places everything under usr/local (some tools keep a nested usr/local)
        src_root = mports / "usr/local" if (mports / "usr/local").is_dir() else mports
        dst_root = tree / "usr/local"
        dst_root.mkdir(parents=True, exist_ok=True)
        subprocess = bsdlike.subprocess
        # cp -a preserves symlinks/permissions; 5 GB takes a few seconds
        subprocess.run(["cp", "-a", f"{src_root}/.", str(dst_root)], check=True)
        etc = tree / "etc"
        (etc / "rc.conf").write_text(RC_CONF)
        (etc / "fbreceipt").write_text("")
        fb = etc / "rc.d" / "firstboot"
        if fb.exists():
            fb.unlink()
        (tree / "usr/local/etc/mlogind.conf").write_text(MLOGIND_CONF)
        # the mports GLib schemas are shipped as .xml only: compile them at boot (the packager
        # normally runs glib-compile-schemas in +POSTINSTALL, which we skip when overlaying on the
        # host).  Without gschemas.compiled xfce4-session aborts with "No GSettings schemas are
        # installed on the system" (signal 5) right after mlogind starts X.
        rc_local = etc / "rc.local"
        rc_text = rc_local.read_text() if rc_local.exists() else "#!/bin/sh\n"
        # first-boot pkg registration for the overlay (network-free): GLib schemas, gdk-pixbuf
        # loaders cache (without it GTK aborts "Unrecognized image file format" and xfce4-session
        # dies on signal 6), fontconfig config, MIME database.
        rc_setup = (
            "/usr/local/bin/glib-compile-schemas /usr/local/share/glib-2.0/schemas 2>/dev/null || true\n"
            "/usr/local/bin/gdk-pixbuf-query-loaders /usr/local/lib/gdk-pixbuf-2.0/2.10.0/loaders/*.so "
            "> /usr/local/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache 2>/dev/null || true\n"
            "cp -f /usr/local/etc/fonts/fonts.conf.sample /usr/local/etc/fonts/fonts.conf 2>/dev/null || true\n"
            "/usr/local/bin/update-mime-database /usr/local/share/mime 2>/dev/null || true\n"
            "/usr/local/bin/gtk-update-icon-cache -f -q /usr/local/share/icons/elementary-xfce 2>/dev/null || true\n"
        )
        if "glib-compile-schemas" not in rc_text:
            lines = rc_text.splitlines(keepends=True)
            # insert after the shebang
            rc_local.write_text(lines[0] + rc_setup + "".join(lines[1:]))
        rc_local.chmod(0o755)
        # ConsoleKit: mlogind opens its session through org.freedesktop.ConsoleKit on the system
        # bus; without the daemon running it fails with "Failed to execute program
        # org.freedesktop.ConsoleKit: Permission denied" and the X session exits immediately.
        ck = tree / "usr/local/etc/rc.d/console-kit-daemon"
        if not ck.exists():
            ck.write_text("""#!/bin/sh
# PROVIDE: consolekit
# REQUIRE: dbus
# KEYWORD: shutdown
. /etc/rc.subr
name=consolekit
rcvar=consolekit_enable
command=/usr/sbin/daemon
command_args="-f -p /var/run/ConsoleKit/pid /usr/local/sbin/console-kit-daemon --no-daemon"
run_rc_command "$1"
""")
            ck.chmod(0o755)
        (tree / "var/run/ConsoleKit").mkdir(parents=True, exist_ok=True)
        (tree / "var/db/ConsoleKit").mkdir(parents=True, exist_ok=True)
        # complete Xorg config for the kernel efifb (scfb driver): the cardDetect stub lacks
        # ServerLayout/Screen/Monitor and Xorg 1.21 rejects it with "no screens found"
        for conf in (tree / "usr/local/etc/X11/xorg.conf", tree / "etc/X11/xorg.conf"):
            conf.parent.mkdir(parents=True, exist_ok=True)
            conf.write_text(XORG_CONF)
        # add the mports service accounts to master.passwd/group (pwd_mkdb rebuilds the db later)
        mp = etc / "master.passwd"
        grp = etc / "group"
        mp_text = mp.read_text() if mp.exists() else ""
        gr_text = grp.read_text() if grp.exists() else ""
        for uid, user, gecos in ACCOUNTS:
            if f"\n{user}:" not in "\n" + mp_text:
                if not mp_text.endswith("\n"):
                    mp_text += "\n"
                mp_text += f"{user}:*:{uid}:{uid}::0:0:{gecos}:/nonexistent:/usr/sbin/nologin\n"
            if f"\n{user}:" not in "\n" + gr_text:
                if not gr_text.endswith("\n"):
                    gr_text += "\n"
                gr_text += f"{user}:*:{uid}:\n"
        mp.write_text(mp_text)
        grp.write_text(gr_text)
        home = tree / "home/vmuser"
        home.mkdir(parents=True, exist_ok=True)
        (home / ".xinitrc").write_text(XINITRC)
        (home / ".xinitrc").chmod(0o755)
        (home / ".xsession").write_text(XINITRC)
        (home / ".xsession").chmod(0o755)
        os.chown(home, 1001, 1001)
        for fn in (".xinitrc", ".xsession"):
            os.chown(home / fn, 1001, 1001)
        # the X session needs to find /usr/local/bin (startxfce4)
        prof = etc / "profile"
        prof_text = prof.read_text() if prof.exists() else ""
        if "/usr/local/bin" not in prof_text.split("PATH=")[0]:
            prof.write_text(prof_text + '\nPATH=/usr/local/bin:/usr/local/sbin:$PATH; export PATH\n')
    return hook


def bake(iso: pathlib.Path, mother: pathlib.Path, work: pathlib.Path, ehyp_bin: str,
         disk_gb: int = 24, mports_dir: pathlib.Path | None = None) -> pathlib.Path:
    mports = ensure_mports(mports_dir or pathlib.Path("/work/bake/mb-local"))
    return bsdlike.bake(iso, mother, work, ehyp_bin, disk_gb, name="midnightbsd",
                        marker="MBSHELL_READY", tree_hook=_hook_factory(mports, work),
                        vmuser=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--mother", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--ehyp", default=os.environ.get("EHYP_BIN", "/work/oscompat/bin/ehyp"))
    ap.add_argument("--disk-gb", type=int, default=24)
    ap.add_argument("--mports-dir", default="")
    args = ap.parse_args()
    disk = bake(pathlib.Path(args.iso), pathlib.Path(args.mother), pathlib.Path(args.work),
                args.ehyp, args.disk_gb,
                pathlib.Path(args.mports_dir) if args.mports_dir else None)
    print(f"done: {disk} ({disk.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
