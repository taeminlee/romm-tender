"""Fork addition (0.33.1-msu17): gather a diagnostic bundle and send it to the RomM server.

Debugging the Switch setup on a Deck meant photographing a terminal. This
collects the same facts as plain text and POSTs them to ``/hb/deck/diag`` on
the configured RomM server, where the add-on beside RomM (``romm-hb``) keeps the
last few after checking the request's RomM token. A server without that add-on
answers 404, which is reported as such.

Read-only on the Deck: it only reads files and ``/proc``. What it reads is the
user's own setup (paths, settings, emulator logs); it holds no RomM token or
password, and the text goes only to the user's own server.
"""

from __future__ import annotations

import glob
import json
import os
import platform
import time
from typing import Any

MAX_BYTES = 850_000
_LOG_LINES = 400
_PROC_WORDS = ("ryujinx", "retrodeck", "es-de", "lsfg", "reaper")


def _read(path: str, limit: int = 200_000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError as e:
        return f"<{e.__class__.__name__}: {e.strerror or e}>"


def _tail(path: str, lines: int, skip: tuple[str, ...] = ()) -> str:
    text = _read(path, 8_000_000)
    rows = [r for r in text.splitlines() if not any(s in r for s in skip)]
    return "\n".join(rows[-lines:])


def _head(path: str, lines: int) -> str:
    return "\n".join(_read(path, 2_000_000).splitlines()[:lines])


_NOTABLE = (
    "Loader",
    "Patch",
    "Update",
    "update",
    "LayeredFS",
    "Firmware",
    "firmware",
    "Critical",
    "<Error>",
    "<Warning>",
)


def _notable(path: str, limit: int = 200) -> str:
    """Lines worth reading from a log that floods (repeats collapsed): loaders, patches, warnings, errors."""
    out: list[str] = []
    seen: dict[str, int] = {}
    for line in _read(path, 8_000_000).splitlines():
        if not any(k in line for k in _NOTABLE):
            continue
        key = line.split("]", 1)[-1]
        seen[key] = seen.get(key, 0) + 1
        if seen[key] == 1:
            out.append(line)
    rows = [f"{r}  (x{seen[r.split(']', 1)[-1]]})" if seen[r.split("]", 1)[-1]] > 1 else r for r in out]
    return "\n".join(rows[:limit])


def _newest(pattern: str, count: int) -> list[str]:
    files = [p for p in glob.glob(pattern) if os.path.isfile(p)]
    return sorted(files, key=os.path.getmtime, reverse=True)[:count]


def _processes() -> str:
    out = []
    for pid in sorted((p for p in os.listdir("/proc") if p.isdigit()), key=int):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        except OSError:
            continue
        if cmd and any(w in cmd.lower() for w in _PROC_WORDS):
            out.append(f"{pid} {cmd[:240]}")
    return "\n".join(out) or "(none)"


def _ini_section(path: str, name: str) -> str:
    out, inside = [], False
    for line in _read(path).splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            inside = s[1:-1] == name
        elif inside:
            out.append(line)
    return "\n".join(out)


def _listing(data: str) -> str:
    keys = os.path.join(data, "keys")
    reg = os.path.join(data, "nand", "system", "Contents", "registered")
    load = os.path.join(data, "load")
    rows = [
        "keys: " + (" ".join(sorted(os.listdir(keys))) if os.path.isdir(keys) else "(none)"),
        "firmware ncas: " + (str(len(os.listdir(reg))) if os.path.isdir(reg) else "(none)"),
    ]
    if os.path.isdir(load):
        rows.extend(
            f"load/{t}: {' '.join(sorted(os.listdir(os.path.join(load, t))))}" for t in sorted(os.listdir(load))
        )
    return "\n".join(rows)


def _ryubing_config(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        return f"<{e}>"
    keys = (
        "version",
        "docked_mode",
        "enable_ptc",
        "enable_vsync",
        "vsync_mode",
        "graphics_backend",
        "res_scale",
        "audio_backend",
        "enable_mouse",
        "start_fullscreen",
        "check_updates_on_start",
        "game_dirs",
    )
    lines = [f"{k}: {cfg.get(k)!r}" for k in keys if k in cfg]
    fields = ("player_index", "backend", "id", "name", "controller_type")
    lines.extend("input: " + " ".join(str(i.get(f)) for f in fields) for i in cfg.get("input_config") or [])
    return "\n".join(lines)


def plugin_version(plugin_dir: str) -> str:
    try:
        with open(os.path.join(plugin_dir, "plugin.json"), encoding="utf-8") as f:
            return str(json.load(f).get("version", "?"))
    except (OSError, ValueError):
        return "?"


def collect(user_home: str, plugin_version: str, roms_path: str) -> str:
    """The bundle as text, newest and most useful parts first, capped at ``MAX_BYTES``."""
    rd = os.path.join(user_home, ".var", "app", "net.retrodeck.retrodeck")
    comp = os.path.join(rd, "data", "retrodeck", "external_components", "ryubing")
    ryu = os.path.join(rd, "config", "Ryujinx")
    parts: list[tuple[str, str]] = [
        ("system", f"tender {plugin_version}\nkernel {platform.release()}\ntime {time.strftime('%Y-%m-%d %H:%M:%S')}"),
        ("processes", _processes()),
        ("memory", "\n".join(_read("/proc/meminfo").splitlines()[:6])),
        ("lsfg-systems", _read(os.path.join(user_home, ".config", "romm-tender", "lsfg-systems"))),
        ("~/lsfg", "\n".join(_read(os.path.join(user_home, "lsfg")).splitlines()[:40])),
        (
            "eden component",
            _read(os.path.join(rd, "data", "retrodeck", "external_components", "eden", "component_version")).strip(),
        ),
        ("eden launcher (ryubing slot)", _read(os.path.join(comp, "component_launcher.sh"))),
        ("eden qt-config [Paths]", _ini_section(os.path.join(rd, "config", "eden", "qt-config.ini"), "Paths")),
        ("eden log (start)", _head(os.path.join(rd, "data", "eden", "log", "eden_log.txt"), 250)),
        ("eden log (notable)", _notable(os.path.join(rd, "data", "eden", "log", "eden_log.txt"))),
        ("eden log (end)", _tail(os.path.join(rd, "data", "eden", "log", "eden_log.txt"), 40)),
        ("eden keys/firmware", _listing(os.path.join(rd, "data", "eden"))),
        ("ryubing component", _read(os.path.join(comp, "component_version")).strip()),
        ("ryubing config", _ryubing_config(os.path.join(ryu, "Config.json"))),
        ("ryubing last-launch.log", _tail(os.path.join(comp, "last-launch.log"), 60)),
        ("ryubing last-launch.out", _tail(os.path.join(comp, "last-launch.out"), 200, ("LogValueChange",))),
    ]
    logs = [
        *(
            (f"ryubing log {os.path.basename(p)}", p, _LOG_LINES)
            for p in _newest(os.path.join(ryu, "Logs", "*.log"), 2)
        ),
        *(
            (f"retrodeck {os.path.basename(p)}", p, 150)
            for p in _newest(os.path.join(user_home, "retrodeck", "logs", "*.log"), 1)
        ),
        *(
            (f"tender {os.path.basename(p)}", p, 150)
            for p in _newest(os.path.join(user_home, "homebrew", "logs", "romm-tender", "*.log"), 1)
        ),
    ]
    parts.extend((name, _tail(path, n, ("LogValueChange",))) for name, path, n in logs)
    if roms_path:
        parts.append(
            (
                "roms/switch",
                "\n".join(sorted(os.listdir(os.path.join(roms_path, "switch"))))
                if os.path.isdir(os.path.join(roms_path, "switch"))
                else "(none)",
            )
        )
    text = "".join(f"===== {name} =====\n{body.rstrip()}\n\n" for name, body in parts)
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES:
        text = data[:MAX_BYTES].decode("utf-8", "ignore") + "\n<cut>\n"
    return text


def send(user_home: str, plugin_version: str, roms_path: str, post_json: Any, label: str = "deck") -> dict[str, Any]:
    """Collect and POST the bundle with Tender's RomM client; ``{success, saved}`` or the failure shape."""
    text = collect(user_home, plugin_version, roms_path)
    try:
        r = post_json("/hb/deck/diag", {"label": label, "text": text})
    except Exception as e:
        msg = str(e)
        if "404" in msg:
            msg = "이 RomM 서버는 진단 로그를 받지 않습니다 (romm-hb 없음)."
        return {"success": False, "reason": "send_failed", "message": f"보내지 못했습니다: {msg}"}
    if not isinstance(r, dict) or not r.get("ok"):
        return {"success": False, "reason": "rejected", "message": f"서버가 거절했습니다: {r}"}
    return {"success": True, "saved": str(r.get("saved", "")), "bytes": len(text.encode("utf-8"))}
