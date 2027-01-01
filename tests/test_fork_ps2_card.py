"""Fork addition (0.33.2-msu50): PS2 saves between PCSX2's folder card and LRPS2's card image."""

import os
import struct

import fork_ps2_card as c
import pytest
from test_fork_dirsaves import FIXTURES, Api, _w

from services.saves.service import fork_dir_saves_step

RD = (".var", "app", "net.retrodeck.retrodeck")
SER = "SLUS-20062"
T0 = 1_797_382_583


def _save(name=b"BASLUS-20062GAME", files=((b"icon.sys", b"i" * 964), (b"data", b"d" * 3000)), t=T0):
    kids = [c.Node(c.make_entry(n, c.DEFAULT_FILE_MODE, t, t + 1), data=d) for n, d in files]
    return c.Node(c.make_entry(name, c.DEFAULT_DIR_MODE, t, t + 2), children=kids)


def _put_folder(card, *saves):
    os.makedirs(card, exist_ok=True)
    c.replace_in_folder(str(card), SER, list(saves))


def _put_image(path, *saves):
    img = c.CardImage.blank()
    img.roots = list(saves)
    _w(str(path), img.build())


def _in_image(path, serial=SER):
    return c.digest(c.card_saves(c.read_card(str(path)), serial))


def _in_folder(card):
    return c.digest(c.folder_saves(str(card), SER))


@pytest.fixture
def cards(tmp_path):
    folder, image, state = tmp_path / "Mcd001-folder.ps2", tmp_path / "ra" / "Mcd001.ps2", tmp_path / "root"
    folder.mkdir()
    state.mkdir()
    return folder, image, state


def _run(cards):
    return c.reconcile(str(cards[0]), str(cards[1]), SER, str(cards[2]))["direction"]


def test_spare_bytes_of_known_pages():
    assert c._spare(b"\0" * 512) == b"\x77\x7f\x7f" * 4 + b"\0" * 4
    one = b"\x01" + b"\0" * 511
    assert c._spare(one)[:3] == bytes([~0x87 & 0x77, 0x00, 0x7F])


def test_image_keeps_order_metadata_subfolders_empty_files_and_exact_size():
    inner = c.Node(
        c.make_entry(b"sub", c.DEFAULT_DIR_MODE, T0, T0),
        children=[c.Node(c.make_entry(b"deep", 0x9417, T0, T0), data=b"x" * 1024)],
    )
    save = _save(files=((b"z", b"1"), (b"empty", b""), (b"a", b"2" * 1025)))
    save.children.append(inner)
    img = c.CardImage.blank()
    img.roots = [save]
    raw = img.build()
    assert len(raw) == 8650752
    back = c.CardImage.parse(raw).roots[0]
    assert [n.name for n in back.children] == [b"z", b"empty", b"a", b"sub"]
    assert back.children[3].children[0].mode == 0x9417
    assert (back.created, back.modified) == (T0, T0 + 2)
    assert c.digest([back]) == c.digest([save])


def test_folder_keeps_nonstandard_entries_and_names(tmp_path):
    kid = c.Node(c.make_entry(b"a:b.", 0x9417, T0, T0 + 5), data=b"x")
    save = c.Node(c.make_entry(b"BASLUS-20062GAME", 0x842F, T0, T0), children=[kid])
    _put_folder(tmp_path / "f", save)
    d = tmp_path / "f" / "BASLUS-20062GAME"
    assert (d / "a_b_").read_bytes() == b"x"
    assert (d / "_pcsx2_meta" / "a_b_").stat().st_size == 512 and (d / "_pcsx2_meta_directory").is_file()
    got = c.folder_saves(str(tmp_path / "f"), SER)[0]
    assert got.mode == 0x842F and got.children[0].name == b"a:b." and got.children[0].mode == 0x9417
    assert (tmp_path / "f" / "_pcsx2_superblock").read_bytes() == c.default_superblock()


def test_index_as_pcsx2_writes_it_and_older_forms():
    flow = b"{$ROOT: {timeCreated: 5,timeModified: 6},icon.sys: {order: 1,"
    flow += b"timeCreated: 7,timeModified: 8},'it''s': {order: 2}}"
    assert c.parse_index(flow)[b"icon.sys"] == {"order": 1, "timeCreated": 7, "timeModified": 8}
    assert c.parse_index(flow)[b"it's"] == {"order": 2} and c.parse_index(flow)[b"$ROOT"]["timeModified"] == 6
    block = b"%ROOT:\n  timeCreated: 5\n  timeModified: 6\nBASLUS-20062:\n  order: 3\n"
    assert c.parse_index(block) == {b"%ROOT": {"timeCreated": 5, "timeModified": 6}, b"BASLUS-20062": {"order": 3}}


