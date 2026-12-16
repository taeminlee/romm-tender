"""Fork addition (0.33.1-msu33): the Deck side of the Dolphin / Azahar / PCSX2 save sync (RetroDECK paths)."""

import os
import struct

from services.saves.service import fork_dir_saves_step
from test_fork_dirsaves import FIXTURES, Api, _gc_header, _gci, _ncch, _w

RD = (".var", "app", "net.retrodeck.retrodeck")


def test_gamecube_on_retrodeck(tmp_path):
    home = str(tmp_path)
    rd = os.path.join(home, *RD)
    _w(os.path.join(rd, "config", "dolphin-emu", "Dolphin.ini"), b"[Core]\nSlotA = 8\n")
    _w(os.path.join(rd, "data", "dolphin-emu", "GC", "JAP", "Card A", "01-GFEK-x.gci"), _gci())
    iso = tmp_path / "roms" / "gc" / "fe.iso"
    _w(str(iso), _gc_header())
    api = Api()
    r = fork_dir_saves_step(home, "gc", str(iso), 5, "after", api, None)
    assert r["uploaded"] and r["key"] == "gc:GFEK01"
    assert api.saves[0]["emulator"] == "dolphin-gc"
    assert fork_dir_saves_step(home, "gc", str(iso), 5, "before", api, None)["reason"] == "up_to_date"


def test_3ds_on_retrodeck_reads_sdmc_from_qt_config(tmp_path):
    home = str(tmp_path)
    rd = os.path.join(home, *RD)
    sd = tmp_path / "retrodeck" / "saves" / "n3ds" / "azahar" / "sdmc"
    _w(os.path.join(rd, "config", "azahar-emu", "qt-config.ini"),
       ("[Data%%20Storage]\nuse_custom_storage=true\nsdmc_directory=%s/\n" % sd).encode())
    z = "0" * 32
    _w(str(sd / "Nintendo 3DS" / z / z / "title" / "00040000" / "0009f100" / "data" / "00000001" / "s"), b"s")
    rom = tmp_path / "fe.cxi"
    _w(str(rom), _ncch(0x000400000009F100))
    api = Api()
    r = fork_dir_saves_step(home, "n3ds", str(rom), 6, "after", api, None)
    assert r["uploaded"] and api.saves[0]["file_name"] == "000400000009f100-azahar.zip"


def test_ps2_on_retrodeck_makes_a_folder_card_and_keeps_the_file_card(tmp_path):
    home = str(tmp_path)
    root = os.path.join(home, *RD, "config", "PCSX2")
    mc = tmp_path / "retrodeck" / "saves" / "ps2" / "pcsx2" / "memcards"
    _w(os.path.join(root, "inis", "PCSX2.ini"),
       ("[Folders]\nMemoryCards = %s\n\n[MemoryCards]\nSlot1_Enable = true\nSlot1_Filename = Mcd001.ps2\n" % mc).encode())
    _w(str(mc / "Mcd001.ps2"), b"\0" * 64)
    api = Api()
    chd = os.path.join(FIXTURES, "ps2_dvd.chd")
    r = fork_dir_saves_step(home, "ps2", chd, 8, "before", api, None)
    assert r["reason"] == "none_on_server" and r["key"] == "SLUS-20062"
    assert r["card"]["note"].startswith("file_card_kept")
    assert os.path.isfile(mc / "Mcd001.ps2") and os.path.isdir(mc / "Mcd001-folder.ps2")
    _w(str(mc / "Mcd001-folder.ps2" / "BASLUS-20062GAME" / "d"), b"d")
    assert fork_dir_saves_step(home, "ps2", chd, 8, "after", api, None)["uploaded"]
    assert os.path.isfile(os.path.join(root, ".tender-ps2-serials.json"))


def test_missing_emulators_are_reported_not_raised(tmp_path):
    api = Api()
    assert fork_dir_saves_step(str(tmp_path), "ps2", "/nope.chd", 1, "before", api, None) == {"reason": "no_pcsx2_config"}
    rom = tmp_path / "x.cxi"
    _w(str(rom), _ncch(1 << 50))
    assert fork_dir_saves_step(str(tmp_path), "n3ds", str(rom), 1, "after", api, None) == {"reason": "no_azahar_config"}
    junk = tmp_path / "j.iso"
    _w(str(junk), struct.pack(">I", 0) * 64)
    assert fork_dir_saves_step(str(tmp_path), "wii", str(junk), 1, "after", api, None) == {"reason": "no_game_id"}


# ---- msu34: 3DS in Azahar's RetroArch core (azahar_libretro) -----------------------------------

Z = "0" * 32
TITLE = ("title", "00040000", "0009f100", "data", "00000001")


