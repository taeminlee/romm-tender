"""Fork addition (0.33.1-msu33): Dolphin / Azahar / PCSX2 saves to and from RomM, one zip per game.

The same modules run on the Deck (RetroDECK paths) and in the Mac's HB Play (macOS paths); these
tests play a game on one layout and continue it on the other.
"""

import io
import os
import struct
import zipfile
import zlib

import fork_azahar_saves as az
import fork_dirsaves as ds
import fork_disc_id as di
import fork_dolphin_saves as dol
import fork_pcsx2_saves as ps

# ----------------------------------------------------------------------------- fakes


class Api:
    def __init__(self):
        self.saves = []
        self.blobs = {}
        self.n = 0

    def list_saves(self, rom_id):
        return [s for s in self.saves if s["rom_id"] == rom_id]

    def upload_save(self, rom_id, path, emulator, autocleanup_limit=None):
        name = os.path.basename(path)
        with open(path, "rb") as f:
            body = f.read()
        self.n += 1
        stamp = "2026-12-15T10:%02d:00Z" % self.n
        for s in self.saves:  # RomM updates a same-named save in place
            if s["rom_id"] == rom_id and s["file_name"] == name and s["emulator"] == emulator:
                s["updated_at"] = stamp
                self.blobs[s["id"]] = body
                return dict(s)
        rec = {"id": 500 + self.n, "rom_id": rom_id, "emulator": emulator, "file_name": name, "updated_at": stamp}
        self.saves.append(rec)
        self.blobs[rec["id"]] = body
        return dict(rec)

    def download_save(self, sid, dest):
        with open(dest, "wb") as f:
            f.write(self.blobs[sid])

    def put_zip(self, rom_id, emulator, name, entries):
        self.n += 1
        sid = 900 + self.n
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for k, v in entries.items():
                z.writestr(k, v)
        self.blobs[sid] = buf.getvalue()
        self.saves.append({"id": sid, "rom_id": rom_id, "emulator": emulator, "file_name": name,
                           "updated_at": "2099-01-01T00:00:00Z"})
        return sid


def _w(path, body=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)


def _r(path):
    with open(path, "rb") as f:
        return f.read()


# ----------------------------------------------------------------------------- disc ids


def _gc_header(gid=b"GFEK01", wii=False):
    h = bytearray(0x440)
    h[0:6] = gid
    if wii:
        h[0x18:0x1C] = struct.pack(">I", di.WII_MAGIC)
    else:
        h[0x1C:0x20] = struct.pack(">I", di.GC_MAGIC)
    return bytes(h)


def test_dolphin_ids_from_iso_rvz_wbfs_ciso_gcz_and_m3u(tmp_path):
    iso = tmp_path / "g.iso"
    iso.write_bytes(_gc_header())
    assert di.dolphin_game(str(iso)) == ("gc", "GFEK01")
    rvz = tmp_path / "w.rvz"
    rvz.write_bytes(b"RVZ\x01" + b"\0" * (0x58 - 4) + _gc_header(b"RFEK01", wii=True)[:0x80] + b"\0" * 64)
    assert di.dolphin_game(str(rvz)) == ("wii", "RFEK01")
    assert dol.game_key(str(rvz)) == "wii:RFEK01"
    wbfs = bytearray(0x400)
    wbfs[0:4] = b"WBFS"
    wbfs[8] = 9
    wbfs[512 : 512 + 0x80] = _gc_header(b"RSPE01", wii=True)[:0x80]
    (tmp_path / "x.wbfs").write_bytes(bytes(wbfs))
    assert di.dolphin_game(str(tmp_path / "x.wbfs")) == ("wii", "RSPE01")
    ciso = b"CISO" + b"\0" * (0x8000 - 4) + _gc_header(b"GALE01")
    (tmp_path / "c.ciso").write_bytes(ciso)
    assert di.dolphin_game(str(tmp_path / "c.ciso")) == ("gc", "GALE01")
    block = _gc_header(b"GZLE01") + b"\0" * (0x4000 - 0x440)
    comp = zlib.compress(block)
    gcz = struct.pack("<IIQQII", 0xB10BC001, 0, len(comp), len(block), 0x4000, 1)
    gcz += struct.pack("<Q", 0) + struct.pack("<I", 0) + comp
    (tmp_path / "z.gcz").write_bytes(gcz)
    assert di.dolphin_game(str(tmp_path / "z.gcz")) == ("gc", "GZLE01")
    (tmp_path / "set.m3u").write_text("# discs\ng.iso\n")
    assert dol.game_key(str(tmp_path / "set.m3u")) == "gc:GFEK01"
    (tmp_path / "junk.iso").write_bytes(b"\0" * 0x100)
    assert dol.game_key(str(tmp_path / "junk.iso")) is None


