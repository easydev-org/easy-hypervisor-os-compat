#!/bin/bash
# bake_remote.sh <system> [--publish] — run bake/<group>/<id>.py in sandbox m14ssv.
# Env: REMOTE_ROOT=/work/oscompat  WORK=/work/bake/<id>  POD=m14ssv NS=sandbox
set -eu
SYS="${1:?usage: bake_remote.sh <group>/<id> [--publish]}"
shift || true
POD="${POD:-m14ssv}"; NS="${NS:-sandbox}"
WORK="${WORK:-/work/bake/$(basename "$SYS")}"
ISO="${ISO:-}"
MODULE="bake.$(echo "$SYS" | tr '/' '.')"
EXTRA="$*"
timeout 5400 kubectl exec -n "$NS" "$POD" -- sh -c "
set -eu
cd $REMOTE_ROOT
. $REMOTE_ROOT/env.sh
export https_proxy=http://mihomo.infra.svc.cluster.local:7890 http_proxy=http://mihomo.infra.svc.cluster.local:7890
export no_proxy='localhost,127.0.0.1,.svc,.cluster.local,172.16.0.0/12,10.0.0.0/8,172.17.0.0/16'
rm -rf $WORK; mkdir -p $WORK
python3 -u -m $MODULE --iso '$ISO' --work $WORK $EXTRA
"
