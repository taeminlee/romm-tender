"""Fork addition (0.33.1-msu26): PC-98 setup for np2kai in RetroDECK's RetroArch."""

import os

import fork_pc98 as pc


def _read(p):
    with open(p) as f:
        return f.read()


def _ra(tmp_path):
    ra = pc.retroarch_dir(str(tmp_path))
    os.makedirs(ra)
    return ra


def test_sets_options_in_the_global_file_and_writes_the_remap(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "retroarch_running", lambda: False)
    ra = _ra(tmp_path)
    g = os.path.join(ra, "retroarch-core-options.cfg")
    with open(g, "w") as f:
        f.write('a_other = "1"\nnp2kai_clk_mult = "4"\nnp2kai_joymode = "OFF"\nnp2kai_joymode = "OFF"\n')
    r = pc.setup(str(tmp_path))
    assert r == {"success": True, "options": 1}
    text = _read(g).splitlines()
    assert text[:2] == ['a_other = "1"', 'np2kai_clk_mult = "16"']
    assert text.count('np2kai_joymode = "Arrows"') == 1
    assert 'np2kai_joynp2menu = "L3"' in text
    rmp = _read(pc.remap_path(str(tmp_path)))
    assert 'input_player1_btn_r2 = "15"' in rmp and 'input_player1_btn_b = "3"' in rmp
    assert not pc.set_keys(g, pc.OPTIONS)


def test_per_game_files_too_and_a_core_file_when_none(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "retroarch_running", lambda: False)
    ra = _ra(tmp_path)
    assert pc.option_files(str(tmp_path)) == [os.path.join(ra, "config", pc.CORE, f"{pc.CORE}.opt")]
    game = os.path.join(ra, "config", pc.CORE, "EVE.opt")
    os.makedirs(os.path.dirname(game))
    with open(game, "w") as f:
        f.write('np2kai_clk_mult = "8"\n')
    pc.setup(str(tmp_path))
    assert 'np2kai_clk_mult = "16"' in _read(game)


def test_refuses_while_retroarch_runs_or_without_retrodeck(tmp_path, monkeypatch):
    assert pc.setup(str(tmp_path))["success"] is False
    _ra(tmp_path)
    monkeypatch.setattr(pc, "retroarch_running", lambda: True)
    assert pc.setup(str(tmp_path))["success"] is False
    assert not os.path.exists(pc.remap_path(str(tmp_path)))


def test_leaves_game_files_from_server_settings_alone(tmp_path, monkeypatch):
    import fork_game_config as gc

    monkeypatch.setattr(pc, "retroarch_running", lambda: False)
    ra = _ra(tmp_path)
    cfg = {"retroarch": {"core": pc.CORE, "options": {"np2kai_joymode": "Keypad"}, "remap": {}}}
    gc.sync(str(tmp_path), "SH.hdi", lambda n: {"config": cfg})
    pc.setup(str(tmp_path))
    assert 'np2kai_joymode = "Keypad"' in _read(os.path.join(ra, "config", pc.CORE, "SH.opt"))
