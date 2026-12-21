"""Fork addition (0.33.2-msu40): the RomM server's NP2kai core ("HB core") for PC-98 launches.

The RomM server ships a patched NP2kai libretro core that exposes the PC-98 linear
address space as ``RETRO_MEMORY_SYSTEM_RAM``, so RetroArch's own achievements can read
game memory. ``GET /hb/deck/ra-config`` offers it next to the notification font::

    "np2kai_core": {"url": "/hb/deck/np2kai-core.so", "sha256": "<hex>", "name": "np2kai_libretro.so"}

Tender launches PC-98 games with RetroDECK's ``cores/np2kai_libretro.so``. Before each
PC-98 launch (RetroDECK updates may put the stock core back) :func:`ensure` checks that
file against the server's sha256 and, when it differs, downloads the core to a temp file
in the same folder, verifies it and swaps it in with ``os.replace``. The core found there
before (one Tender did not install) is kept once as ``np2kai_libretro.so.retrodeck-orig``;
an existing backup is never overwritten. The installed sha256, size and mtime go to
``~/.config/romm-tender/np2kai-core.json`` so an unchanged core is not re-hashed.
Every failure is reported in the return value, never raised. Turned off with
``"fork_np2kai_core": false`` in settings.json.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
from typing import TYPE_CHECKING, Any

import fork_game_config

if TYPE_CHECKING:
    from collections.abc import Callable

SETTING = "fork_np2kai_core"
DEFAULT_ENABLED = True
CORE_NAME = "np2kai_libretro.so"
BACKUP_SUFFIX = ".retrodeck-orig"
_SHA = re.compile(r"^[0-9a-f]{64}$")


def enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get(SETTING, DEFAULT_ENABLED))


def core_path(user_home: str) -> str:
    return os.path.join(fork_game_config.retroarch_dir(user_home), "cores", CORE_NAME)


def _state_path(user_home: str) -> str:
    return os.path.join(user_home, ".config", "romm-tender", "np2kai-core.json")


def _load_state(user_home: str) -> dict[str, Any]:
    try:
        with open(_state_path(user_home), encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(user_home: str, st: dict[str, Any]) -> None:
    p = _state_path(user_home)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(p + ".tmp", p)


def _digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _stamp(path: str) -> dict[str, int]:
    s = os.stat(path)
    return {"size": s.st_size, "mtime_ns": s.st_mtime_ns}


def _current_sha(path: str, st: dict[str, Any]) -> str:
    """sha256 of *path*; taken from the state file while size and mtime still match it."""
    if st.get("sha256") and st.get("stamp") == _stamp(path):
        return str(st["sha256"])
    return _digest(path)


def _valid(info: Any) -> tuple[str, str] | None:
    if not isinstance(info, dict):
        return None
    url, sha, name = info.get("url"), info.get("sha256"), info.get("name")
    if not (isinstance(url, str) and url.startswith("/hb/")):
        return None
    if not (isinstance(sha, str) and _SHA.match(sha.lower())) or name != CORE_NAME:
        return None
    return url, sha.lower()


def ensure(user_home: str, info: Any, download: Callable[[str, str], Any] | None) -> str:
    """Put the server's core in place: "installed", "current", "skipped" or "failed:<why>"."""
    valid = _valid(info)
    if valid is None or download is None or not user_home:
        return "skipped"
    url, sha = valid
    if not os.path.isdir(fork_game_config.retroarch_dir(user_home)):
        return "skipped"  # no RetroDECK RetroArch on this Deck
    dest = core_path(user_home)
    tmp = dest + ".tender-tmp"
    try:
        st = _load_state(user_home)
        existing = os.path.isfile(dest)
        if existing:
            cur = _current_sha(dest, st)
            if cur == sha:
                if st.get("sha256") != sha or st.get("stamp") != _stamp(dest):
                    _save_state(user_home, {"sha256": sha, "stamp": _stamp(dest)})
                return "current"
            ours = bool(st.get("sha256")) and cur == st.get("sha256")
            mode = os.stat(dest).st_mode & 0o777
        else:
            ours, mode = False, 0o755
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        download(url, tmp)
        got = _digest(tmp)
        if got != sha:
            os.remove(tmp)
            return f"failed:sha256 mismatch ({got[:12]})"
        os.chmod(tmp, mode)
        backup = dest + BACKUP_SUFFIX
        if existing and not ours and not os.path.lexists(backup):
            shutil.copy2(dest, backup + ".tender-tmp")
            os.replace(backup + ".tender-tmp", backup)
        os.replace(tmp, dest)
        _save_state(user_home, {"sha256": sha, "stamp": _stamp(dest)})
        return "installed"
    except Exception as e:  # the stock core still runs the game
        for leftover in (tmp, dest + BACKUP_SUFFIX + ".tender-tmp"):
            with contextlib.suppress(OSError):
                os.remove(leftover)
        return f"failed:{type(e).__name__}: {e}"
