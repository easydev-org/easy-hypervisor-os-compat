#!/bin/sh
# fetch_isos.sh — download the Linux distro ISOs into /work/iso (resumable, backgrounded).
# Runs on the sandbox pod (m14ssv). Sources are the upstream URLs from easyvm-linux's pinned
# catalogue; mihomo proxy is used because direct egress is throttled/blocked.
set -u
DEST="${ISO_DIR:-/work/iso}"
mkdir -p "$DEST"
export https_proxy=http://mihomo.infra.svc.cluster.local:7890
export http_proxy=http://mihomo.infra.svc.cluster.local:7890
export no_proxy='localhost,127.0.0.1,.svc,.cluster.local,172.16.0.0/12,10.0.0.0/8,172.17.0.0/16'

fetch() {
    name="$1"; url="$2"
    [ -f "$DEST/$name.iso" ] && return 0
    (
        cd "$DEST"
        curl -sSL --retry 8 --retry-all-errors --retry-delay 3 -C - -o "$name.iso.part" "$url" \
            && mv "$name.iso.part" "$name.iso"
    ) > "$DEST/$name.dl.log" 2>&1 &
}

fetch kubuntu   'https://cdimage.ubuntu.com/kubuntu/releases/26.04/release/kubuntu-26.04.1-desktop-amd64.iso'
fetch endeavour 'https://mirror.alpix.eu/endeavouros/iso/EndeavourOS_Titan-Nova-2026.08.15.iso'
fetch manjaro   'https://download.manjaro.org/kde/26.1.0/manjaro-kde-26.1.0-260812-linux71.iso'
fetch mint      'https://mirrors.kernel.org/linuxmint/stable/22.3/linuxmint-22.3-cinnamon-64bit.iso'
fetch nixos     'https://releases.nixos.org/nixos/26.11/nixos-26.11.743.3fa8acbc070d/nixos-graphical-26.11.743.3fa8acbc070d-x86_64-linux.iso'
fetch popos     'https://iso.pop-os.org/26.04/amd64/generic/1/pop-os_26.04_amd64_generic_1.iso'
fetch zorin     'https://mirrors.edge.kernel.org/zorinos-isos/18/Zorin-OS-18.1-Core-64-bit.iso'
fetch anduinos  'https://cf.anduinos.com/AnduinOS-2.0.6-amd64.iso'
# mx (SourceForge) and pearos (Cloudflare 403 from the pod) are fetched separately / from the
# existing ghcr tags (iso-mx-xfce, iso-pearos) which hold the same pinned bytes.
wait
echo "fetch_isos: done"
