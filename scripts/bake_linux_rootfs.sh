#!/bin/sh
# bake_linux_rootfs.sh <distro> [<distro> ...]
#
# End-to-end rootfs bake for one Linux distro (run in the sandbox pod, e.g. m14ssv):
#   1. bake/linux/rootfs.py --distro <id> extracts the ISO's live rootfs + kernel + initrd,
#      builds a 64 GiB sparse raw disk (ESP with standalone GRUB + ext4 root);
#   2. scripts/smoke_raw.sh boots that raw disk in ehyp and asserts a serial `login:` prompt;
#   3. zstd -> .raw.zst, push to ghcr.io/easydev-org/easy-hypervisor-os-compat:linux-<distro>;
#   4. scripts/run_one.py pulls the published tag back from GHCR and runs the system.toml smoke.
#
# Never publishes a disk that has not passed step 2.
set -eu
ROOT="${REMOTE_ROOT:-/work/oscompat}"
ISO_DIR="${ISO_DIR:-/work/iso}"
WORK_ROOT="${WORK_ROOT:-/work/bake}"
EHYP="${EHYP_BIN:-$ROOT/bin/ehyp}"
[ $# -ge 1 ] || { echo "usage: bake_linux_rootfs.sh <distro>..." >&2; exit 2; }
cd "$ROOT"
. "$ROOT/env.sh"
export https_proxy=http://mihomo.infra.svc.cluster.local:7890
export http_proxy=http://mihomo.infra.svc.cluster.local:7890
export no_proxy='localhost,127.0.0.1,.svc,.cluster.local,172.16.0.0/12,10.0.0.0/8,172.17.0.0/16'

for d in "$@"; do
    echo "=== linux/$d"
    iso="$ISO_DIR/$d.iso"
    [ -f "$iso" ] || { echo "missing ISO $iso (run scripts/fetch_isos.sh)" >&2; exit 1; }
    work="$WORK_ROOT/$d-rootfs"
    rm -rf "$work" "$WORK_ROOT/$d-smoke" "$WORK_ROOT/$d-smoke-ghcr"
    if python3 -c "import sys; sys.path.insert(0,'$ROOT'); from bake.linux.rootfs import DISTROS; assert '$d' in DISTROS"; then :; else
        echo "no rootfs preset for $d in bake/linux/rootfs.py DISTROS" >&2; exit 1
    fi
    echo "--- build"
    python3 -u -m bake.linux.rootfs --iso "$iso" --work "$work" --distro "$d" \
        --hostname "easyvm-$d" --disk-gb 64 2>&1 | tee "$WORK_ROOT/$d-bake.log"
    echo "--- local smoke (raw disk)"
    if ! sh scripts/smoke_raw.sh "$work/disk.raw" "$WORK_ROOT/$d-smoke" --timeout-sec 300 \
            2>&1 | tee "$WORK_ROOT/$d-smoke.log"; then
        echo "linux/$d: local smoke FAILED — not publishing" >&2
        exit 1
    fi
    echo "--- compress (sparse raw -> zstd)"
    python3 -c "import pathlib,sys; sys.path.insert(0,'$ROOT'); from bake.common import publish_raw_zst; publish_raw_zst(pathlib.Path('$work/disk.raw'), pathlib.Path('$work/disk.raw.zst'))"
    echo "--- publish"
    python3 -u scripts/push_artifact.py "$work/disk.raw.zst" \
        easydev-org/easy-hypervisor-os-compat "linux-$d" "linux-$d.raw.zst" \
        2>&1 | tee "$WORK_ROOT/$d-push.log"
    echo "--- ghcr smoke"
    pkill -x ehyp 2>/dev/null || true
    python3 -u scripts/run_one.py "$ROOT/systems/linux/$d/system.toml" "$EHYP" \
        "$WORK_ROOT/$d-smoke-ghcr" 2>&1 | tee "$WORK_ROOT/$d-smoke-ghcr.log"
    echo "=== linux/$d OK"
done
