#!/bin/sh
# bake_linux_rootfs.sh <distro> [<distro> ...]
#
# End-to-end rootfs bake for Linux distros (run in the sandbox pod, e.g. m14ssv):
#   wait for ISO (sha256-checked if a pin is known) -> bake/linux/rootfs.py --distro <id>
#   -> scripts/smoke_desktop.sh (real desktop screenshot) -> zstd -> push to
#   ghcr.io/easydev-org/easy-hypervisor-os-compat:linux-<distro> -> delete big intermediates.
#
# Never publishes a disk that has not passed the desktop smoke. Deletes disk.raw, rootfs
# intermediates and the local zst after a successful push so /work (EmptyDir, 400Gi limit)
# does not fill up.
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
    # wait up to 90 minutes for the ISO download to finish
    waited=0
    while [ ! -f "$iso" ]; do
        if [ "$waited" -ge 5400 ]; then echo "missing ISO $iso after wait" >&2; exit 1; fi
        sleep 10; waited=$((waited + 10))
    done
    work="$WORK_ROOT/$d-rootfs"
    rm -rf "$work" "$WORK_ROOT/$d-smoke" "$WORK_ROOT/$d-smoke-ghcr"
    # ehyp's firmware=ovmf/bios expects the host's OVMF + SeaBIOS images
    for fw in /usr/share/OVMF/OVMF_CODE_4M.fd /usr/share/OVMF/OVMF_VARS_4M.fd; do
        [ -f "$fw" ] || { echo "missing $fw — apt-get install -y ovmf seabios" >&2; exit 1; }
    done
    echo "--- build $d"
    if ! python3 -u -m bake.linux.rootfs --iso "$iso" --work "$work" --distro "$d" \
            --hostname "easyvm-$d" --disk-gb 64 > "$WORK_ROOT/$d-bake.log" 2>&1; then
        cat "$WORK_ROOT/$d-bake.log"; echo "linux/$d: build FAILED" >&2; exit 1
    fi
    cat "$WORK_ROOT/$d-bake.log"
    if [ ! -f "$work/disk.raw" ] || [ "$(stat -c %b "$work/disk.raw")" -lt 1000000 ]; then
        echo "linux/$d: bake produced no usable disk" >&2; exit 1
    fi
    echo "--- desktop smoke $d"
    pkill -x ehyp 2>/dev/null || true
    if ! sh scripts/smoke_desktop.sh "$work/disk.raw" "$WORK_ROOT/$d-smoke" --timeout-sec 420 \
            > "$WORK_ROOT/$d-smoke.log" 2>&1; then
        cat "$WORK_ROOT/$d-smoke.log"
        echo "linux/$d: desktop smoke FAILED — not publishing" >&2
        exit 1
    fi
    cat "$WORK_ROOT/$d-smoke.log"
    echo "--- compress $d"
    if ! python3 -c "import pathlib,sys; sys.path.insert(0,'$ROOT'); from bake.common import publish_raw_zst; publish_raw_zst(pathlib.Path('$work/disk.raw'), pathlib.Path('$work/disk.raw.zst'))"; then
        echo "linux/$d: compress FAILED" >&2; exit 1
    fi
    echo "--- publish $d"
    if ! python3 -u scripts/push_artifact.py "$work/disk.raw.zst" \
            easydev-org/easy-hypervisor-os-compat "linux-$d" "linux-$d.raw.zst" \
            > "$WORK_ROOT/$d-push.log" 2>&1; then
        cat "$WORK_ROOT/$d-push.log"; echo "linux/$d: push FAILED" >&2; exit 1
    fi
    tail -2 "$WORK_ROOT/$d-push.log"
    # keep the final desktop screenshot as evidence, delete big intermediates
    mkdir -p /work/smoke && cp "$WORK_ROOT/$d-smoke/desktop.png" "/work/smoke/$d.desktop.png" 2>/dev/null || true
    rm -rf "$work" "$WORK_ROOT/$d-smoke" "$WORK_ROOT/$d-smoke-ghcr"
    echo "=== linux/$d OK"
done
echo "bake_linux_rootfs: all done"
