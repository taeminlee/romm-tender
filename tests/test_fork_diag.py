"""Fork addition (0.33.1-msu17): the diagnostic bundle and its upload."""

import json

import fork_diag

RD = (".var", "app", "net.retrodeck.retrodeck")


def _home(tmp_path):
    home = tmp_path / "home"
    comp = home.joinpath(*RD, "data", "retrodeck", "external_components", "ryubing")
    comp.mkdir(parents=True)
    (comp / "component_version").write_text("ryujinx-1.4.0-x64.AppImage\n")
    (comp / "component_launcher.sh").write_text("#!/bin/bash\n# tender-ryubing-launcher\n")
    logs = home.joinpath(*RD, "config", "Ryujinx", "Logs")
    logs.mkdir(parents=True)
    (logs / "Ryujinx_1.log").write_text("a LogValueChange x\nreal line\n|E| boom\n")
    cfg = {"docked_mode": False, "input_config": [{"player_index": "Player1", "backend": "GamepadSDL3", "id": "0-x"}]}
    (logs.parent / "Config.json").write_text(json.dumps(cfg))
    return home


def test_collect_has_the_useful_parts(tmp_path):
    text = fork_diag.collect(str(_home(tmp_path)), "0.33.1-msu17", "")
    assert "tender 0.33.1-msu17" in text
    assert "ryujinx-1.4.0-x64.AppImage" in text
    assert "input: Player1 GamepadSDL3 0-x" in text
    assert "docked_mode: False" in text
    assert "|E| boom" in text and "LogValueChange" not in text


def test_collect_is_capped(tmp_path, monkeypatch):
    home = _home(tmp_path)
    log = home.joinpath(*RD, "config", "Ryujinx", "Logs", "Ryujinx_1.log")
    log.write_text("x" * 300 + "\n" * 1 + ("y" * 3000 + "\n") * 400)
    monkeypatch.setattr(fork_diag, "MAX_BYTES", 5000)
    text = fork_diag.collect(str(home), "v", "")
    assert len(text.encode()) <= 5000 + 10 and text.endswith("<cut>\n")


def test_send_posts_and_reports(tmp_path):
    sent = {}

    def post(path, data):
        sent.update(path=path, data=data)
        return {"ok": True, "saved": "20261208-x-deck.txt"}

    r = fork_diag.send(str(_home(tmp_path)), "v", "", post)
    assert r["success"] is True and r["saved"] == "20261208-x-deck.txt"
    assert sent["path"] == "/hb/deck/diag" and sent["data"]["label"] == "deck" and "ryubing" in sent["data"]["text"]


def test_send_explains_a_server_without_the_add_on(tmp_path):
    def post(path, data):
        raise RuntimeError("HTTP 404 not found")

    r = fork_diag.send(str(_home(tmp_path)), "v", "", post)
    assert r["success"] is False and "romm-hb" in r["message"]


def test_eden_log_keeps_the_start_and_collapses_floods(tmp_path):
    home = _home(tmp_path)
    log = home.joinpath(*RD, "data", "eden", "log")
    log.mkdir(parents=True)
    flood = "".join(
        f"[  16.{i:06d}] HW.Memory <Error> core/memory.cpp:624: Unmapped Read32 @ 0x1\n" for i in range(5000)
    )
    (log / "eden_log.txt").write_text("[   0.1] Loader <Info> Loading update v65536\n" + flood)
    text = fork_diag.collect(str(home), "v", "")
    assert "Loading update v65536" in text
    assert "Unmapped Read32 @ 0x1  (x5000)" in text
