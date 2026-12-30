import logging

import fork_autostates as auto


def state_dir(tmp_path):
    path = tmp_path / "retrodeck" / "states" / "gba"
    path.mkdir(parents=True)
    return path


def test_status_identifies_exact_game():
    assert auto.content_crc("GET_STATUS PLAYING gba,Rhythm Tengoku,crc32=aabbccdd", "Rhythm Tengoku") == "aabbccdd"
    assert auto.matches_content("GET_STATUS PAUSED gba,Rhythm Tengoku.gba,crc32=aabbccdd", "Rhythm Tengoku")
    assert not auto.matches_content("GET_STATUS PLAYING gba,Other,crc32=aabbccdd", "Rhythm Tengoku")


def test_capture_explicit_slot_preserves_manual_state(tmp_path, monkeypatch):
    directory = state_dir(tmp_path)
    manual = directory / "Game.state1"
    manual.write_bytes(b"manual")
    commands = []

    def reply(_port, text, _timeout=1):
        commands.append(text)
        if text == "GET_STATUS":
            return "GET_STATUS PLAYING gba,Game,crc32=1234"
        if text == "SAVE_STATE_SLOT 900000":
            (directory / "Game.state900000").write_bytes(b"checkpoint")
            return "OK"
        return "OK"

    monkeypatch.setattr(auto, "command", reply)
    target = tmp_path / "checkpoint.pending"
    assert auto.capture(str(tmp_path), "Game", 55355, 900000, target)
    assert target.read_bytes() == b"checkpoint"
    assert manual.read_bytes() == b"manual"
    assert not (directory / "Game.state900000").exists()
    assert "SAVE_STATE" not in commands


def test_legacy_capture_when_no_manual_states(tmp_path, monkeypatch):
    directory = state_dir(tmp_path)

    def reply(_port, text, _timeout=1):
        if text == "GET_STATUS":
            return "GET_STATUS PLAYING gba,Game,crc32=1234"
        if text.startswith("SAVE_STATE_SLOT"):
            return "ERROR unsupported"
        if text == "SAVE_STATE":
            (directory / "Game.state").write_bytes(b"old-core-checkpoint")
        return None

    monkeypatch.setattr(auto, "command", reply)
    target = tmp_path / "checkpoint.pending"
    assert auto.capture(str(tmp_path), "Game", 55355, 900000, target)
    assert target.read_bytes() == b"old-core-checkpoint"
    assert not list(directory.glob("*.state*"))


def test_legacy_does_not_overwrite_manual_state(tmp_path, monkeypatch):
    directory = state_dir(tmp_path)
    manual = directory / "Game.state"
    manual.write_bytes(b"manual")
    commands = []

    def reply(_port, text, _timeout=1):
        commands.append(text)
        if text == "GET_STATUS":
            return "GET_STATUS PLAYING gba,Game,crc32=1234"
        return "ERROR unsupported"

    monkeypatch.setattr(auto, "command", reply)
    assert not auto.capture(str(tmp_path), "Game", 55355, 900000, tmp_path / "checkpoint.pending")
    assert manual.read_bytes() == b"manual"
    assert "SAVE_STATE" not in commands


def test_prunes_only_own_automatic_checkpoints():
    prefix = "tender-auto-mgba-hash-1234-"
    device = "0123456789"
    records = [{"id": n, "file_name": f"{prefix}{device}-{1700000000000000000 + n}.state"} for n in range(1, 6)]
    records += [
        {"id": 6, "file_name": "Game.state"},
        {"id": 7, "file_name": f"{prefix}9999999999-1700000000000000000.state"},
        {"id": 8, "file_name": f"{prefix}{device}-1700000000000000000.state", "channel_id": "managed"},
    ]
    assert auto.excess_states(records, prefix, device) == [2, 1]


def test_worker_core_name_handles_bare_core(tmp_path):
    worker = auto.CheckpointWorker(
        str(tmp_path), 316, "Game", "mgba_libretro", 55355, None, logging.getLogger("test"), lambda: True, "device"
    )
    assert worker.core_name == "mgba"
    assert not worker.capture_thread.is_alive()