def _ncch(pid):
    h = bytearray(0x200)
    h[0x100:0x104] = b"NCCH"
    h[0x118:0x120] = struct.pack("<Q", pid)
    return bytes(h)


def test_3ds_title_id_from_ncsd_ncch_and_cia(tmp_path):
    ncsd = bytearray(0x200)
    ncsd[0x100:0x104] = b"NCSD"
    ncsd[0x108:0x110] = struct.pack("<Q", 0x000400000009F100)
    ncsd[0x120:0x124] = struct.pack("<I", 1)  # partition 0 at media unit 1 (0x200)
    (tmp_path / "a.3ds").write_bytes(bytes(ncsd) + _ncch(0x000400000009F100))
    assert az.game_key(str(tmp_path / "a.3ds")) == "000400000009f100"
    (tmp_path / "b.cxi").write_bytes(_ncch(0x00040000000E9A00))
    assert az.game_key(str(tmp_path / "b.cxi")) == "00040000000e9a00"
    hdr = struct.pack("<IHHIII", 0x2020, 0, 0, 0xA00, 0x350, 0xB64).ljust(0x2020, b"\0")
    al = lambda n: (n + 0x3F) & ~0x3F  # noqa: E731
    tmd = struct.pack(">I", 0x10004) + b"\0" * (0x100 + 0x3C) + b"\0" * 0x4C + bytes.fromhex("0004000000123400")
    blob = hdr.ljust(al(0x2020), b"\0") + b"\0" * al(0xA00) + b"\0" * al(0x350) + tmd
    (tmp_path / "c.cia").write_bytes(blob)
    assert az.game_key(str(tmp_path / "c.cia")) == "0004000000123400"


def _iso_with_cnf(cnf: bytes) -> bytes:
    sec = lambda b=b"": b.ljust(2048, b"\0")  # noqa: E731

    def rec(name, lba, size, flags=0):
        r = bytearray(33 + len(name) + (1 - len(name) % 2))
        r[0] = len(r)
        r[2:6] = struct.pack("<I", lba)
        r[6:10] = struct.pack(">I", lba)
        r[10:14] = struct.pack("<I", size)
        r[14:18] = struct.pack(">I", size)
        r[25] = flags
        r[32] = len(name)
        r[33 : 33 + len(name)] = name
        return bytes(r)

    pvd = bytearray(2048)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[156:190] = rec(b"\0", 18, 2048, 2)
    root = rec(b"\0", 18, 2048, 2) + rec(b"\1", 18, 2048, 2) + rec(b"SYSTEM.CNF;1", 19, len(cnf))
    return b"\0" * 2048 * 16 + bytes(pvd) + sec(b"\xff") + sec(root) + sec(cnf)


def _cso(iso: bytes, bsize=2048) -> bytes:
    n = (len(iso) + bsize - 1) // bsize
    head = struct.pack("<4sIQIBB2x", b"CISO", 24, len(iso), bsize, 1, 0)
    data = b""
    index = []
    off = len(head) + (n + 1) * 4
    for i in range(n):
        c = zlib.compressobj(9, zlib.DEFLATED, -15)
        blk = c.compress(iso[i * bsize : (i + 1) * bsize]) + c.flush()
        index.append(off + len(data))
        data += blk
    index.append(off + len(data))
    return head + struct.pack("<%dI" % (n + 1), *index) + data


