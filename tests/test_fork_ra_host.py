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


# msu38: network commands and a Hangul font for RetroArch's PC-98 popups

FONT = b"pretend ttf"
FONT_INFO = {
    "url": "/hb/deck/ra-font.ttf",
    "sha256": __import__("hashlib").sha256(FONT).hexdigest(),
    "name": "NanumSquareRoundB.ttf",
}
ON98 = {**ON, "pc98_mailbox": True, "font": FONT_INFO}


def _download(calls, data=FONT):
    def download(url, dest):
        calls.append(url)
        with open(dest, "wb") as f:
            f.write(data)

    return download


def test_pc98_popups_turn_on_commands_and_font(tmp_path):
    p = _cfg(tmp_path, 'a = "1"\nnetwork_cmd_enable = "false"\nvideo_font_path = ""\n')
    calls = []
    r = rh.sync(str(tmp_path), lambda: ON98, _download(calls))
    font = rh.font_path(str(tmp_path), "NanumSquareRoundB.ttf")
    assert r["changed"] is True and sorted(r["extras"]) == ["network_cmd_enable", "video_font_path"]
    assert rh.read_key(p, "network_cmd_enable") == "true"
    assert rh.read_key(p, "video_font_path") == font
    with open(font, "rb") as f:
        assert f.read() == FONT
    assert rh.sync(str(tmp_path), lambda: ON98, _download(calls)) == {"reason": "ok", "changed": False}
    assert calls == [FONT_INFO["url"]]  # kept, not downloaded again
    rh.sync(str(tmp_path), lambda: OFF)
    assert _read(p) == 'a = "1"\nnetwork_cmd_enable = "false"\nvideo_font_path = ""\n'


def test_a_font_the_player_chose_is_kept(tmp_path):
    p = _cfg(tmp_path, 'video_font_path = "/my/font.ttf"\n')
    r = rh.sync(str(tmp_path), lambda: ON98, _download([]))
    assert r["extras"] == ["network_cmd_enable"]
    assert rh.read_key(p, "video_font_path") == "/my/font.ttf"
    rh.sync(str(tmp_path), lambda: OFF)
    assert _read(p) == 'video_font_path = "/my/font.ttf"\n'


def test_bad_font_is_not_used(tmp_path):
    p = _cfg(tmp_path, 'a = "1"\n')
    r = rh.sync(str(tmp_path), lambda: ON98, _download([], data=b"something else"))
    assert r["extras"] == ["network_cmd_enable"]
    assert rh.read_key(p, "video_font_path") is None
    assert not os.path.exists(rh.font_path(str(tmp_path), "NanumSquareRoundB.ttf"))
    bad = {**ON98, "font": {**FONT_INFO, "name": "../../evil.ttf"}}
    assert rh.sync(str(tmp_path), lambda: bad, _download([]))["changed"] is False


def test_server_dropping_pc98_popups_undoes_them(tmp_path):
    p = _cfg(tmp_path, 'a = "1"\n')
    rh.sync(str(tmp_path), lambda: ON98, _download([]))
    r = rh.sync(str(tmp_path), lambda: ON)
    assert r == {"reason": "ok", "changed": True, "extras": ["network_cmd_enable", "video_font_path"]}
    assert _read(p) == f'a = "1"\ncheevos_custom_host = "{HOST}"\n'


def test_command_port(tmp_path):
    p = _cfg(tmp_path, 'network_cmd_port = "55400"\n')
    assert rh.command_port(str(tmp_path)) == 55400
    rh.write_key(p, "network_cmd_port", "nope")
    assert rh.command_port(str(tmp_path)) == rh.DEFAULT_CMD_PORT
