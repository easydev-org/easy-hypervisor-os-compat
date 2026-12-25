# easy-hypervisor-os-compat

OS compatibility matrix for **easy-hypervisor** (`ehyp`): every OS / distribution is booted from a
**published disk** (the existing `easyvm-*` GHCR artifacts, reused as-is) with `ehyp serve` — **no
qemu anywhere** — and a per-system smoke assertion proves the guest came up.

* `systems/<id>/system.toml` — one self-contained manifest per OS:
  * `[artifact]` GHCR repository + tag (plus optional `[[extra]]` assets, e.g. macOS OpenCore
    firmware),
  * `[machine]` the exact `ehyp` machine TOML (`{disk}`, `{work}`, `{serial_log}` and `{<extra-key>}`
    placeholders are substituted at run time),
  * `[smoke]` what proves the guest booted: a serial marker, the VGA text buffer, a screen predicate
    (non-black pixels / brightness / white fraction), OCR of the VGA screen (`mode = "ocr"` via
    tesseract), and/or the reverse `easyvm-agent` channel.
* `scripts/run_one.py` — generic runner: pull artifact from GHCR (resumable), unpack
  tar/zstd/qcow2/raw, render the TOML, start `ehyp serve`, poll the assertion, collect evidence.
* `scripts/pull-artifact.sh` — resumable OCI blob download (Range requests).
* `scripts/fetch-ehyp.sh` — resolve/build the `ehyp` binary.
* `.github/workflows/smoke.yml` — matrix over all systems (or one system / one category).

## Layout

```
systems/linux/<distro>/system.toml      14 desktop Linux
systems/bsd/<distro>/system.toml        6 BSD
systems/illumos/<distro>/system.toml    4 illumos (3 rebuilt here + OpenIndiana awaiting easy-hypervisor#2)
systems/windows/<flavour>/system.toml   6 Windows
systems/macos/<release>/system.toml     3 macOS (14 + 15/26 upgraded from 14)
systems/android/<flavour>/system.toml   2 Android disks (BlissOS x86_64 + Waydroid LineageOS)
systems/otheros/<name>/system.toml      9 other OS
```

## Run locally

```sh
# ehyp binary is required; any recent static build of easydev-org/easy-hypervisor works
EHYP_BIN=/path/to/ehyp scripts/smoke.sh linux/ubuntu
EHYP_BIN=/path/to/ehyp scripts/smoke.sh --all
```

`WORK` selects the scratch directory (default `mktemp -d`). Each system runs in
`$WORK/<id>/` and leaves `machine.toml`, `serial.log`, `serve.log`, `screen.png` and `result.json`.
Pulled artifacts are cached under `$WORK/.cache/` when `CACHE=1` is set.

## CI

