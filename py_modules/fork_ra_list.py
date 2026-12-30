"""Fork addition (0.33.2-msu37): achievements for ROMs RomM RA serves itself.

RomM only knows RetroAchievements data for ROMs whose hash RetroAchievements
recognises (``rom.ra_id``). Korean-patched ROMs mapped to an original set, and
PC-98 recall sets made on the server, have no ``ra_id``, so the game page showed
no Achievements tab for them. The server add-on answers:

- ``GET /hb/ra/deck/maps`` -> ``{"roms": {"<rom_id>": <game id>}}``
- ``GET /hb/ra/deck/achievements?rom_id=N`` -> the achievement list and the
  player's progress in the shapes ``services/achievements.py`` already returns.

The map is cached for ``TTL`` seconds and refreshed in the background, so the
game page never waits on the network for it. Every failure means "no data".
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

TTL = 600.0
_lock = threading.Lock()
_state: dict[str, Any] = {"at": 0.0, "roms": {}, "fetch": None, "busy": False}


def configure_offline_cache(callback) -> None:
    _state["offline_cache"] = callback


def configure(fetch: Callable[[str], Any] | None) -> None:
    """``fetch(path)`` does an authenticated GET on the RomM server and returns parsed JSON."""
    _state["fetch"] = fetch


def refresh() -> None:
    fetch = _state["fetch"]
    if fetch is None:
        return
    try:
        ans = fetch("/hb/ra/deck/maps")
        roms = ans.get("roms") if isinstance(ans, dict) else None
        if isinstance(roms, dict):
            _state["roms"] = {str(k): int(v) for k, v in roms.items()}
    except Exception:  # no add-on or server down: keep what we had
        pass
    finally:
        _state["at"] = time.time()
        _state["busy"] = False


def _kick() -> None:
    with _lock:
        if _state["busy"] or _state["fetch"] is None or time.time() - _state["at"] < TTL:
            return
        _state["busy"] = True
    threading.Thread(target=refresh, name="fork-ra-list", daemon=True).start()


def game_id(rom_id: Any) -> int | None:
    """The RomM RA game id for this ROM from the cache (refreshing it in the background)."""
    _kick()
    cached = _state["roms"].get(str(rom_id))
    if cached is not None:
        return cached
    callback = _state.get("offline_cache")
    return callback(rom_id) if callback else None


def fetch_achievements(rom_id: int) -> dict[str, Any] | None:
    """``{"achievements": [...], "progress": {...}}`` for a mapped ROM, or None."""
    fetch = _state["fetch"]
    if fetch is None:
        return None
    try:
        ans = fetch(f"/hb/ra/deck/achievements?rom_id={int(rom_id)}")
    except Exception:
        return None
    if not isinstance(ans, dict) or not ans.get("mapped"):
        return None
    if not isinstance(ans.get("achievements"), list) or not isinstance(ans.get("progress"), dict):
        return None
    return ans
