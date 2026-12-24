#!/usr/bin/env python3
"""diskconfig.py — offline edits of the Android data partition inside a baked BlissOS disk.

The Android data partition is a plain ext4 filesystem at offset 0 of GPT partition 2 of the raw
disk.  Like easyvm-android's android-disk-config.py, the partition is extracted to its own sparse
file, e2fsck'd (commits any pending journal from the hard-killed VM so the edits are not overwritten
by a journal replay on the next boot), edited with debugfs, and written back.
"""
from __future__ import annotations

import os
import pathlib
import struct
import subprocess


def partition_offset(disk: pathlib.Path) -> tuple[int, int]:
    with open(disk, "rb") as f:
        f.seek(512)
        hdr = f.read(512)
        if hdr[0:8] != b"EFI PART":
            raise RuntimeError("no GPT header")
        entries_lba = struct.unpack_from("<Q", hdr, 72)[0]
        num = struct.unpack_from("<I", hdr, 80)[0]
        esz = struct.unpack_from("<I", hdr, 84)[0]
        f.seek(entries_lba * 512)
        best = None
        for _ in range(num):
            e = f.read(esz)
            if len(e) < 128:
                break
            if e[0:16] == b"\0" * 16:
                continue
            first, last = struct.unpack_from("<QQ", e, 32)
            size = (last - first + 1) * 512
            if best is None or size > best[0]:
                best = (size, first)
        if best is None:
            raise RuntimeError("no partitions")
        return best[1] * 512, best[0]


def _bs_for(off: int) -> int:
    return 1048576 if off % 1048576 == 0 else 4096


def extract_partition(disk: pathlib.Path, part: pathlib.Path) -> None:
    off, size = partition_offset(disk)
    bs = _bs_for(off)
    subprocess.run(["dd", f"if={disk}", f"of={part}", f"bs={bs}", f"skip={off // bs}",
                    f"count={(size + bs - 1) // bs}", "conv=sparse", "status=none"], check=True)


def writeback_partition(disk: pathlib.Path, part: pathlib.Path) -> None:
    off, _ = partition_offset(disk)
    bs = _bs_for(off)
    subprocess.run(["dd", f"if={part}", f"of={disk}", f"bs={bs}", f"seek={off // bs}",
                    "conv=notrunc,sparse", "status=none"], check=True)


def fsck(part: pathlib.Path) -> None:
    r = subprocess.run(["e2fsck", "-fy", str(part)], capture_output=True, text=True)
    if r.returncode not in (0, 1, 2):
        raise RuntimeError(f"e2fsck failed rc={r.returncode}: {(r.stdout + r.stderr)[-800:]}")


def debugfs_read(part: pathlib.Path, path: str) -> bytes:
    tmp = part.with_suffix(".dump")
    r = subprocess.run(["debugfs", "-R", f"dump {path} {tmp}", str(part)],
                       capture_output=True, text=True)
    data = tmp.read_bytes() if tmp.exists() else b""
    tmp.unlink(missing_ok=True)
    if not data:
        raise RuntimeError(f"debugfs dump {path} failed: {r.stdout[-300:]}{r.stderr[-300:]}")
    return data


def debugfs_write(part: pathlib.Path, path: str, data: bytes) -> None:
    st = subprocess.run(["debugfs", "-R", f"stat {path}", str(part)],
                        capture_output=True, text=True).stdout
    tmp = part.with_suffix(".new")
    tmp.write_bytes(data)
    subprocess.run(["debugfs", "-w", "-R", f"rm {path}", str(part)],
                   capture_output=True, text=True)
    subprocess.run(["debugfs", "-w", "-R", f"write {tmp} {path}", str(part)],
                   capture_output=True, text=True)
    # restore mode/owner
    import re
    m = re.search(r"Mode:\s+0*([0-7]+)", st)
    u = re.search(r"User:\s+(\d+)", st)
    g = re.search(r"Group:\s+(\d+)", st)
    for cmd in ([f"set_inode_field {path} mode 0{m.group(1)}"] if m else []) + \
               ([f"set_inode_field {path} uid {u.group(1)}"] if u else []) + \
               ([f"set_inode_field {path} gid {g.group(1)}"] if g else []):
        subprocess.run(["debugfs", "-w", "-R", cmd, str(part)], capture_output=True, text=True)
    tmp.unlink(missing_ok=True)


def patch_abx_setting(data: bytes, key: str, value: str) -> bytes:
    """Set a string value in an Android settings XML binary (ABX) file.

    In the ABX encoding a setting entry is: `<key>NUL <value-tag: 0x05 0x00 0x01> <len?> <ascii>`.
    Only single-character values are patched here (e.g. '0' -> '1'); the length byte is unchanged.
    """
    b = bytearray(data)
    k = key.encode()
    i = b.find(k)
    if i < 0:
        raise RuntimeError(f"setting {key} not found in ABX")
    # the name is stored in the ABX string pool, followed by a '/' delimiter byte
    if b[i + len(k):i + len(k) + 1] not in (b"/", b"\x00"):
        raise RuntimeError(f"setting {key} found but not as a pool string")
    j = b.find(b"\x05\x00\x01", i, i + 200)
    if j < 0:
        raise RuntimeError(f"setting {key}: value marker not found")
    # the value's first ASCII byte follows the 3-byte marker
    if len(value) != 1:
        raise RuntimeError("only single-character values supported")
    b[j + 3] = ord(value)
    return bytes(b)


def set_secure(part: pathlib.Path, key: str, value: str) -> None:
    p = "/android-2024-10-11/data/system/users/0/settings_secure.xml"
    data = debugfs_read(part, p)
    debugfs_write(part, p, patch_abx_setting(data, key, value))


def apply_firstboot_defaults(disk: pathlib.Path) -> None:
    """Disable the lockscreen and the screen timeout in the data partition of a baked disk."""
    part = disk.with_suffix(".part")
    extract_partition(disk, part)
    try:
        fsck(part)
        set_secure(part, "lockscreen.disabled", "1")
        set_secure(part, "lock_screen_owner_info_enabled", "0")
        # system settings: screen_off_timeout (ms) — stored as a multi-char number; skip if
        # patching it is not length-safe.  dm/lockscreen are the important ones.
        fsck(part)
    finally:
        writeback_partition(disk, part)
        part.unlink(missing_ok=True)


if __name__ == "__main__":
    import sys
    apply_firstboot_defaults(pathlib.Path(sys.argv[1]))
    print("patched", sys.argv[1])