def test_ps2_serial_from_iso_and_cso_and_cache(tmp_path):
    iso = _iso_with_cnf(b"BOOT2 = cdrom0:\\SLPS_254.26;1\r\nVER = 1.00\r\n")
    (tmp_path / "g.iso").write_bytes(iso)
    assert di.ps2_serial(str(tmp_path / "g.iso")) == "SLPS-25426"
    (tmp_path / "g.cso").write_bytes(_cso(iso))
    assert di.ps2_serial(str(tmp_path / "g.cso")) == "SLPS-25426"
    cache = tmp_path / "cache"
    assert ps.game_key_detail(str(tmp_path / "g.iso"), str(cache)) == ("SLPS-25426", "ok")
    assert ps.game_key_detail(str(tmp_path / "g.iso"), str(cache)) == ("SLPS-25426", "cached")
    (tmp_path / "n.iso").write_bytes(_iso_with_cnf(b"VMODE = NTSC\r\n"))
    assert ps.game_key_detail(str(tmp_path / "n.iso"))[0] is None
    (tmp_path / "x.chd").write_bytes(b"MComprHD" + b"\0" * 200)
    serial, why = ps.game_key_detail(str(tmp_path / "x.chd"))
    assert serial is None and why.startswith("unreadable")


# ----------------------------------------------------------------------------- Dolphin


def _gci(code=b"GFEK", maker=b"01", body=b"save"):
    return code + maker + b"\xff" + b"\0" * 57 + body


def test_gamecube_round_trip_deck_to_mac_touches_only_this_games_gci(tmp_path):
    api = Api()
    # Deck: RetroDECK links GC/JAP to ~/retrodeck/saves/gc/dolphin/JP
    deck = tmp_path / "deck" / "dolphin-emu"
    real = tmp_path / "deck" / "retrodeck" / "saves" / "gc" / "dolphin" / "JP"
    os.makedirs(real / "Card A")
    os.makedirs(deck / "GC")
    os.symlink(real, deck / "GC" / "JAP")
    cfg = tmp_path / "deck" / "config" / "Dolphin.ini"
    _w(str(cfg), b"[Core]\nSlotA = 8\nSlotB = 255\n")
    _w(str(real / "Card A" / "01-GFEK-fe.gci"), _gci())
    _w(str(real / "Card A" / "AF-GTOJ-tos.gci"), _gci(b"GTOJ", b"AF"))
    r = dol.after_exit(str(deck), "gc:GFEK01", 7, api, config_path=str(cfg))
    assert r["uploaded"] and r["files"] == 1
    assert api.saves[0]["file_name"] == "GFEK01-dolphin-gc.zip" and api.saves[0]["emulator"] == "dolphin-gc"
    with zipfile.ZipFile(io.BytesIO(api.blobs[api.saves[0]["id"]])) as z:
        assert z.namelist() == ["GC/JAP/01-GFEK-fe.gci"]
    # Mac: default Dolphin user dir, another game's save already there
    mac = tmp_path / "mac" / "Dolphin"
    _w(str(mac / "GC" / "JAP" / "Card A" / "AF-GTOJ-other.gci"), _gci(b"GTOJ", b"AF", b"mac"))
    r = dol.before_launch(str(mac), "gc:GFEK01", 7, api)
    assert r["downloaded"] and r["files"] == 1
    assert _r(str(mac / "GC" / "JAP" / "Card A" / "01-GFEK-fe.gci")) == _gci()
    assert _r(str(mac / "GC" / "JAP" / "Card A" / "AF-GTOJ-other.gci")) == _gci(b"GTOJ", b"AF", b"mac")
    assert dol.before_launch(str(mac), "gc:GFEK01", 7, api)["reason"] == "up_to_date"
    # played on the Mac → back on the Deck
    _w(str(mac / "GC" / "JAP" / "Card A" / "01-GFEK-fe.gci"), _gci(body=b"mac progress"))
    assert dol.after_exit(str(mac), "gc:GFEK01", 7, api)["uploaded"]
    r = dol.before_launch(str(deck), "gc:GFEK01", 7, api, config_path=str(cfg))
    assert r["downloaded"]
    assert _r(str(real / "Card A" / "01-GFEK-fe.gci")) == _gci(body=b"mac progress")
    assert os.path.isfile(real / "Card A" / "AF-GTOJ-tos.gci")
    assert os.path.islink(deck / "GC" / "JAP")
    backups = os.listdir(deck / ".tender-save-backups")
    assert len(backups) == 1 and backups[0].endswith("GFEK01-dolphin-gc.zip")


