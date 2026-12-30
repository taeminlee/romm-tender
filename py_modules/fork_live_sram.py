"""Debounced RetroArch SRAM uploads and durable retry markers."""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

QUIET_SECONDS = 5
MAX_WAIT_SECONDS = 60
_workers = {}


def pending_dir(home: str) -> Path:
    return Path(home) / ".config/romm-tender/pending-sram"


def mark_pending(home: str, rom_id: int) -> None:
    folder = pending_dir(home)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (folder / str(rom_id)).touch()


def clear_pending(home: str, rom_id: int) -> None:
    (pending_dir(home) / str(rom_id)).unlink(missing_ok=True)


def pending_ids(home: str) -> list[int]:
    return [int(path.name) for path in pending_dir(home).glob("*") if path.name.isdigit()]


def active(rom_id: int) -> bool:
    worker = _workers.get(rom_id)
    return worker is not None and worker.thread.is_alive()


def fingerprint(paths: list[str]) -> tuple[tuple[str, str], ...] | None:
    result = []
    for name in paths:
        path = Path(name)
        try:
            before = path.stat()
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = path.stat()
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                return None
            result.append((name, digest))
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return tuple(result)


class SaveTracker:
    def __init__(self, baseline, pending=False):
        self.previous = baseline
        self.uploaded = None if pending else baseline
        self.changed_at = 0.0
        self.pending_since = None

    def offer(self, current, now: float) -> bool:
        if current is None:
            return False
        if current != self.previous:
            self.previous = current
            self.changed_at = now
            self.pending_since = now if self.pending_since is None else self.pending_since
            return False
        if not current or current == self.uploaded:
            self.pending_since = None
            return False
        self.pending_since = now if self.pending_since is None else self.pending_since
        return now - self.changed_at >= QUIET_SECONDS or now - self.pending_since >= MAX_WAIT_SECONDS

    def complete(self, current):
        self.uploaded = current
        self.pending_since = None


class LiveSaveWorker:
    def __init__(self, home, rom_id, paths, is_running, enabled, upload, logger):
        self.home, self.rom_id, self.paths = home, rom_id, paths
        self.is_running, self.enabled, self.upload, self.logger = is_running, enabled, upload, logger
        self.stop = threading.Event()
        self.tracker = SaveTracker(fingerprint(paths), rom_id in pending_ids(home))
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        future = None
        sent = None
        next_attempt = 0.0
        backoff = 5
        deadline = time.monotonic() + 90
        started = False
        try:
            while not self.stop.wait(1) and self.enabled():
                now = time.monotonic()
                if not self.is_running():
                    if started or now < deadline:
                        continue
                    break
                started = True
                current = fingerprint(self.paths)
                if current and current != self.tracker.uploaded:
                    mark_pending(self.home, self.rom_id)
                ready = self.tracker.offer(current, now)
                if future is not None and future.done():
                    try:
                        result = future.result()
                        if result.get("success") and not result.get("conflicts") and not result.get("errors"):
                            self.tracker.complete(sent)
                            if current == sent:
                                clear_pending(self.home, self.rom_id)
                            backoff = 5
                        else:
                            next_attempt = now + backoff
                            backoff = min(backoff * 2, 60)
                    except Exception:
                        next_attempt = now + backoff
                        backoff = min(backoff * 2, 60)
                    future = None
                if ready and future is None and now >= next_attempt:
                    sent = current
                    future = self.upload()
        except Exception as error:
            self.logger.warning("Live SRAM watcher stopped: %s", error)


def start(home, rom_id, paths, is_running, enabled, upload, logger):
    if active(rom_id) or not paths:
        return
    worker = LiveSaveWorker(home, rom_id, paths, is_running, enabled, upload, logger)
    _workers[rom_id] = worker
    worker.thread.start()


def stop(rom_id):
    worker = _workers.pop(rom_id, None)
    if worker:
        worker.stop.set()
        worker.thread.join(timeout=2)


def stop_all():
    for rom_id in list(_workers):
        stop(rom_id)
