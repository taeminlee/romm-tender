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

msu38: when the answer also says ``"pc98_mailbox": true`` (the server's PC-98 recall sets
carry RetroArch conditions), two more lines are managed the same way, so RetroArch can
show its own achievement popups for PC-98 games:

- ``network_cmd_enable = "true"``: Tender tells RetroArch about a PC-98 unlock with a
  ``WRITE_CORE_RAM`` network command (``fork_pc98_live``).
- ``video_font_path``: RetroArch's default font has no Hangul, so the Korean titles in the
  popups came out as boxes. The server's font (``"font": {"url", "sha256", "name"}``) is
  saved under RetroArch's config folder and used only when the line is empty (a font the
  player chose is kept).

Each value found before is kept in the same state file and comes back when RomM RA is
turned off, again only when the line still holds what Tender wrote.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import TYPE_CHECKING, Any

import fork_game_config
import fork_ra_offline

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "cheevos_custom_host"
_HOST = re.compile(r'^https?://[^\s"]{3,200}$')
_LINE = re.compile(r"^\s*" + KEY + r"\s*=")
_FONT_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}\.ttf$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_CMD_PORT = 55355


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


def _line_re(key: str) -> re.Pattern[str]:
    return _LINE if key == KEY else re.compile(r"^\s*" + re.escape(key) + r"\s*=")


def read_key(path: str, key: str) -> str | None:
    """The current value of *key*, or None when the line is missing."""
    line_re = _line_re(key)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line_re.match(line):
                    return line.partition("=")[2].strip().strip('"')
    except OSError:
        pass
    return None


def read_host(path: str) -> str | None:
    """The current value, or None when the line is missing (RetroArch then uses retroachievements.org)."""
    return read_key(path, KEY)


def write_host(path: str, value: str | None) -> None:
    """Set (or with None remove) the one line, keeping every other line as it was."""
    write_key(path, KEY, value)


def write_key(path: str, key: str, value: str | None) -> None:
    """Set (or with None remove) the line for *key*, keeping every other line as it was."""
    line_re = _line_re(key)
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.readlines()
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        lines, mode = [], 0o644
    new = f'{key} = "{value}"\n' if value is not None else None
    out, done = [], False
    for line in lines:
        if line_re.match(line):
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


def command_port(user_home: str) -> int:
    """The UDP port of RetroArch's network commands (``network_cmd_port``)."""
    try:
        port = int(read_key(cfg_path(user_home), "network_cmd_port") or DEFAULT_CMD_PORT)
    except ValueError:
        return DEFAULT_CMD_PORT
    return port if 0 < port < 65536 else DEFAULT_CMD_PORT


def font_path(user_home: str, name: str) -> str:
    return os.path.join(fork_game_config.retroarch_dir(user_home), "fonts", "romm-tender-" + name)


def ensure_font(user_home: str, info: Any, download: Callable[[str, str], Any] | None) -> str | None:
    """The server's notification font on this Deck (downloaded once, checked by sha256), or None."""
    if not isinstance(info, dict) or download is None:
        return None
    url, sha, name = info.get("url"), str(info.get("sha256") or ""), str(info.get("name") or "")
    if not (isinstance(url, str) and url.startswith("/hb/") and _SHA.match(sha) and _FONT_NAME.match(name)):
        return None
    dest = font_path(user_home, name)

    def digest(p: str) -> str:
        with open(p, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    try:
        if os.path.isfile(dest) and digest(dest) == sha:
            return dest
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".tender-tmp"
        download(url, tmp)
        if digest(tmp) != sha:
            os.remove(tmp)
            return None
        os.replace(tmp, dest)
        return dest
    except Exception:  # no font: popups still work, Hangul just shows as boxes
        return None


def _wanted_extras(
    user_home: str, answer: dict[str, Any], download: Callable[[str, str], Any] | None
) -> dict[str, str]:
    if not answer.get("enabled") or not answer.get("pc98_mailbox"):
        return {}
    want = {"network_cmd_enable": "true"}
    font = ensure_font(user_home, answer.get("font"), download)
    if font:
        want["video_font_path"] = font
    return want


def _sync_extras(path: str, st: dict[str, Any], want: dict[str, str]) -> list[str]:
    """Apply *want* to retroarch.cfg, undoing Tender's own earlier values that are no longer wanted."""
    saved = st.get("extra")
    extra: dict[str, Any] = dict(saved) if isinstance(saved, dict) else {}
    changed: list[str] = []
    for key, value in want.items():
        cur = read_key(path, key)
        old = extra.get(key)
        ours = isinstance(old, dict) and old.get("applied") == cur
        if cur == value:
            continue
        if key == "video_font_path" and cur and not ours:  # a font the player chose
            continue
        previous = old.get("previous") if ours and isinstance(old, dict) else cur
        extra[key] = {"previous": previous, "applied": value}
        write_key(path, key, value)
        changed.append(key)
    for key in [k for k in extra if k not in want]:
        rec = extra.pop(key)
        if isinstance(rec, dict) and rec.get("applied") is not None and read_key(path, key) == rec["applied"]:
            write_key(path, key, rec.get("previous"))
            changed.append(key)
    if extra:
        st["extra"] = extra
    else:
        st.pop("extra", None)
    return changed


def sync(user_home: str, fetch: Callable[[], Any], download: Callable[[str, str], Any] | None = None, *, offline: bool = False) -> dict[str, Any]:
    """Apply the server's RomM RA setting to retroarch.cfg; never raises on a bad answer.
    ``download(url_path, dest)`` saves a file from the RomM server (the notification font)."""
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
    if offline and answer.get("enabled"):
        try:
            upstream = host
            host = fork_ra_offline.start(user_home, upstream)
            st["offline_upstream"] = upstream
        except (OSError, ValueError):
            # An occupied loopback port must never prevent online play.
            host = answer.get("host")
    elif offline:
        fork_ra_offline.stop()
        st.pop("offline_upstream", None)
    had_state = bool(st)
    extras = _sync_extras(path, st, _wanted_extras(user_home, answer, download))
    res: dict[str, Any]
    if answer.get("enabled"):
        if current == host:
            res = {"reason": "ok", "changed": False}
        else:
            if st.get("applied") != current:  # remember what was there before Tender's first change
                st["previous"] = current
            st["applied"] = host
            write_host(path, host)
            res = {"reason": "ok", "changed": True, "host": host}
    elif st.get("applied") and current == st["applied"]:  # disabled: undo only our own change
        write_host(path, st.get("previous"))
        st.pop("applied", None)
        st.pop("previous", None)
        res = {"reason": "restored", "changed": True}
    else:
        st.pop("applied", None)
        st.pop("previous", None)
        res = {"reason": "disabled", "changed": False}
    if extras:
        res["changed"] = True
        res["extras"] = extras
    if res["changed"] or (had_state and not st) or st.get("offline_upstream"):
        _save_state(user_home, st)
    return res


def start_cached_proxy(user_home: str) -> bool:
    state = _load_state(user_home)
    upstream = state.get("offline_upstream")
    if not isinstance(upstream, str) or not _HOST.match(upstream):
        return False
    if read_host(cfg_path(user_home)) != fork_ra_offline.LOCAL_HOST:
        return False
    try:
        fork_ra_offline.start(user_home, upstream)
        return True
    except (OSError, ValueError):
        return False
