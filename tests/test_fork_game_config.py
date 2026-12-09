"""Fork addition (0.33.1-msu28): per-game emulator settings from the RomM server."""

import os

import fork_game_config as gc

NAME = "Steam Heart's (Japan) (Korean v1.2)"
CORE = "Neko Project II kai"
CFG = {"retroarch": {"core": CORE, "options": {"np2kai_joymode": "Keypad", "np2kai_stick2mouse": "OFF"}, "remap": {}}}


def _read(p):
    with open(p) as f:
        return f.read()


def _ra(tmp_path):
    ra = gc.retroarch_dir(str(tmp_path))
    os.makedirs(ra)
    with open(os.path.join(ra, "retroarch-core-options.cfg"), "w") as f:
        f.write('np2kai_model = "PC-9801VX"\nnp2kai_joymode = "Arrows"\nsnes9x_x = "1"\n')
    return ra


def test_writes_game_files_from_server(tmp_path):
    ra = _ra(tmp_path)
    r = gc.sync(str(tmp_path), f"/roms/pc98/{NAME}.hdi", lambda n: {"config": CFG} if n == NAME else None)
    assert len(r["written"]) == 2
    opt = _read(os.path.join(ra, "config", CORE, f"{NAME}.opt"))
    assert 'np2kai_model = "PC-9801VX"' in opt and 'np2kai_joymode = "Keypad"' in opt
    assert "snes9x" not in opt and 'np2kai_joymode = "Arrows"' not in opt
    rmp = _read(os.path.join(ra, "config", "remaps", CORE, f"{NAME}.rmp"))
    assert rmp == 'input_libretro_device_p1 = "1"\ninput_remap_port_p1 = "0"\n'


def test_keeps_player_changes_until_the_server_changes(tmp_path):
    ra = _ra(tmp_path)
    fetch = lambda n: {"config": CFG}  # noqa: E731
    gc.sync(str(tmp_path), f"{NAME}.hdi", fetch)
    opt = os.path.join(ra, "config", CORE, f"{NAME}.opt")
    with open(opt, "a") as f:
        f.write('np2kai_clk_mult = "8"\n')
    assert gc.sync(str(tmp_path), f"{NAME}.hdi", fetch)["written"] == []
    assert 'np2kai_clk_mult = "8"' in _read(opt)
    os.remove(opt)
    assert gc.sync(str(tmp_path), f"{NAME}.hdi", fetch)["written"] == [opt]
    new = {"retroarch": {**CFG["retroarch"], "options": {"np2kai_joymode": "Arrows"}}}
    assert opt in gc.sync(str(tmp_path), f"{NAME}.hdi", lambda n: {"config": new})["written"]
    assert 'np2kai_joymode = "Arrows"' in _read(opt)


def test_nothing_on_server_offline_or_unsafe(tmp_path):
    ra = _ra(tmp_path)

    def boom(n):
        raise OSError("offline")

    assert gc.sync(str(tmp_path), "a.hdi", lambda n: {"config": None})["written"] == []
    assert gc.sync(str(tmp_path), "a.hdi", boom)["reason"].startswith("fetch_failed")
    bad = {"retroarch": {"core": "../x", "options": {"a_b": "1"}}}
    assert gc.sync(str(tmp_path), "a.hdi", lambda n: {"config": bad})["reason"] == "bad_core"
    inj = {"retroarch": {"core": CORE, "options": {"a_b": 'x"\nvideo_driver = "y'}}}
    assert gc.sync(str(tmp_path), "a.hdi", lambda n: {"config": inj})["reason"].startswith("apply_failed")
    assert not os.path.exists(os.path.join(ra, "config"))