def test_gamecube_raw_card_and_custom_folder_are_skipped(tmp_path):
    api = Api()
    cfg = tmp_path / "Dolphin.ini"
    _w(str(cfg), b"[Core]\nSlotA = 1\n")
    assert dol.after_exit(str(tmp_path), "gc:GFEK01", 7, api, config_path=str(cfg))["reason"].startswith(
        "slot_a_not_gci_folder"
    )
    _w(str(cfg), b"[Core]\nSlotA = 8\nGCIFolderAPath = /x/y\n")
    assert dol.before_launch(str(tmp_path), "gc:GFEK01", 7, api, config_path=str(cfg))["reason"] == "custom_gci_folder"


def test_gamecube_server_zip_cannot_write_other_games_or_escape(tmp_path):
    api = Api()
    api.put_zip(7, "dolphin-gc", "GFEK01-dolphin-gc.zip", {
        "GC/JAP/01-GFEK-ok.gci": _gci(),
        "GC/JAP/AF-GTOJ-evil.gci": _gci(b"GTOJ"),  # another game's gamecode
        "GC/JAP/../../../evil.gci": _gci(),
        "GC/JAP/sub/x.gci": _gci(),
        "/abs.gci": _gci(),
        "Wii/title/x": b"x",
    })
    mac = tmp_path / "Dolphin"
    r = dol.before_launch(str(mac), "gc:GFEK01", 7, api)
    assert r["files"] == 1
    assert os.listdir(mac / "GC" / "JAP" / "Card A") == ["01-GFEK-ok.gci"]
    assert not os.path.exists(tmp_path / "evil.gci")


def test_wii_nand_title_folder(tmp_path):
    api = Api()
    deck = tmp_path / "deck"
    real_wii = tmp_path / "retrodeck" / "saves" / "wii" / "dolphin"
    os.makedirs(real_wii)
    os.makedirs(deck)
    os.symlink(real_wii, deck / "Wii")
    data = real_wii / "title" / "00010000" / "5246454b" / "data"
    _w(str(data / "banner.bin"), b"b")
    _w(str(data / "sav" / "01.dat"), b"one")
    _w(str(real_wii / "title" / "00010000" / "52535045" / "data" / "x"), b"other game")
    assert dol.after_exit(str(deck), "wii:RFEK01", 9, api)["files"] == 2
    mac = tmp_path / "Dolphin"
    _w(str(mac / "Wii" / "title" / "00010000" / "5246454b" / "data" / "stale"), b"old")
    # no sync record on the Mac and the local file is older than the server save → replaced
    os.utime(mac / "Wii" / "title" / "00010000" / "5246454b" / "data" / "stale", (1, 1))
    assert dol.before_launch(str(mac), "wii:RFEK01", 9, api)["downloaded"]
    got = sorted(os.listdir(mac / "Wii" / "title" / "00010000" / "5246454b" / "data"))
    assert got == ["banner.bin", "sav"]
    unit, _ = dol.unit_for(str(mac), "wii:0001000152534d45")
    assert unit is not None and unit.files() == {}


