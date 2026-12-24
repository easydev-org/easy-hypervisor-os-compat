"""bsd_isos.py — pinned ISO table for the BSD bake pipelines.

Each BSD entry has: url, sha256, size in bytes, and the `bsd-bake` driver module
(`bake/bsd/<id>.py`) plus its display/smoke mode:
  * screen  — the baked disk boots into an X session; smoke_desktop.sh (stdvga 1024x768) asserts it
  * serial  — the baked disk auto-logs a root shell on the serial console; smoke_raw.sh asserts it

The BSDs cannot be assembled offline on Linux (FFS/disklabel/installboot, UFS2+boot blocks, ZFS);
each bake boots a small ChrootOS "mother" appliance (`MOTHERS`, published in this repo as
`bsd-bootstrap-<mom>`) under ehyp, attaches the target disk as a second virtio-blk disk and a data CD
carrying the ISO's contents, and runs the BSD's native tools inside the mother.
"""
from __future__ import annotations

ISOS = {
    'openbsd': {
        "url": 'https://cdn.openbsd.org/pub/OpenBSD/7.8/amd64/install78.iso',
        "sha256": 'a228d0a1ef558b4d9ec84c698f0d3ffd13cd38c64149487cba0f1ad873be07b2',
        "size": 811106304,
        "mother": "openbsd", "smoke": "screen", "disk_gb": 16,
    },
    'netbsd': {
        "url": 'https://cdn.netbsd.org/pub/NetBSD/NetBSD-11.1/images/NetBSD-11.1-amd64.iso',
        "sha256": 'e1c6e53c19f8f77bb5c9d25ad040c2b81fc5f1d75771e65b5eb50b1807580073',
        "size": 692914176,
        "mother": "netbsd", "smoke": "screen", "disk_gb": 16,
    },
    'freebsd': {
        "url": 'https://download.freebsd.org/releases/amd64/amd64/ISO-IMAGES/15.1/FreeBSD-15.1-RELEASE-amd64-disc1.iso',
        "sha256": 'fa27646f05a1440fd26ffbb85e06a50bc86e128242a4e9cb7bb3ea76e1aa5fd9',
        "size": 1352255488,
        "mother": "freebsd", "smoke": "serial", "disk_gb": 16,
    },
    'midnightbsd': {
        "url": 'https://discovery.midnightbsd.org/ftp/releases/amd64/ISO-IMAGES/4.0.9/MidnightBSD-4.0.9--amd64-disc1.iso',
        "sha256": '7e0bee661443a0559a02b3c654f5475296616a059d34571e8715cc8fa2c6677b',
        "size": 1081038848,
        "mother": "freebsd", "smoke": "serial", "marker": "MBSHELL_READY", "disk_gb": 16,
    },
    'hardenedbsd': {
        "url": 'https://installers.hardenedbsd.org/pub/15-stable/amd64/amd64/installer/LATEST/disc1.iso',
        "sha256": 'd1e3e0f8c736dcc1925beefdc123b0b599f183c4b59d5c69d282af8f03a1633f',
        "size": 1348937728,
        "mother": "freebsd", "smoke": "serial", "marker": "HBSHELL_READY", "disk_gb": 16,
    },
    'ghostbsd': {
        "url": 'https://download.ghostbsd.org/releases/amd64/26.3.R15.1p6/GhostBSD-26.3.R15.1p6.iso',
        "sha256": '2d1b46e7d0d9339ef04d2ee386783a2431f43eecb873b8f11b7109a43c577f7f',
        "size": 4122404864,
        "mother": "freebsd", "smoke": "screen", "disk_gb": 32,
    },
}

# ChrootOS mother appliances published in this repository (tags `bsd-bootstrap-<name>`).
MOTHERS = {
    "openbsd": {"tag": "bsd-bootstrap-openbsd", "file": "mother-openbsd.img.zst", "size": 522412406},
    "netbsd": {"tag": "bsd-bootstrap-netbsd", "file": "mother-netbsd.img.zst", "size": 94051069},
    "freebsd": {"tag": "bsd-bootstrap-freebsd", "file": "mother-freebsd.img.zst", "size": 182343808},
}
