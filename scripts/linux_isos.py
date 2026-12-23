"""linux_isos.py — pinned ISO source table for the Linux distro bake pipelines.

Each Linux distro entry has: url, sha256 (or "md5:<hex>" when the upstream only publishes md5),
size in bytes (0 = unknown). The download workflow uses it to fetch + verify + publish the ISO
to GHCR (`iso-linux-<distro>`); the bake workflow pulls that tag and runs bake/linux/rootfs.py.
"""
from __future__ import annotations

ISOS = {
    'anduinos': {"url": 'https://cf.anduinos.com/AnduinOS-2.0.6-amd64.iso', "sha256": '14499814d4b45192b03c083df511a001690ff5d3d5c587f283f1516ff83747df', "size": 2402392064},
    'cachyos': {"url": 'https://mirror.cachyos.org/ISO/desktop/261123/cachyos-desktop-linux-261123.iso', "sha256": 'bb9d4c4091ef6445e78f1a67052d9d3f22bdff2608f3b2e226bac99bb0b708ec', "size": 3230695424},
    'endeavour': {"url": 'https://mirror.alpix.eu/endeavouros/iso/EndeavourOS_Titan-Nova-2026.08.15.iso', "sha256": '0487f46fe29e0ab2ed153ba874568cc542a0507fb6029f29ad552b36ba447393', "size": 3898638336},
    'fedora-workstation': {"url": 'https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Workstation/x86_64/iso/Fedora-Workstation-Live-45-1.4.x86_64.iso', "sha256": '68338c6bfe4f0d64151f2e47efe9f44a8855ad05b460e56b844fb3fa2c9a3beb', "size": 2925092864},
    'kubuntu': {"url": 'https://cdimage.ubuntu.com/kubuntu/releases/26.04/release/kubuntu-26.04.1-desktop-amd64.iso', "sha256": '831e4d4bb85098339ba43d3502cd6619b27e76daf37246a084cd68a6413090b8', "size": 5072990208},
    'manjaro': {"url": 'https://download.manjaro.org/kde/26.1.0/manjaro-kde-26.1.0-260812-linux71.iso', "sha256": '711b64362abe0b45348dc33bd4a2c654641e069b50ae9ae37c01771da880aa99', "size": 5534201856},
    'mint': {"url": 'https://mirrors.kernel.org/linuxmint/stable/22.3/linuxmint-22.3-cinnamon-64bit.iso', "sha256": 'a081ab202cfda17f6924128dbd2de8b63518ac0531bcfe3f1a1b88097c459bd4', "size": 3091660800},
    # mx/pearos upstream answer 403/404 to CI runners -> mirror from easydev-org/easyvm-linux GHCR
    'mx': {"url": 'https://sourceforge.net/projects/mx-linux/files/Final/Xfce/MX-25.3_Xfce_x64.iso/download', "sha256": '25b5ce20caeee1b0e50507291df5ac8a8211b1b9999d8dd7416da9b66ed9fbf9', "size": 2927624192,
           "upstream_repo": "easydev-org/easyvm-linux", "upstream_tag": "iso-mx-xfce"},
    'nixos': {"url": 'https://releases.nixos.org/nixos/26.11/nixos-26.11.743.3fa8acbc070d/nixos-graphical-26.11.743.3fa8acbc070d-x86_64-linux.iso', "sha256": 'c307c91053cacfe1991c1116aaeb0067857a73dc70aca06d8e5403665f770e6f', "size": 4009754624},
    'opensuse-leap-16.1': {"url": 'https://download.opensuse.org/distribution/leap/16.1/offline/Leap-16.1-offline-installer-x86_64-Build60.2.install.iso', "sha256": '91970c13c3e1dd825c6d6166a97e4576e66eae0731465db08b6910b2e4d33da1', "size": 4516216832},
    'pearos': {"url": 'https://iso.pearos.xyz/iso/pearOS-NiceC0re-2026.11-x86_64.iso', "sha256": '9f3cab6015c99cf013d4a0d62a04312809c6a2d21999a00463ebbb6ea125452c', "size": 3467685888,
               "upstream_repo": "easydev-org/easyvm-linux", "upstream_tag": "iso-pearos"},
    'popos': {"url": 'https://iso.pop-os.org/26.04/amd64/generic/1/pop-os_26.04_amd64_generic_1.iso', "sha256": 'd6b3f5a3ed52e57fe95d98df5bf765827e57b1f97ad9852b037582ad8f7b4cae', "size": 3499589632},
    'solaris': {"url": 'https://archive.org/download/oracle-solaris-11.4/sol-11_4-text-x86.iso', "sha256": 'md5:20489697e97bdcf14ff0c25de1b4cfda', "size": 741826560},
    'ubuntu': {"url": 'https://releases.ubuntu.com/26.04/ubuntu-26.04.1-desktop-amd64.iso', "sha256": '601e30fbf5d97759367c632e2c33630665039b7e2158fd068403da3ccf1bda1f', "size": 6482409472},
    'zorin': {"url": 'https://mirrors.edge.kernel.org/zorinos-isos/18/Zorin-OS-18.1-Core-64-bit.iso', "sha256": '44649b97bd307fc4c8529205d098ebbf98575a1e1ba2ee7d7005b697af1721d5', "size": 3909091328},
}
