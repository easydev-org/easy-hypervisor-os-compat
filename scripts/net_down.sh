#!/bin/sh
# net_down.sh <id> — tear down what net_up.sh <id> created.
set -eu
ID="${1:?usage: net_down.sh <id>}"
BRIDGE="br-ee${ID}"
TAP="ee${ID}tap"
if [ -f "/tmp/ee-dnsmasq-${ID}.pid" ]; then
    kill "$(cat "/tmp/ee-dnsmasq-${ID}.pid")" 2>/dev/null || true
    rm -f "/tmp/ee-dnsmasq-${ID}.pid"
fi
ip link del "$TAP" 2>/dev/null || true
ip link del "$BRIDGE" 2>/dev/null || true
echo "net_down: $BRIDGE / $TAP removed (iptables rules left benign)"
