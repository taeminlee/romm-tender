"""Fork addition (0.33.1-msu23): Eden Switch saves to and from RomM, one zip per game."""

import os
import shutil
import zipfile

import fork_eden_saves as es

TID = "01001110232DA000"
ME = "A" * 32
OTHER = "B" * 32


def _save(data, user=ME, files=None):
    d = os.path.join(es.save_root(str(data)), user, TID)
    os.makedirs(d, exist_ok=True)
    for name, body in (files or {"save.dat": b"v1"}).items():
        with open(os.path.join(d, name), "wb") as f:
            f.write(body)
    return d


class Api:
    def __init__(self, tmp):
        self.tmp = tmp
        self.saves = []
        self.blobs = {}
        self.uploads = 0

    def list_saves(self, rom_id):
        return list(self.saves)

    def upload_save(self, rom_id, path, emulator, autocleanup_limit=None):
        self.uploads += 1
        sid = 100 + self.uploads
        with open(path, "rb") as f:
            self.blobs[sid] = f.read()
        rec = {
            "id": sid,
            "emulator": emulator,
            "file_name": os.path.basename(path),
            "updated_at": f"2026-12-08T10:0{self.uploads}:00Z",
        }
        self.saves.append(rec)
        return rec

    def download_save(self, sid, dest):
        with open(dest, "wb") as f:
            f.write(self.blobs[sid])


def test_upload_only_when_changed(tmp_path):
    data = tmp_path / "eden"
    api = Api(tmp_path)
    assert es.after_exit(str(data), TID, 93, api)["reason"] == "no_save"
    _save(data)
    assert es.after_exit(str(data), TID, 93, api)["uploaded"] is True
    assert es.after_exit(str(data), TID, 93, api)["reason"] == "unchanged"
    _save(data, files={"save.dat": b"v2"})
    assert es.after_exit(str(data), TID, 93, api)["uploaded"] is True
    with zipfile.ZipFile(__import__("io").BytesIO(api.blobs[102])) as z:
        assert z.namelist() == [f"{ME}/{TID}/save.dat"]


def test_launch_restores_a_newer_server_save_and_backs_up(tmp_path):
    a, b = tmp_path / "deckA", tmp_path / "deckB"
    api = Api(tmp_path)
    _save(a, files={"save.dat": b"from A"})
    es.after_exit(str(a), TID, 93, api)
    _save(b, user=OTHER, files={"save.dat": b"old B"})
    os.utime(os.path.join(es.save_root(str(b)), OTHER, TID, "save.dat"), (0, 0))
    r = es.before_launch(str(b), TID, 93, api)
    assert r["downloaded"] is True
    # A's profile id is unknown on B, so it lands in B's only profile.
    with open(os.path.join(es.save_root(str(b)), OTHER, TID, "save.dat"), "rb") as f:
        assert f.read() == b"from A"
    assert not os.path.exists(os.path.join(es.save_root(str(b)), ME))
    assert len(os.listdir(b / ".tender-save-backups")) == 1
    assert es.before_launch(str(b), TID, 93, api)["reason"] == "up_to_date"


def test_launch_keeps_local_progress_not_yet_uploaded(tmp_path):
    data = tmp_path / "eden"
    api = Api(tmp_path)
    _save(data, files={"save.dat": b"v1"})
    es.after_exit(str(data), TID, 93, api)
    api.saves.append({"id": 200, "emulator": "eden", "file_name": "x.zip", "updated_at": "2026-12-09T00:00:00Z"})
    _save(data, files={"save.dat": b"played offline"})
    assert es.before_launch(str(data), TID, 93, api)["reason"] == "local_changed"


def test_first_sync_keeps_a_newer_local_save(tmp_path):
    data = tmp_path / "eden"
    api = Api(tmp_path)
    api.saves.append({"id": 5, "emulator": "eden", "file_name": "x.zip", "updated_at": "2000-01-01T00:00:00Z"})
    _save(data)
    assert es.before_launch(str(data), TID, 93, api)["reason"] == "local_newer"


def test_unpack_ignores_foreign_and_unsafe_entries(tmp_path):
    data = tmp_path / "eden"
    z = tmp_path / "s.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(f"{ME}/{TID}/ok.dat", b"1")
        zf.writestr(f"{ME}/0100000000000000/other.dat", b"2")
        zf.writestr(f"{ME}/{TID}/../../escape.dat", b"3")
        zf.writestr("notauser/x/y", b"4")
    assert es.unpack(str(data), TID, str(z)) == 1
    assert os.listdir(os.path.join(es.save_root(str(data)), ME, TID)) == ["ok.dat"]
    assert not (tmp_path / "escape.dat").exists()
    shutil.rmtree(data)


def test_other_emulators_saves_are_ignored(tmp_path):
    api = Api(tmp_path)
    api.saves.append({"id": 9, "emulator": "ryujinx", "file_name": "a.zip", "updated_at": "2030-01-01T00:00:00Z"})
    assert es.before_launch(str(tmp_path / "eden"), TID, 93, api)["reason"] == "none_on_server"
