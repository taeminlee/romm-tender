"""Fork addition (0.33.2-msu35): PC-98 disk changes sent while the game runs (RomM RA)."""

import base64
import io
import json
import os
import zipfile

import fork_pc98_live as live
import fork_pc98_saves as saves

BLOCK = saves.BLOCK


def _image(tmp_path, blocks=3):
    p = tmp_path / "game.hdi"
    p.write_bytes(b"\0" * (BLOCK * blocks))
    files = {"game.hdi": {"base": "b", "size": BLOCK * blocks, "blocks": [saves._bh(b"\0" * BLOCK)] * blocks}}
    return str(p), files


def _watcher(tmp_path, answers=None):
    path, files = _image(tmp_path)
    sent, shown = [], []

    def post(payload):
        sent.append(payload)
        return answers.pop(0) if answers else {"ok": True, "new": []}

    w = live.Watcher(7, files, {"game.hdi": path}, post, shown.append, poll=0.01, settle=0.01)
    return w, path, sent, shown


def _write(path, off, data):
    with open(path, "r+b") as f:
        f.seek(off)
        f.write(data)
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def _manifest(payload):
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(payload["zip"]))) as z:
        return json.loads(z.read("manifest.json"))


def test_nothing_sent_while_the_image_is_unchanged(tmp_path):
    w, _, sent, _ = _watcher(tmp_path)
    assert w.check() is False
    assert sent == []


def test_changed_blocks_are_sent_once(tmp_path):
    w, path, sent, _ = _watcher(tmp_path)
    _write(path, BLOCK + 10, b"\x01\x02")
    assert w.check() is True
    assert sent[0]["rom_id"] == 7
    assert _manifest(sent[0])["files"]["game.hdi"]["blocks"] == [1]
    assert w.check() is False  # same stamp
    _write(path, BLOCK + 10, b"\x01\x02")  # touched but same content
    assert w.check() is False
    assert len(sent) == 1


def test_new_unlocks_are_shown(tmp_path):
    w, path, _, shown = _watcher(tmp_path, answers=[{"ok": True, "new": [{"title": "회상 1"}]}])
    _write(path, 0, b"\x05")
    w.check()
    assert shown == [[{"title": "회상 1"}]]


def test_stop_sends_what_is_left(tmp_path):
    w, path, sent, _ = _watcher(tmp_path)
    w.start()
    w.stop(final=False)
    _write(path, 2 * BLOCK, b"\x09")
    w.stop(final=True)
    assert _manifest(sent[-1])["files"]["game.hdi"]["blocks"] == [2]


def test_start_needs_ra_enabled(tmp_path):
    path, _ = _image(tmp_path)

    def fetch(p):
        if p == "/hb/deck/ra-config":
            return {"ok": True, "enabled": False}
        raise AssertionError(p)

    r = live.start(7, path, None, fetch, lambda p: {}, lambda n: None)
    assert r == {"started": False, "reason": "disabled"}


# msu38: RetroArch's own popups through the mailbox byte


class _FakeRetroArch:
    """A UDP listener that answers READ_CORE_RAM like RetroArch and records WRITE_CORE_RAM."""

    def __init__(self, loaded=True):
        import socket
        import threading

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.loaded, self.writes = loaded, []
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        while True:
            try:
                data, peer = self.sock.recvfrom(4096)
            except OSError:
                return
            parts = data.decode().split()
            if parts[0] == "READ_CORE_RAM":
                self.sock.sendto(f"READ_CORE_RAM {parts[1]} {'00' if self.loaded else '-1'}".encode(), peer)
            elif parts[0] == "WRITE_CORE_RAM":
                self.writes.append((parts[1], parts[2]))

    def close(self):
        self.sock.close()


