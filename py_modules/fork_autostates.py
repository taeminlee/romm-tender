"""HB RetroArch checkpoints while a game is running.

Use the explicit save-slot command so a checkpoint never overwrites the
player's selected slot. The temporary numbered state is moved out of
RetroArch's state directory after the write has settled.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import select
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import fork_states

INTERVAL = 120
HISTORY = 3
MAX_BYTES = fork_states.MAX_BYTES
_workers: dict[int, CheckpointWorker] = {}


def command(port: int, text: str, timeout: float = 1.0) -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.connect(("127.0.0.1", port))
            sock.send(text.encode())
            return sock.recv(8192).decode(errors="replace").strip()
    except OSError:
        return None


def content_crc(status: str | None, stem: str) -> str | None:
    if not status:
        return None
    match = re.match(r"^GET_STATUS (?:PLAYING|PAUSED) [^,]+,(.*),crc32=([0-9a-f]+)$", status, re.I)
    if not match:
        return None
    name = os.path.basename(match.group(1))
    if name != stem and os.path.splitext(name)[0] != stem:
        return None
    return match.group(2).lower()


def matches_content(status: str | None, stem: str) -> bool:
    return content_crc(status, stem) is not None


def core_digest(core: str) -> str | None:
    """Identify the actual loaded libretro binary, including Flatpak builds."""
    expected = os.path.basename(core)
    if not expected.endswith(".so"):
        expected += ".so"
    paths = set()
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if "retroarch" not in (proc / "comm").read_text().lower():
                continue
            for line in (proc / "maps").read_text().splitlines():
                parts = line.split(maxsplit=5)
                if len(parts) == 6 and os.path.basename(parts[5]) == expected:
                    paths.add(proc / "root" / parts[5].lstrip("/"))
        except OSError:
            continue
    if not paths:
        return None
    digests = set()
    for path in paths:
        try:
            with path.open("rb") as f:
                digests.add(hashlib.file_digest(f, "sha256").hexdigest())
        except OSError:
            return None
    return digests.pop() if len(digests) == 1 else None


def state_files(home: str, stem: str, slot: int) -> list[Path]:
    return [Path(p) for p in fork_states.find_states(home, stem) if p.endswith(f".state{slot}")]


def settled_file(home: str, stem: str, slot: int, timeout: float = 3) -> Path | None:
    until = time.monotonic() + timeout
    previous = None
    while time.monotonic() < until:
        paths = state_files(home, stem, slot)
        if len(paths) == 1:
            try:
                stat = paths[0].stat()
                stamp = (paths[0], stat.st_size, stat.st_mtime_ns)
                if stamp == previous and 0 < stat.st_size <= MAX_BYTES:
                    return paths[0]
                previous = stamp
            except OSError:
                pass
        time.sleep(0.15)
    return None


def temporary_state(home: str, stem: str, port: int, slot: int) -> tuple[Path, str] | None:
    """Use the explicit slot API, or legacy SAVE_STATE only with no existing states."""
    if state_files(home, stem, slot):
        return None
    if not matches_content(command(port, "GET_STATUS"), stem):
        return None
    reply = command(port, f"SAVE_STATE_SLOT {slot}", 1)
    if not reply or not ("error" in reply.lower() or "failed" in reply.lower()):
        src = settled_file(home, stem, slot, timeout=1.5)
        if src is not None:
            return src, f"LOAD_STATE_SLOT {slot}"
    # Older RetroArch has only the selected-slot SAVE_STATE hotkey. Never
    # invoke it if a manual state already exists, even on a different slot.
    if fork_states.find_states(home, stem):
        return None
    if not matches_content(command(port, "GET_STATUS"), stem):
        return None
    command(port, "SAVE_STATE", 0.2)
    until = time.monotonic() + 2
    previous = None
    while time.monotonic() < until:
        paths = fork_states.find_states(home, stem)
        if len(paths) == 1:
            try:
                path = Path(paths[0])
                stat = path.stat()
                stamp = (path, stat.st_size, stat.st_mtime_ns)
                if stamp == previous and 0 < stat.st_size <= MAX_BYTES:
                    return path, "LOAD_STATE"
                previous = stamp
            except OSError:
                pass
        time.sleep(0.1)
    return None


def capture(home: str, stem: str, port: int, slot: int, target: Path) -> bool:
    if not matches_content(command(port, "GET_STATUS"), stem):
        return False
    command(port, "SAVE_FILES", 0.3)
    result = temporary_state(home, stem, port, slot)
    if result is None:
        return False
    src, _load = result
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        shutil.copyfile(src, tmp)
        os.replace(tmp, target)
        return True
    finally:
        src.unlink(missing_ok=True)
        Path(str(src) + ".png").unlink(missing_ok=True)


def checkpoint_time(name: str, prefix: str) -> int:
    match = re.fullmatch(re.escape(prefix) + r"[a-f0-9]{10}-(\d{19})\.state", name)
    return int(match.group(1)) if match else 0


def excess_states(states: list[dict], prefix: str, device: str) -> list[int]:
    owned = [
        (checkpoint_time(str(state.get("file_name", "")), prefix), state)
        for state in states
        if str(state.get("file_name", "")).startswith(prefix + device + "-")
        and not state.get("channel_id")
        and state.get("id")
    ]
    return [
        int(state["id"]) for stamp, state in sorted(owned, key=lambda item: item[0], reverse=True)[HISTORY:] if stamp
    ]


class CheckpointWorker:
    def __init__(
        self,
        home: str,
        rom_id: int,
        stem: str,
        core: str,
        port: int,
        client: Any,
        logger: Any,
        enabled,
        device_id: str,
        on_flush=None,
    ):
        self.home, self.rom_id, self.stem, self.core = home, rom_id, stem, core
        self.port, self.client, self.logger, self.enabled = port, client, logger, enabled
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.digest: str | None = None
        self.crc: str | None = None
        self.slot = 900000 + (int.from_bytes(os.urandom(2), "big") % 90000)
        self.device_id = device_id
        self.on_flush = on_flush
        self.flush_future = None
        self.device = hashlib.sha256(device_id.encode()).hexdigest()[:10]
        self.folder = Path(home) / ".config/romm-tender/auto-states" / str(rom_id)
        self.monitor: subprocess.Popen | None = None
        self.inhibitor: subprocess.Popen | None = None
        self.capture_thread = threading.Thread(target=self.run, daemon=True)
        self.upload_thread = threading.Thread(target=self.upload_loop, daemon=True)

    @property
    def core_name(self) -> str:
        return os.path.basename(self.core).removesuffix(".so").removesuffix("_libretro")

    @property
    def prefix(self) -> str:
        return f"tender-auto-{self.core_name}-{self.digest}-{self.crc}-"

    def acquire_inhibitor(self):
        try:
            self.inhibitor = subprocess.Popen(
                [
                    "systemd-inhibit",
                    "--what=sleep",
                    "--mode=delay",
                    "--who=Tender",
                    "--why=Save RetroArch checkpoint",
                    "cat",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self.inhibitor = None

    def release_inhibitor(self):
        if self.inhibitor is not None:
            try:
                self.inhibitor.stdin.close()
                self.inhibitor.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                self.inhibitor.terminate()
            self.inhibitor = None

    def capture_now(self, force_flush: bool = False) -> Path | None:
        if not self.digest or not self.enabled():
            return None
        if content_crc(command(self.port, "GET_STATUS"), self.stem) != self.crc:
            return None
        target = self.folder / f"{self.prefix}{time.time_ns()}.pending"
        working = target.with_suffix(".capture")
        saved = capture(self.home, self.stem, self.port, self.slot, working)
        if force_flush and self.on_flush and (self.flush_future is None or self.flush_future.done()):
            self.flush_future = self.on_flush()
        if saved:
            self.logger.info("Tender checkpoint recorded for ROM %s", self.rom_id)
            # Keep the current offline checkpoint for the next launch as well.
            latest = self.folder / (self.prefix + "latest.state")
            tmp = latest.with_suffix(".tmp")
            shutil.copyfile(working, tmp)
            os.replace(tmp, latest)
            os.replace(working, target)
            for old in sorted(self.folder.glob(f"{self.prefix}*.pending"))[:-HISTORY]:
                old.unlink(missing_ok=True)
            self.wake.set()
            return target
        self.logger.warning(
            "Tender checkpoint unavailable for ROM %s (RetroArch may lack SAVE_STATE_SLOT or have manual states)",
            self.rom_id,
        )
        return None

    def list_states(self):
        result = self.client.request_once(f"/api/states?rom_id={self.rom_id}", timeout=5)
        return result if isinstance(result, list) else []

    @staticmethod
    def timestamp(value: Any) -> float:
        try:
            return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            return 0.0

    def restore_latest(self):
        """Resume only an exact-core checkpoint, before the player has started playing."""
        deadline = time.monotonic() + 8
        latest = self.folder / (self.prefix + "latest.state")
        candidate = latest if latest.is_file() else None
        stamp = latest.stat().st_mtime if candidate else 0
        remote_stamp = 0.0
        downloaded = self.folder / (self.prefix + "restore.tmp")
        try:
            states = self.list_states()
            matched = [
                state
                for state in states
                if str(state.get("file_name", "")).startswith(self.prefix)
                and checkpoint_time(str(state.get("file_name", "")), self.prefix)
                and state.get("id")
            ]
            newest = max(matched, key=lambda s: checkpoint_time(s["file_name"], self.prefix), default=None)
            remote_stamp = checkpoint_time(newest["file_name"], self.prefix) / 1e9 if newest else 0
            # A newer normal game save may reflect play on another device.
            rom = self.client.request_once(f"/api/roms/{self.rom_id}", timeout=3)
            if isinstance(rom, dict):
                checkpoint_stamp = max(stamp, remote_stamp)
                checkpoint_device = self.device
                if newest and remote_stamp > stamp:
                    checkpoint_device = newest["file_name"].removeprefix(self.prefix).split("-", 1)[0]
                for save in rom.get("user_saves") or []:
                    origin = str(save.get("origin_device_id") or "")
                    same_device = bool(origin) and hashlib.sha256(origin.encode()).hexdigest()[:10] == checkpoint_device
                    # SRAM and state upload are separate requests for one capture.
                    # Allow that small same-device gap, never a newer foreign save.
                    grace = 30 if same_device else 0
                    if self.timestamp(save.get("updated_at")) > checkpoint_stamp + grace:
                        return
            if newest and remote_stamp > stamp:
                if not 0 < int(newest.get("file_size_bytes") or 0) <= MAX_BYTES:
                    return
                self.folder.mkdir(parents=True, exist_ok=True)
                self.client.download(f"/api/states/{int(newest['id'])}/content", str(downloaded))
                if 0 < downloaded.stat().st_size <= MAX_BYTES:
                    candidate = downloaded
        except Exception as error:
            self.logger.info("Tender checkpoint lookup unavailable: %s", error)
        try:
            if candidate is None or time.monotonic() >= deadline or self.stop.is_set():
                return
            if any(
                Path(p).stat().st_mtime > max(stamp, remote_stamp)
                for p in fork_states.find_states(self.home, self.stem)
            ):
                return
            if not matches_content(command(self.port, "GET_STATUS"), self.stem):
                return
            if state_files(self.home, self.stem, self.slot):
                return
            # A temporary fresh state identifies the exact sorted directory.
            result = temporary_state(self.home, self.stem, self.port, self.slot)
            if result is None:
                return
            path, load = result
            try:
                if (
                    self.stop.is_set()
                    or time.monotonic() >= deadline
                    or not matches_content(command(self.port, "GET_STATUS"), self.stem)
                ):
                    return
                tmp = path.with_suffix(".tender-restore")
                shutil.copyfile(candidate, tmp)
                os.replace(tmp, path)
                reply = command(self.port, load, 3)
                if reply and ("ok" in reply.lower() or "loaded" in reply.lower()):
                    self.logger.info("Tender checkpoint resumed for ROM %s", self.rom_id)
                elif load == "LOAD_STATE":
                    # Legacy hotkeys have no reply. Give the core time to read
                    # the state before deleting the temporary file.
                    time.sleep(0.5)
                    self.logger.info("Tender checkpoint resume requested for ROM %s", self.rom_id)
            finally:
                path.unlink(missing_ok=True)
                Path(str(path) + ".png").unlink(missing_ok=True)
        finally:
            downloaded.unlink(missing_ok=True)

    def upload_loop(self):
        while not self.stop.is_set():
            self.wake.wait(10)
            self.wake.clear()
            if not self.digest or not self.enabled():
                continue
            for pending in sorted(self.folder.glob(f"{self.prefix}*.pending")):
                if self.stop.is_set():
                    break
                try:
                    devices = self.client.request_once("/api/devices", timeout=5)
                    if not isinstance(devices, list) or not any(
                        str(d.get("id")) == self.device_id and d.get("sync_enabled", True) for d in devices
                    ):
                        break
                    states = self.list_states()
                    captured = pending.stem.removeprefix(self.prefix)
                    name = self.prefix + self.device + "-" + captured + ".state"
                    target = self.folder / name
                    shutil.copyfile(pending, target)
                    try:
                        if not any(s.get("file_name") == name for s in states):
                            query = urllib.parse.urlencode(
                                {
                                    "rom_id": self.rom_id,
                                    "emulator": "retroarch-" + self.core_name,
                                    "core": self.core_name,
                                    "core_version": self.digest,
                                    "device_id": self.device_id,
                                }
                            )
                            fork_states._multipart(
                                self.client, f"/api/states?{query}", "POST", [("stateFile", str(target))]
                            )
                    finally:
                        target.unlink(missing_ok=True)
                    pending.unlink(missing_ok=True)
                    old_ids = excess_states(self.list_states(), self.prefix, self.device)
                    if old_ids:
                        self.client.post_json("/api/states/delete", {"states": old_ids})
                    self.logger.info("Tender checkpoint uploaded for ROM %s", self.rom_id)
                except Exception as error:
                    self.logger.warning("Tender checkpoint upload pending: %s", error)
                    break

    def run(self):
        try:
            # pre-launch starts the watcher before RetroArch exists.
            until = time.monotonic() + 90
            while not self.stop.is_set() and time.monotonic() < until:
                self.crc = content_crc(command(self.port, "GET_STATUS"), self.stem)
                if self.crc is not None:
                    self.digest = core_digest(self.core)
                    if self.digest:
                        break
                self.stop.wait(1)
            if not self.digest or self.stop.is_set():
                return
            self.restore_latest()
            self.wake.set()  # retry a checkpoint left by an offline session
            try:
                self.monitor = subprocess.Popen(
                    [
                        "dbus-monitor",
                        "--system",
                        "type='signal',interface='org.freedesktop.login1.Manager',member='PrepareForSleep'",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                self.acquire_inhibitor()
            except OSError:
                self.monitor = None
            deadline = time.monotonic() + INTERVAL
            buffer = b""
            while not self.stop.is_set() and self.enabled():
                if self.monitor and self.monitor.poll() is None:
                    ready, _, _ = select.select([self.monitor.stdout], [], [], 1)
                    if ready:
                        buffer += os.read(self.monitor.stdout.fileno(), 4096)
                        lines = buffer.split(b"\n")
                        buffer = lines.pop()
                        for line in lines:
                            if b"boolean true" in line:
                                # logind normally gives delay inhibitors five seconds.
                                sleep_deadline = time.monotonic() + 4.5
                                pending = self.capture_now(force_flush=True)
                                while (
                                    (pending and pending.exists())
                                    or (self.flush_future and not self.flush_future.done())
                                ) and time.monotonic() < sleep_deadline:
                                    self.stop.wait(0.1)
                                    if self.stop.is_set():
                                        break
                                self.release_inhibitor()
                                deadline = time.monotonic() + INTERVAL
                            elif b"boolean false" in line:
                                self.acquire_inhibitor()
                                self.wake.set()
                else:
                    self.release_inhibitor()
                    self.stop.wait(1)
                if time.monotonic() >= deadline:
                    self.capture_now()
                    deadline = time.monotonic() + INTERVAL
        except Exception as error:
            self.logger.warning("Tender checkpoint watcher stopped: %s", error)
        finally:
            self.release_inhibitor()
            if self.monitor:
                self.monitor.terminate()

    def start(self):
        self.upload_thread.start()
        self.capture_thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.capture_thread.join(timeout=1)


def start(home, rom_id, stem, core, port, client, logger, enabled, device_id, on_flush=None):
    stop(rom_id)
    worker = CheckpointWorker(home, rom_id, stem, core, port, client, logger, enabled, device_id, on_flush)
    _workers[rom_id] = worker
    worker.start()


def stop(rom_id):
    worker = _workers.pop(rom_id, None)
    if worker:
        worker.close()