def test_standalone_save_shows_in_the_core_and_progress_comes_back(cards):
    folder, image, _ = cards
    _put_folder(folder, _save())
    assert _run(cards) == "to_card" and _in_image(image) == _in_folder(folder)
    assert _run(cards) == "same"
    _put_image(image, _save(files=((b"data", b"core progress"),), t=T0 - 999999))  # older clock, but only it changed
    assert _run(cards) == "to_folder"
    assert (folder / "BASLUS-20062GAME" / "data").read_bytes() == b"core progress"
    assert os.listdir(cards[2] / ".tender-card-backups")


def test_other_games_on_the_shared_image_are_kept_and_a_symlinked_image_stays_a_link(cards, tmp_path):
    folder, image, _ = cards
    real = tmp_path / "saves" / "Mcd001.ps2"
    other = _save(b"BISLPM-65338X", ((b"o", b"other" * 900),))
    _put_image(real, other, _save(files=((b"old", b"old"),), t=T0 - 100))
    image.parent.mkdir()
    image.symlink_to(real)
    _put_folder(folder, _save())
    assert _run(cards) == "to_card"
    assert image.is_symlink() and _in_image(real) == _in_folder(folder)
    assert _in_image(real, "SLPM-65338") == c.digest([other])


@pytest.mark.parametrize(("folder_t", "image_t", "want"), [(T0 + 50, T0, "to_card"), (T0, T0 + 50, "to_folder")])
def test_both_changed_newest_wins_and_the_loser_is_backed_up(cards, folder_t, image_t, want):
    folder, image, state = cards
    _put_folder(folder, _save(files=((b"data", b"standalone"),), t=folder_t))
    _put_image(image, _save(files=((b"data", b"core"),), t=image_t))
    assert _run(cards) == want
    assert _in_image(image) == _in_folder(folder)
    assert len(os.listdir(state / ".tender-card-backups")) == 1


def test_deleted_in_the_core_is_deleted_but_a_new_empty_card_deletes_nothing(cards):
    folder, image, _ = cards
    _put_folder(folder, _save())
    _w(str(image), b"\xff" * 8650752)  # created by the core, never formatted
    assert _run(cards) == "to_card"
    _put_image(image)
    assert _run(cards) == "to_folder" and _in_folder(folder) is None


@pytest.mark.parametrize("damage", ["truncated", "chain", "garbage"])
def test_a_damaged_image_is_refused_and_nothing_changes(cards, damage):
    folder, image, _ = cards
    _put_folder(folder, _save())
    img = c.CardImage.blank()
    img.roots = [_save(b"BISLPM-65338X", ((b"o", b"o" * 5000),))]
    raw = bytearray(img.build())
    if damage == "truncated":
        raw = raw[:-528]
    elif damage == "garbage":
        raw = bytearray(b"\0" * len(raw))
    else:
        fat = 9 * 2 * 528
        raw[fat : fat + 512] = struct.pack("<128I", *[c.FREE] * 128)
    _w(str(image), bytes(raw))
    with pytest.raises(c.CardError):
        _run(cards)
    assert image.read_bytes() == bytes(raw) and _in_folder(folder)


def test_a_full_card_is_refused_and_stays_as_it_was(cards):
    folder, image, _ = cards
    _put_image(image, _save(b"BISLPM-65338X", ((b"o", b"o" * 7_900_000),)))
    before = image.read_bytes()
    _put_folder(folder, _save(files=((b"data", b"d" * 400_000),)))
    with pytest.raises(c.CardFull):
        _run(cards)
    assert image.read_bytes() == before


def _deck(tmp_path):
    root = os.path.join(str(tmp_path), *RD, "config", "PCSX2")
    mc = tmp_path / "retrodeck" / "saves" / "ps2" / "pcsx2" / "memcards"
    ini = f"[Folders]\nMemoryCards = {mc}\n\n[MemoryCards]\nSlot1_Enable = true\nSlot1_Filename = Mcd001.ps2\n"
    _w(os.path.join(root, "inis", "PCSX2.ini"), ini.encode())
    image = tmp_path / "retrodeck" / "saves" / "ps2" / "retroarch-core" / "LRPS2" / "memcards" / "Mcd001.ps2"
    return mc, image, os.path.join(FIXTURES, "ps2_dvd.chd"), ("/cores/pcsx2_libretro.so", str(image))


def _step(tmp_path, phase, api, core=None):
    chd = os.path.join(FIXTURES, "ps2_dvd.chd")
    return fork_dir_saves_step(str(tmp_path), "ps2", chd, 8, phase, api, None, core)


