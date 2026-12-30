"""A loopback RetroAchievements bridge with durable offline game data.

Offline unlocks are local; queued awards are sent to the RomM-only ingestion
endpoint, which rejects official hashes. Normal online requests use RomM RA.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PORT = 55358
LOCAL_HOST = f"http://127.0.0.1:{PORT}"
READS = {"login2", "gameid", "achievementsets", "patch", "startsession", "unlocks"}
MEDIA = re.compile(r"^/(?:Badge|Images|UserPic)/[A-Za-z0-9_.-]+\.png$")
MAX_RESPONSE = 16 << 20
_server = None
_bridge = None


def key_for(fields):
    kind = fields.get("r", "")
    if kind == "gameid":
        parts = [kind, fields.get("m", "").lower()]
    elif kind == "login2":
        parts = [kind, fields.get("u", "").lower(), fields.get("t", ""), fields.get("p", "")]
    else:
        parts = [
            kind,
            fields.get("u", "").lower(),
            fields.get("t", ""),
            fields.get("g", ""),
            fields.get("m", "").lower(),
            fields.get("h", ""),
        ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def account(fields):
    return hashlib.sha256((fields.get("u", "").lower() + "\0" + fields.get("t", "")).encode()).hexdigest()


def failure(message):
    return {"Success": False, "Error": message}


class Bridge:
    def __init__(self, folder: Path, upstream: str):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = folder / "cache.sqlite"
        self.upstream = upstream.rstrip("/")
        self.lock = threading.RLock()
        self.retry_lock = threading.Lock()
        self.down_until = 0.0
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, body BLOB);
                CREATE TABLE IF NOT EXISTS games (hash TEXT PRIMARY KEY, game INTEGER);
                CREATE TABLE IF NOT EXISTS definitions (game INTEGER, achievement INTEGER, points INTEGER,
                    PRIMARY KEY(game,achievement));
                CREATE TABLE IF NOT EXISTS sessions (account TEXT PRIMARY KEY, game INTEGER, hash TEXT);
                CREATE TABLE IF NOT EXISTS awards (account TEXT, game INTEGER, achievement INTEGER,
                    hardcore INTEGER, stamp INTEGER, request TEXT, sent INTEGER DEFAULT 0,
                    PRIMARY KEY(account,game,achievement,hardcore));
                CREATE TABLE IF NOT EXISTS media (path TEXT PRIMARY KEY, data BLOB);
            """)
        os.chmod(self.db_path, 0o600)

    def connect(self):
        return sqlite3.connect(self.db_path, timeout=10)

    def request(self, path, fields=None, user_agent="Tender/OfflineRA"):
        data = urllib.parse.urlencode(fields).encode() if fields is not None else None
        req = urllib.request.Request(self.upstream + path, data=data, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(req, timeout=3) as response:
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("RA response too large")
        return raw

    def game(self, db, fields):
        game = fields.get("g", "")
        h = fields.get("m", "").lower()
        if h:
            row = db.execute("SELECT game FROM games WHERE hash=?", (h,)).fetchone()
            if row:
                return row[0]
        if game.isdigit():
            return int(game)
        row = db.execute("SELECT game FROM sessions WHERE account=?", (account(fields),)).fetchone()
        return row[0] if row else 0

    def remember(self, db, fields, reply):
        kind = fields.get("r")
        game = self.game(db, fields)
        if kind == "gameid":
            game = int(reply.get("GameID") or reply.get("GameId") or 0)
            if game and fields.get("m"):
                db.execute("INSERT OR REPLACE INTO games VALUES (?,?)", (fields["m"].lower(), game))
        if kind in {"achievementsets", "patch"}:
            patch = reply.get("PatchData") or {}
            game = int(reply.get("GameId") or patch.get("ID") or game)
            if game and fields.get("m"):
                db.execute("INSERT OR REPLACE INTO games VALUES (?,?)", (fields["m"].lower(), game))
            achievements = list(patch.get("Achievements") or [])
            for item in reply.get("Sets") or []:
                if item.get("Type", "core") == "core":
                    achievements.extend(item.get("Achievements") or [])
            for a in achievements:
                if a.get("ID"):
                    db.execute(
                        "INSERT OR REPLACE INTO definitions VALUES (?,?,?)",
                        (game, int(a["ID"]), int(a.get("Points") or 0)),
                    )
        if kind == "startsession" and game:
            db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?,?)", (account(fields), game, fields.get("m", "")))
        if kind in READS:
            db.execute("INSERT OR REPLACE INTO responses VALUES (?,?)", (key_for(fields), json.dumps(reply)))
            if kind == "login2" and reply.get("Token"):
                token_fields = {"r": "login2", "u": fields.get("u", ""), "t": reply["Token"]}
                db.execute("INSERT OR REPLACE INTO responses VALUES (?,?)", (key_for(token_fields), json.dumps(reply)))

    def add_local_unlocks(self, db, fields, reply):
        if fields.get("r") not in {"startsession", "unlocks"}:
            return reply
        game = self.game(db, fields)
        rows = db.execute(
            "SELECT achievement,hardcore,stamp FROM awards WHERE account=? AND game=?", (account(fields), game)
        ).fetchall()
        if fields.get("r") == "startsession":
            for key, mode in (("Unlocks", 0), ("HardcoreUnlocks", 1)):
                saved = {int(item["ID"]): item for item in reply.get(key) or []}
                for achievement, hardcore, stamp in rows:
                    if mode == 0 or hardcore:
                        saved.setdefault(achievement, {"ID": achievement, "When": stamp})
                reply[key] = list(saved.values())
            reply["ServerNow"] = int(time.time())
        else:
            ids = set(reply.get("UserUnlocks") or [])
            ids.update(a for a, hardcore, _ in rows if fields.get("h") != "1" or hardcore)
            reply["UserUnlocks"] = sorted(ids)
        return reply

    def offline(self, db, fields):
        kind = fields.get("r")
        if kind == "ping":
            return {"Success": True}
        if kind in READS:
            row = db.execute("SELECT body FROM responses WHERE key=?", (key_for(fields),)).fetchone()
            if row:
                reply = json.loads(row[0])
                if kind == "startsession":
                    self.remember(db, fields, reply)
                return self.add_local_unlocks(db, fields, reply)
            return failure("Offline: open this game online once to cache its achievements")
        if kind == "awardachievement":
            game = self.game(db, fields)
            session = db.execute("SELECT game,hash FROM sessions WHERE account=?", (account(fields),)).fetchone()
            try:
                achievement = int(fields.get("a", ""))
            except ValueError:
                return failure("Invalid achievement")
            if (
                not session
                or session[0] != game
                or not db.execute(
                    "SELECT 1 FROM definitions WHERE game=? AND achievement=?", (game, achievement)
                ).fetchone()
            ):
                return failure("Offline: achievement set not cached")
            if fields.get("m") and session[1] and fields["m"].lower() != session[1].lower():
                return failure("Offline: game hash changed")
            mode = int(fields.get("h") == "1")
            payload = dict(fields)
            payload["m"] = fields.get("m") or session[1]
            db.execute(
                "INSERT OR IGNORE INTO awards VALUES (?,?,?,?,?,?,0)",
                (account(fields), game, achievement, mode, int(time.time()), json.dumps(payload)),
            )
            score, count = db.execute(
                "SELECT COALESCE(SUM(points),0), COUNT(*) FROM definitions WHERE game=? AND achievement IN "
                "(SELECT achievement FROM awards WHERE account=? AND game=? AND hardcore>=?)",
                (game, account(fields), game, mode),
            ).fetchone()
            total = db.execute("SELECT COUNT(*) FROM definitions WHERE game=?", (game,)).fetchone()[0]
            return {
                "Success": True,
                "AchievementID": achievement,
                "Score": score,
                "SoftcoreScore": score,
                "AchievementsRemaining": max(0, total - count),
            }
        return failure("Offline: request unavailable")

    def handle(self, fields, user_agent="Tender/OfflineRA"):
        if time.monotonic() >= self.down_until:
            try:
                reply = json.loads(self.request("/dorequest.php", fields, user_agent))
            except urllib.error.HTTPError as error:
                if error.code < 500:
                    try:
                        return json.loads(error.read(MAX_RESPONSE))
                    except ValueError:
                        return failure(f"RA HTTP {error.code}")
                self.down_until = time.monotonic() + 5
            except (OSError, ValueError, urllib.error.URLError):
                self.down_until = time.monotonic() + 5
            else:
                if reply.get("Success"):
                    with self.lock, self.connect() as db:
                        self.remember(db, fields, reply)
                        self.add_local_unlocks(db, fields, reply)
                    self.retry_async()
                return reply
        with self.lock, self.connect() as db:
            return self.offline(db, fields)

    def retry_async(self):
        if not self.retry_lock.acquire(blocking=False):
            return
        threading.Thread(target=self.retry, daemon=True).start()

    def retry(self):
        try:
            with self.lock, self.connect() as db:
                rows = db.execute("SELECT rowid,request FROM awards WHERE sent=0 ORDER BY stamp LIMIT 100").fetchall()
            for row_id, payload in rows:
                try:
                    reply = json.loads(self.request("/offline-award", json.loads(payload)))
                except (OSError, ValueError, urllib.error.URLError):
                    break
                if reply.get("Success") or reply.get("LocalOnly"):
                    with self.lock, self.connect() as db:
                        db.execute("UPDATE awards SET sent=1 WHERE rowid=?", (row_id,))
                else:
                    break
        finally:
            self.retry_lock.release()

    def media(self, path):
        if not MEDIA.fullmatch(path):
            return None
        with self.connect() as db:
            row = db.execute("SELECT data FROM media WHERE path=?", (path,)).fetchone()
            if row:
                return row[0]
        try:
            data = self.request(path)
        except (OSError, ValueError, urllib.error.URLError):
            return None
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO media VALUES (?,?)", (path, data))
        return data

    def local_urls(self, value):
        if isinstance(value, dict):
            return {k: self.local_urls(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.local_urls(v) for v in value]
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            path = urllib.parse.urlsplit(value).path
            suffix = re.search(r"/(?:Badge|Images|UserPic)/[A-Za-z0-9_.-]+\.png$", path)
            if suffix:
                return LOCAL_HOST + suffix.group()
        return value


def start(home: str, upstream: str) -> str:
    global _server, _bridge
    if _server is not None and _bridge.upstream == upstream.rstrip("/"):
        return LOCAL_HOST
    stop()
    host_hash = hashlib.sha256(upstream.encode()).hexdigest()[:16]
    bridge = Bridge(Path(home) / ".config/romm-tender/offline-ra" / host_hash, upstream)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.dispatch()

        def do_POST(self):
            self.dispatch()

        def dispatch(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/dorequest.php":
                length = int(self.headers.get("Content-Length") or 0)
                if length > 65536:
                    self.send_error(413)
                    return
                body = self.rfile.read(length).decode("utf-8", "replace")
                fields = dict(urllib.parse.parse_qsl(url.query) + urllib.parse.parse_qsl(body))
                data = json.dumps(
                    bridge.local_urls(bridge.handle(fields, self.headers.get("User-Agent", "Tender/OfflineRA")))
                ).encode()
                mime = "application/json"
            else:
                data = bridge.media(url.path)
                mime = "image/png"
                if data is None:
                    self.send_error(404)
                    return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    _server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    _bridge = bridge
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    return LOCAL_HOST


def retry_pending():
    if _bridge:
        _bridge.retry_async()


def stop():
    global _server, _bridge
    if _server:
        _server.shutdown()
        _server.server_close()
    _server = _bridge = None
