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
systems/linux/<distro>/system.toml      14 desktop Linux + waydroid
systems/bsd/<distro>/system.toml        5 BSD
systems/illumos/<distro>/system.toml    4 illumos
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

## Known failures / flakiness

Boot failures and the root cause / blocker for each disk are tracked in
[issue #1 "Published-disk smoke failures under ehyp"](https://github.com/easydev-org/easy-hypervisor-os-compat/issues/1):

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

FreeBSD's disc1 carries no X11 packages, so its smoke target is the auto-login root shell (gettytab
`al.115200`/`al.Pc`); OpenBSD/NetBSD ship X sets in the ISO and GhostBSD bundles MATE, so those three
assert a real desktop screenshot. MidnightBSD was removed upstream (mport package index 404).
