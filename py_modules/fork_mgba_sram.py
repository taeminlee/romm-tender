"""mGBA can expose a 128 KiB erased-padded SRAM buffer during play.

Only strip the verified erased tail of a previously known smaller GBA save.
The live disk file is never changed by this normalization.
"""

from __future__ import annotations

import hashlib
import os

SAVE_SIZES = frozenset({512, 8192, 32768, 65536, 131072})


def applies(system: str, emulator: str | None, core: str | None, filename: str) -> bool:
    return (
        system.lower() == "gba"
        and filename.lower().endswith(".srm")
        and (emulator == "retroarch-mgba" or "mgba_libretro" in str(core or "") or core == "mgba")
    )


def erased_prefix_hash(path: str, size: int) -> str | None:
    """Hash a valid smaller prefix if the extra bytes are all erased (0xff)."""
    if size not in SAVE_SIZES or size >= 131072:
        return None
    try:
        if os.path.getsize(path) != 131072:
            return None
        with open(path, "rb") as stream:
            prefix = stream.read(size)
            tail = stream.read()
        if len(prefix) == size and tail and tail == b"\xff" * len(tail):
            return hashlib.md5(prefix, usedforsecurity=False).hexdigest()
    except OSError:
        pass
    return None
