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

msu38, RetroArch's own popups: RetroArch hashes a PC-98 image (an extension rcheevos has no
rule for) as the MD5 of the whole file, up to 64 MiB, and np2kai's disk writes change that
hash from session to session. So before launch the hash RetroArch is about to compute goes
to ``POST /hb/ra/pc98/hash``, which links it to the game's recall set. Every achievement of
that set waits for one byte of a "mailbox" in np2kai's extended memory (the server answers
each new unlock with its ``addr``). When the server reports a new unlock, Tender writes 1
there with RetroArch's ``WRITE_CORE_RAM`` network command, and RetroArch shows its usual
popup (badge, title, points) and records it on RomM RA itself. A ``READ_CORE_RAM`` probe
first checks that RetroArch answers and has the set loaded; otherwise the Decky toast is
shown as before. RetroArch pauses hardcore mode when memory is written this way.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import socket
import threading
import zipfile
from typing import TYPE_CHECKING, Any

import fork_pc98_saves as saves

if TYPE_CHECKING:
    from collections.abc import Callable

POLL_SECONDS = 3.0
SETTLE_SECONDS = 2.0
MAX_ZIP = 880_000  # the server takes up to ~900 kB


RC_HASH_LIMIT = 64 << 20  # rcheevos hashes at most the first 64 MiB of a whole file
_ADDR = re.compile(r"^[0-9a-f]{1,8}$")