def test_local_progress_not_yet_uploaded_is_kept(tmp_path):
    api = Api()
    a, b = tmp_path / "a", tmp_path / "b"
    _w(str(a / "GC" / "USA" / "Card A" / "01-GALE-x.gci"), _gci(b"GALE", body=b"A1"))
    dol.after_exit(str(a), "gc:GALE01", 3, api)
    _w(str(b / "GC" / "USA" / "Card A" / "01-GALE-x.gci"), _gci(b"GALE", body=b"B1"))
    dol.before_launch(str(b), "gc:GALE01", 3, api)  # b has local data newer than nothing synced
    _w(str(b / "GC" / "USA" / "Card A" / "01-GALE-x.gci"), _gci(b"GALE", body=b"B2"))
    r = dol.before_launch(str(b), "gc:GALE01", 3, api)
    assert not r["downloaded"]
    assert _r(str(b / "GC" / "USA" / "Card A" / "01-GALE-x.gci")).endswith(b"B2")


# ----------------------------------------------------------------------------- Azahar

TID = "000400000009f100"


def test_azahar_deck_custom_sdmc_to_mac_default(tmp_path):
    api = Api()
    sd = tmp_path / "retrodeck" / "saves" / "n3ds" / "azahar" / "sdmc"
    cfg = tmp_path / "config" / "azahar-emu" / "qt-config.ini"
    _w(str(cfg), ("[Data%%20Storage]\nsdmc_directory=%s/\nsdmc_directory\\default=false\n"
                  "use_custom_storage=true\nuse_custom_storage\\default=false\n" % sd).encode())
    deck_data = tmp_path / "data" / "azahar-emu"
    zero = "0" * 32
    save = sd / "Nintendo 3DS" / zero / zero / "title" / "00040000" / "0009f100" / "data" / "00000001"
    _w(str(save / "Chapter0"), b"c0")
    _w(str(sd / "Nintendo 3DS" / zero / zero / "title" / "00040000" / "000e9a00" / "data" / "00000001" / "x"), b"o")
    r = az.after_exit(str(deck_data), TID, 11, api, config_path=str(cfg))
    assert r["uploaded"] and r["files"] == 1 and api.saves[0]["file_name"] == TID + "-azahar.zip"
    mac = tmp_path / "Azahar"
    assert az.sdmc_dir(str(mac)) == str(mac / "sdmc")
    assert az.before_launch(str(mac), TID, 11, api)["downloaded"]
    got = mac / "sdmc" / "Nintendo 3DS" / zero / zero / "title" / "00040000" / "0009f100" / "data" / "00000001"
    assert _r(str(got / "Chapter0")) == b"c0"
    assert az.after_exit(str(mac), "zz", 11, api)["reason"] == "bad_title_id"


def test_azahar_libretro_core_on_mac_reads_a_deck_core_save(tmp_path):
    """msu34: the RetroArch core's SD card is ``<RetroArch save dir>/Azahar/sdmc``, same zip as standalone."""
    api = Api()
    zero = "0" * 32
    deck = tmp_path / "deck" / "saves" / "n3ds"
    mac = tmp_path / "mac" / "saves" / "3ds"
    assert az.libretro_sdmc(str(deck)) == str(deck / "Azahar" / "sdmc")
    title = ("Nintendo 3DS", zero, zero, "title", "00040000", "0009f100", "data", "00000001")
    _w(str((deck / "Azahar" / "sdmc").joinpath(*title, "Chapter0")), b"deck")
    # a qt-config.ini that would point elsewhere is ignored when sdmc= is given
    _w(str(deck / "Azahar" / "config" / "qt-config.ini"),
       b"[Data%20Storage]\nuse_custom_storage=true\nsdmc_directory=/nowhere/\n")
    r = az.after_exit(az.libretro_user_dir(str(deck)), TID, 11, api, sdmc=az.libretro_sdmc(str(deck)))
    assert r["uploaded"] and api.saves[0]["file_name"] == TID + "-azahar.zip"
    with zipfile.ZipFile(io.BytesIO(api.blobs[api.saves[0]["id"]])) as z:
        assert z.namelist() == ["title/00040000/0009f100/data/00000001/Chapter0"]
    assert az.before_launch(az.libretro_user_dir(str(mac)), TID, 11, api, sdmc=az.libretro_sdmc(str(mac)))["downloaded"]
    assert _r(str((mac / "Azahar" / "sdmc").joinpath(*title, "Chapter0"))) == b"deck"


