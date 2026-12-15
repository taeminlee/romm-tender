"""Fork addition (0.33.1-msu33): one-zip-per-game save sync with RomM, shared by Dolphin, Azahar and PCSX2.

The same rules as ``fork_eden_saves`` (msu23), for emulators whose per-game save is a set of
files inside a bigger tree:

- **After the game** the game's files are zipped (paths relative to a fixed root, the same on
  every machine) as ``<key>-<emulator>.zip`` and uploaded as a new RomM save version of the
  ROM, when their contents changed since the last sync.
- **Before the game** the newest zip of that emulator on RomM for the ROM is unpacked when it is
  not the one this machine last synced. The game's current files are zipped into
  ``<state dir>/.tender-save-backups`` first, then replaced (the game's files only; nothing of
  another game is touched). Played here since the last sync and not uploaded yet: the local
  files are kept and go up at the next exit.

The last synced save id and contents hash per game are kept in ``<state dir>/.tender-saves.json``
(key ``<emulator>:<key>``). Archives from the server are untrusted: only entries the unit
accepts are written, never ``..``, absolute paths, links or directories, each at most 256 MiB.

Pure standard library, Python 3.9+: the same file runs in the Deck's Tender and in the Mac's
HB Play, so both make and read the same zips.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import zipfile
from datetime import datetime
from typing import Any, Callable

KEEP_VERSIONS = 10
KEEP_BACKUPS = 40
MAX_ENTRY = 256 << 20


class Unit:
    """One game's save files for one emulator.

    ``files()`` maps a zip path (``/``-separated, relative to the unit's fixed root) to the local
    file. ``accept(rel)`` says whether a zip entry belongs to this game. ``target(rel)`` is where an
    accepted entry is written (None skips it). ``clear()`` removes the game's current files before
    the server's are put in place. ``hashed(rel)`` leaves bookkeeping files out of the change test.
    ``head_ok(rel, first 64 bytes)`` can refuse an entry by its contents.
    """

    def __init__(
        self,
        emulator: str,
        key: str,
        state_dir: str,
        files: Callable[[], dict[str, str]],
        accept: Callable[[str], bool],
        target: Callable[[str], str | None],
        clear: Callable[[], None],
        hashed: Callable[[str], bool] = lambda rel: True,
        head_ok: Callable[[str, bytes], bool] = lambda rel, head: True,
    ) -> None:
        self.emulator = emulator
        self.key = key
        self.state_dir = state_dir
        self.files = files
        self.accept = accept
        self.target = target
        self.clear = clear
        self.hashed = hashed
        self.head_ok = head_ok

    @property
    def state_key(self) -> str:
        return "%s:%s" % (self.emulator, self.key)

    @property
    def zip_name(self) -> str:
        return "%s-%s.zip" % (self.key, self.emulator)


def walk_files(base: str, prefix: str) -> dict[str, str]:
    """Every regular file below ``base`` as ``prefix/<relative path>`` → local path (links skipped)."""
    out: dict[str, str] = {}
    if not os.path.isdir(base):
        return out
    for dirpath, dirnames, names in os.walk(base):
        dirnames.sort()
        for n in sorted(names):
            p = os.path.join(dirpath, n)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            rel = os.path.relpath(p, base).replace(os.sep, "/")
            out[prefix.rstrip("/") + "/" + rel if prefix else rel] = p
    return out


def _state_path(state_dir: str) -> str:
    return os.path.join(state_dir, ".tender-saves.json")


def load_state(state_dir: str) -> dict[str, Any]:
    try:
        with open(_state_path(state_dir), encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state_dir: str, st: dict[str, Any]) -> None:
    os.makedirs(state_dir, exist_ok=True)
    tmp = _state_path(state_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, sort_keys=True)
    os.replace(tmp, _state_path(state_dir))


def contents_hash(unit: Unit) -> str | None:
    files = {r: p for r, p in unit.files().items() if unit.hashed(r)}
    if not files:
        return None
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0")
        with open(files[rel], "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        h.update(b"\0")
    return h.hexdigest()


def pack(unit: Unit, dest: str) -> int:
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        for rel, p in sorted(unit.files().items()):
            z.write(p, rel)
            n += 1
    return n


def _safe_rel(name: str) -> str | None:
    if not name or name.startswith("/") or "\\" in name or ":" in name.split("/")[0]:
        return None
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return name


def unpack(unit: Unit, zip_path: str) -> int:
    """Replace the game's files with the zip's accepted entries; returns how many were written."""
    os.makedirs(unit.state_dir, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".tender-unpack-", dir=unit.state_dir)
    staged: list[tuple[str, str]] = []
    try:
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                if info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                rel = _safe_rel(info.filename)
                if rel is None or not unit.accept(rel) or info.file_size > MAX_ENTRY:
                    continue
                out = os.path.join(staging, "%05d" % len(staged))
                with z.open(info) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                with open(out, "rb") as f:
                    if not unit.head_ok(rel, f.read(64)):
                        continue
                staged.append((rel, out))
        if not staged:
            return 0
        unit.clear()
        n = 0
        for rel, src in staged:
            dest = unit.target(rel)
            if not dest:
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(src, dest)
            n += 1
        return n
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _local_mtime(unit: Unit) -> float:
    return max((os.path.getmtime(p) for r, p in unit.files().items() if unit.hashed(r)), default=0.0)


def _server_time(save: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(save.get("updated_at")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def server_saves(romm_api: Any, rom_id: int, unit: Unit) -> list[dict[str, Any]]:
    want = unit.zip_name.lower()
    return [
        s
        for s in romm_api.list_saves(rom_id) or []
        if str(s.get("emulator") or "").lower() == unit.emulator
        and _base_name(str(s.get("file_name") or "")).lower() == want
    ]


def _base_name(name: str) -> str:
    """RomM may add a ``[timestamp]`` before the extension of a saved file name; drop it."""
    stem, ext = os.path.splitext(name)
    if stem.endswith("]") and " [" in stem:
        stem = stem[: stem.rindex(" [")]
    return stem + ext


def _newest(saves: list[dict[str, Any]]) -> dict[str, Any] | None:
    return max(saves, key=lambda s: (str(s.get("updated_at") or ""), int(s.get("id") or 0)), default=None)


def after_exit(unit: Unit, rom_id: int, romm_api: Any, logger: Any = None) -> dict[str, Any]:
    """Upload the game's files when they changed since the last sync."""
    current = contents_hash(unit)
    if current is None:
        return {"uploaded": False, "reason": "no_save"}
    st = load_state(unit.state_dir)
    rec = st.get(unit.state_key, {})
    if rec.get("hash") == current:
        return {"uploaded": False, "reason": "unchanged"}
    os.makedirs(unit.state_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".tender-up-", dir=unit.state_dir)
    try:
        path = os.path.join(work, unit.zip_name)
        n = pack(unit, path)
        r = romm_api.upload_save(rom_id, path, unit.emulator, autocleanup_limit=KEEP_VERSIONS) or {}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    st[unit.state_key] = {"save_id": int(r.get("id") or 0), "updated_at": r.get("updated_at"), "hash": current}
    save_state(unit.state_dir, st)
    if logger:
        logger.info("%s saves: uploaded %s (%d files) as save %s" % (unit.emulator, unit.key, n, r.get("id")))
    return {"uploaded": True, "save_id": r.get("id"), "files": n}


def before_launch(unit: Unit, rom_id: int, romm_api: Any, logger: Any = None) -> dict[str, Any]:
    """Bring in the newest server save when it is not the one this machine last synced."""
    newest = _newest(server_saves(romm_api, rom_id, unit))
    if newest is None:
        return {"downloaded": False, "reason": "none_on_server"}
    st = load_state(unit.state_dir)
    rec = st.get(unit.state_key, {})
    if int(newest.get("id") or 0) == int(rec.get("save_id") or -1) and newest.get("updated_at") == rec.get(
        "updated_at"
    ):
        return {"downloaded": False, "reason": "up_to_date"}
    current = contents_hash(unit)
    if current is not None and current != rec.get("hash"):
        if rec:
            return {"downloaded": False, "reason": "local_changed"}
        if _local_mtime(unit) > _server_time(newest):
            return {"downloaded": False, "reason": "local_newer"}
    os.makedirs(unit.state_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".tender-dl-", dir=unit.state_dir)
    try:
        zpath = os.path.join(work, "server.zip")
        romm_api.download_save(int(newest["id"]), zpath)
        if current is not None:
            backups = os.path.join(unit.state_dir, ".tender-save-backups")
            os.makedirs(backups, exist_ok=True)
            pack(unit, os.path.join(backups, "%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), unit.zip_name)))
            for old in sorted(os.listdir(backups))[:-KEEP_BACKUPS]:
                os.remove(os.path.join(backups, old))
        n = unpack(unit, zpath)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if n == 0:
        return {"downloaded": False, "reason": "empty_archive"}
    st[unit.state_key] = {
        "save_id": int(newest["id"]),
        "updated_at": newest.get("updated_at"),
        "hash": contents_hash(unit),
    }
    save_state(unit.state_dir, st)
    if logger:
        logger.info("%s saves: restored %s from save %s (%d files)" % (unit.emulator, unit.key, newest["id"], n))
    return {"downloaded": True, "save_id": newest["id"], "files": n}


def read_ini(path: str) -> dict[str, dict[str, str]]:
    """A forgiving INI reader (``key = value`` or ``key=value``); section and key names as written."""
    out: dict[str, dict[str, str]] = {}
    cur = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s or s[0] in ";#":
                    continue
                if s.startswith("[") and s.endswith("]"):
                    cur = s[1:-1].strip()
                    out.setdefault(cur, {})
                elif "=" in s:
                    k, v = s.split("=", 1)
                    out.setdefault(cur, {})[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def ini_set(path: str, section: str, values: dict[str, str]) -> None:
    """Set keys in one INI section, keeping every other line as it was."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    out: list[str] = []
    cur = None
    seen: set[str] = set()
    placed = False
    for ln in lines:
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            if cur == section and not placed:
                out += ["%s = %s" % (k, v) for k, v in values.items() if k not in seen]
                placed = True
            cur = s[1:-1].strip()
        elif cur == section and "=" in ln:
            k = ln.split("=", 1)[0].strip()
            if k in values:
                seen.add(k)
                ln = "%s = %s" % (k, values[k])
        out.append(ln)
    if cur == section and not placed:
        out += ["%s = %s" % (k, v) for k, v in values.items() if k not in seen]
        placed = True
    if not placed:
        if out and out[-1].strip():
            out.append("")
        out.append("[%s]" % section)
        out += ["%s = %s" % (k, v) for k, v in values.items()]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(path + ".tmp", path)
