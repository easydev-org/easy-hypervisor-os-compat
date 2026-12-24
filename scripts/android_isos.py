"""android_isos.py — pinned inputs for the Android bake pipelines.

  blissos  the BlissOS 16.9.7 ISO (published as iso-blissos-16.9.7)

Waydroid (Android in a Debian 13 container) is assembled from three pinned downloads:
  waydroid-cloud   Debian 13 genericcloud raw disk (the generic kernel has binder_linux)
  waydroid-system  LineageOS 20 VANILLA x86_64 system image zip  (ota.waydro.id channel JSON)
  waydroid-vendor  LineageOS 20 MAINLINE x86_64 vendor image zip (ota.waydro.id channel JSON)

The waydroid zips are fetched from the URL in the OTA channel JSON
(https://ota.waydro.id/system/lineage/waydroid_x86_64/VANILLA.json and
https://ota.waydro.id/vendor/waydroid_x86_64/MAINLINE.json) and verified by the sha256/size pinned
here.  Everything is published to this repo's GHCR as iso-android-waydroid-*.
"""
from __future__ import annotations

SOURCES = {
    "waydroid-cloud": {
        "url": "https://cloud.debian.org/images/cloud/trixie/20261217-2695/debian-13-genericcloud-amd64-20261217-2695.raw",
        "size": 3221225472,
        "sha512": "34e86b3f30f6f2530f1ed9d92a0828e3fa88009434d0b19c6f09697d04bf3860e394aafe40553d8420d7b77350eb09765d806dc8a82c78e18921f3d2da9c75c7",
        "tag": "iso-android-waydroid-cloud",
        "file": "debian-13-genericcloud-amd64.raw",
    },
    "waydroid-system": {
        "url": "https://ota.waydro.id/system/lineage/waydroid_x86_64/VANILLA.json",
        "url_is_channel_json": True,
        "size": 847449341,
        "sha256": "053552725bf4ae25e2d3f7e6f1947203294aa9d73dc17fe1f3abe646e5d3bd8a",
        "tag": "iso-android-waydroid-system",
        "file": "lineage-20.0-20260927-VANILLA-waydroid_x86_64-system.zip",
    },
    "waydroid-vendor": {
        "url": "https://ota.waydro.id/vendor/waydroid_x86_64/MAINLINE.json",
        "url_is_channel_json": True,
        "size": 189818691,
        "sha256": "91663c337013145208b6c533d7e1fa2a915a9864ddc8fc56966f40cd759648ac",
        "tag": "iso-android-waydroid-vendor",
        "file": "lineage-20.0-20261022-MAINLINE-waydroid_x86_64-vendor.zip",
    },
}