def _standalone_sd(tmp_path, home):
    sd = tmp_path / "retrodeck" / "saves" / "n3ds" / "azahar" / "sdmc"
    _w(os.path.join(home, *RD, "config", "azahar-emu", "qt-config.ini"),
       f"[Data%20Storage]\nuse_custom_storage=true\nsdmc_directory={sd}/\n".encode())
    return sd


def test_3ds_core_save_lives_under_the_retroarch_save_dir_and_is_the_same_zip(tmp_path):
    home = str(tmp_path)
    ra_saves = tmp_path / "retrodeck" / "saves" / "n3ds"  # sort-by-content: saves/<rom folder>
    core_sd = ra_saves / "Azahar" / "sdmc" / "Nintendo 3DS" / Z / Z
    _w(str(core_sd.joinpath(*TITLE, "Chapter0")), b"core")
    _w(str(core_sd / "title" / "00040000" / "000e9a00" / "data" / "00000001" / "other"), b"o")
    rom = tmp_path / "fe.3ds"
    _w(str(rom), _ncch(0x000400000009F100))
    api = Api()
    core = ("azahar_libretro", str(ra_saves))
    r = fork_dir_saves_step(home, "n3ds", str(rom), 6, "after", api, None, core)
    assert r["uploaded"] and r["files"] == 1 and r["core"] == "azahar_libretro"
    assert api.saves[0]["file_name"] == "000400000009f100-azahar.zip" and api.saves[0]["emulator"] == "azahar"
    assert os.path.isfile(ra_saves / "Azahar" / ".tender-saves.json")
    # no qt-config.ini needed for the core, and nothing new lands directly in the RetroArch save dir
    assert sorted(os.listdir(ra_saves)) == ["Azahar"]
    assert fork_dir_saves_step(home, "n3ds", str(rom), 6, "before", api, None, core)["reason"] == "up_to_date"


def test_3ds_standalone_save_continues_in_the_core_and_back(tmp_path):
    home = str(tmp_path)
    sd = _standalone_sd(tmp_path, home)
    _w(str((sd / "Nintendo 3DS" / Z / Z).joinpath(*TITLE, "Chapter0")), b"standalone")
    rom = tmp_path / "fe.3ds"
    _w(str(rom), _ncch(0x000400000009F100))
    api = Api()
    assert fork_dir_saves_step(home, "n3ds", str(rom), 6, "after", api, None)["uploaded"]
    ra_saves = tmp_path / "retrodeck" / "saves" / "n3ds"
    core = ("azahar_libretro", str(ra_saves))
    r = fork_dir_saves_step(home, "n3ds", str(rom), 6, "before", api, None, core)
    assert r["downloaded"]
    got = (ra_saves / "Azahar" / "sdmc" / "Nintendo 3DS" / Z / Z).joinpath(*TITLE, "Chapter0")
    assert got.read_bytes() == b"standalone"
    got.write_bytes(b"played in core")
    assert fork_dir_saves_step(home, "n3ds", str(rom), 6, "after", api, None, core)["uploaded"]
    assert fork_dir_saves_step(home, "n3ds", str(rom), 6, "before", api, None)["downloaded"]
    assert (sd / "Nintendo 3DS" / Z / Z).joinpath(*TITLE, "Chapter0").read_bytes() == b"played in core"


def test_3ds_other_cores_and_missing_save_dir_are_reported(tmp_path):
    rom = tmp_path / "fe.3ds"
    _w(str(rom), _ncch(0x000400000009F100))
    api = Api()
    r = fork_dir_saves_step(str(tmp_path), "n3ds", str(rom), 6, "after", api, None, ("citra_libretro", "/x"))
    assert r == {"reason": "unsupported_core", "core": "citra_libretro"}
    r = fork_dir_saves_step(str(tmp_path), "n3ds", str(rom), 6, "after", api, None, ("azahar_libretro", None))
    assert r == {"reason": "no_save_dir", "core": "azahar_libretro"}
    assert api.saves == []


def test_fork_n3ds_core_reads_the_active_core_and_save_dir():
    from types import SimpleNamespace

    from services.saves.service import SaveService

    def fake(core_so, saves_dir):
        return SimpleNamespace(
            _config=SimpleNamespace(active_core=SimpleNamespace(active_core_for_rom=lambda rid: (core_so, "L"))),
            _rom_info=SimpleNamespace(get_rom_save_info=lambda rid: {"saves_dir": saves_dir}),
        )

    assert SaveService._fork_n3ds_core(fake("azahar_libretro", "/s/n3ds"), 6) == ("azahar_libretro", "/s/n3ds")
    assert SaveService._fork_n3ds_core(fake(None, "/s/n3ds"), 6) is None  # standalone Azahar
