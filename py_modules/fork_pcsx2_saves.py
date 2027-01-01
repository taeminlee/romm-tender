"""Fork addition (0.33.1-msu33): PCSX2 saves with RomM through a folder memory card, emulator ``pcsx2-folder``.

Same format on the Steam Deck (RetroDECK's PCSX2) and on a Mac (HB Play). Engine:
``fork_dirsaves``.

A PS2 file memory card (``Mcd001.ps2``) is one image shared by every game, so it cannot be synced
per game. PCSX2 also has *folder* memory cards: a directory in place of the image, with one
sub-folder per save (``BASLUS-20062…``), and it shows a game only the folders whose name holds
its serial (``FolderMemoryCard::AddFolder`` filter). So:

- :func:`ensure_folder_card` makes slot 1 a folder card: ``inis/PCSX2.ini`` ``[MemoryCards]``
  ``Slot1_Filename`` names a path below ``[Folders] MemoryCards``; PCSX2 treats a directory there
  as a folder card (``FileMcd_SetType``). Nothing there yet: a folder card is made under that
  name. A file card there: it is **kept**, a folder card ``<name>-folder.ps2`` is made beside it
  and slot 1 points to it (the file card's saves stay in that file; reported).
  A new folder card is a directory with an empty ``_pcsx2_superblock``, which is what PCSX2's own
  "create folder card" makes (the game or BIOS formats it on first save).
- The game's save is every top-level card folder whose name contains the disc serial
  (``SLUS-20062``, read from SYSTEM.CNF by ``fork_disc_id.ps2_serial``), zipped as
  ``<folder>/…`` with the card's ``_pcsx2_superblock`` (not part of the change test; written only
  into a card that is not formatted yet), named ``<serial>-pcsx2-folder.zip``.

Serials are cached per ROM file (path, size, mtime) in ``<data root>/.tender-ps2-serials.json``,
because a CHD's map has to be decoded to read one. State and backups live in the PCSX2 data root
(the folder holding ``inis/``), never inside the memory card folder.

Since 0.33.2-msu50 the same save also reaches PCSX2's RetroArch core (LRPS2), which only reads a
card image: :func:`sync_core_card` keeps the core's ``Mcd001.ps2`` and the folder card the same
(``fork_ps2_card``). The folder card stays the one that syncs. :func:`adopt_file_card` brings a
game's saves over from the image :func:`ensure_folder_card` left behind.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any

import fork_dirsaves as ds
import fork_disc_id
import fork_ps2_card

EMULATOR = "pcsx2-folder"
SUPERBLOCK = "_pcsx2_superblock"
_SERIAL_RE = re.compile(r"^[A-Z]{4}-\d{5}$")


def ini_path(data_root: str) -> str:
    return os.path.join(data_root, "inis", "PCSX2.ini")


def memcards_dir(data_root: str) -> str:
    v = ds.read_ini(ini_path(data_root)).get("Folders", {}).get("MemoryCards", "").strip() or "memcards"
    return v if os.path.isabs(v) else os.path.join(data_root, v)


def card_path(data_root: str) -> str:
    name = ds.read_ini(ini_path(data_root)).get("MemoryCards", {}).get("Slot1_Filename", "Mcd001.ps2").strip()
    # PCSX2 joins the name below the card folder even when it looks absolute (FullpathToMcd).
    return os.path.join(memcards_dir(data_root), name.lstrip("/\\") or "Mcd001.ps2")


def _new_folder_card(path: str) -> None:
    os.makedirs(path, exist_ok=True)
    sb = os.path.join(path, SUPERBLOCK)
    if not os.path.exists(sb):
        open(sb, "wb").close()


def ensure_folder_card(data_root: str) -> dict[str, Any]:
    """Make PCSX2's slot 1 a folder memory card; returns what was done."""
    ini = ini_path(data_root)
    sec = ds.read_ini(ini).get("MemoryCards", {})
    path = card_path(data_root)
    changes: dict[str, str] = {}
    note = "folder_card"
    if os.path.isdir(path):
        pass
    elif os.path.exists(path):
        stem, ext = os.path.splitext(os.path.basename(path))
        n = 0
        while True:
            name = "%s-folder%s%s" % (stem, "" if n == 0 else n, ext or ".ps2")
            new = os.path.join(os.path.dirname(path), name)
            if not os.path.exists(new) or os.path.isdir(new):
                break
            n += 1
        _new_folder_card(new)
        changes["Slot1_Filename"] = name
        note = "file_card_kept:%s -> folder card %s" % (os.path.basename(path), name)
        path = new
    else:
        _new_folder_card(path)
        note = "folder_card_created:%s" % os.path.basename(path)
        if "Slot1_Filename" not in sec:
            changes["Slot1_Filename"] = os.path.basename(path)
    if sec.get("Slot1_Enable", "true").strip().lower() != "true":
        changes["Slot1_Enable"] = "true"
    if changes:
        ds.ini_set(ini, "MemoryCards", changes)
    return {"card": path, "changed": bool(changes) or note != "folder_card", "note": note}


def game_key(rom_path: str, cache_dir: str | None = None) -> str | None:
    """The disc serial of a PS2 ROM file, cached in ``cache_dir`` when given."""
    return game_key_detail(rom_path, cache_dir)[0]