def hashed_file(file_path: str) -> str | None:
    """The file rcheevos hashes for this launch target (an ``.m3u`` means its first entry)."""
    if not file_path or not os.path.isfile(file_path):
        return None
    if not file_path.lower().endswith(".m3u"):
        return file_path
    try:
        with open(file_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    p = os.path.join(os.path.dirname(file_path), line)
                    return p if os.path.isfile(p) else None
    except OSError:
        pass
    return None


def launch_md5(file_path: str) -> str | None:
    """The hash RetroArch's rcheevos computes for this PC-98 launch target, or None."""
    p = hashed_file(file_path)
    if not p:
        return None
    md5 = hashlib.md5()
    left = RC_HASH_LIMIT
    with open(p, "rb") as f:
        while left > 0:
            chunk = f.read(min(1 << 20, left))
            if not chunk:
                break
            md5.update(chunk)
            left -= len(chunk)
    return md5.hexdigest()


class Mailbox:
    """RetroArch's network commands on this Deck (UDP, ``network_cmd_enable``)."""

    def __init__(self, port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> None:
        self.addr, self.timeout = (host, int(port)), timeout

    def _ask(self, cmd: str, reply: bool) -> str | None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(self.timeout)
            s.sendto(cmd.encode(), self.addr)
            if not reply:
                return ""
            try:
                return s.recv(4096).decode(errors="replace").strip()
            except OSError:
                return None

    def award(self, addr: str) -> bool:
        """Set the mailbox byte; True when RetroArch has achievement memory there to write."""
        addr = str(addr).lower()
        if not _ADDR.match(addr):
            return False
        try:
            probe = self._ask(f"READ_CORE_RAM {addr} 1", reply=True)
            parts = (probe or "").split()
            # "READ_CORE_RAM <addr> <byte>"; "-1" when no game/achievements are loaded
            if len(parts) != 3 or parts[0] != "READ_CORE_RAM" or not re.fullmatch(r"[0-9a-fA-F]{2}", parts[2]):
                return False
            self._ask(f"WRITE_CORE_RAM {addr} 01", reply=False)
            return True
        except OSError:
            return False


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
        mailbox: Mailbox | None = None,
        offline_game=None,
    ) -> None:
        self.rom_id, self.files, self.paths = int(rom_id), files, paths
        self.post, self.notify, self.logger = post, notify, logger
        self.mailbox = mailbox
        self.offline_game = offline_game
        self.poll, self.settle = poll, settle
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen = None if offline_game else self._stamp()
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
        stamp = self._stamp()
        changes = saves.diff(self.files, self.paths)
        if self._stamp() != stamp:
            return False
        h = saves.changes_hash(changes)
        if h == self._sent or not changes:
            return False
        raw = pack_bytes(self.files, changes)
        if self.offline_game:
            new = self.offline_game.evaluate(self.paths, raw, stable=lambda: self._stamp() == stamp)
            if self._stamp() != stamp:
                return False
            self.offline_game.mark_save()
            self.offline_game.queue_latest(raw)
            if new:
                self.announce(new)
            # The reconnect worker submits persisted evidence. Keep evaluating
            # immediately while offline or while an HTTP request is delayed.
            self._sent = h
            self.sent_count += 1
            return True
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
            self.announce([a for a in new if isinstance(a, dict)])
        return True

    def announce(self, new: list[dict[str, Any]]) -> None:
        """RetroArch's own popup where it can show one, the Decky toast for the rest."""
        rest = new
        if self.mailbox is not None:
            rest = [a for a in new if not (a.get("addr") and self.mailbox.award(str(a["addr"])))]
            if self.logger and len(rest) < len(new):
                self.logger.info(f"RomM RA live: rom {self.rom_id} {len(new) - len(rest)} unlock(s) sent to RetroArch")
        if rest:
            self.notify(rest)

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
    post_hash: Callable[[dict[str, Any]], Any] | None = None,
    cmd_port: int | None = None,
    offline_game=None,
    cached_only: bool = False,
) -> dict[str, Any]:
    if offline_game and offline_game.ready:
        files = offline_game.files
        paths = saves._paths(files, file_path, rom_dir)
        if not paths:
            return {"started": False, "reason": "no_disks"}
        md5 = launch_md5(file_path)
        linked = bool(md5 and offline_game.register_proxy(md5))
        if md5 and not linked and not cached_only and post_hash and cmd_port:
            try:
                answer = post_hash({"rom_id": int(rom_id), "md5": md5})
                linked = bool(isinstance(answer, dict) and answer.get("ok"))
            except Exception:
                pass
        mailbox = Mailbox(cmd_port) if linked and cmd_port else None
        w = Watcher(rom_id, files, paths, post, notify, logger, mailbox=mailbox, offline_game=offline_game)
        with _lock:
            old = _watchers.pop(int(rom_id), None)
            _watchers[int(rom_id)] = w
        if old:
            old.stop(final=False)
        w.start()
        return {"started": True, "images": len(paths), "offline": True, "retroarch_popups": mailbox is not None}
    if cached_only:
        return {"started": False, "reason": "offline_cache_missing"}
    cfg = fetch("/hb/deck/ra-config")
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return {"started": False, "reason": "disabled"}
    mailbox = None
    if cfg.get("pc98_mailbox") and post_hash is not None and cmd_port:
        try:  # link the hash RetroArch will compute to the recall set (no set: the server says no)
            md5 = launch_md5(file_path)
            ans = post_hash({"rom_id": int(rom_id), "md5": md5}) if md5 else None
            if isinstance(ans, dict) and ans.get("ok"):
                mailbox = Mailbox(cmd_port)
        except Exception as e:
            if logger:
                logger.info(f"RomM RA live: rom {rom_id} hash not linked: {e}")
    files = saves._server_hashes(fetch, rom_id)
    paths = saves._paths(files, file_path, rom_dir)
    if not paths:
        return {"started": False, "reason": "no_disks", "retroarch_popups": mailbox is not None}
    w = Watcher(rom_id, files, paths, post, notify, logger, mailbox=mailbox)
    with _lock:
        old = _watchers.pop(int(rom_id), None)
        _watchers[int(rom_id)] = w
    if old:
        old.stop(final=False)
    w.start()
    return {"started": True, "images": len(paths), "retroarch_popups": mailbox is not None}


def stop(rom_id: int) -> dict[str, Any]:
    with _lock:
        w = _watchers.pop(int(rom_id), None)
    if not w:
        return {"stopped": False}
    w.stop(final=True)
    return {"stopped": True, "sent": w.sent_count}


def active(rom_id: int) -> bool:
    with _lock:
        return int(rom_id) in _watchers


def announce(rom_id: int, new: list[dict[str, Any]]) -> bool:
    with _lock:
        watcher = _watchers.get(int(rom_id))
    if watcher:
        watcher.announce(new)
        return True
    return False
