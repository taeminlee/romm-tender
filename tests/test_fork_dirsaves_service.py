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
