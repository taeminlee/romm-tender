"""Fork addition (0.33.1-msu31): PC-98 saves carried as disk-image block changes."""

import base64
import hashlib
import io
import os
import zipfile

import fork_pc98_saves as ps

B = ps.BLOCK
REL = "Game.hdi"


def _image(seed=0, blocks=4):
    return b"".join(bytes([(seed + i) % 251]) * B for i in range(blocks))


def _hashes(data):
    hs = [hashlib.sha256(data[i : i + B]).hexdigest()[:16] for i in range(0, len(data), B)]
    return {"size": len(data), "blocks": hs, "base": hashlib.sha256("".join(hs).encode()).hexdigest()[:24]}


class Server:
    """Fake RomM saves API + hb disk endpoints over one pristine image."""

    def __init__(self, pristine):
        self.pristine = pristine
        self.saves = []
        self.blob = {}
        self.block_requests = []

    # hb add-on
    def fetch(self, path):
        if path.startswith("/hb/deck/disk-hashes"):
            return {"block": B, "files": {REL: _hashes(self.pristine)}}
        if path.startswith("/hb/deck/disk-blocks"):
            idx = [int(x) for x in path.split("&i=")[1].split(",")]
            self.block_requests.extend(idx)
            return {"blocks": {str(i): base64.b64encode(self.pristine[i * B : (i + 1) * B]).decode() for i in idx}}
        raise AssertionError(path)

    # RomM saves API
    def list_saves(self, rom_id):
        return list(self.saves)

    def upload_save(self, rom_id, path, emulator, autocleanup_limit=None):
        sid = len(self.saves) + 1
        with open(path, "rb") as f:
            self.blob[sid] = f.read()
        rec = {"id": sid, "emulator": emulator, "file_name": os.path.basename(path), "updated_at": f"2026-12-1{sid}"}
        self.saves.append(rec)
        return rec

    def download_save(self, save_id, dest):
        with open(dest, "wb") as f:
            f.write(self.blob[save_id])


def _deck(tmp_path, name, data):
    home = tmp_path / name
    d = home / "roms"
    d.mkdir(parents=True)
    p = d / REL
    p.write_bytes(data)
    return str(home), str(p)


def _play(path, block, byte):
    with open(path, "r+b") as f:
        f.seek(block * B + 10)
        f.write(bytes([byte]) * 100)


def test_upload_only_changed_blocks_then_restore_on_another_deck(tmp_path):
    pristine = _image()
    srv = Server(pristine)
    home_a, img_a = _deck(tmp_path, "a", pristine)
    assert ps.after_exit(home_a, 7, img_a, None, srv, srv.fetch)["reason"] == "pristine"
    _play(img_a, 2, 0xAA)
    r = ps.after_exit(home_a, 7, img_a, None, srv, srv.fetch)
    assert r["uploaded"] and r["blocks"] == 1
    with zipfile.ZipFile(io.BytesIO(srv.blob[1])) as z:
        assert len(z.read("blocks/0.bin")) == B
    assert ps.after_exit(home_a, 7, img_a, None, srv, srv.fetch)["reason"] == "unchanged"

    home_b, img_b = _deck(tmp_path, "b", pristine)
    r = ps.before_launch(home_b, 7, img_b, None, srv, srv.fetch)
    assert r["downloaded"]
    with open(img_a, "rb") as fa, open(img_b, "rb") as fb:
        assert fa.read() == fb.read()
    assert ps.before_launch(home_b, 7, img_b, None, srv, srv.fetch)["reason"] == "up_to_date"


def test_restore_resets_blocks_the_save_does_not_have(tmp_path):
    pristine = _image()
    srv = Server(pristine)
    home_a, img_a = _deck(tmp_path, "a", pristine)
    _play(img_a, 1, 0x11)
    ps.after_exit(home_a, 7, img_a, None, srv, srv.fetch)
    home_b, img_b = _deck(tmp_path, "b", pristine)
    ps.after_exit(home_b, 7, img_b, None, srv, srv.fetch)  # nothing to upload, records nothing
    # B synced earlier (state says pristine), then A uploads a newer save touching block 1
    st = ps._load_state(home_b)
    st["7"] = {"save_id": 0, "updated_at": "x", "hash": ps.changes_hash({})}
    ps._save_state(home_b, st)
    r = ps.before_launch(home_b, 7, img_b, None, srv, srv.fetch)
    assert r["downloaded"]
    # now B plays block 3 and uploads; A comes back: block 1 (A's local, not in B's save) is reset from pristine
    _play(img_b, 3, 0x33)
    ps.after_exit(home_b, 7, img_b, None, srv, srv.fetch)
    r = ps.before_launch(home_a, 7, img_a, None, srv, srv.fetch)
    assert r["downloaded"]
    with open(img_a, "rb") as fa, open(img_b, "rb") as fb:
        assert fa.read() == fb.read()


def test_local_unsynced_progress_is_not_overwritten(tmp_path):
    pristine = _image()
    srv = Server(pristine)
    home_a, img_a = _deck(tmp_path, "a", pristine)
    _play(img_a, 0, 0x01)
    ps.after_exit(home_a, 7, img_a, None, srv, srv.fetch)
    home_b, img_b = _deck(tmp_path, "b", pristine)
    _play(img_b, 2, 0xEE)  # played on B before it ever synced
    r = ps.before_launch(home_b, 7, img_b, None, srv, srv.fetch)
    assert r["reason"] == "local_unsynced"
    with open(img_b, "rb") as f:
        f.seek(2 * B + 10)
        assert f.read(1) == b"\xee"


def test_save_for_another_image_version_is_refused(tmp_path):
    pristine = _image()
    srv = Server(pristine)
    home_a, img_a = _deck(tmp_path, "a", pristine)
    _play(img_a, 0, 0x01)
    ps.after_exit(home_a, 7, img_a, None, srv, srv.fetch)
    srv.pristine = _image(seed=9)  # the server's image was replaced
    home_b, img_b = _deck(tmp_path, "b", srv.pristine)
    r = ps.before_launch(home_b, 7, img_b, None, srv, srv.fetch)
    assert not r["downloaded"] and "another version" in r["reason"]


def test_folder_rom_paths_stay_inside_the_folder(tmp_path):
    d = tmp_path / "Zenith.cmd"
    d.mkdir()
    assert ps.local_path(str(d / "Zenith.cmd"), str(d), "Zenith.hdi") == os.path.realpath(d / "Zenith.hdi")
    assert ps.local_path(str(d / "Zenith.cmd"), str(d), "../evil.hdi") is None
