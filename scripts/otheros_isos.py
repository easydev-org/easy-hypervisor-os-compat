"""otheros_isos.py — pinned inputs for the otheros bake pipeline.

These are the non-Linux/Windows/macOS/BSD/Android guests in `systems/otheros/`. Some are live media
that boot straight to their desktop/console (AROS, KolibriOS, 9front, ToaruOS), two are installers
(Haiku anyboot ISO, ReactOS ISO), one is a finished disk image (Debian GNU/Hurd), and Redox has a
livedisk ISO plus an assembled disk (`assembled: "redox"`).

Every entry is downloaded from the vendor's own URL, verified against the published digest and
published to this repository's GHCR as `iso-otheros-<id>` (or `disk-otheros-<id>`).
"""
from __future__ import annotations

# key -> vendor URL / digest / GHCR tag / file name
SOURCES = {
    "aros": {
        "url": "https://www.axrt.org/download/aros/v11/AROS-202609-pc-x86_64-boot-iso.zip",
        "sha256": "4d405e07b597d8d43964548b54b7c38dc4becaac6c6d681ad341567770fa007f",
        "size": 122819457,
        "tag": "iso-otheros-aros-202609", "gen_tag": "iso-aros-202609",
        "file": "AROS-202609-pc-x86_64-boot-iso.zip",
        "zip_member": "AROS-202609-pc-x86_64-boot-iso/aros-pc-x86_64.iso",
        "member_out": "aros-pc-x86_64.iso",
    },
    "kolibri": {
        "url": "https://builds.kolibrios.org/ci/0.7.7.0-9261-g8d5545ae/en_US/kolibrios-0.7.7.0-9261-g8d5545ae-en_US.iso.zst",
        "sha256": "bfb8bb9154d58c1cc5044746efb4e3612d6cce1c7bc6a8e3924bc88fc2a0757a",
        "size": 50791474,
        "tag": "iso-otheros-kolibrios", "gen_tag": "iso-kolibrios-0.7.7.0",
        "file": "kolibrios.iso.zst",
        "zstd_out": "kolibrios-0.7.7.0-9261-g8d5545ae-en_US.iso",
    },
    "ninefront": {
        "url": "https://9front.org/iso/9front-11952.amd64.iso.gz",
        "sha256": "59ba79f1304f02c1aae573b337fa2569fc78027ce8e4c2056c4117e971025b91",
        "size": 250764788,
        "tag": "iso-otheros-9front-11952", "gen_tag": "iso-9front-11952",
        "file": "9front-11952.amd64.iso.gz",
        "gzip_out": "9front-11952.amd64.iso",
    },
    "toaru": {
        "url": "https://github.com/klange/toaruos/releases/download/v2.3.2/image.iso",
        "sha256": "b1dc51bd48f2b4613237185c9acb1a9beb13ab6acdd2e01d9722f77343e4c9ea",
        "size": 7483392,
        "tag": "iso-otheros-toaruos-2.3.2", "gen_tag": "iso-toaruos-2.3.2",
        "file": "image.iso",
    },
    "redox": {
        "url": "https://static.redox-os.org/releases/0.9.0/x86_64/redox_desktop_x86_64_2024-09-07_1225_livedisk.iso.zst",
        "sha256": "0b63f7e138c7b0ad08e1d7f4c4779b20427673a01fe25603b93659605e029bc9",
        "size": 120804843,
        "tag": "iso-otheros-redox-0.9.0-desktop", "gen_tag": "iso-redox-0.9.0-desktop",
        "file": "redox_livedisk.iso.zst",
        "zstd_out": "redox_desktop_x86_64_2024-09-07_1225_livedisk.iso",
    },
    "hurd": {
        "url": "https://cdimage.debian.org/cdimage/ports/latest/hurd-amd64/debian-hurd.img.tar.xz",
        "sha256": "57658ad3c99dd947619a932178cf883f20837c08beae7640d3873862dcff1d50",
        "size": 371808120,
        "tag": "disk-otheros-hurd-20260314", "gen_tag": "disk-hurd-20260314-r2",
        "file": "debian-hurd.img.tar.xz",
        "xz_member": "debian-hurd-amd64-20260314.img",
    },
    "haiku": {
        "url": "https://mirrors.osuosl.org/pub/haiku/r1beta5/haiku-r1beta5-x86_64-anyboot.iso",
        "sha256": "22ae312a38e98083718b6984186e753d15806bd6ea44542144fdcef42c4dcb69",
        "size": 1477246976,
        "tag": "iso-otheros-haiku-r1beta5", "gen_tag": "iso-haiku-r1beta5",
        "file": "haiku-r1beta5-x86_64-anyboot.iso",
    },
    # NOTE: the vendor's sculpt-26-10.img was replaced in place (42,184,704 bytes, sha256
    # 06c55e52...), so the digest on genode.org no longer describes the published 42,016,768-byte
    # asset (`disk-sculpt-26.10`, already self-contained in this repository). Not republished here.
    "sculpt": {
        "url": "https://genode.org/files/sculpt/sculpt-26-10.img",
        "sha256": "d4b8a81f3d927623fd2aef668abbcdc6502ca078d82e4d330f7a8e7509150a16",
        "size": 42016768,
        "tag": "disk-otheros-sculpt-26.10",
        "file": "sculpt-26-10.img",
        "publish": False,
    },
}
