"""Fork addition (msu32): upload a PC-98 game's RetroArch save states to RomM after the game exits.

PC-98 saves travel as disk-image block changes (``fork_pc98_saves``), which only hold what the game
wrote to its own disk. A RetroArch save state holds the exact moment instead, so a crash can be
reproduced on the server. After a PC-98 game exits, every state of that game that is new or changed
since the last upload goes to RomM's ``/api/states``: a new entry, or the same-named entry updated
in place. Upload only: states are never downloaded or deleted here.

States are found under ``~/retrodeck/states`` (any depth), named like the launched file:
``<stem>.state``, ``<stem>.state1``…, ``<stem>.state.auto``. A ``.png`` thumbnail beside a state goes
along as its screenshot.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from typing import Any

EMULATOR = "np2kai"
MAX_BYTES = 64 * 1024 * 1024


def _seen_path(user_home: str) -> str:
    return os.path.join(user_home, ".config", "romm-tender", "uploaded-states.json")


def _load_seen(user_home: str) -> dict[str, Any]:
    try:
        with open(_seen_path(user_home), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_seen(user_home: str, seen: dict[str, Any]) -> None:
    p = _seen_path(user_home)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(seen, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def launch_stem(file_path: str, rom_dir: str | None) -> str | None:
    """The name RetroArch gives the states: the launched file's stem (a folder game launches its .cmd)."""
    target = rom_dir or file_path
    if target and os.path.isdir(target):
        cmds = sorted(f for f in os.listdir(target) if f.lower().endswith(".cmd"))
        if cmds:
            return os.path.splitext(cmds[0])[0]
        return os.path.basename(target.rstrip("/"))
    if not file_path:
        return None
    return os.path.splitext(os.path.basename(file_path))[0]


def find_states(user_home: str, stem: str) -> list[str]:
    root = os.path.join(user_home, "retrodeck", "states")
    pat = re.compile(re.escape(stem) + r"\.state(\d+|\.auto)?$")
    out = []
    for d, _dirs, files in os.walk(root):
        out.extend(os.path.join(d, f) for f in files if pat.match(f))
    return sorted(out)


def _multipart(client: Any, path: str, method: str, parts: list[tuple[str, str]]) -> Any:
    """``client.upload_multipart`` names its one field ``saveFile``; states need ``stateFile`` (+ screenshot)."""
    import urllib.request
    import uuid

    boundary = uuid.uuid4().hex
    body = b""
    for field, fp in parts:
        name = os.path.basename(fp).replace("\r", "").replace("\n", "").replace("\0", "").replace('"', '\\"')
        with open(fp, "rb") as f:
            data = f.read()
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{field}"; filename="{name}"\r\n'.encode()
        body += b"Content-Type: application/octet-stream\r\n\r\n" + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    url = client._settings["romm_url"].rstrip("/") + path
    req = urllib.request.Request(url, data=body, method=method)
    client._apply_default_headers(req)
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    try:
        with client._urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except Exception as exc:
        raise client.translate_http_error(exc, url, method) from exc


def after_exit(user_home: str, rom_id: int, file_path: str, rom_dir: str | None, client: Any, logger: Any) -> dict:
    stem = launch_stem(file_path, rom_dir)
    if not stem:
        return {"uploaded": 0, "reason": "no_stem"}
    states = find_states(user_home, stem)
    if not states:
        return {"uploaded": 0, "reason": "no_states"}
    seen = _load_seen(user_home)
    mine = seen.setdefault(str(rom_id), {})
    todo = []
    for p in states:
        st = os.stat(p)
        sig = [int(st.st_mtime), st.st_size]
        if mine.get(p) != sig and st.st_size <= MAX_BYTES:
            todo.append((p, sig))
    if not todo:
        return {"uploaded": 0, "reason": "unchanged"}
    listed = client.request(f"/api/states?rom_id={int(rom_id)}")
    existing = {s.get("file_name"): s.get("id") for s in listed} if isinstance(listed, list) else {}
    done = 0
    for p, sig in todo:
        parts = [("stateFile", p)]
        png = p + ".png"
        if os.path.isfile(png):
            parts.append(("screenshotFile", png))
        sid = existing.get(os.path.basename(p))
        try:
            if sid:
                _multipart(client, f"/api/states/{int(sid)}", "PUT", parts)
            else:
                q = urllib.parse.urlencode({"rom_id": int(rom_id), "emulator": EMULATOR})
                _multipart(client, f"/api/states?{q}", "POST", parts)
        except Exception as e:  # one failed state must not stop the others
            logger.warning(f"State upload failed for {os.path.basename(p)}: {e}")
            continue
        mine[p] = sig
        done += 1
    _save_seen(user_home, seen)
    return {"uploaded": done, "of": len(todo)}
