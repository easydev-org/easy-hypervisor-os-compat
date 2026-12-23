#!/bin/bash
# Run one or more systems in the sandbox pod (m14ssv) where /dev/kvm exists.
# Paths: repo mounted at $REMOTE_ROOT (default /work/oscompat), work dir $WORK (default /work/oscompat-test).
# Uses the cluster mihomo proxy for GHCR downloads.
set -eu
REMOTE_ROOT="${REMOTE_ROOT:-/work/oscompat}"
WORK="${WORK:-/work/oscompat-test}"
POD="${POD:-m14ssv}"
NS="${NS:-sandbox}"
IDS="$*"
[ -n "$IDS" ] || { echo "usage: smoke_remote.sh <group/id>..." >&2; exit 2; }
timeout 1800 kubectl exec -n "$NS" "$POD" -- sh -c "
set -eu
cd $REMOTE_ROOT
. $REMOTE_ROOT/env.sh
export https_proxy=http://mihomo.infra.svc.cluster.local:7890 http_proxy=http://mihomo.infra.svc.cluster.local:7890
export no_proxy='localhost,127.0.0.1,.svc,.cluster.local,172.16.0.0/12,10.0.0.0/8,172.17.0.0/16'
RC=0
for id in $IDS; do
  echo \"=== \$id\"
  python3 scripts/run_one.py \"$REMOTE_ROOT/systems/\$id/system.toml\" \"$REMOTE_ROOT/bin/ehyp\" $WORK || RC=1
done
exit \$RC
"
