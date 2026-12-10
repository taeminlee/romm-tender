"""Fork addition (0.33.1-msu31): sync PC-98 saves, which live inside the disk images.

A PC-98 game saves the way the real machine did: it writes to its hard disk or
floppy image (``.hdi``, ``.hdm``, …). np2kai has no save RAM, so Tender's save sync
finds nothing to carry. This module carries the *changes to the disk images*
instead, around Tender's own pre-launch and post-exit sync:

- The server-side add-on knows the pristine images in the RomM library and answers
  ``GET /hb/deck/disk-hashes?rom_id=<id>`` with a sha256 prefix per 64 KiB block of
  every writable image of the ROM, and ``GET /hb/deck/disk-blocks?rom_id=…&file=…&i=…``
  with pristine block contents. Both need the RomM login Tender already sends.
- **After the game** the local images are hashed block by block; every block that
  differs from the pristine one goes into a zip (``manifest.json`` + one
  ``blocks/<n>.bin`` per changed file), uploaded as a new RomM save version of the
  ROM, emulator ``np2kai-disk``, when it differs from what this Deck last synced.
  A save is usually a few dozen KiB.
- **Before the game** the newest ``np2kai-disk`` save on RomM is applied when it is
  not the one this Deck last synced: every image becomes pristine + the saved
  blocks (local blocks that differ from both are reset from the server's pristine
  blocks). What was there is kept as a zip in
  ``~/.config/romm-tender/pc98-save-backups`` first. A save made against another
  version of the image (the manifest's ``base`` differs) is not applied.
- Played here since the last sync and not uploaded yet: the local disks win and are
  uploaded at the next exit, as with Tender's own saves.

State per ROM is kept in ``~/.config/romm-tender/pc98-saves.json``. Archives from the
server are untrusted: only manifest-listed files of this ROM, in-range block numbers
and exact block sizes are written.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import tempfile
import time
import urllib.parse
import zipfile
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

EMULATOR = "np2kai-disk"
KEEP_VERSIONS = 10
BLOCK = 65536
FORMAT = 1


def _cfg_dir(user_home: str) -> str:
    return os.path.join(user_home, ".config", "romm-tender")


def _state_path(user_home: str) -> str:
    return os.path.join(_cfg_dir(user_home), "pc98-saves.json")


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
        json.dump(st, f, indent=2)
    os.replace(p + ".tmp", p)


def _bh(chunk: bytes) -> str:
    return hashlib.sha256(chunk).hexdigest()[:16]


def local_path(file_path: str, rom_dir: str | None, rel: str) -> str | None:
    """Where the server's image *rel* is on this Deck (folder ROM or single file)."""
    if rom_dir and os.path.isdir(rom_dir):
        p = os.path.realpath(os.path.join(rom_dir, rel))
        root = os.path.realpath(rom_dir)
        return p if p.startswith(root + os.sep) else None
    if os.path.basename(file_path) == rel or "/" not in rel:
        return file_path
    return None


def _server_hashes(fetch: Callable[[str], Any], rom_id: int) -> dict[str, Any]:
    ans = fetch(f"/hb/deck/disk-hashes?rom_id={int(rom_id)}")
    if not isinstance(ans, dict) or int(ans.get("block") or 0) != BLOCK or not isinstance(ans.get("files"), dict):
        raise ValueError("bad disk-hashes answer")
    return ans["files"]


def diff(files: dict[str, Any], paths: dict[str, str]) -> dict[str, dict[int, bytes]]:
    """Blocks of each local image that differ from the pristine hashes (and blocks past its end)."""
    out: dict[str, dict[int, bytes]] = {}
    for rel, rec in files.items():
        p = paths.get(rel)
        if not p or not os.path.isfile(p):
            continue
        pristine = rec.get("blocks") or []
        with open(p, "rb") as f:
            changed = {
                i: chunk
                for i, chunk in enumerate(iter(lambda: f.read(BLOCK), b""))
                if i >= len(pristine) or _bh(chunk) != pristine[i]
            }
        if changed:
            out[rel] = changed
    return out


