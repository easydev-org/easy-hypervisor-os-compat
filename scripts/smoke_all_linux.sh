#!/bin/sh
# smoke_all_linux.sh — run scripts/smoke_desktop.sh over every built linux rootfs disk, sequentially.
# Prints one PASS/FAIL line per distro and copies the final desktop.png to /work/smoke/<distro>.desktop.png
set -u
ROOT="${REMOTE_ROOT:-/work/oscompat}"
cd "$ROOT"
mkdir -p /work/smoke
RC=0
for d in "$@"; do
    disk="/work/bake/$d-rootfs/disk.raw"
    [ -f "$disk" ] || { echo "SKIP $d (no disk)"; continue; }
    pkill -x ehyp 2>/dev/null; sleep 1
    rm -rf "/work/smoke/$d-smoke"
    echo "===== $d"
    if sh scripts/smoke_desktop.sh "$disk" "/work/smoke/$d-smoke" --timeout-sec 420 \
            > "/work/smoke/$d-smoke.log" 2>&1; then
        echo "PASS $d"
        cp "/work/smoke/$d-smoke/desktop.png" "/work/smoke/$d.desktop.png" 2>/dev/null
    else
        echo "FAIL $d"
        tail -3 "/work/smoke/$d-smoke.log" | sed 's/^/    /'
        RC=1
    fi
done
echo "smoke_all_linux: rc=$RC"
exit $RC
