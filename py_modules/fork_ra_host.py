"""Fork addition (0.33.2-msu35): point RetroArch's RetroAchievements server at RomM RA.

The RomM server's add-on (custom/hb/hb_ra.py) speaks RetroAchievements' dorequest.php.
Requests for official hashes go on to retroachievements.org unchanged; hashes the server
maps (Korean-patched ROMs) get the original game's set and are recorded on the RomM
server only. Before a game starts, Tender asks ``GET /hb/deck/ra-config`` and gets::

    {"ok": true, "enabled": true, "host": "https://romm.example/hb/ra"}

When enabled, ``cheevos_custom_host`` in RetroDECK's retroarch.cfg becomes that host; the
value found there before is kept in ``~/.config/romm-tender/ra-host.json``. When the
server says disabled, the old value comes back, but only if the setting is still the
one Tender wrote (a value the player set by hand is left alone). A server without the
add-on, an unreachable server or a bad answer leaves everything as it was. Only that one
line of retroarch.cfg is touched.
"""

from __future__ import annotations

import json
import os
import re
from typing import TYPE_CHECKING, Any

import fork_game_config

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "cheevos_custom_host"
_HOST = re.compile(r'^https?://[^\s"]{3,200}$')
_LINE = re.compile(r"^\s*" + KEY + r"\s*=")


def cfg_path(user_home: str) -> str:
    return os.path.join(fork_game_config.retroarch_dir(user_home), "retroarch.cfg")


def _state_path(user_home: str) -> str:
    return os.path.join(user_home, ".config", "romm-tender", "ra-host.json")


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


def read_host(path: str) -> str | None:
    """The current value, or None when the line is missing (RetroArch then uses retroachievements.org)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if _LINE.match(line):
                    return line.partition("=")[2].strip().strip('"')
    except OSError:
        pass
    return None


def write_host(path: str, value: str | None) -> None:
    """Set (or with None remove) the one line, keeping every other line as it was."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.readlines()
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        lines, mode = [], 0o644
    new = f'{KEY} = "{value}"\n' if value is not None else None
    out, done = [], False
    for line in lines:
        if _LINE.match(line):
            if new is not None and not done:
                out.append(new)
            done = True
            continue
        out.append(line)
    if new is not None and not done:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(new)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tender-tmp"
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.writelines(out)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def sync(user_home: str, fetch: Callable[[], Any]) -> dict[str, Any]:
    """Apply the server's RomM RA setting to retroarch.cfg; never raises on a bad answer."""
    try:
        answer = fetch()
    except Exception as e:  # unreachable server: leave everything as it was
        return {"reason": f"fetch_failed: {e}"}
    if not isinstance(answer, dict) or "enabled" not in answer:
        return {"reason": "no_addon"}
    path = cfg_path(user_home)
    if not os.path.isfile(path):
        return {"reason": "no_retroarch_cfg"}
    st = _load_state(user_home)
    current = read_host(path)
    host = answer.get("host")
    if answer.get("enabled") and not (isinstance(host, str) and _HOST.match(host)):
        return {"reason": "bad_host"}
    if answer.get("enabled"):
        if current == host:
            return {"reason": "ok", "changed": False}
        if st.get("applied") != current:  # remember what was there before Tender's first change
            st["previous"] = current
        st["applied"] = host
        write_host(path, host)
        _save_state(user_home, st)
        return {"reason": "ok", "changed": True, "host": host}
    # disabled: undo only our own change
    if st.get("applied") and current == st["applied"]:
        write_host(path, st.get("previous"))
        _save_state(user_home, {})
        return {"reason": "restored", "changed": True}
    if st:
        _save_state(user_home, {})
    return {"reason": "disabled", "changed": False}
