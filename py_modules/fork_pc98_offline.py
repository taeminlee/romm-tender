"""Account-scoped PC-98 achievement definitions, local evaluation and durable proof queue."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import hb_pc98_eval
import hb_pc98fs

MAX_PROOF = 6 * 1024 * 1024 - 4096
_lock = threading.RLock()
CACHE_TTL = 24 * 60 * 60


def cache_root(home: str, settings: dict[str, Any]) -> Path | None:
    url = str(settings.get("romm_url") or "").rstrip("/")
    token = settings.get("romm_api_token")
    if not home or not url or not token:
        return None
    identity = settings.get("romm_user_id") or hashlib.sha256(str(token).encode()).hexdigest()
    scope = hashlib.sha256(f"{url}|{identity}".encode()).hexdigest()[:24]
    return Path(home) / ".config/romm-tender/pc98-offline" / scope


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class OfflineGame:
    def __init__(self, root: Path, rom_id: int):
        self.rom_id = int(rom_id)
        self.folder = root / str(self.rom_id)
        self.bundle_file = self.folder / "bundle.json"
        self.bundle = read_json(self.bundle_file, {})
        self.local_earned = set(read_json(self.folder / "earned.json", []))

    def fresh(self, age=CACHE_TTL) -> bool:
        try:
            return time.time() - self.bundle_file.stat().st_mtime < age
        except OSError:
            return False

    def refresh(self, fetch, user_id=None) -> bool:
        version = self.bundle.get("version", "") if self.bundle.get("media") else ""
        reply = fetch(f"/hb/ra/pc98/offline?rom_id={self.rom_id}&media_version={version}")
        if not isinstance(reply, dict) or not reply.get("ok") or reply.get("rom_id") != self.rom_id:
            raise ValueError("Invalid offline PC-98 bundle")
        if user_id is not None and str(reply.get("user_id")) != str(user_id):
            raise ValueError("Offline PC-98 bundle belongs to another user")
        if reply.get("media") is None and reply.get("version") == self.bundle.get("version"):
            reply["media"] = self.bundle.get("media")
        write_json(self.bundle_file, reply)
        self.bundle = reply
        write_json(self.folder / "index.json", {"game_id": reply.get("game_id") if self.ready else None})
        return self.ready

    @property
    def ready(self) -> bool:
        return bool(self.bundle.get("enabled") and self.bundle.get("definition") and self.bundle.get("files"))

    @property
    def files(self):
        return self.bundle.get("files") or {}

    @property
    def known(self) -> set[int]:
        self.local_earned.update(read_json(self.folder / "earned.json", []))
        return self.local_earned | {int(row["id"]) for row in self.bundle.get("unlocks", [])}

    def changed_files(self, paths: dict[str, str]) -> dict[str, bytes]:
        definition = self.bundle["definition"]
        names = {name for region in definition["regions"] for name in region["files"]}
        files = {}
        for rel, path in paths.items():
            baseline = self.bundle["targets"].get(rel)
            if baseline is not None and os.path.isfile(path):
                files.update(hb_pc98fs.changed_targets(path, names, baseline))
        return files

    def evaluate(self, paths: dict[str, str], proof: bytes | None = None, stable=lambda: True) -> list[dict]:
        if not self.ready:
            return []
        definition = self.bundle["definition"]
        earned = set(hb_pc98_eval.earned_ids(self.rom_id, definition, self.changed_files(paths)))
        new_ids = earned - self.known
        if not stable() or not new_ids:
            return []
        # Store the exact disk snapshot before announcing the unlock. On
        # reconnect RomM re-evaluates the original evidence, even if a later
        # save has cleared the relevant flag.
        if proof and len(proof) <= MAX_PROOF:
            self.queue_proof(proof)
        with _lock:
            self.local_earned.update(read_json(self.folder / "earned.json", []))
            self.local_earned.update(new_ids)
            write_json(self.folder / "earned.json", sorted(self.local_earned))
        details = []
        for a in definition["achievements"]:
            aid = hb_pc98_eval.ACH_BASE + self.rom_id * 1000 + a["k"]
            if aid in new_ids:
                details.append(
                    {
                        "id": aid,
                        "title": a["title"],
                        "description": a["desc"],
                        "addr": f"{int(self.bundle['mailbox']) + a['k']:x}",
                    }
                )
        return details

    def _payload(self, proof: bytes):
        return {
            "rom_id": self.rom_id,
            "definition_version": self.bundle.get("version"),
            "zip": base64.b64encode(proof).decode(),
        }

    def queue_proof(self, proof: bytes) -> Path:
        digest = hashlib.sha256(proof).hexdigest()
        path = self.folder / "proofs" / (digest + ".json")
        write_json(path, self._payload(proof))
        return path

    def queue_latest(self, proof: bytes) -> None:
        if len(proof) <= MAX_PROOF:
            with _lock:
                write_json(self.folder / "latest.json", self._payload(proof))

    def record_server_unlocks(self, new: list[dict]) -> list[dict]:
        already = self.known
        fresh = [a for a in new if int(a["id"]) not in already]
        if new:
            with _lock:
                self.local_earned.update(read_json(self.folder / "earned.json", []))
                self.local_earned.update(int(a["id"]) for a in new)
                write_json(self.folder / "earned.json", sorted(self.local_earned))
        return fresh

    def queue_hash(self, md5: str) -> None:
        write_json(self.folder / "hashes" / (md5 + ".json"), {"rom_id": self.rom_id, "md5": md5})

    def register_proxy(self, md5: str) -> bool:
        import fork_ra_offline

        bundle = {k: v for k, v in self.bundle.items() if k not in {"targets", "files", "definition"}}
        bundle["local_earned"] = sorted(self.known)
        if not fork_ra_offline.register_pc98(md5, bundle):
            return False
        self.queue_hash(md5)
        return True

    def mark_save(self) -> None:
        write_json(self.folder / "save-pending.json", {"rom_id": self.rom_id})

    def clear_save(self) -> None:
        (self.folder / "save-pending.json").unlink(missing_ok=True)

    def flush(self, post_hash, post, notify=None, limit=10) -> bool:
        for path in sorted((self.folder / "hashes").glob("*.json"))[:limit]:
            payload = read_json(path)
            try:
                reply = post_hash(payload)
            except Exception:
                # A rejected re-link does not prevent authenticated disk proof
                # submission, whose identity is the RomM ROM id.
                continue
            if not isinstance(reply, dict) or not reply.get("ok"):
                continue
            import fork_ra_offline

            fork_ra_offline.mark_pc98_registered(payload["md5"])
            path.unlink(missing_ok=True)
        for path in sorted((self.folder / "proofs").glob("*.json"))[:limit]:
            reply = post(read_json(path))
            if not isinstance(reply, dict) or not reply.get("ok"):
                return False
            new = self.record_server_unlocks(reply.get("new") or [])
            if new and notify:
                notify(new)
            with _lock:
                latest = self.folder / "latest.json"
                if read_json(latest) == read_json(path):
                    latest.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
        latest = self.folder / "latest.json"
        payload = read_json(latest)
        if payload:
            reply = post(payload)
            if not isinstance(reply, dict) or not reply.get("ok"):
                return False
            new = self.record_server_unlocks(reply.get("new") or [])
            if new and notify:
                notify(new)
            with _lock:
                if read_json(latest) == payload:
                    latest.unlink(missing_ok=True)
        return True


def needs_refresh(root: Path, rom_id: int) -> bool:
    try:
        return time.time() - (root / str(rom_id) / "bundle.json").stat().st_mtime >= CACHE_TTL
    except OSError:
        return True


def cached_game_id(root: Path | None, rom_id: int) -> int | None:
    if root is None:
        return None
    return (read_json(root / str(rom_id) / "index.json", {}) or {}).get("game_id")


def cached_games(root: Path) -> list[OfflineGame]:
    result = []
    for path in root.glob("*"):
        if not path.is_dir() or not path.name.isdigit():
            continue
        if (
            (path / "latest.json").is_file()
            or (path / "save-pending.json").is_file()
            or next((path / "hashes").glob("*.json"), None)
            or next((path / "proofs").glob("*.json"), None)
        ):
            result.append(OfflineGame(root, int(path.name)))
    return result


def cached_achievement_view(root: Path | None, rom_id: int) -> dict | None:
    if root is None:
        return None
    game = OfflineGame(root, rom_id)
    if not game.ready:
        return None
    bundle = game.bundle
    media = bundle.get("media") or {}
    achievements = []
    for entry in (bundle.get("achievementsets") or {}).get("Sets", []):
        for a in entry.get("Achievements", []):
            badge = a.get("BadgeName", "")

            def badge_url(suffix):
                data = media.get(badge + suffix + ".png")
                return "data:image/png;base64," + data if data else ""

            achievements.append(
                {
                    "ra_id": int(a["ID"]),
                    "badge_id": badge,
                    "title": a.get("Title", ""),
                    "description": a.get("Description", ""),
                    "points": int(a.get("Points", 0)),
                    "badge_url": badge_url(""),
                    "badge_url_lock": badge_url("_lock"),
                    "display_order": len(achievements),
                    "type": a.get("Type") or "",
                    "num_awarded": 0,
                    "num_awarded_hardcore": 0,
                }
            )
    from datetime import datetime, timezone

    dates = {}
    import fork_ra_offline

    native = fork_ra_offline.pc98_local_awards(int(bundle["game_id"]), str(bundle["user"]))
    for record in [*bundle.get("unlocks", []), *native]:
        date = datetime.fromtimestamp(record["ts"], timezone.utc).isoformat()
        earned = dates.setdefault(int(record["id"]), {"id": str(record["id"]), "date": date, "date_hardcore": None})
        if record.get("hardcore"):
            earned["date_hardcore"] = date
    for aid in game.known:
        dates.setdefault(aid, {"id": str(aid), "date": "Offline", "date_hardcore": None})
    return {
        "success": True,
        "achievements": achievements,
        "progress": {
            "success": True,
            "earned": len(dates),
            "earned_hardcore": sum(bool(a["date_hardcore"]) for a in dates.values()),
            "total": len(achievements),
            "earned_achievements": list(dates.values()),
            "stale": True,
        },
    }