def _wait(cond):
    import time

    for _ in range(200):
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_launch_md5_is_the_whole_file_like_rcheevos(tmp_path, monkeypatch):
    import hashlib

    p = tmp_path / "game.hdi"
    p.write_bytes(b"abc" * 1000)
    assert live.launch_md5(str(p)) == hashlib.md5(b"abc" * 1000).hexdigest()
    monkeypatch.setattr(live, "RC_HASH_LIMIT", 100)  # only the first 64 MiB count
    assert live.launch_md5(str(p)) == hashlib.md5((b"abc" * 1000)[:100]).hexdigest()


def test_m3u_means_its_first_entry(tmp_path):
    (tmp_path / "disk1.hdi").write_bytes(b"1")
    (tmp_path / "disk2.hdi").write_bytes(b"2")
    m = tmp_path / "game.m3u"
    m.write_text("# list\n\ndisk1.hdi\ndisk2.hdi\n")
    assert live.hashed_file(str(m)) == str(tmp_path / "disk1.hdi")
    m.write_text("missing.hdi\n")
    assert live.hashed_file(str(m)) is None
    assert live.launch_md5(str(tmp_path / "nothing.hdi")) is None


def test_unlock_goes_to_retroarch_when_it_has_the_set(tmp_path):
    ra = _FakeRetroArch()
    try:
        w, path, _, shown = _watcher(
            tmp_path, answers=[{"ok": True, "new": [{"title": "회상 1", "addr": "2ff004"}, {"title": "옛 서버"}]}]
        )
        w.mailbox = live.Mailbox(ra.port)
        _write(path, 0, b"\x05")
        w.check()
        assert _wait(lambda: ra.writes == [("2ff004", "01")])
        assert shown == [[{"title": "옛 서버"}]]  # no address: still the toast
    finally:
        ra.close()


def test_toast_when_retroarch_has_no_achievements_loaded(tmp_path):
    ra = _FakeRetroArch(loaded=False)
    try:
        w, path, _, shown = _watcher(tmp_path, answers=[{"ok": True, "new": [{"title": "회상 1", "addr": "2ff004"}]}])
        w.mailbox = live.Mailbox(ra.port)
        _write(path, 0, b"\x05")
        w.check()
        assert shown == [[{"title": "회상 1", "addr": "2ff004"}]]
        assert ra.writes == []
    finally:
        ra.close()


def test_toast_when_nothing_listens():
    mb = live.Mailbox(9, timeout=0.05)  # discard port: no RetroArch there
    assert mb.award("2ff004") is False
    assert mb.award("2ff004; QUIT") is False


def test_start_links_the_launch_hash_only_when_the_server_supports_it(tmp_path):
    import hashlib

    path, files = _image(tmp_path)
    cfg = {"ok": True, "enabled": True, "pc98_mailbox": True}

    def fetch(p):
        if p == "/hb/deck/ra-config":
            return cfg
        if p.startswith("/hb/deck/disk-hashes"):
            return {"block": BLOCK, "files": files}
        raise AssertionError(p)

    hashes = []

    def post_hash(payload):
        hashes.append(payload)
        return {"ok": True, "game_id": 98000007}

    r = live.start(7, path, None, fetch, lambda p: {}, lambda n: None, None, post_hash, 55355)
    live.stop(7)
    assert r["started"] is True and r["retroarch_popups"] is True
    with open(path, "rb") as f:
        assert hashes == [{"rom_id": 7, "md5": hashlib.md5(f.read()).hexdigest()}]

    cfg.pop("pc98_mailbox")  # older server: nothing posted, toasts only
    r = live.start(7, path, None, fetch, lambda p: {}, lambda n: None, None, post_hash, 55355)
    live.stop(7)
    assert r["retroarch_popups"] is False and len(hashes) == 1

    cfg["pc98_mailbox"] = True  # no set for this ROM: the server says no

    def refuse(payload):
        raise OSError("400")

    r = live.start(7, path, None, fetch, lambda p: {}, lambda n: None, None, refuse, 55355)
    live.stop(7)
    assert r["retroarch_popups"] is False
