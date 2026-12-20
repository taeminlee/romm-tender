"""Fork addition (0.33.2-msu35): near-real-time PC-98 achievements (RomM RA recall sets).

While a PC-98 game runs, np2kai writes the game's disk image in place. This watcher
looks at the image files every few seconds; when one changed and then stayed still for
a moment, the blocks that differ from the pristine image (same 64 KiB blocks and zip
format as ``fork_pc98_saves``) go to ``POST /hb/ra/pc98/live``. The server reads the
game's recall flags out of them and answers with the achievements that just unlocked,
which are shown as a Decky toast. The RomM save itself is still uploaded after exit by
``fork_pc98_saves``; this path only feeds the achievements.

The watcher runs only when the server's ``/hb/deck/ra-config`` says RomM RA is enabled.
Every failure is swallowed: achievements must never disturb the game.
"""

from __future__ import annotations

import base64
import io
import json
import os
import threading
import time
import zipfile
from typing import TYPE_CHECKING, Any

import fork_pc98_saves as saves

if TYPE_CHECKING:
    from collections.abc import Callable

POLL_SECONDS = 3.0
SETTLE_SECONDS = 2.0
MAX_ZIP = 880_000  # the server takes up to ~900 kB


def pack_bytes(files: dict[str, Any], changes: dict[str, dict[int, bytes]]) -> bytes:
    """The ``fork_pc98_saves.pack`` zip, in memory."""
    buf = io.BytesIO()
    manifest: dict[str, Any] = {"format": saves.FORMAT, "block": saves.BLOCK, "files": {}}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, rel in enumerate(sorted(changes)):
            idx = sorted(changes[rel])
            manifest["files"][rel] = {
                "base": files[rel].get("base"),
                "size": files[rel].get("size"),
                "blocks": idx,
                "sizes": [len(changes[rel][i]) for i in idx],
                "data": f"blocks/{n}.bin",
            }
            z.writestr(f"blocks/{n}.bin", b"".join(changes[rel][i] for i in idx))
        z.writestr("manifest.json", json.dumps(manifest))
    return buf.getvalue()


class Watcher:
    """One running game. ``post(payload) -> answer``; ``notify(list_of_new)`` shows them."""

    def __init__(
        self,
        rom_id: int,
        files: dict[str, Any],
        paths: dict[str, str],
        post: Callable[[dict[str, Any]], Any],
        notify: Callable[[list[dict[str, Any]]], None],
        logger: Any = None,
        poll: float = POLL_SECONDS,
        settle: float = SETTLE_SECONDS,
    ) -> None:
        self.rom_id, self.files, self.paths = int(rom_id), files, paths
        self.post, self.notify, self.logger = post, notify, logger
        self.poll, self.settle = poll, settle
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen = self._stamp()
        self._sent: str | None = None
        self.sent_count = 0

    def _stamp(self) -> tuple:
        out = []
        for rel in sorted(self.paths):
            try:
                st = os.stat(self.paths[rel])
                out.append((rel, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((rel, None, None))
        return tuple(out)

    def check(self) -> bool:
        """One round: send when the images changed and settled. Returns whether it sent."""
        now = self._stamp()
        if now == self._seen:
            return False
        if self._stop.wait(self.settle):
            return False
        if self._stamp() != now:  # still being written; look again next round
            return False
        self._seen = now
        return self.send()

    def send(self) -> bool:
        changes = saves.diff(self.files, self.paths)
        h = saves.changes_hash(changes)
        if h == self._sent or not changes:
            return False
        raw = pack_bytes(self.files, changes)
        if len(raw) > MAX_ZIP:
            if self.logger:
                self.logger.info(f"RomM RA live: rom {self.rom_id} changes too large ({len(raw)} bytes)")
            self._sent = h
            return False
        ans = self.post({"rom_id": self.rom_id, "zip": base64.b64encode(raw).decode()})
        self._sent = h
        self.sent_count += 1
        new = ans.get("new") if isinstance(ans, dict) else None
        if isinstance(new, list) and new:
            self.notify([a for a in new if isinstance(a, dict)])
        return True

    def _run(self) -> None:
        while not self._stop.wait(self.poll):
            try:
                self.check()
            except Exception as e:  # never disturb the game
                if self.logger:
                    self.logger.warning(f"RomM RA live: rom {self.rom_id}: {e}")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"romm-ra-live-{self.rom_id}", daemon=True)
        self._thread.start()

    def stop(self, final: bool = True) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.settle + 5)
        if final:
            try:
                self.send()
            except Exception as e:
                if self.logger:
                    self.logger.warning(f"RomM RA live: rom {self.rom_id} final send: {e}")


_watchers: dict[int, Watcher] = {}
_lock = threading.Lock()


def start(
    rom_id: int,
    file_path: str,
    rom_dir: str | None,
    fetch: Callable[[str], Any],
    post: Callable[[dict[str, Any]], Any],
    notify: Callable[[list[dict[str, Any]]], None],
    logger: Any = None,
) -> dict[str, Any]:
    cfg = fetch("/hb/deck/ra-config")
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return {"started": False, "reason": "disabled"}
    files = saves._server_hashes(fetch, rom_id)
    paths = saves._paths(files, file_path, rom_dir)
    if not paths:
        return {"started": False, "reason": "no_disks"}
    w = Watcher(rom_id, files, paths, post, notify, logger)
    with _lock:
        old = _watchers.pop(int(rom_id), None)
        _watchers[int(rom_id)] = w
    if old:
        old.stop(final=False)
    w.start()
    return {"started": True, "images": len(paths)}


def stop(rom_id: int) -> dict[str, Any]:
    with _lock:
        w = _watchers.pop(int(rom_id), None)
    if not w:
        return {"stopped": False}
    w.stop(final=True)
    return {"stopped": True, "sent": w.sent_count}
