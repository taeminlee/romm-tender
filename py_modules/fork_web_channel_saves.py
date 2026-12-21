"""Fork addition (0.33.2-msu39): bring saves made in RomM's web player into the Deck's slot.

RomM's web player (EmulatorJS) saves through the channel/snapshot API. Its saves
have ``slot = null``, the EmulatorJS core as ``emulator`` (``mgba``) and the same
``channel_id`` the Deck's own named-slot saves carry. Tender files a slot-null
save under "legacy" and never mixes it into a named slot (#1061), and the
server's negotiate plans no download for it, so a game saved in the browser only
reached the Deck when the user copied it from legacy into the slot by hand.

Before a ROM's sync this module does that copy itself, when it is safe:

1. S = the newest save of the active slot; no S or no ``channel_id`` -> nothing.
2. W = the newest slot-null save with S's ``channel_id`` and a later
   ``updated_at`` than S -> otherwise nothing.
3. The local save must be unchanged since Tender last synced it (every local
   save file's content hash equals its ``last_sync_hash`` baseline). If not, the
   local save is kept and one INFO line says a newer web save waits in legacy.
4. The copy is the manual "copy to slot" path (``SaveCopyService``), so the file
   lands where the emulator reads it and is uploaded into the slot as usual.

Only RetroArch slot saves are bridged; the fork's own save kinds (PC-98 disks,
Eden, Azahar, PCSX2, np2kai states) are left alone. Nothing is deleted on the
server. Every failure is logged and swallowed. Upstream issue #2030 is expected
to replace this. Turned off with ``"fork_web_channel_bridge": false`` in
settings.json.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import logging
    from collections.abc import Awaitable, Callable

SETTING = "fork_web_channel_bridge"
DEFAULT_ENABLED = True
# Save kinds the fork carries itself; never bridged.
FORK_EMULATORS = frozenset({"np2kai", "np2kai-disk", "eden", "azahar", "pcsx2-folder"})


def enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get(SETTING, DEFAULT_ENABLED))


def _time(save: dict[str, Any]) -> datetime | None:
    raw = save.get("updated_at") or save.get("created_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _ext(save: dict[str, Any]) -> str:
    ext = save.get("file_extension")
    if not ext:
        ext = os.path.splitext(str(save.get("file_name") or ""))[1]
    return str(ext or "").lstrip(".").lower()


def decide(server_saves: list[dict[str, Any]], active_slot: str | None, local_unchanged: bool) -> dict[str, Any]:
    """What to do for one ROM: ``{"action": "adopt" | "manual" | "none", "reason", "web", "slot_save"}``.

    Pure; *server_saves* is ``GET /api/saves?rom_id=N`` unfiltered.
    """
    out: dict[str, Any] = {"action": "none", "reason": "", "web": None, "slot_save": None}
    if not active_slot:
        out["reason"] = "no_named_slot"
        return out
    in_slot = [s for s in server_saves if s.get("slot") == active_slot and _time(s) is not None]
    if not in_slot:
        out["reason"] = "no_slot_save"
        return out
    slot_save = max(in_slot, key=lambda s: _time(s))  # type: ignore[arg-type,return-value]
    out["slot_save"] = slot_save
    channel = slot_save.get("channel_id")
    if not channel:
        out["reason"] = "no_channel"
        return out
    slot_emu = str(slot_save.get("emulator") or "")
    if not slot_emu.startswith("retroarch"):
        out["reason"] = "not_retroarch"
        return out
    newest = _time(slot_save)
    assert newest is not None
    web = [
        s
        for s in server_saves
        if not s.get("slot")
        and s.get("channel_id") == channel
        and str(s.get("emulator") or "") not in FORK_EMULATORS
        and (_time(s) or newest) > newest
    ]
    if not web:
        out["reason"] = "no_newer_web_save"
        return out
    w = max(web, key=lambda s: _time(s))  # type: ignore[arg-type,return-value]
    out["web"] = w
    if _ext(w) and _ext(slot_save) and _ext(w) != _ext(slot_save):
        out["reason"] = "other_file_type"
        return out
    wh = w.get("content_hash")
    if wh and any(s.get("content_hash") == wh for s in in_slot):
        out["reason"] = "already_in_slot"
        return out
    if not local_unchanged:
        out["action"], out["reason"] = "manual", "local_changed"
        return out
    out["action"], out["reason"] = "adopt", "ok"
    return out


def local_unchanged(
    local_files: list[dict[str, str]], baselines: dict[str, str | None], content_hash: Callable[[str], str]
) -> bool:
    """True when every local save file still has the hash Tender recorded at its last sync.

    No local file means nothing to lose. A file Tender never synced counts as changed.
    """
    for f in local_files:
        base = baselines.get(f["filename"])
        if not base or content_hash(f["path"]) != base:
            return False
    return True


async def run(
    rom_id: int,
    *,
    active_slot: str | None,
    list_saves: Callable[[], Awaitable[list[dict[str, Any]]]],
    is_unchanged: Callable[[], Awaitable[bool]],
    copy: Callable[[int, str], Awaitable[dict[str, Any]]],
    logger: logging.Logger,
) -> dict[str, Any]:
    """Bridge one ROM; never raises. Returns the decision (plus ``copy`` when a copy ran)."""
    try:
        if not active_slot:
            return {"action": "none", "reason": "no_named_slot"}
        saves = await list_saves()
        first = decide(saves, active_slot, True)
        if first["action"] == "none":
            return first
        d = decide(saves, active_slot, await is_unchanged())
        w = d["web"]
        if d["action"] == "manual":
            logger.info(
                f"web channel bridge: rom {rom_id}: newer web save {w.get('id')} (channel {w.get('channel_id')}) "
                f"is in legacy, but the local save of slot {active_slot!r} changed since its last sync; "
                f"choose one by hand"
            )
            return d
        r = await copy(int(w["id"]), active_slot)
        d["copy"] = r
        if r.get("status") == "ok":
            logger.info(
                f"web channel bridge: web save {w.get('id')} from channel {w.get('channel_id')} "
                f"adopted into slot {active_slot!r} (rom {rom_id})"
            )
        else:
            logger.warning(f"web channel bridge: rom {rom_id}: copying web save {w.get('id')} gave {r}")
        return d
    except Exception as e:
        logger.warning(f"web channel bridge: rom {rom_id} failed: {e}")
        return {"action": "none", "reason": "error"}