def pack(files: dict[str, Any], changes: dict[str, dict[int, bytes]], dest: str) -> None:
    """Write the save zip: ``manifest.json`` + one ``blocks/<n>.bin`` per changed image."""
    manifest: dict[str, Any] = {"format": FORMAT, "block": BLOCK, "files": {}}
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        for n, rel in enumerate(sorted(changes)):
            idx = sorted(changes[rel])
            manifest["files"][rel] = {
                "base": files[rel]["base"],
                "size": files[rel]["size"],
                "blocks": idx,
                "sizes": [len(changes[rel][i]) for i in idx],
                "data": f"blocks/{n}.bin",
            }
            z.writestr(f"blocks/{n}.bin", b"".join(changes[rel][i] for i in idx))
        z.writestr("manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False))


def changes_hash(changes: dict[str, dict[int, bytes]]) -> str:
    h = hashlib.sha256()
    for rel in sorted(changes):
        idx = sorted(changes[rel])
        data = b"".join(changes[rel][i] for i in idx)
        h.update(rel.encode() + json.dumps([idx, [len(changes[rel][i]) for i in idx]]).encode())
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()


def _read_save(zip_path: str, files: dict[str, Any]) -> dict[str, dict[int, bytes]]:
    """Validated blocks of a server save; raises ValueError when it does not fit these images."""
    with zipfile.ZipFile(zip_path) as z:
        man = json.loads(z.read("manifest.json"))
        if man.get("format") != FORMAT or man.get("block") != BLOCK or not isinstance(man.get("files"), dict):
            raise ValueError("unknown save format")
        out: dict[str, dict[int, bytes]] = {}
        for rel, rec in man["files"].items():
            if rel not in files:
                raise ValueError(f"save names an image this ROM does not have: {rel}")
            if rec.get("base") != files[rel]["base"]:
                raise ValueError(f"save was made for another version of {rel}")
            idx, sizes = rec.get("blocks") or [], rec.get("sizes") or []
            if len(idx) != len(sizes):
                raise ValueError("bad manifest")
            data = io.BytesIO(z.read(str(rec.get("data"))))
            blocks: dict[int, bytes] = {}
            limit = max(len(files[rel]["blocks"]), 1) * 4  # images do not grow beyond reason
            for i, n in zip(idx, sizes, strict=True):
                i, n = int(i), int(n)
                if not (0 <= i < limit) or not (0 < n <= BLOCK):
                    raise ValueError("bad block")
                chunk = data.read(n)
                if len(chunk) != n:
                    raise ValueError("short block data")
                blocks[i] = chunk
            out[rel] = blocks
        return out


def _pristine_blocks(fetch: Callable[[str], Any], rom_id: int, rel: str, idx: list[int]) -> dict[int, bytes]:
    out: dict[int, bytes] = {}
    for k in range(0, len(idx), 64):
        part = idx[k : k + 64]
        q = (
            f"/hb/deck/disk-blocks?rom_id={int(rom_id)}&file={urllib.parse.quote(rel, safe='')}"
            f"&i={','.join(str(i) for i in part)}"
        )
        ans = fetch(q)
        blocks = ans.get("blocks") if isinstance(ans, dict) else None
        if not isinstance(blocks, dict):
            raise ValueError("bad disk-blocks answer")
        for i in part:
            out[i] = base64.b64decode(blocks[str(i)])
    return out


def apply_save(
    files: dict[str, Any],
    paths: dict[str, str],
    saved: dict[str, dict[int, bytes]],
    fetch: Callable[[str], Any],
    rom_id: int,
) -> int:
    """Make every image pristine + *saved*; returns the number of blocks written."""
    current = diff(files, paths)
    written = 0
    for rel, rec in files.items():
        p = paths.get(rel)
        if not p or not os.path.isfile(p):
            continue
        want = saved.get(rel, {})
        have = current.get(rel, {})
        pristine_len = len(rec["blocks"])
        reset = sorted(i for i in have if i not in want and i < pristine_len)
        fresh = _pristine_blocks(fetch, rom_id, rel, reset) if reset else {}
        for i in reset:
            if _bh(fresh[i]) != rec["blocks"][i]:
                raise ValueError(f"pristine block {i} of {rel} does not match its hash")
        if not want and not reset and os.path.getsize(p) == rec["size"]:
            continue
        with open(p, "r+b") as f:
            for i, chunk in {**fresh, **want}.items():
                f.seek(i * BLOCK)
                f.write(chunk)
                written += 1
            end = max([rec["size"]] + [i * BLOCK + len(c) for i, c in want.items()])
            f.truncate(end)
    return written


def _saves(romm_api: Any, rom_id: int) -> list[dict[str, Any]]:
    return [
        s
        for s in romm_api.list_saves(rom_id) or []
        if str(s.get("emulator") or "").lower() == EMULATOR and str(s.get("file_name", "")).lower().endswith(".zip")
    ]


def _newest(saves: list[dict[str, Any]]) -> dict[str, Any] | None:
    return max(saves, key=lambda s: (str(s.get("updated_at") or ""), int(s.get("id") or 0)), default=None)


def _paths(files: dict[str, Any], file_path: str, rom_dir: str | None) -> dict[str, str]:
    out = {}
    for rel in files:
        p = local_path(file_path, rom_dir, rel)
        if p:
            out[rel] = p
    return out


def after_exit(
    user_home: str,
    rom_id: int,
    file_path: str,
    rom_dir: str | None,
    romm_api: Any,
    fetch: Callable[[str], Any],
    logger: Any = None,
) -> dict[str, Any]:
    """Upload the disk changes when they differ from what this Deck last synced."""
    files = _server_hashes(fetch, rom_id)
    paths = _paths(files, file_path, rom_dir)
    if not paths:
        return {"uploaded": False, "reason": "no_disks"}
    changes = diff(files, paths)
    current = changes_hash(changes)
    st = _load_state(user_home)
    rec = st.get(str(rom_id), {})
    if rec.get("hash") == current:
        return {"uploaded": False, "reason": "unchanged"}
    if not changes and not rec:
        return {"uploaded": False, "reason": "pristine"}
    work = tempfile.mkdtemp(prefix=".tender-pc98-", dir=_ensure(_cfg_dir(user_home)))
    try:
        stem = os.path.splitext(os.path.basename(rom_dir or file_path))[0] or f"rom{rom_id}"
        path = os.path.join(work, f"{stem}.pc98disk.zip")
        pack(files, changes, path)
        r = romm_api.upload_save(rom_id, path, EMULATOR, autocleanup_limit=KEEP_VERSIONS)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    st[str(rom_id)] = {"save_id": int(r.get("id") or 0), "updated_at": r.get("updated_at"), "hash": current}
    _save_state(user_home, st)
    n = sum(len(v) for v in changes.values())
    if logger:
        logger.info(f"PC-98 disk save: uploaded rom {rom_id} as save {r.get('id')} ({n} blocks)")
    return {"uploaded": True, "save_id": r.get("id"), "blocks": n}


def _ensure(d: str) -> str:
    os.makedirs(d, exist_ok=True)
    return d


def before_launch(
    user_home: str,
    rom_id: int,
    file_path: str,
    rom_dir: str | None,
    romm_api: Any,
    fetch: Callable[[str], Any],
    logger: Any = None,
) -> dict[str, Any]:
    """Apply the newest server save when it is not the one this Deck last synced."""
    newest = _newest(_saves(romm_api, rom_id))
    if newest is None:
        return {"downloaded": False, "reason": "none_on_server"}
    st = _load_state(user_home)
    rec = st.get(str(rom_id), {})
    if int(newest.get("id") or 0) == int(rec.get("save_id") or -1) and newest.get("updated_at") == rec.get(
        "updated_at"
    ):
        return {"downloaded": False, "reason": "up_to_date"}
    files = _server_hashes(fetch, rom_id)
    paths = _paths(files, file_path, rom_dir)
    if not paths:
        return {"downloaded": False, "reason": "no_disks"}
    changes = diff(files, paths)
    current = changes_hash(changes)
    if rec and current != rec.get("hash"):
        # Played here since the last sync and not uploaded yet: keep it; the next exit uploads it.
        return {"downloaded": False, "reason": "local_changed"}
    if not rec and changes:
        # Never synced here but already played here: do not overwrite unknown progress.
        return {"downloaded": False, "reason": "local_unsynced"}
    work = tempfile.mkdtemp(prefix=".tender-pc98-", dir=_ensure(_cfg_dir(user_home)))
    try:
        zpath = os.path.join(work, "server.zip")
        romm_api.download_save(int(newest["id"]), zpath)
        try:
            saved = _read_save(zpath, files)
        except (ValueError, KeyError, zipfile.BadZipFile) as e:
            return {"downloaded": False, "reason": f"unusable: {e}"}
        if changes:
            backups = _ensure(os.path.join(_cfg_dir(user_home), "pc98-save-backups"))
            pack(files, changes, os.path.join(backups, f"{time.strftime('%Y%m%d-%H%M%S')}-rom{rom_id}.zip"))
            for old in sorted(os.listdir(backups))[:-30]:
                os.remove(os.path.join(backups, old))
        n = apply_save(files, paths, saved, fetch, rom_id)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    after = diff(files, paths)
    st[str(rom_id)] = {
        "save_id": int(newest["id"]),
        "updated_at": newest.get("updated_at"),
        "hash": changes_hash(after),
    }
    _save_state(user_home, st)
    if logger:
        logger.info(f"PC-98 disk save: applied save {newest['id']} to rom {rom_id} ({n} blocks written)")
    return {"downloaded": True, "save_id": newest["id"], "blocks": n}