def game_key_detail(rom_path: str, cache_dir: str | None = None) -> tuple[str | None, str]:
    rom_path = fork_disc_id.follow_m3u(rom_path)
    try:
        stt = os.stat(rom_path)
    except OSError as e:
        return None, "unreadable: %s" % e
    stamp = [stt.st_size, int(stt.st_mtime)]
    cache_file = os.path.join(cache_dir, ".tender-ps2-serials.json") if cache_dir else None
    cache: dict[str, Any] = {}
    if cache_file:
        try:
            with open(cache_file, encoding="utf-8") as f:
                cache = json.load(f)
        except (OSError, ValueError):
            cache = {}
        hit = cache.get(os.path.abspath(rom_path))
        if isinstance(hit, dict) and hit.get("stamp") == stamp and hit.get("serial"):
            return hit["serial"], "cached"
    serial, why = fork_disc_id.ps2_serial_detail(rom_path)
    if serial and cache_file:
        cache[os.path.abspath(rom_path)] = {"stamp": stamp, "serial": serial}
        try:
            os.makedirs(cache_dir or ".", exist_ok=True)
            with open(cache_file + ".tmp", "w", encoding="utf-8") as f:
                json.dump(cache, f, indent=1)
            os.replace(cache_file + ".tmp", cache_file)
        except OSError:
            pass
    return serial, why


def _formatted(card: str) -> bool:
    try:
        with open(os.path.join(card, SUPERBLOCK), "rb") as f:
            raw = f.read(0x17)
        return len(raw) == 0x17 and raw[0x16] == 0x6F  # FolderMemoryCard::IsFormatted
    except OSError:
        return False


def unit_for(data_root: str, serial: str, card: str | None = None) -> ds.Unit:
    card = card or card_path(data_root)

    def mine(name: str) -> bool:
        return serial in name and not name.startswith("_pcsx2")

    def files() -> dict[str, str]:
        out: dict[str, str] = {}
        if not os.path.isdir(card):
            return out
        for n in sorted(os.listdir(card)):
            p = os.path.join(card, n)
            if mine(n) and os.path.isdir(p) and not os.path.islink(p):
                out.update(ds.walk_files(p, n))
        if out:
            sb = os.path.join(card, SUPERBLOCK)
            if os.path.isfile(sb) and os.path.getsize(sb) > 0:
                out[SUPERBLOCK] = sb
        return out

    def accept(rel: str) -> bool:
        parts = rel.split("/")
        return rel == SUPERBLOCK or (len(parts) >= 2 and mine(parts[0]))

    def target(rel: str) -> str | None:
        if rel == SUPERBLOCK:
            return None if _formatted(card) else os.path.join(card, SUPERBLOCK)
        return os.path.join(card, *rel.split("/"))

    def clear() -> None:
        if not os.path.isdir(card):
            return
        for n in os.listdir(card):
            p = os.path.join(card, n)
            if mine(n) and os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)

    return ds.Unit(EMULATOR, serial, data_root, files, accept, target, clear, hashed=lambda rel: rel != SUPERBLOCK)


def _check(data_root: str, serial: str) -> str | None:
    if not _SERIAL_RE.match(serial or ""):
        return "bad_serial"
    if not os.path.isdir(card_path(data_root)):
        return "not_a_folder_card"
    return None


def before_launch(data_root: str, serial: str, rom_id: int, romm_api: Any, logger: Any = None) -> dict[str, Any]:
    bad = _check(data_root, serial)
    if bad:
        return {"downloaded": False, "reason": bad}
    return ds.before_launch(unit_for(data_root, serial), rom_id, romm_api, logger)


def after_exit(data_root: str, serial: str, rom_id: int, romm_api: Any, logger: Any = None) -> dict[str, Any]:
    bad = _check(data_root, serial)
    if bad:
        return {"uploaded": False, "reason": bad}
    return ds.after_exit(unit_for(data_root, serial), rom_id, romm_api, logger)


def sync_core_card(
    data_root: str, serial: str, core: tuple[str, str | None] | None, logger: Any = None
) -> dict[str, Any]:
    """Make the game's saves the same in the folder card and in the RetroArch core's card image.

    Never raises for a card that cannot be read or is full: that is logged and both stay as they were.
    """
    image = core[1] if core else None
    bad = "no_card_path" if not image else _check(data_root, serial)
    if bad or not image:
        r: dict[str, Any] = {"direction": None, "reason": bad}
    else:
        try:
            r = fork_ps2_card.reconcile(card_path(data_root), image, serial, data_root)
        except (fork_ps2_card.CardError, OSError) as e:
            r = {"direction": None, "reason": f"{type(e).__name__}: {e}"}
    if logger:
        (logger.info if r["direction"] else logger.warning)(f"PS2 card image for {serial} ({image}): {r}")
    return r


def _left_behind(card: str) -> str | None:
    """The image :func:`ensure_folder_card` made ``card`` beside, when ``card`` has such a name."""
    m = re.fullmatch(r"(.+)-folder\d*(\.[^.]*)", os.path.basename(card))
    return os.path.join(os.path.dirname(card), m.group(1) + m.group(2)) if m else None


def adopt_file_card(data_root: str, serial: str, logger: Any = None) -> None:
    old = _left_behind(card_path(data_root))
    if not old or _check(data_root, serial):
        return
    try:
        r = fork_ps2_card.adopt_file_card(card_path(data_root), old, serial, data_root)
    except (fork_ps2_card.CardError, OSError) as e:
        r = {"adopted": 0, "reason": f"{type(e).__name__}: {e}"}
    if r and logger:
        logger.info(f"PS2 saves of {serial} from the previous card {old}: {r}")