# ----------------------------------------------------------------------------- PCSX2

SER = "SLPS-25426"


def _ini(root, body):
    _w(os.path.join(str(root), "inis", "PCSX2.ini"), body.encode())


def test_folder_card_made_when_nothing_is_there(tmp_path):
    root = tmp_path / "PCSX2"
    _ini(root, "[MemoryCards]\nSlot1_Enable = true\nSlot1_Filename = Mcd001.ps2\n")
    r = ps.ensure_folder_card(str(root))
    card = root / "memcards" / "Mcd001.ps2"
    assert os.path.isdir(card) and os.path.isfile(card / "_pcsx2_superblock")
    assert r["card"] == str(card) and r["changed"]
    assert ps.ensure_folder_card(str(root)) == {"card": str(card), "changed": False, "note": "folder_card"}


def test_existing_file_card_is_kept(tmp_path):
    root = tmp_path / "PCSX2"
    mc = tmp_path / "saves" / "ps2" / "pcsx2" / "memcards"
    _ini(root, "[Folders]\nMemoryCards = %s\n\n[MemoryCards]\nSlot1_Enable = false\nSlot1_Filename = Mcd001.ps2\n"
         "Slot2_Filename = Mcd002.ps2\n" % mc)
    _w(str(mc / "Mcd001.ps2"), b"\0" * 1024)
    r = ps.ensure_folder_card(str(root))
    assert r["note"].startswith("file_card_kept")
    assert os.path.isfile(mc / "Mcd001.ps2") and os.path.isdir(mc / "Mcd001-folder.ps2")
    ini = ds.read_ini(ps.ini_path(str(root)))["MemoryCards"]
    assert ini["Slot1_Filename"] == "Mcd001-folder.ps2" and ini["Slot1_Enable"] == "true"
    assert ini["Slot2_Filename"] == "Mcd002.ps2"
    assert ps.card_path(str(root)) == str(mc / "Mcd001-folder.ps2")


def _formatted_superblock():
    sb = bytearray(0x200)
    sb[0x16] = 0x6F
    return bytes(sb)


def test_pcsx2_round_trip_only_this_serials_folders(tmp_path):
    api = Api()
    deck = tmp_path / "deck" / "PCSX2"
    _ini(deck, "[MemoryCards]\nSlot1_Filename = Mcd001.ps2\n")
    ps.ensure_folder_card(str(deck))
    card = deck / "memcards" / "Mcd001.ps2"
    _w(str(card / "_pcsx2_superblock"), _formatted_superblock())
    _w(str(card / "BISLPS-25426CONAN" / "save.dat"), b"conan")
    _w(str(card / "BISLPS-25426CONAN" / "_pcsx2_index"), b"idx")
    _w(str(card / "BISCPS-15017" / "p.dat"), b"parappa")
    _w(str(card / "_pcsx2_index"), b"root")
    r = ps.after_exit(str(deck), SER, 21, api)
    assert r["uploaded"] and r["files"] == 3  # 2 files + superblock
    assert api.saves[0]["file_name"] == SER + "-pcsx2-folder.zip"
    assert ps.after_exit(str(deck), SER, 21, api)["reason"] == "unchanged"
    # Mac: fresh folder card (empty superblock, unformatted) gets the save and the superblock
    mac = tmp_path / "mac" / "PCSX2"
    _ini(mac, "[UI]\nSetupWizardIncomplete = false\n")
    ps.ensure_folder_card(str(mac))
    mcard = mac / "memcards" / "Mcd001.ps2"
    _w(str(mcard / "BISCPS-15017" / "p.dat"), b"mac parappa")
    assert ps.before_launch(str(mac), SER, 21, api)["downloaded"]
    assert _r(str(mcard / "BISLPS-25426CONAN" / "save.dat")) == b"conan"
    assert _r(str(mcard / "_pcsx2_superblock")) == _formatted_superblock()
    assert _r(str(mcard / "BISCPS-15017" / "p.dat")) == b"mac parappa"
    # a formatted local superblock is never overwritten
    _w(str(mcard / "_pcsx2_superblock"), _formatted_superblock()[:-1] + b"\1")
    _w(str(mcard / "BISLPS-25426CONAN" / "save.dat"), b"mac conan")
    assert ps.after_exit(str(mac), SER, 21, api)["uploaded"]
    assert ps.before_launch(str(deck), SER, 21, api)["downloaded"]
    assert _r(str(card / "BISLPS-25426CONAN" / "save.dat")) == b"mac conan"
    assert _r(str(card / "_pcsx2_superblock")) == _formatted_superblock()
    assert _r(str(card / "BISCPS-15017" / "p.dat")) == b"parappa"


