"""Fork addition (0.33.1-msu23): sync Eden's Switch saves with RomM, one zip per game.

Tender's save sync has no card for any Switch emulator, so a Switch game ends
with ``save_shape_unsupported``. For Eden set up by ``fork_eden`` this carries
the game's save folders itself, around Tender's own pre-launch and post-exit
sync:

- Eden keeps an account save at
  ``<data>/eden/nand/user/save/0000000000000000/<user>/<TITLEID>/``
  (``savedata_factory.cpp``: ``save/{:016X}/{:016X}{:016X}/{:016X}``), ``<user>``
  being the profile's 128-bit id, all zeros for a device save.
- **After the game** the title's folders (every ``<user>``) are zipped as
  ``<user>/<TITLEID>/…`` and uploaded as a new RomM save version of that ROM,
  emulator ``eden``, when their contents changed since the last sync.
- **Before the game** the newest ``eden`` zip on RomM for that ROM is unpacked
  when it is not the one this Deck last synced. What was there is zipped into
  ``<data>/eden/.tender-save-backups`` first. A profile id that this Eden does
  not have is mapped onto its one profile, so a save made on another machine
  lands in this one's profile.

The last synced save id and contents hash per title are kept in
``<data>/eden/.tender-saves.json``. Archives from the server are untrusted:
only ``<32 hex>/<TITLEID>/…`` entries are taken, with no ``..`` or links.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from datetime import datetime
from typing import Any

EMULATOR = "eden"
KEEP_VERSIONS = 10
_USER_RE = re.compile(r"^[0-9A-Fa-f]{32}$")
_ZERO_USER = "0" * 32


def save_root(data: str) -> str:
    return os.path.join(data, "nand", "user", "save", "0000000000000000")


def _state_path(data: str) -> str:
    return os.path.join(data, ".tender-saves.json")


def _load_state(data: str) -> dict[str, Any]:
    try:
        with open(_state_path(data), encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(data: str, st: dict[str, Any]) -> None:
    tmp = _state_path(data) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2)
    os.replace(tmp, _state_path(data))


def title_dirs(data: str, tid: str) -> list[str]:
    """``<user>/<TITLEID>`` folders holding this title's saves, relative to :func:`save_root`."""
    root = save_root(data)
    if not os.path.isdir(root):
        return []
    return [
        f"{user}/{tid.upper()}"
        for user in sorted(os.listdir(root))
        if _USER_RE.match(user) and os.path.isdir(os.path.join(root, user, tid.upper()))
    ]