def test_on_retrodeck_from_standalone_to_core_to_romm_to_standalone(tmp_path):
    mc, image, _, core = _deck(tmp_path)
    api = Api()
    _step(tmp_path, "before", api)
    folder = mc / "Mcd001.ps2"
    _put_folder(folder, _save())
    assert _step(tmp_path, "after", api)["uploaded"]
    # the same game, now in the RetroArch core
    assert _step(tmp_path, "before", api, core)["reason"] == "up_to_date"
    assert _step(tmp_path, "card", api, core)["direction"] == "to_card"
    _put_image(image, _save(files=((b"data", b"core progress"),), t=T0 + 60))
    assert _step(tmp_path, "after", api, core)["uploaded"]
    assert _step(tmp_path, "before", api)["reason"] == "up_to_date"
    assert (folder / "BASLUS-20062GAME" / "data").read_bytes() == b"core progress"


def test_a_bad_core_card_does_not_stop_the_launch_or_the_upload(tmp_path):
    mc, image, _, core = _deck(tmp_path)
    api = Api()
    _step(tmp_path, "before", api, core)
    _put_folder(mc / "Mcd001.ps2", _save())
    _w(str(image), b"junk")
    assert _step(tmp_path, "card", api, core)["reason"].startswith("CardError")
    assert _step(tmp_path, "after", api, core)["uploaded"] and image.read_bytes() == b"junk"
    assert _step(tmp_path, "card", api, ("pcsx2_libretro", None))["reason"] == "no_card_path"


def test_saves_left_in_the_old_file_card_are_adopted_once(tmp_path):
    mc, _, _, _ = _deck(tmp_path)
    _put_image(mc / "Mcd001.ps2", _save())
    api = Api()
    _step(tmp_path, "before", api)
    d = mc / "Mcd001-folder.ps2" / "BASLUS-20062GAME"
    assert (d / "data").read_bytes() == b"d" * 3000 and _in_image(mc / "Mcd001.ps2")
    c.replace_in_folder(str(mc / "Mcd001-folder.ps2"), SER, [])  # the player deletes it in the game
    _step(tmp_path, "before", api)
    assert not d.exists()


def test_the_cores_own_card_rule(tmp_path):
    ra, bios, saves = tmp_path / "ra", tmp_path / "bios", tmp_path / "saves"
    rom = "/roms/ps2/Some Game (Japan).chd"

    def path():
        return c.core_image_path(str(ra), str(bios), str(saves), rom)

    assert path() is None
    (bios / "pcsx2" / "memcards").mkdir(parents=True)
    saves.mkdir()
    assert path() == str(bios / "pcsx2" / "memcards" / "Mcd001.ps2")
    _w(str(ra / "retroarch-core-options.cfg"), b'x = "1"\npcsx2_shared_memory_cards = "disabled"\n')
    assert path() == str(saves / "Some Game (Japan).ps2")
    _w(str(ra / "config" / "LRPS2" / "LRPS2.opt"), b'pcsx2_shared_memory_cards = "enabled"\n')
    assert path() == str(bios / "pcsx2" / "memcards" / "Mcd001.ps2")


class _Answers:
    def __init__(self, tmp_path, components=()):
        self.tmp, self.components = tmp_path, components

    def save_answer(self, rom_id):
        return self

    def get_rom_save_info(self, rom_id):
        return {"saves_dir": str(self.tmp / "saves"), "file_path": "/roms/ps2/G.chd"}


@pytest.mark.parametrize(
    ("core", "named", "want"),
    [
        (None, True, None),
        ("/c/play_libretro.so", True, None),
        ("/c/pcsx2_libretro.so", True, "named/Mcd001.ps2"),
        ("/c/pcsx2_libretro.so", False, "bios/pcsx2/memcards/Mcd001.ps2"),
    ],
)
def test_service_finds_the_core_card(tmp_path, monkeypatch, core, named, want):
    from types import SimpleNamespace as N

    import fork_eden

    from services.saves.service import SaveService

    monkeypatch.setattr(fork_eden, "_home", str(tmp_path))
    (tmp_path / "bios" / "pcsx2" / "memcards").mkdir(parents=True)
    comps = [N(name=f"Mcd00{i}.ps2", directory=str(tmp_path / "named"), role="memory-card") for i in (2, 1)]
    svc = object.__new__(SaveService)
    svc._rom_info = _Answers(tmp_path, comps if named else ())
    svc._config = N(
        active_core=N(active_core_for_rom=lambda r: (core, "x")),
        retrodeck_paths=N(bios_path=lambda: str(tmp_path / "bios")),
    )
    got = svc._fork_ps2_core(1)
    assert got == (None if want is None else (core, str(tmp_path / want)))
