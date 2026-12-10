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


# msu29: PC-98 per-game font.bmp ------------------------------------------------

import base64  # noqa: E402
import hashlib  # noqa: E402

FONT = b"BM" + bytes(range(256)) * 4
FONT_SHA = hashlib.sha256(FONT).hexdigest()


def _bios(tmp_path, content=b"OLDFONT"):
    d = gc.np2kai_bios_dir(str(tmp_path))
    os.makedirs(d)
    with open(os.path.join(d, "font.bmp"), "wb") as f:
        f.write(content)
    return d


def test_pc98_font_written_and_original_kept(tmp_path):
    d = _bios(tmp_path)
    asked = []

    def fetch_font(sha):
        asked.append(sha)
        return {"data": base64.b64encode(FONT).decode()}

    r = gc.sync(str(tmp_path), "Trigger 2.hdi", lambda n: {"config": {"pc98_font": {"sha256": FONT_SHA}}}, fetch_font)
    assert r["font"] == "written" and r["reason"] == "no_config"
    with open(os.path.join(d, "font.bmp"), "rb") as f:
        assert f.read() == FONT
    with open(os.path.join(str(tmp_path), ".config", "romm-tender", "pc98-fonts", "original.bmp"), "rb") as f:
        assert f.read() == b"OLDFONT"
    # same font again: nothing fetched or written
    r = gc.sync(str(tmp_path), "Trigger 2.hdi", lambda n: {"config": {"pc98_font": {"sha256": FONT_SHA}}}, fetch_font)
    assert r["font"] == "same" and asked == [FONT_SHA]


def test_pc98_font_uses_cache_and_rejects_bad_data(tmp_path):
    d = _bios(tmp_path)
    bad = gc.sync(
        str(tmp_path),
        "x.hdi",
        lambda n: {"config": {"pc98_font": {"sha256": FONT_SHA}}},
        lambda sha: {"data": base64.b64encode(b"tampered").decode()},
    )
    assert bad["font"] == "bad_font"
    with open(os.path.join(d, "font.bmp"), "rb") as f:
        assert f.read() == b"OLDFONT"
    gc.sync(
        str(tmp_path),
        "x.hdi",
        lambda n: {"config": {"pc98_font": {"sha256": FONT_SHA}}},
        lambda sha: {"data": base64.b64encode(FONT).decode()},
    )
    with open(os.path.join(d, "font.bmp"), "wb") as f:
        f.write(b"OTHER")  # another game switched it
    r = gc.sync(
        str(tmp_path),
        "x.hdi",
        lambda n: {"config": {"pc98_font": {"sha256": FONT_SHA}}},
        lambda sha: (_ for _ in ()).throw(AssertionError("should use cache")),
    )
    assert r["font"] == "written"


def test_pc98_font_skipped_without_bios_or_with_bad_sha(tmp_path):
    r = gc.sync(str(tmp_path), "x.hdi", lambda n: {"config": {"pc98_font": {"sha256": FONT_SHA}}}, None)
    assert r["font"] == "no_bios_dir"
    _bios(tmp_path)
    r = gc.sync(str(tmp_path), "x.hdi", lambda n: {"config": {"pc98_font": {"sha256": "../etc"}}}, None)
    assert r["font"] == "none"


def test_pc98_font_alongside_retroarch_settings(tmp_path):
    ra = _ra(tmp_path)
    _bios(tmp_path)
    cfg = dict(CFG, pc98_font={"sha256": FONT_SHA})
    r = gc.sync(
        str(tmp_path), f"{NAME}.hdi", lambda n: {"config": cfg}, lambda sha: {"data": base64.b64encode(FONT).decode()}
    )
    assert len(r["written"]) == 2 and r["font"] == "written"
    assert os.path.exists(os.path.join(ra, "config", CORE, f"{NAME}.opt"))