`smoke.yml` takes `system` (one id, blank = all), `group` (`linux`, `bsd`, `illumos`, `windows`,
`macos`, `android`, `otheros`), and `ehyp_ref` (default `main`). The ehyp-native microvm images
live in [`easydev-org/easy-hypervisor-os`](https://github.com/easydev-org/easy-hypervisor-os). The
`ehyp` job builds the static binary once from `easy-hypervisor` and every smoke job downloads that
artifact, so there is no external token requirement.

## Linux bake pipeline (3-stage CI)

All 14 desktop Linux disks are built inside this repository, self-contained (no `easyvm-*` GHCR
dependency). Each `linux-<distro>` asset is a 64 GiB sparse raw disk (`ESP + ext4 root`) produced by
extracting the distro's live rootfs, patching the initrd/root offline, and proving a real desktop
login via a screenshot smoke (`scripts/smoke_desktop.sh`):

1. `linux-iso.yml` — download + sha256-verify the distro ISO → GHCR `iso-linux-<distro>`
   (mx/pearos are mirrored from the public `easyvm-linux` GHCR because upstream blocks CI runners).
2. `linux-bake.yml` — pull `iso-linux-<distro>` → `bake/linux/rootfs.py` (rootfs + minimal
   busybox initramfs for NixOS/MX, squashfs/erofs/ext4-inner/multi-layer, SELinux off, autologin)
   → `smoke_desktop.sh` (virtio-gpu 1920x1080, `nonblack>=0.50 && colorful>=0.02 && uniq>=64`)
   → zstd → GHCR `linux-<distro>`. A distro that fails the desktop smoke is **not** published.
3. `smoke.yml` — pull `linux-<distro>` and boot it under `ehyp`.

`scripts/ghcr.py` pushes OCI artifacts (including `org.opencontainers.image.source`); the org
package must be public and Actions needs `write` access (repo secret `GHCR_TOKEN` PAT is used when
`github.token` is denied).


## Android and illumos bake pipelines

1. `android-iso.yml` — download + verify the Waydroid inputs → GHCR `iso-android-waydroid-cloud`,
   `iso-android-waydroid-system`, `iso-android-waydroid-vendor`.
2. `android-bake.yml` — pull them → `bake/android/{blissos,waydroid}.py` → framebuffer smoke
   (`bake/android/{blissos,waydroid}_smoke.py`) → zstd → GHCR `android-<id>-install`.
3. `smoke.yml` — pull `android-<id>-install` and boot it under ehyp.

* **BlissOS 16.9.7 (Android 13 x86_64)** — `bake/android/blissos.py` builds the installed layout
  straight from the ISO (xorriso extracts `/kernel`, `/initrd.img`, `/system.efs`; `fsck.erofs`
  unpacks the inner ext4 `system.img`; `mke2fs -d` populates `/android-2024-10-11/`; a monolithic
  GRUB (`grub-mkstandalone`) in the ESP boots it). The machine needs `legacy_pci_config = true`
  (the Android-x86 initrd discovers the virtio disk before the kernel's PCIe ECAM setup) and
  `virtio-gpu` with `vga_compat = true`. `bake/android/blissos_smoke.py` boots the disk and checks
  the Android system UI on the framebuffer; `bake/android/firstboot.py`/`diskconfig.py` are the
  first-boot configuration helpers. Published as `android-blissos-install`.
* **Waydroid (LineageOS 20 / Android 13 in a Debian 13 container)** — `bake/android/waydroid.py`
  takes the Debian 13 `genericcloud` raw disk (`scripts/android_isos.py` pins the cloud image plus
  the LineageOS VANILLA system and MAINLINE vendor zips from the `ota.waydro.id` channel JSONs,
  published as `iso-android-waydroid-{cloud,system,vendor}`), grows it, chroot-installs Debian's
  generic kernel (`binder_linux`) + `waydroid` (trixie-backports) + `cage`/`seatd`/`lxc`, bakes the
  preinstalled images into `/etc/waydroid-extra/images`, writes a first-boot oneshot that runs
  `waydroid init -f`, forces SwiftShader/CPU rendering and patches the LXC config for cgroup v2, and
  boots `cage-waydroid.service` (`waydroid show-full-ui` as cage's only client). Published as
  `android-waydroid-install`; `bake/android/waydroid_smoke.py` asserts the Android system UI on the
  virtio-gpu framebuffer (`nonblack>=0.50 && colorful>=0.02 && uniq>=64`).
* **illumos family** — `scripts/illumos_isos.py` pins the OpenIndiana GUI, OmniOS, Tribblix,
  SmartOS and Oracle Solaris 11.4 text ISOs; `bake/illumos/{common,openindiana,omnios,tribblix,smartos}.py`
  drive each vendor installer under ehyp (OCR page identity, clicks/keys) onto a raw disk.
  SmartOS is installed unattended from the remastered ISO carrying `/local/answers.json` +
  `/boot/loader.conf.local` (`bootpool=zones`, `pisource=media`).

## otheros bake pipeline

`otheros-iso.yml` publishes the non-Linux/Windows/macOS/BSD/Android media from the vendors' own URLs
into this repository's GHCR under the tags `systems/otheros/*` already pull (`scripts/otheros_isos.py`):

| system | vendor medium | published tag | smoke |
|---|---|---|---|
| AROS 202609 | `AROS-202609-pc-x86_64-boot-iso.zip` → `aros-pc-x86_64.iso` | `iso-aros-202609` | screen (640x480 desktop) |
| KolibriOS 0.7.7.0 | `kolibrios-…-en_US.iso.zst` → ISO | `iso-kolibrios-0.7.7.0` | screen (1024x768 desktop) |
| 9front 11952 | `9front-11952.amd64.iso.gz` → ISO | `iso-9front-11952` | VGA text (`bootargs`) |
| ToaruOS 2.3.2 | `image.iso` | `iso-toaruos-2.3.2` | screen (desktop) |
| Redox 0.9.0 | `…livedisk.iso.zst` → ISO | `iso-redox-0.9.0-desktop` | serial (`redox login:`) |
| Debian GNU/Hurd 20260314 | `debian-hurd.img.tar.xz` → raw disk | `disk-hurd-20260314-r2` | serial (`login:`, flaky — see issue #1) |
| Haiku r1beta5 | `haiku-r1beta5-x86_64-anyboot.iso` | `iso-haiku-r1beta5` | (install medium) |

Sculpt OS 26.10's vendor image was replaced in place (the published 42,016,768-byte
`disk-sculpt-26.10` is already self-contained in this repository), so it is not re-fetched.
The installed Haiku/ReactOS disks (`haiku-install`, `reactos-install`) are still mirrored from
`easyvm-otheros` pending their own installer-driven bake.

## Known failures / flakiness

Boot failures and the root cause / blocker for each disk are tracked in
[issue #1 "Published-disk smoke failures under ehyp"](https://github.com/easydev-org/easy-hypervisor-os-compat/issues/1):

* `illumos/openindiana` and `illumos/solaris` — both are **fixed** for
  [easy-hypervisor#2](https://github.com/easydev-org/easy-hypervisor/issues/2): OpenIndiana's GUI
  live root and Xorg SIGILL were fixed by the xHCI/AHCI/XSAVE work plus stdvga at `0:1.0` with
  `display.ramfb = true` (its Xorg does 32-byte AVX `vmovntdq` stores to the framebuffer, which
  KVM's MMIO emulator cannot decode; a RAM-backed BAR0 bypasses that). Solaris 11.4 installs from
  the text ISO with `xhci = true`, `virtio-blk-legacy` and stdvga, and the installed SATA disk
  boots to `solaris console login:` (published as `solaris-install`, smoke in
  `systems/illumos/solaris`).
* `android/blissos` (`android-blissos-install`) — was failing because the qcow2 image has 57k
  **deflate/zlib** compressed clusters (`compression_type=0`) and ehyp's qcow2 reader only decoded
  zstd; fixed in easy-hypervisor `fea68c8` (deflate clusters now decode). The duplicate
  `android/blissos-vm` manifest (the same install disk re-published after the vm-configure stage,
  with an injected agent hook) was removed: the official install output is the canonical disk.
* `windows-11`, `windows-tiny11core`, `otheros/hurd` — flaky on first boot (stuck at the Tiano /
  Windows Boot Manager frame or an AHCI IDENTIFY timeout); re-running the same smoke passes.
* `windows-tiny11`, `windows-server2025`, macOS 15/26 and the long Linux install disks can take
  several minutes to reach their marker; the per-system `timeout_sec` in `system.toml` is set for the
  slow end.

## BSD bake pipeline

The BSD group is built from the official ISOs with the same three stages as Linux:

1. `bsd-iso.yml` — download + sha256-verify each BSD ISO → GHCR `iso-bsd-<id>`; the ChrootOS mother
   appliances (`bake/bsd/` driver) are mirrored as `bsd-bootstrap-openbsd|netbsd|freebsd`.
2. `bsd-bake.yml` — pull `iso-bsd-<id>` + its mother → `bake/bsd/<id>.py`: boot the mother under ehyp
   with the target disk as a second virtio-blk disk and a data CD carrying the ISO's sets; inside the
   guest use the BSD's native tools (`fdisk/disklabel/newfs/installboot` for OpenBSD,
   `gpt/newfs/tar` + `bootx64.efi` for NetBSD, `gpart/newfs/tar/loader.efi` for FreeBSD,
   `gpart/zpool+zfs recv` for GhostBSD) → smoke → zstd → GHCR `bsd-<id>-install`.
3. `smoke.yml` (or `scripts/run_one.py`) — pull `bsd-<id>-install` and boot it under ehyp.

| system | ISO | root FS | smoke | disk |
|---|---|---|---|---|
| OpenBSD 7.8 | install78.iso | FFS + disklabel + `installboot` | desktop screenshot (xenodm autologin + colourful XPM root) | `bsd-openbsd-install` |
| NetBSD 11.1 | NetBSD-11.1-amd64.iso | FFSv2 GPT wedge + `bootx64.efi` | desktop screenshot (Xorg wsfb colour-chart session) | `bsd-netbsd-install` |
| FreeBSD 15.1 | disc1 ISO | UFS2 GPT + `loader.efi` | serial auto-login root shell (`FBSHELL_READY`) | `bsd-freebsd-install` |
| GhostBSD 26.3 | ISO `/data/system.img` | ZFS (pool `ghostbsd`, received from the ISO stream) + `loader.efi` | desktop screenshot (MATE) | `bsd-ghostbsd-install` |
| MidnightBSD 4.0.9 | disc1 ISO + offline `midnightbsd-desktop` mports closure | UFS2 GPT + `loader.efi` + `/usr/local` mports overlay (Xorg/mlogind/Xfce) | desktop screenshot (mlogind autologin → Xfce on stdvga/scfb) | `bsd-midnightbsd-install` |
| HardenedBSD 15-stable | disc1 ISO | UFS2 GPT + `loader.efi` | serial auto-login root shell (`HBSHELL_READY`) | `bsd-hardenedbsd-install` |

FreeBSD's and HardenedBSD's disc1 carry no X11 packages, so their smoke target is the auto-login root
shell (gettytab `al.115200`/`al.Pc`); OpenBSD/NetBSD ship X sets in the ISO, GhostBSD bundles MATE and
MidnightBSD's desktop comes from the official `mports` package closure downloaded offline at bake
time (488 packages; `scripts/bsd_mports.py`-style fetch into `/work/bake/mb-local`), so those assert
a real desktop screenshot.
