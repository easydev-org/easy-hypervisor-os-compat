#!/bin/sh
# fetch_isos.sh — download the Linux distro ISOs into /work/iso (resumable, backgrounded).
# Runs on the sandbox pod (m14ssv). Sources are the upstream URLs from easyvm-linux's pinned
# catalogue; mihomo proxy is used because direct egress is throttled/blocked.
# pearos and mx answer 403/404 to the pod, so they are pulled from their pinned ghcr tags
# (iso-pearos, iso-mx-xfce in easydev-org/easyvm-linux) and sha256-checked.
set -u
DEST="${ISO_DIR:-/work/iso}"
ROOT="${REMOTE_ROOT:-/work/oscompat}"
mkdir -p "$DEST"
. "$ROOT/env.sh" 2>/dev/null || true
# mihomo is optional: probe it, fall back to direct egress when it is down
if curl -sS -m 8 -o /dev/null -x http://mihomo.infra.svc.cluster.local:7890 https://releases.ubuntu.com/ 2>/dev/null; then
    export https_proxy=http://mihomo.infra.svc.cluster.local:7890
    export http_proxy=http://mihomo.infra.svc.cluster.local:7890
    export no_proxy='localhost,127.0.0.1,.svc,.cluster.local,172.16.0.0/12,10.0.0.0/8,172.17.0.0/16'
    echo "fetch_isos: using mihomo proxy"
else
    unset https_proxy http_proxy HTTPS_PROXY HTTP_PROXY
    echo "fetch_isos: mihomo unreachable, using direct egress"
fi

fetch() {
    name="$1"; url="$2"; sha="$3"
    if [ -f "$DEST/$name.iso" ]; then
        if [ -z "$sha" ] || [ "$(sha256sum "$DEST/$name.iso" | cut -d' ' -f1)" = "$sha" ]; then
            return 0
        fi
    fi
    (
        cd "$DEST"
        curl -fsSL --retry 8 --retry-all-errors --retry-delay 3 -C - -o "$name.iso.part" "$url" \
            && mv "$name.iso.part" "$name.iso"
    ) > "$DEST/$name.dl.log" 2>&1 &
}

fetch_ghcr() {
    name="$1"; tag="$2"; sha="$3"
    if [ -f "$DEST/$name.iso" ]; then
        if [ -z "$sha" ] || [ "$(sha256sum "$DEST/$name.iso" | cut -d' ' -f1)" = "$sha" ]; then
            return 0
        fi
    fi
    (
        bash "$ROOT/scripts/pull-artifact.sh" ghcr.io easydev-org/easyvm-linux "$tag" \
            "$DEST/$name.iso.part" && mv "$DEST/$name.iso.part" "$DEST/$name.iso"
    ) > "$DEST/$name.dl.log" 2>&1 &
}

fetch ubuntu 'https://releases.ubuntu.com/26.04/ubuntu-26.04.1-desktop-amd64.iso' \
      '601e30fbf5d97759367c632e2c33630665039b7e2158fd068403da3ccf1bda1f'
fetch kubuntu   'https://cdimage.ubuntu.com/kubuntu/releases/26.04/release/kubuntu-26.04.1-desktop-amd64.iso' \
      '831e4d4bb85098339ba43d3502cd6619b27e76daf37246a084cd68a6413090b8'
fetch cachyos   'https://mirror.cachyos.org/ISO/desktop/261123/cachyos-desktop-linux-261123.iso' \
      'bb9d4c4091ef6445e78f1a67052d9d3f22bdff2608f3b2e226bac99bb0b708ec'
fetch endeavour 'https://mirror.alpix.eu/endeavouros/iso/EndeavourOS_Titan-Nova-2026.08.15.iso' \
      '0487f46fe29e0ab2ed153ba874568cc542a0507fb6029f29ad552b36ba447393'
fetch manjaro   'https://download.manjaro.org/kde/26.1.0/manjaro-kde-26.1.0-260812-linux71.iso' \
      '711b64362abe0b45348dc33bd4a2c654641e069b50ae9ae37c01771da880aa99'
fetch mint      'https://mirrors.kernel.org/linuxmint/stable/22.3/linuxmint-22.3-cinnamon-64bit.iso' \
      'a081ab202cfda17f6924128dbd2de8b63518ac0531bcfe3f1a1b88097c459bd4'
fetch nixos     'https://releases.nixos.org/nixos/26.11/nixos-26.11.743.3fa8acbc070d/nixos-graphical-26.11.743.3fa8acbc070d-x86_64-linux.iso' \
      'c307c91053cacfe1991c1116aaeb0067857a73dc70aca06d8e5403665f770e6f'
fetch popos     'https://iso.pop-os.org/26.04/amd64/generic/1/pop-os_26.04_amd64_generic_1.iso' \
      'd6b3f5a3ed52e57fe95d98df5bf765827e57b1f97ad9852b037582ad8f7b4cae'
fetch zorin     'https://mirrors.edge.kernel.org/zorinos-isos/18/Zorin-OS-18.1-Core-64-bit.iso' \
      '44649b97bd307fc4c8529205d098ebbf98575a1e1ba2ee7d7005b697af1721d5'
fetch anduinos  'https://cf.anduinos.com/AnduinOS-2.0.6-amd64.iso' \
      '14499814d4b45192b03c083df511a001690ff5d3d5c587f283f1516ff83747df'
fetch fedora-workstation 'https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Workstation/x86_64/iso/Fedora-Workstation-Live-45-1.4.x86_64.iso' ''
fetch opensuse-leap-16.1 'https://download.opensuse.org/distribution/leap/16.1/offline/Leap-16.1-offline-installer-x86_64-Build60.2.install.iso' ''
fetch_ghcr mx 'iso-mx-xfce' '25b5ce20caeee1b0e50507291df5ac8a8211b1b9999d8dd7416da9b66ed9fbf9'
fetch_ghcr pearos 'iso-pearos' '9f3cab6015c99cf013d4a0d62a04312809c6a2d21999a00463ebbb6ea125452c'
# Oracle Solaris 11.4 text installer: Oracle's own download requires an Oracle account
# (edelivery login), so the archive.org mirror of the same official ISO is used.
fetch solaris 'https://archive.org/download/oracle-solaris-11.4/sol-11_4-text-x86.iso' ''
wait
echo "fetch_isos: done"
