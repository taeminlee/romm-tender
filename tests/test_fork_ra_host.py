"""Fork addition (0.33.2-msu35): RetroArch's RetroAchievements server set from the RomM server."""

import os

import fork_ra_host as rh

HOST = "https://romm.example/hb/ra"
ON = {"ok": True, "enabled": True, "host": HOST}
OFF = {"ok": True, "enabled": False, "host": None}


def _cfg(tmp_path, body='video_driver = "vulkan"\ncheevos_enable = "true"\n'):
    p = rh.cfg_path(str(tmp_path))
    os.makedirs(os.path.dirname(p))
    with open(p, "w") as f:
        f.write(body)
    return p


def _read(p):
    with open(p) as f:
        return f.read()


def test_sets_host_and_keeps_other_lines(tmp_path):
    p = _cfg(tmp_path)
    r = rh.sync(str(tmp_path), lambda: ON)
    assert r == {"reason": "ok", "changed": True, "host": HOST}
    assert _read(p) == f'video_driver = "vulkan"\ncheevos_enable = "true"\ncheevos_custom_host = "{HOST}"\n'
    assert rh.sync(str(tmp_path), lambda: ON) == {"reason": "ok", "changed": False}


def test_replaces_existing_line_in_place(tmp_path):
    p = _cfg(tmp_path, 'a = "1"\ncheevos_custom_host = ""\nb = "2"\n')
    rh.sync(str(tmp_path), lambda: ON)
    assert _read(p) == f'a = "1"\ncheevos_custom_host = "{HOST}"\nb = "2"\n'


def test_disable_restores_previous_value(tmp_path):
    p = _cfg(tmp_path, 'a = "1"\ncheevos_custom_host = ""\n')
    rh.sync(str(tmp_path), lambda: ON)
    assert rh.sync(str(tmp_path), lambda: OFF) == {"reason": "restored", "changed": True}
    assert _read(p) == 'a = "1"\ncheevos_custom_host = ""\n'


def test_disable_removes_line_that_was_missing(tmp_path):
    p = _cfg(tmp_path, 'a = "1"\n')
    rh.sync(str(tmp_path), lambda: ON)
    rh.sync(str(tmp_path), lambda: OFF)
    assert _read(p) == 'a = "1"\n'


def test_disable_leaves_a_value_the_player_changed(tmp_path):
    p = _cfg(tmp_path)
    rh.sync(str(tmp_path), lambda: ON)
    rh.write_host(p, "https://other.example")
    assert rh.sync(str(tmp_path), lambda: OFF)["reason"] == "disabled"
    assert rh.read_host(p) == "https://other.example"


def test_bad_or_missing_answers_change_nothing(tmp_path):
    p = _cfg(tmp_path)
    before = _read(p)

    def boom():
        raise OSError("down")

    assert rh.sync(str(tmp_path), boom)["reason"].startswith("fetch_failed")
    assert rh.sync(str(tmp_path), lambda: None)["reason"] == "no_addon"
    assert rh.sync(str(tmp_path), lambda: {"ok": False, "error": "not found"})["reason"] == "no_addon"
    rh.sync(str(tmp_path), lambda: {"ok": True, "enabled": True, "host": 'x" injected = "1'})
    assert _read(p) == before


def test_no_retroarch_cfg(tmp_path):
    assert rh.sync(str(tmp_path), lambda: ON)["reason"] == "no_retroarch_cfg"
