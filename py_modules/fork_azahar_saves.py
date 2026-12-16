"""Fork addition (0.33.1-msu33): Azahar (3DS) saves with RomM, one zip per game, emulator ``azahar``.

Same format on the Steam Deck (RetroDECK's Azahar) and on a Mac (HB Play). Engine:
``fork_dirsaves``.

A 3DS game's save is the folder
``<sdmc>/Nintendo 3DS/<32 zeros>/<32 zeros>/title/<high8>/<low8>/data/``
(Azahar ``archive_source_sd_savedata.cpp``; the two ids are all zeros in Azahar), keyed by the
program id read from the ROM header (``fork_disc_id.n3ds_title_id``). It is zipped as
``title/<high>/<low>/data/…`` and named ``<title id>-azahar.zip``. The SD folder is read the way
Azahar reads it: ``qt-config.ini`` ``[Data%20Storage]`` ``use_custom_storage`` /
``sdmc_directory`` (RetroDECK sets both), else ``<user dir>/sdmc``. Extra data (``extdata``)
is not carried.

State and backups live in Azahar's user folder.

Since 0.33.2-msu34 the same save also comes from Azahar's RetroArch core (``azahar_libretro``,
the same on the Deck and the Mac). With its default "Save Data Location" (``LibRetro Default``)
the core makes ``<RetroArch save directory>/Azahar/`` its user folder
(``src/citra_libretro/core_settings.cpp`` ``ParseStorageOptions``: ``GetSaveDir() + "Azahar/"``
then ``FileUtil::SetUserPath``), so its SD card is ``<save dir>/Azahar/sdmc`` with the same tree
below (``common/file_util.cpp`` ``SetUserPath``). The save directory is the one RetroArch hands
the core (``RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY``), i.e. after RetroArch's sort-by-content /
sort-by-core subfolders. Pass ``sdmc=`` (see :func:`libretro_user_dir`) to use it: the zip, its
name and the emulator key stay ``azahar``, so the standalone app, the Deck's core and the Mac's
core all read each other's saves.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

import fork_dirsaves as ds
import fork_disc_id

EMULATOR = "azahar"
_ZERO = "0" * 32
LIBRETRO_CORE = "azahar_libretro"
LIBRETRO_DIR = "Azahar"  # the core's library_name; its user folder under the RetroArch save dir


def libretro_user_dir(retroarch_save_dir: str) -> str:
    """The core's user folder for a game whose RetroArch save directory is ``retroarch_save_dir``."""
    return os.path.join(retroarch_save_dir, LIBRETRO_DIR)


def libretro_sdmc(retroarch_save_dir: str) -> str:
    return os.path.join(libretro_user_dir(retroarch_save_dir), "sdmc")


def game_key(rom_path: str) -> str | None:
    return fork_disc_id.n3ds_title_id(rom_path)


def sdmc_dir(user_dir: str, config_path: str | None = None) -> str:
    cfg = ds.read_ini(config_path or os.path.join(user_dir, "config", "qt-config.ini"))
    sec = cfg.get("Data%20Storage", {})
    custom = sec.get("use_custom_storage", "false").lower() == "true"
    path = sec.get("sdmc_directory", "")
    if custom and path and sec.get("sdmc_directory\\default", "false").lower() != "true":
        return path.rstrip("/") or path
    return os.path.join(user_dir, "sdmc")


def unit_for(user_dir: str, tid: str, config_path: str | None = None, sdmc: str | None = None) -> ds.Unit:
    """``sdmc`` given: that SD folder (the RetroArch core's); else the one Azahar's config names."""
    tid = tid.lower()
    hi, lo = tid[:8], tid[8:]
    prefix = "title/%s/%s/data" % (hi, lo)
    data = os.path.join(sdmc or sdmc_dir(user_dir, config_path), "Nintendo 3DS", _ZERO, _ZERO, "title", hi, lo, "data")

    def files() -> dict[str, str]:
        return ds.walk_files(data, prefix)

    def accept(rel: str) -> bool:
        return rel.startswith(prefix + "/")

    def target(rel: str) -> str:
        return os.path.join(data, *rel[len(prefix) + 1 :].split("/"))

    def clear() -> None:
        shutil.rmtree(data, ignore_errors=True)

    return ds.Unit(EMULATOR, tid, user_dir, files, accept, target, clear)


def _check(tid: str) -> str | None:
    if len(tid) != 16 or any(c not in "0123456789abcdef" for c in tid.lower()):
        return "bad_title_id"
    return None


def before_launch(user_dir: str, tid: str, rom_id: int, romm_api: Any, logger: Any = None,
                  config_path: str | None = None, sdmc: str | None = None) -> dict[str, Any]:
    bad = _check(tid)
    if bad:
        return {"downloaded": False, "reason": bad}
    return ds.before_launch(unit_for(user_dir, tid, config_path, sdmc), rom_id, romm_api, logger)


def after_exit(user_dir: str, tid: str, rom_id: int, romm_api: Any, logger: Any = None,
               config_path: str | None = None, sdmc: str | None = None) -> dict[str, Any]:
    bad = _check(tid)
    if bad:
        return {"uploaded": False, "reason": bad}
    return ds.after_exit(unit_for(user_dir, tid, config_path, sdmc), rom_id, romm_api, logger)
