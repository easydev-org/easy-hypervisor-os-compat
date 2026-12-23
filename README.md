# easy-hypervisor-os-compat

OS compatibility matrix for **easy-hypervisor** (`ehyp`): every OS / distribution is booted from a
**published disk** (the existing `easyvm-*` GHCR artifacts, reused as-is) with `ehyp serve` — **no
qemu anywhere** — and a per-system smoke assertion proves the guest came up.

* `systems/<id>/system.toml` — one self-contained manifest per OS:
  * `[artifact]` GHCR repository + tag (plus optional `[[extra]]` assets, e.g. microvm kernels or
    macOS OpenCore firmware),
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
systems/android/<flavour>/system.toml   2 Android-x86 disks
systems/otheros/<name>/system.toml      9 other OS
systems/microvm/<name>/system.toml      38 microvm guests (14 headless + 24 Arch desktops)
systems/fileos/<os>/system.toml         7 FileOS agent appliances
```

## Run locally

```sh
# ehyp binary is required; any recent static build of easydev-org/easy-hypervisor works
EHYP_BIN=/path/to/ehyp scripts/smoke.sh linux/ubuntu
EHYP_BIN=/path/to/ehyp scripts/smoke.sh --group microvm
EHYP_BIN=/path/to/ehyp scripts/smoke.sh --all
```

`WORK` selects the scratch directory (default `mktemp -d`). Each system runs in
`$WORK/<id>/` and leaves `machine.toml`, `serial.log`, `serve.log`, `screen.png` and `result.json`.
Pulled artifacts are cached under `$WORK/.cache/` when `CACHE=1` is set.

## CI

`smoke.yml` takes `system` (one id, blank = all), `group` (`linux`, `bsd`, `illumos`, `windows`,
`macos`, `android`, `otheros`, `microvm`, `fileos`), and `ehyp_ref` (default `main`). The
`ehyp` job builds the static binary once from `easy-hypervisor` and every smoke job downloads that
artifact, so there is no external token requirement.

## Known failures / flakiness

Boot failures and the root cause / blocker for each disk are tracked in
[issue #1 "Published-disk smoke failures under ehyp"](https://github.com/easydev-org/easy-hypervisor-os-compat/issues/1):

* `android/blissos` (`android-blissos-install`) — **fixed**: the qcow2 image has 57k **deflate/zlib**
  compressed clusters (`compression_type=0`), which ehyp now decodes (raw deflate + zlib fallback,
  `easy-hypervisor@fea68c8`); verified PASS with ehyp `bf5123b` (91s, 322519 non-black px) once the
  runner had `python3-pil`/`python3-numpy` and a clean (unwritten) cached disk blob.
  For `mode = "screen"`, the runner now fails fast when `python3-pil`/`python3-numpy` are missing
  (previously every poll logged "screen decode error" and timed out). `run_one.py` also always
  delegates the cached blob to `pull-artifact.sh`, which re-downloads when the file size no longer
  matches the GHCR manifest — manifests use `overlay = false`, so a previous boot's guest writes can
  grow the cached qcow2 and break later runs unless it is refreshed.
* `windows-11`, `windows-tiny11core`, `otheros/hurd` — flaky on first boot (stuck at the Tiano /
  Windows Boot Manager frame or an AHCI IDENTIFY timeout); re-running the same smoke passes.
* `windows-tiny11`, `windows-server2025`, macOS 15/26 and the long Linux install disks can take
  several minutes to reach their marker; the per-system `timeout_sec` in `system.toml` is set for the
  slow end.
