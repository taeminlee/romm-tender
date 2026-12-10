"""Fork addition (0.33.1-msu28): per-game emulator settings kept on the RomM server.

Some games need their own RetroArch settings (a PC-98 shooter wants the D-pad on the
numeric keypad, not the cursor keys the PC-98 setup gives adventure games). Those
settings live on the server, one JSON per game, so a new game needs no Tender
release. Before a game starts, Tender asks the server-side add-on
``GET /hb/deck/game-config?name=<launch file name without extension>`` and gets::

    {"config": {"retroarch": {"core": "Neko Project II kai",
                              "options": {"np2kai_joymode": "Keypad", ...},
                              "remap": {}}}}

or ``{"config": null``}. ``core`` is the RetroArch core name; ``options`` and
``remap`` become RetroArch's game-specific files, named like the content as
RetroArch looks them up:

- ``config/<core>/<name>.opt``: RetroArch reads it *instead of* the shared options,
  so it holds the shared values for the same options (same prefix, e.g. ``np2kai_``)
  with the game's on top.
- ``config/remaps/<core>/<name>.rmp`` when ``remap`` is given (``{}`` = the plain
  RetroPad, replacing a core-wide remap for this game).

A file is written when it is missing, or when the server's settings changed since
Tender last wrote them (``~/.config/romm-tender/game-configs.json``); settings the
player changed in RetroArch are otherwise kept. A server without the add-on, an
unreachable server or a bad answer leaves everything as it was.

msu29: PC-98 Korean patches each expect their own ``font.bmp`` (the kanji ROM the
patch draws Hangul from). For a PC-98 game Tender asks with ``&system=pc98`` and the
answer may carry ``{"pc98_font": {"sha256": ...}}``. Tender then makes
``~/retrodeck/bios/np2kai/font.bmp`` that font, fetching it once from
``GET /hb/deck/pc98-font?sha=<sha256>`` (base64) into
``~/.config/romm-tender/pc98-fonts/<sha256>.bmp``. The font.bmp found there the first
time is kept as ``original.bmp`` in that folder.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

_KEY = re.compile(r"^[A-Za-z0-9_]{1,80}$")
_VALUE = re.compile(r'^[^"\r\n]{0,200}$')
_NAME_BAD = re.compile(r"[/\\\x00]|^\.")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_FONT_MAX = 4 << 20


def retroarch_dir(user_home: str) -> str:
    return os.path.join(user_home, ".var", "app", "net.retrodeck.retrodeck", "config", "retroarch")


def _state_path(user_home: str) -> str:
    return os.path.join(user_home, ".config", "romm-tender", "game-configs.json")


def _load_state(user_home: str) -> dict[str, str]:
    try:
        with open(_state_path(user_home), encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(user_home: str, st: dict[str, str]) -> None:
    p = _state_path(user_home)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def _clean(values: Any) -> dict[str, str]:
    if not isinstance(values, dict):
        raise ValueError("not a mapping")
    out = {}
    for k, v in values.items():
        v = str(v)
        if not _KEY.match(str(k)) or not _VALUE.match(v):
            raise ValueError(f"bad setting {k!r}")
        out[str(k)] = v
    return out


def _read_cfg(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                key, sep, value = line.partition("=")
                if sep:
                    out[key.strip()] = value.strip().strip('"')
    except OSError:
        pass
    return out


def _write_cfg(path: str, values: dict[str, str]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tender-tmp", "w", encoding="utf-8") as f:
        f.write("".join(f'{k} = "{v}"\n' for k, v in values.items()))
    os.replace(path + ".tender-tmp", path)


def _sha256_file(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def np2kai_bios_dir(user_home: str) -> str:
    return os.path.join(user_home, "retrodeck", "bios", "np2kai")


def apply_pc98_font(user_home: str, font: Any, fetch_font: Callable[[str], Any] | None) -> dict[str, Any]:
    """Make np2kai's font.bmp the server's font for this game (see module doc)."""
    if not isinstance(font, dict) or not _SHA.match(str(font.get("sha256", ""))):
        return {"font": "none"}
    sha = str(font["sha256"])
    bios = np2kai_bios_dir(user_home)
    if not os.path.isdir(bios):
        return {"font": "no_bios_dir"}
    target = os.path.join(bios, "font.bmp")
    if _sha256_file(target) == sha:
        return {"font": "same"}
    cache_dir = os.path.join(user_home, ".config", "romm-tender", "pc98-fonts")
    os.makedirs(cache_dir, exist_ok=True)
    original = os.path.join(cache_dir, "original.bmp")
    if os.path.exists(target) and not os.path.exists(original):
        with open(target, "rb") as src, open(original + ".tmp", "wb") as dst:
            dst.write(src.read())
        os.replace(original + ".tmp", original)
    cached = os.path.join(cache_dir, sha + ".bmp")
    if _sha256_file(cached) != sha:
        if fetch_font is None:
            return {"font": "no_fetch"}
        answer = fetch_font(sha)
        data = base64.b64decode(answer.get("data", "")) if isinstance(answer, dict) else b""
        if not data or len(data) > _FONT_MAX or hashlib.sha256(data).hexdigest() != sha:
            return {"font": "bad_font"}
        with open(cached + ".tmp", "wb") as f:
            f.write(data)
        os.replace(cached + ".tmp", cached)
    with open(cached, "rb") as src, open(target + ".tender-tmp", "wb") as dst:
        dst.write(src.read())
    os.replace(target + ".tender-tmp", target)
    return {"font": "written", "path": target}


def apply(user_home: str, name: str, config: Any) -> dict[str, Any]:
    """Write the game's RetroArch files from the server's *config* (see module doc)."""
    if not isinstance(config, dict) or not isinstance(config.get("retroarch"), dict):
        return {"written": [], "reason": "no_config"}
    if not name or _NAME_BAD.search(name):
        return {"written": [], "reason": "bad_name"}
    ra_cfg = config["retroarch"]
    core = str(ra_cfg.get("core", ""))
    if not core or _NAME_BAD.search(core) or len(core) > 80:
        return {"written": [], "reason": "bad_core"}
    options = _clean(ra_cfg.get("options") or {})
    remap = _clean(ra_cfg["remap"]) if ra_cfg.get("remap") is not None else None
    ra = retroarch_dir(user_home)
    if not os.path.isdir(ra):
        return {"written": [], "reason": "no_retroarch"}
    digest = hashlib.sha256(json.dumps(ra_cfg, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    st = _load_state(user_home)
    changed = st.get(name) != digest
    opt = os.path.join(ra, "config", core, f"{name}.opt")
    rmp = os.path.join(ra, "config", "remaps", core, f"{name}.rmp")
    written = []
    if options and (changed or not os.path.exists(opt)):
        prefixes = {k.split("_", 1)[0] + "_" for k in options}
        shared = {
            k: v
            for k, v in _read_cfg(os.path.join(ra, "retroarch-core-options.cfg")).items()
            if any(k.startswith(p) for p in prefixes)
        }
        _write_cfg(opt, {**shared, **options})
        written.append(opt)
    if remap is not None and (changed or not os.path.exists(rmp)):
        _write_cfg(rmp, {"input_libretro_device_p1": "1", "input_remap_port_p1": "0", **remap})
        written.append(rmp)
    if changed:
        st[name] = digest
        _save_state(user_home, st)
    return {"written": written, "reason": "ok"}


def sync(
    user_home: str,
    launch_file: str,
    fetch: Callable[[str], Any],
    fetch_font: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Ask the server for *launch_file*'s settings and apply them; never raises."""
    name = os.path.splitext(os.path.basename(launch_file or ""))[0]
    if not name:
        return {"written": [], "reason": "no_file"}
    try:
        answer = fetch(name)
    except Exception as e:  # no add-on (404), offline, timeout: keep what is there
        return {"written": [], "reason": f"fetch_failed: {type(e).__name__}"}
    if not isinstance(answer, dict):
        return {"written": [], "reason": "bad_answer"}
    config = answer.get("config")
    try:
        result = apply(user_home, name, config)
    except (OSError, ValueError) as e:
        result = {"written": [], "reason": f"apply_failed: {e}"}
    if isinstance(config, dict) and "pc98_font" in config:
        try:
            result.update(apply_pc98_font(user_home, config["pc98_font"], fetch_font))
        except Exception as e:  # a font problem must not block the game
            result["font"] = f"failed: {type(e).__name__}"
    return result
