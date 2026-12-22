#!/bin/bash
# smoke.sh <id> [id...] | --group <group> | --all
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
EHYP="${EHYP_BIN:-}"
[ -x "$EHYP" ] || { echo "error: EHYP_BIN is not executable: '$EHYP'" >&2; exit 2; }
export GITHUB_TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
WORK="${WORK:-$(mktemp -d /tmp/os-compat.XXXXXX)}"
mkdir -p "$WORK"
if [ "${1:-}" = "--all" ]; then
  IDS="$(find "$ROOT/systems" -name system.toml | sort | sed "s#$ROOT/systems/##;s#/system.toml##")"
elif [ "${1:-}" = "--group" ]; then
  IDS="$(find "$ROOT/systems/${2:?group}" -name system.toml | sort | sed "s#$ROOT/systems/##;s#/system.toml##")"
else
  IDS="$*"
fi
[ -n "$IDS" ] || { echo "usage: smoke.sh <id>...|--group <g>|--all" >&2; exit 2; }
RC=0
for id in $IDS; do
  echo "================================================================"
  echo "=== $id  ($(date -u +%T))"
  python3 "$ROOT/scripts/run_one.py" "$ROOT/systems/$id/system.toml" "$EHYP" "$WORK" || RC=1
done
[ "$RC" = 0 ] && echo "ALL OK" || echo "SOME FAILED"
exit "$RC"
