"""illumos_isos.py — pinned ISO table for the illumos family + Oracle Solaris bake pipelines.

Each entry has: url, sha256 (or "md5:<hex>"), size in bytes, `smoke` (screen = desktop screenshot
with the per-system display size, serial = console login marker) and disk layout hints.

  openindiana  GUI ISO (MATE + lightdm shipped on the medium; installer copies 1368 packages)
  omnios       text TUI installer (no desktop; server system)
  tribblix     live system + `live_install.sh ... desktop` (Xfce/SLiM overlay from the medium)
  smartos      live hypervisor + unattended boot-module answers (remastered ISO with answers.json)
  solaris      Oracle Solaris 11.4 text installer (no desktop)
"""
from __future__ import annotations

ISOS = {
    'openindiana': {
        "url": 'https://dlc.openindiana.org/isos/hipster/20261030/OI-hipster-gui-20261030.iso',
        "sha256": 'fed68fdc2334fdaf1b63006b491de364ea008de11b1f048e506ec0d20c6b3c53',
        "size": 2654926848,
        "smoke": "screen", "disk_gb": 32, "timeout_sec": 1200,
    },
    'omnios': {
        "url": 'https://downloads.omnios.org/media/stable/omnios-r151060.iso',
        "sha256": 'ddb82557a580fbd295d5d2f59742517458c2cb73f36b5bff74b3d1c65158a311',
        "size": 329123840,
        "smoke": "ocr", "marker": "omnios console login|console login",
        "disk_gb": 25, "timeout_sec": 900,
    },
    'tribblix': {
        "url": 'https://iso.tribblix.org/iso/tribblix-0m41.1.iso',
        "sha256": 'ff5044c0c588424ddabaaeb2ab533dc4a5b99e41732649ba7a05147acf7b91b6',
        "size": 1396197376,
        "smoke": "screen", "disk_gb": 25, "timeout_sec": 1200,
    },
    'smartos': {
        # already remastered with /local/answers.json + /boot/loader.conf.local
        # (bootpool=zones, pisource=media, root_password=admin, hostname=smartos)
        "url": 'https://us-central.manta.mnx.io/Joyent_Dev/public/SmartOS/20261121T172607Z/smartos-20261121T172607Z.iso',
        "sha256": '001cb5c1cc0c038fa7fda4b9766c106590e254be96f9d5ae3fc4650e458ebe77',
        "size": 642430976,
        "smoke": "ocr", "marker": "uscons login|ttya login",
        "disk_gb": 20, "timeout_sec": 900,
    },
    'solaris': {
        "url": 'https://archive.org/download/oracle-solaris-11.4/sol-11_4-text-x86.iso',
        "sha256": 'md5:20489697e97bdcf14ff0c25de1b4cfda',
        "size": 741826560,
        "smoke": "ocr", "marker": "solaris console login|console login",
        "disk_gb": 30, "timeout_sec": 2400,
    },
}