def contents_hash(data: str, tid: str) -> str | None:
    """Hash of every file (path and bytes) in the title's save folders; None when there are none."""
    root = save_root(data)
    rels = title_dirs(data, tid)
    if not rels:
        return None
    h = hashlib.sha256()
    for rel in rels:
        for dirpath, dirnames, files in os.walk(os.path.join(root, rel)):
            dirnames.sort()
            for name in sorted(files):
                p = os.path.join(dirpath, name)
                h.update(os.path.relpath(p, root).encode())
                with open(p, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
    return h.hexdigest()


def pack(data: str, tid: str, dest: str) -> int:
    """Zip the title's save folders as ``<user>/<TITLEID>/…``; returns the file count."""
    root = save_root(data)
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        for rel in title_dirs(data, tid):
            for dirpath, _dirs, files in os.walk(os.path.join(root, rel)):
                for name in sorted(files):
                    p = os.path.join(dirpath, name)
                    z.write(p, os.path.relpath(p, root).replace(os.sep, "/"))
                    n += 1
    return n


def _local_profiles(data: str) -> list[str]:
    root = save_root(data)
    if not os.path.isdir(root):
        return []
    return [u for u in os.listdir(root) if _USER_RE.match(u) and u != _ZERO_USER]


def unpack(data: str, tid: str, zip_path: str) -> int:
    """Replace the title's save folders with the zip's; returns the file count.

    A profile folder in the zip that this Eden does not have is written to its
    single profile, when it has exactly one.
    """
    root = save_root(data)
    tid = tid.upper()
    mine = _local_profiles(data)
    os.makedirs(os.path.dirname(root), exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".tender-", dir=os.path.dirname(root))
    n = 0
    try:
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                if info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                parts = info.filename.split("/")
                if len(parts) < 3 or not _USER_RE.match(parts[0]) or parts[1].upper() != tid or ".." in parts:
                    continue
                user = parts[0].upper()
                if user != _ZERO_USER and user not in mine and len(mine) == 1:
                    user = mine[0]
                out = os.path.join(staging, user, tid, *parts[2:])
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with z.open(info) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                n += 1
        if n == 0:
            return 0
        os.makedirs(root, exist_ok=True)
        for user in os.listdir(staging):
            dest = os.path.join(root, user, tid)
            shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.rename(os.path.join(staging, user, tid), dest)
        return n
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _local_mtime(data: str, tid: str) -> float:
    root = save_root(data)
    newest = 0.0
    for rel in title_dirs(data, tid):
        for dirpath, _dirs, files in os.walk(os.path.join(root, rel)):
            for name in files:
                newest = max(newest, os.path.getmtime(os.path.join(dirpath, name)))
    return newest


def _server_time(save: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(save.get("updated_at")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _eden_saves(romm_api: Any, rom_id: int) -> list[dict[str, Any]]:
    saves = romm_api.list_saves(rom_id)
    return [
        s
        for s in saves or []
        if str(s.get("emulator") or "").lower() == EMULATOR and str(s.get("file_name", "")).lower().endswith(".zip")
    ]


def _newest(saves: list[dict[str, Any]]) -> dict[str, Any] | None:
    return max(saves, key=lambda s: (str(s.get("updated_at") or ""), int(s.get("id") or 0)), default=None)


def after_exit(data: str, tid: str, rom_id: int, romm_api: Any, logger: Any = None) -> dict[str, Any]:
    """Upload the title's saves when they changed since the last sync."""
    current = contents_hash(data, tid)
    if current is None:
        return {"uploaded": False, "reason": "no_save"}
    st = _load_state(data)
    rec = st.get(tid.upper(), {})
    if rec.get("hash") == current:
        return {"uploaded": False, "reason": "unchanged"}
    work = tempfile.mkdtemp(prefix=".tender-", dir=data)
    try:
        path = os.path.join(work, f"{tid.upper()}-eden.zip")
        pack(data, tid, path)
        r = romm_api.upload_save(rom_id, path, EMULATOR, autocleanup_limit=KEEP_VERSIONS)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    st[tid.upper()] = {"save_id": int(r.get("id") or 0), "updated_at": r.get("updated_at"), "hash": current}
    _save_state(data, st)
    if logger:
        logger.info(f"Eden saves: uploaded {tid} as save {r.get('id')}")
    return {"uploaded": True, "save_id": r.get("id")}


def before_launch(data: str, tid: str, rom_id: int, romm_api: Any, logger: Any = None) -> dict[str, Any]:
    """Bring in the newest server save when it is not the one this Deck last synced."""
    newest = _newest(_eden_saves(romm_api, rom_id))
    if newest is None:
        return {"downloaded": False, "reason": "none_on_server"}
    st = _load_state(data)
    rec = st.get(tid.upper(), {})
    if int(newest.get("id") or 0) == int(rec.get("save_id") or -1) and newest.get("updated_at") == rec.get(
        "updated_at"
    ):
        return {"downloaded": False, "reason": "up_to_date"}
    current = contents_hash(data, tid)
    if current is not None and current != rec.get("hash"):
        if rec:
            # Played here since the last sync and not uploaded yet: keep it; the next exit uploads it.
            return {"downloaded": False, "reason": "local_changed"}
        if _local_mtime(data, tid) > _server_time(newest):
            return {"downloaded": False, "reason": "local_newer"}
    work = tempfile.mkdtemp(prefix=".tender-", dir=data)
    try:
        zpath = os.path.join(work, "server.zip")
        romm_api.download_save(int(newest["id"]), zpath)
        if current is not None:
            backups = os.path.join(data, ".tender-save-backups")
            os.makedirs(backups, exist_ok=True)
            pack(data, tid, os.path.join(backups, f"{time.strftime('%Y%m%d-%H%M%S')}-{tid.upper()}.zip"))
            for old in sorted(os.listdir(backups))[:-20]:
                os.remove(os.path.join(backups, old))
        n = unpack(data, tid, zpath)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if n == 0:
        return {"downloaded": False, "reason": "empty_archive"}
    st[tid.upper()] = {
        "save_id": int(newest["id"]),
        "updated_at": newest.get("updated_at"),
        "hash": contents_hash(data, tid),
    }
    _save_state(data, st)
    if logger:
        logger.info(f"Eden saves: restored {tid} from save {newest['id']} ({n} files)")
    return {"downloaded": True, "save_id": newest["id"], "files": n}
