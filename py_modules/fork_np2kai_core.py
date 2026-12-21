"""Fork addition (0.33.2-msu40, reworked in msu41): the RomM server's NP2kai core ("HB core") for PC-98 launches.

The RomM server ships a patched NP2kai libretro core that exposes the PC-98 linear
address space as ``RETRO_MEMORY_SYSTEM_RAM``, so RetroArch's own achievements can read
game memory. ``GET /hb/deck/ra-config`` offers it next to the notification font::

    "np2kai_core": {"url": "/hb/deck/np2kai-core.so", "sha256": "<hex>", "name": "np2kai_libretro.so"}

msu40 wrote it over RetroDECK's ``config/retroarch/cores/np2kai_libretro.so``. On a real
Deck that ``cores`` entry is RetroDECK's link into its read-only flatpak, so every install
failed (``FileExistsError``). From msu41 Tender keeps the core in its own folder beside it,
``config/retroarch/hb-cores/np2kai_libretro.so`` (``/var/config/retroarch/hb-cores/…``
inside the sandbox), and ``bin/rom-launcher`` points PC-98 launches at it while it exists.
RetroDECK's cores are never touched; a core msu40 did replace (where ``cores`` was a plain
folder) is put back from its ``.retrodeck-orig`` copy.

Before each PC-98 launch :func:`ensure` checks the installed file against the server's
sha256 and, when it differs, downloads the core to a temp file, verifies it and swaps it in
with ``os.replace``. The installed sha256, size and mtime go to
``~/.config/romm-tender/np2kai-core.json`` so an unchanged core is not re-hashed. Every
failure is reported in the return value, never raised. Turned off with
``"fork_np2kai_core": false`` in settings.json, which also removes the core
(:func:`retire`), so PC-98 games go back to RetroDECK's own core.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from typing import TYPE_CHECKING, Any

import fork_game_config

if TYPE_CHECKING:
    from collections.abc import Callable

SETTING = "fork_np2kai_core"
DEFAULT_ENABLED = True
CORE_NAME = "np2kai_libretro.so"
HB_DIR = "hb-cores"
BACKUP_SUFFIX = ".retrodeck-orig"  # msu40's copy of the RetroDECK core it replaced
_SHA = re.compile(r"^[0-9a-f]{64}$")


def enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get(SETTING, DEFAULT_ENABLED))


def core_path(user_home: str) -> str:
    """Where Tender keeps the HB core (rom-launcher looks for this exact file)."""
    return os.path.join(fork_game_config.retroarch_dir(user_home), HB_DIR, CORE_NAME)


def retrodeck_core_path(user_home: str) -> str:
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
    if st.get("sha256") and st.get("stamp") == _stamp(path) and st.get("path") == path:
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


def restore_retrodeck_core(user_home: str) -> bool:
    """Put back the RetroDECK core msu40 replaced, when its ``.retrodeck-orig`` copy is still there.

    Only for a plain ``cores`` folder (a link into the flatpak was never written to)."""
    cores = os.path.dirname(retrodeck_core_path(user_home))
    backup = retrodeck_core_path(user_home) + BACKUP_SUFFIX
    if os.path.islink(cores) or not os.path.isdir(cores) or not os.path.isfile(backup):
        return False
    try:
        os.replace(backup, retrodeck_core_path(user_home))
        return True
    except OSError:
        return False


def ensure(user_home: str, info: Any, download: Callable[[str, str], Any] | None) -> str:
    """Put the server's core in place: "installed", "current", "skipped" or "failed:<why>"."""
    valid = _valid(info)
    if valid is None or download is None or not user_home:
        return "skipped"
    url, sha = valid
    if not os.path.isdir(fork_game_config.retroarch_dir(user_home)):
        return "skipped"  # no RetroDECK RetroArch on this Deck
    restore_retrodeck_core(user_home)
    dest = core_path(user_home)
    tmp = dest + ".tender-tmp"
    try:
        st = _load_state(user_home)
        if os.path.isfile(dest) and _current_sha(dest, st) == sha:
            if st.get("sha256") != sha or st.get("stamp") != _stamp(dest) or st.get("path") != dest:
                _save_state(user_home, {"sha256": sha, "stamp": _stamp(dest), "path": dest})
            return "current"
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        download(url, tmp)
        got = _digest(tmp)
        if got != sha:
            os.remove(tmp)
            return f"failed:sha256 mismatch ({got[:12]})"
        os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
        _save_state(user_home, {"sha256": sha, "stamp": _stamp(dest), "path": dest})
        return "installed"
    except Exception as e:  # RetroDECK's own core still runs the game
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return f"failed:{type(e).__name__}: {e}"


def retire(user_home: str) -> bool:
    """Setting off: remove Tender's core so rom-launcher uses RetroDECK's again. Returns whether one was removed."""
    if not user_home:
        return False
    restore_retrodeck_core(user_home)
    removed = False
    with contextlib.suppress(OSError):
        os.remove(core_path(user_home))
        removed = True
    with contextlib.suppress(OSError):
        os.remove(_state_path(user_home))
    return removed
