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
    files = {"game.hdi": {"base": "b", "size": BLOCK * blocks,
                          "blocks": [saves._bh(b"\0" * BLOCK)] * blocks}}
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
    path, files = _image(tmp_path)

    def fetch(p):
        if p == "/hb/deck/ra-config":
            return {"ok": True, "enabled": False}
        raise AssertionError(p)

    r = live.start(7, path, None, fetch, lambda p: {}, lambda n: None)
    assert r == {"started": False, "reason": "disabled"}