def test_pcsx2_refuses_other_serials_and_file_cards(tmp_path):
    api = Api()
    root = tmp_path / "PCSX2"
    _ini(root, "[MemoryCards]\nSlot1_Filename = Mcd001.ps2\n")
    _w(str(root / "memcards" / "Mcd001.ps2"), b"file card")
    assert ps.before_launch(str(root), SER, 21, api)["reason"] == "not_a_folder_card"
    ps.ensure_folder_card(str(root))
    api.put_zip(21, "pcsx2-folder", SER + "-pcsx2-folder.zip", {
        "BISLPS-25426X/a": b"ok",
        "BISCPS-15017/b": b"other game",
        "_pcsx2_index": b"root index",
        "BISLPS-25426X/../../x": b"escape",
    })
    assert ps.before_launch(str(root), SER, 21, api)["files"] == 1
    card = root / "memcards" / "Mcd001-folder.ps2"
    assert sorted(os.listdir(card)) == ["BISLPS-25426X", "_pcsx2_superblock"]
    assert ps.after_exit(str(root), "bad", 21, api)["reason"] == "bad_serial"


def test_ini_set_keeps_other_lines(tmp_path):
    p = tmp_path / "a.ini"
    p.write_text("; c\n[A]\nx = 1\n\n[MemoryCards]\nSlot1_Filename = Mcd001.ps2\nSlot2_Enable = true\n[B]\ny=2\n")
    ds.ini_set(str(p), "MemoryCards", {"Slot1_Filename": "F.ps2", "Slot1_Enable": "true"})
    t = p.read_text()
    assert "Slot1_Filename = F.ps2" in t and "Slot1_Enable = true" in t and "y=2" in t and "; c" in t
    assert ds.read_ini(str(p))["MemoryCards"]["Slot2_Enable"] == "true"


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fork_fixtures")


def test_ps2_serial_from_chd_dvd_and_cd():
    # Made by chdman 0.276 (createdvd / createcd, default codecs: lzma zlib huff flac / cdlz cdzl cdfl)
    # from a small ISO whose SYSTEM.CNF boots cdrom0:\SLUS_200.62;1
    assert di.ps2_serial_detail(os.path.join(FIXTURES, "ps2_dvd.chd")) == ("SLUS-20062", "ok")
    assert di.ps2_serial_detail(os.path.join(FIXTURES, "ps2_cd.chd")) == ("SLUS-20062", "ok")
    with di.Chd(os.path.join(FIXTURES, "ps2_dvd.chd")) as c:
        assert [c.codecs[i] for i in range(4)] == [b"lzma", b"zlib", b"huff", b"flac"]
        for i in range(c.hunkcount):  # every hunk decodes and matches its CRC-16 in the map
            assert len(c.hunk(i)) == c.hunkbytes
