"""Fork addition (0.33.1-msu33): Dolphin GameCube / Wii saves with RomM, one zip per game.

Same format on the Steam Deck (RetroDECK's Dolphin) and on a Mac (HB Play), so a game can be
continued on either. Engine: ``fork_dirsaves``.

- **GameCube**, emulator ``dolphin-gc``: Dolphin's default slot A device is a GCI folder
  (``[Core] SlotA = 8``), ``<user>/GC/<region>/Card A/`` with one ``.gci`` per save
  (``makercode-gamecode-filename.gci``). The game's saves are the ``.gci`` files whose own
  gamecode (header bytes 0-3) is the disc's — the rule Dolphin itself uses to pick a game's
  files. Zipped as ``GC/<region>/<file>.gci``; other games' files are never touched. A raw
  memory card (SlotA = 1) or a custom GCI folder path is reported and skipped.
- **Wii**, emulator ``dolphin-wii``: the NAND save folder ``title/00010000/<game id hex>/data/``
  (a WAD: ``title/<hi>/<lo>/data/`` from its TMD) below ``[General] NANDRootPath`` (default
  ``<user>/Wii``), zipped as ``title/…/data/…``.

The game key is ``gc:<GAMEID>`` / ``wii:<GAMEID>`` (``wii:<16 hex>`` for a WAD) from the ROM's
header (``fork_disc_id``); zips are named ``<id>-<emulator>.zip``. State and backups live in
Dolphin's user folder.
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Any

import fork_dirsaves as ds
import fork_disc_id

EMU_GC = "dolphin-gc"
EMU_WII = "dolphin-wii"
_REGION_RE = re.compile(r"^[A-Z]{3}$")


def game_key(rom_path: str) -> str | None:
    g = fork_disc_id.dolphin_game(rom_path)
    return "%s:%s" % g if g else None


def _config(user_dir: str, config_path: str | None) -> dict[str, dict[str, str]]:
    return ds.read_ini(config_path or os.path.join(user_dir, "Config", "Dolphin.ini"))


def _gc_unit(user_dir: str, gid: str, cfg: dict[str, dict[str, str]]) -> tuple[ds.Unit | None, str]:
    core = cfg.get("Core", {})
    slot = core.get("SlotA", "8").strip() or "8"
    if slot != "8":
        return None, "slot_a_not_gci_folder (SlotA=%s)" % slot
    if core.get("GCIFolderAPath", "").strip():
        return None, "custom_gci_folder"
    gc_root = os.path.join(user_dir, "GC")
    code = gid[:4].encode("ascii")

    def card(region: str) -> str:
        return os.path.join(gc_root, region, "Card A")

    def files() -> dict[str, str]:
        out: dict[str, str] = {}
        if not os.path.isdir(gc_root):
            return out
        for region in sorted(os.listdir(gc_root)):
            d = card(region)
            if not _REGION_RE.match(region) or not os.path.isdir(d):
                continue
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if not n.lower().endswith(".gci") or os.path.islink(p) or not os.path.isfile(p):
                    continue
                with open(p, "rb") as f:
                    if f.read(4) != code:
                        continue
                out["GC/%s/%s" % (region, n)] = p
        return out

    def accept(rel: str) -> bool:
        parts = rel.split("/")
        return len(parts) == 3 and parts[0] == "GC" and bool(_REGION_RE.match(parts[1])) and parts[2].lower().endswith(".gci")

    def target(rel: str) -> str:
        _gc, region, name = rel.split("/")
        return os.path.join(card(region), name)

    def clear() -> None:
        for p in files().values():
            os.remove(p)

    unit = ds.Unit(EMU_GC, gid, user_dir, files, accept, target, clear,
                   head_ok=lambda rel, head: head[:4] == code)
    return unit, "ok"


def _wii_unit(user_dir: str, tid: str, cfg: dict[str, dict[str, str]]) -> tuple[ds.Unit | None, str]:
    nand = cfg.get("General", {}).get("NANDRootPath", "").strip() or os.path.join(user_dir, "Wii")
    if len(tid) == 16:
        hi, lo = tid[:8].lower(), tid[8:].lower()
    else:
        hi, lo = "00010000", tid[:4].encode("ascii").hex()
    prefix = "title/%s/%s/data" % (hi, lo)
    data = os.path.join(nand, "title", hi, lo, "data")

    def files() -> dict[str, str]:
        return ds.walk_files(data, prefix)

    def accept(rel: str) -> bool:
        return rel.startswith(prefix + "/")

    def target(rel: str) -> str:
        return os.path.join(data, *rel[len(prefix) + 1 :].split("/"))

    def clear() -> None:
        shutil.rmtree(data, ignore_errors=True)

    return ds.Unit(EMU_WII, tid, user_dir, files, accept, target, clear), "ok"


def unit_for(user_dir: str, key: str, config_path: str | None = None) -> tuple[ds.Unit | None, str]:
    """The save unit of a game key, or ``(None, reason)`` when this Dolphin's setup is not carried."""
    system, _, gid = key.partition(":")
    cfg = _config(user_dir, config_path)
    if system == "gc":
        return _gc_unit(user_dir, gid, cfg)
    if system == "wii":
        return _wii_unit(user_dir, gid, cfg)
    return None, "bad_key"


def before_launch(user_dir: str, key: str, rom_id: int, romm_api: Any, logger: Any = None,
                  config_path: str | None = None) -> dict[str, Any]:
    unit, why = unit_for(user_dir, key, config_path)
    if unit is None:
        return {"downloaded": False, "reason": why}
    return ds.before_launch(unit, rom_id, romm_api, logger)


def after_exit(user_dir: str, key: str, rom_id: int, romm_api: Any, logger: Any = None,
               config_path: str | None = None) -> dict[str, Any]:
    unit, why = unit_for(user_dir, key, config_path)
    if unit is None:
        return {"uploaded": False, "reason": why}
    return ds.after_exit(unit, rom_id, romm_api, logger)
