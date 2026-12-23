#!/bin/sh
# net_up.sh <id> [--bridge NAME] [--tap NAME] [--subnet CIDR] [--host-ip IP] [--no-nat]
#
# Host side of an ehyp [network] tap=... up=true guest: bridge + persistent TAP + dnsmasq
# (DHCP + DNS) + iptables MASQUERADE so the guest has real internet access. Self-contained
# (does not depend on any easy-hypervisor repo script).
#
# Needs /dev/net/tun + CAP_NET_ADMIN + iproute2 + iptables + dnsmasq.
set -eu

die() { echo "net_up: $*" >&2; exit 1; }
[ $# -ge 1 ] || die "usage: net_up.sh <id> [--bridge ..] [--tap ..] [--subnet ..] [--host-ip ..] [--no-nat]"
ID="$1"; shift

BRIDGE="br-ee${ID}"
TAP="ee${ID}tap"
if printf '%s' "$ID" | grep -qE '^[0-9]+$'; then
    OCT=$(( ID % 250 + 1 ))
else
    OCT=$(( $(printf '%s' "$ID" | cksum | awk '{print $1}') % 250 + 1 ))
fi
SUBNET="172.30.${OCT}.0/24"
HOST_IP="172.30.${OCT}.1"
DO_NAT=1

while [ $# -gt 0 ]; do
    case "$1" in
        --bridge) BRIDGE="$2"; shift 2;;
        --tap) TAP="$2"; shift 2;;
        --subnet) SUBNET="$2"; shift 2;;
        --host-ip) HOST_IP="$2"; shift 2;;
        --no-nat) DO_NAT=0; shift;;
        *) die "unknown option $1";;
    esac
done

HOST_PREFIX="${HOST_IP%.*}"
DHCP_START="${HOST_PREFIX}.100"
DHCP_END="${HOST_PREFIX}.150"
NET_BASE="${SUBNET%/*}"
MASK="${SUBNET#*/}"

[ -e /dev/net/tun ] || die "/dev/net/tun missing"

# 1. bridge
if ! ip link show "$BRIDGE" >/dev/null 2>&1; then
    ip link add dev "$BRIDGE" type bridge
fi
ip link set "$BRIDGE" up
if ! ip addr show dev "$BRIDGE" | grep -q "inet ${HOST_IP}/"; then
    ip addr add "${HOST_IP}/${MASK}" dev "$BRIDGE"
fi

# 2. persistent tap attached to the bridge
if ! ip link show "$TAP" >/dev/null 2>&1; then
    ip tuntap add dev "$TAP" mode tap user "$(id -u)"
fi
ip link set "$TAP" master "$BRIDGE"
ip link set "$TAP" up

# 3. dnsmasq (DHCP + DNS) bound to the bridge
CONF="/tmp/ee-dnsmasq-${ID}.conf"
LOG="/tmp/ee-dnsmasq-${ID}.log"
PIDF="/tmp/ee-dnsmasq-${ID}.pid"
if [ -f "$PIDF" ]; then
    kill "$(cat "$PIDF")" 2>/dev/null || true
    sleep 0.3
fi
# upstream DNS = the container's resolvers (skip the bridge/loopback addresses)
UPSTREAMS=""
for ns in $(awk '/^nameserver/ {print $2}' /etc/resolv.conf 2>/dev/null | head -3); do
    case "$ns" in
        127.*|"$HOST_IP") ;;
        *) UPSTREAMS="$UPSTREAMS --server=$ns" ;;
    esac
done
cat > "$CONF" <<EOF
interface=$BRIDGE
bind-dynamic
except-interface=lo
port=53
no-resolv
$(for s in $UPSTREAMS; do echo "${s#--server=}"; done | sed 's/^/server=/')
dhcp-range=${DHCP_START},${DHCP_END},255.255.255.0,2h
dhcp-option=3,${HOST_IP}
dhcp-option=6,${HOST_IP}
EOF
rm -f "$LOG"
dnsmasq -C "$CONF" --pid-file="$PIDF" --log-facility="$LOG"

# 4. NAT so the guest reaches the internet via the host uplink
if [ "$DO_NAT" = 1 ]; then
    UPSTREAM="$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}')"
    [ -n "$UPSTREAM" ] || die "no default route for NAT"
    iptables -t nat -C POSTROUTING -s "$NET_BASE/$MASK" -o "$UPSTREAM" -j MASQUERADE 2>/dev/null || \
        iptables -t nat -A POSTROUTING -s "$NET_BASE/$MASK" -o "$UPSTREAM" -j MASQUERADE
    iptables -C FORWARD -i "$BRIDGE" -j ACCEPT 2>/dev/null || iptables -A FORWARD -i "$BRIDGE" -j ACCEPT
    iptables -C FORWARD -o "$BRIDGE" -m state --state RELATED,ESTABLISHED -j ACCEPT 2>/dev/null || \
        iptables -A FORWARD -o "$BRIDGE" -m state --state RELATED,ESTABLISHED -j ACCEPT
fi

echo "net_up: bridge=$BRIDGE tap=$TAP subnet=$SUBNET host=$HOST_IP dhcp=$DHCP_START-$DHCP_END"
