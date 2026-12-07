"""Fork addition: fork_ryubing puts Switch keys, firmware, updates and mods where Ryubing reads them."""

import json
import os
import struct
import threading
import zipfile

import fork_ryubing
import pytest

BASE_TID = "01001110232da000"
UPD_TID = "01001110232da800"


def _nsp(path, names):
    """A minimal PFS0 with the given entry names (all empty)."""
    table = b""
    offsets = []
    for n in names:
        offsets.append(len(table))
        table += n.encode() + b"\0"
    head = b"PFS0" + struct.pack("<II", len(names), len(table)) + b"\0" * 4
    entries = b"".join(struct.pack("<QQII", 0, 0, o, 0) for o in offsets)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + entries + table)
    return str(path)


def _zip(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return str(path)


def _game(tmp_path, mod_members=None):
    game = tmp_path / "roms" / "switch" / "Game.nsp"
    _nsp(game / "Game [01001110232DA000] [v0].nsp", [f"{BASE_TID}0000000000000012.tik", "a.cnmt.nca"])
    _nsp(game / "update" / "Game [01001110232DA800][v65536].nsp", ["b.cnmt.nca", f"{UPD_TID}0000000000000012.tik"])
    _zip(
        game / "mod" / "Korean (LayeredFS 01001110232DA000).zip",
        mod_members
        or {
            "contents/01001110232DA000/romfs/Data/a.assets": b"A",
            "contents/01001110232DA000/romfs/Data/sub/b": b"B",
        },
    )
    return game


def test_title_id_from_ticket_and_name(tmp_path):
    assert fork_ryubing.title_id(_nsp(tmp_path / "x.nsp", ["c.nca", f"{UPD_TID}0000000000000012.tik"])) == UPD_TID
    plain = tmp_path / "Other [0100ABCDEF012000].nsp"
    plain.write_bytes(b"not a pfs0")
    assert fork_ryubing.title_id(str(plain)) == "0100abcdef012000"


def test_link_game_writes_updates_json_and_mod(tmp_path):
    game = _game(tmp_path)
    base = tmp_path / "ryu"
    r = fork_ryubing.link_game(str(game), str(base))
    assert r == {"title_id": BASE_TID, "update": "Game [01001110232DA800][v65536].nsp", "mods": ["Korean"]}
    data = json.loads((base / "games" / BASE_TID / "updates.json").read_text())
    upd = str(game / "update" / "Game [01001110232DA800][v65536].nsp")
    assert data == {"selected": upd, "paths": [upd]}
    mod = base / "mods" / "contents" / BASE_TID / "Korean" / "romfs" / "Data"
    assert (mod / "a.assets").read_bytes() == b"A"
    assert (mod / "sub" / "b").read_bytes() == b"B"


def test_link_updates_keeps_existing_paths(tmp_path):
    game = _game(tmp_path)
    base = tmp_path / "ryu"
    (base / "games" / BASE_TID).mkdir(parents=True)
    (base / "games" / BASE_TID / "updates.json").write_text(json.dumps({"selected": "", "paths": ["/old.nsp"]}))
    fork_ryubing.link_game(str(game), str(base))
    data = json.loads((base / "games" / BASE_TID / "updates.json").read_text())
    assert data["paths"][0] == "/old.nsp" and len(data["paths"]) == 2
    assert data["selected"].endswith("[v65536].nsp")


def test_mod_zip_rejects_traversal_and_foreign_titles(tmp_path):
    game = _game(
        tmp_path,
        {
            "../evil": b"x",
            "contents/0100000000000000/romfs/x": b"x",
            "contents/01001110232da000/exefs/main.npdm": b"E",
            "readme.txt": b"r",
        },
    )
    base = tmp_path / "ryu"
    fork_ryubing.link_game(str(game), str(base))
    mod = base / "mods" / "contents" / BASE_TID / "Korean"
    files = sorted(os.path.relpath(os.path.join(d, f), mod) for d, _, fs in os.walk(mod) for f in fs)
    assert files == ["exefs/main.npdm"]
    assert not (tmp_path / "evil").exists()


def test_game_without_update_or_mod_is_left_alone(tmp_path):
    game = tmp_path / "Solo.nsp"
    _nsp(game / "Solo [0100ABCDEF012000].nsp", [])
    assert fork_ryubing.link_game(str(game), str(tmp_path / "ryu")) is None
    assert not (tmp_path / "ryu").exists()


def test_firmware_zip_layout(tmp_path):
    fw = _zip(
        tmp_path / "fw.zip",
        {
            "00e7f53ae3ee4d6fd915b1ae26fbd1be.cnmt.nca": b"m",
            "fw/02d227be9dd2682bc52551bd10cbe992.nca": b"n",
            "../0123456789abcdef0123456789abcdef.nca/00": b"f",
            "notes.txt": b"t",
        },
    )
    base = tmp_path / "ryu"
    old = base / "bis" / "system" / "Contents" / "registered" / "stale.nca"
    old.mkdir(parents=True)
    assert fork_ryubing.install_firmware_zip(fw, str(base)) == 3
    reg = base / "bis" / "system" / "Contents" / "registered"
    assert sorted(os.listdir(reg)) == [
        "00e7f53ae3ee4d6fd915b1ae26fbd1be.nca",
        "0123456789abcdef0123456789abcdef.nca",
        "02d227be9dd2682bc52551bd10cbe992.nca",
    ]
    assert (reg / "02d227be9dd2682bc52551bd10cbe992.nca" / "00").read_bytes() == b"n"


def test_firmware_zip_without_ncas_keeps_old_install(tmp_path):
    base = tmp_path / "ryu"
    reg = base / "bis" / "system" / "Contents" / "registered" / "keep.nca"
    reg.mkdir(parents=True)
    with pytest.raises(ValueError):
        fork_ryubing.install_firmware_zip(_zip(tmp_path / "e.zip", {"a.txt": b"x"}), str(base))
    assert reg.is_dir()


def test_install_keys_skips_malformed(tmp_path):
    good = tmp_path / "prod.keys"
    good.write_text("header_key = 00ff\nmaster_key_00 = AB12\n")
    bad = tmp_path / "title.keys"
    bad.write_text("this is not a key file\n")
    assert fork_ryubing.install_keys([str(good), str(bad)], str(tmp_path / "ryu")) == ["prod.keys"]
    assert (tmp_path / "ryu" / "system" / "prod.keys").read_text() == good.read_text()


def _appimage(path, machine=0x3E):
    """A file with an ELF header for *machine*; the extract step is faked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x7fELF" + b"\0" * 14 + struct.pack("<H", machine) + b"\0" * 64)
    return str(path)


@pytest.fixture
def fake_extract(monkeypatch):
    """Stand in for ``<AppImage> --appimage-extract``: the current layout, app in usr/lib, usr/bin/Ryujinx a link."""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[0] == "flatpak":
            return _Done()
        usr = os.path.join(kw["cwd"], "squashfs-root", "usr")
        os.makedirs(os.path.join(usr, "lib"))
        os.makedirs(os.path.join(usr, "bin"))
        for n in ("Ryujinx", "Ryujinx.sh", "libSDL2.so"):
            with open(os.path.join(usr, "lib", n), "w") as f:
                f.write(n)
        os.symlink("../lib/Ryujinx", os.path.join(usr, "bin", "Ryujinx"))
        return _Done()

    monkeypatch.setattr(fork_ryubing.subprocess, "run", run)
    return calls


class _Done:
    returncode = 0
    stdout = ""
    stderr = ""


def test_paths_are_retrodecks(tmp_path):
    home = str(tmp_path)
    rd = os.path.join(home, ".var", "app", "net.retrodeck.retrodeck")
    assert fork_ryubing.base_dir(home) == os.path.join(rd, "config", "Ryujinx")
    assert fork_ryubing.retrodeck_launcher_path(home) == os.path.join(
        rd, "data", "retrodeck", "external_components", "ryubing", "component_launcher.sh"
    )


def test_find_appimage_takes_newest_x64_and_names_others(tmp_path):
    _appimage(tmp_path / "Applications" / "ryujinx-1.4.0-arm64.AppImage", machine=0xB7)
    _appimage(tmp_path / "Downloads" / "ryujinx-1.3.3-x64.AppImage")
    new = _appimage(tmp_path / "Applications" / "ryujinx-1.4.0-x64.AppImage")
    (tmp_path / "Applications" / "notes.txt").write_text("x")
    path, skipped = fork_ryubing.find_appimage(str(tmp_path))
    assert path == new
    assert skipped == ["ryujinx-1.4.0-arm64.AppImage"]


def test_install_component_copies_the_app_folder_once(tmp_path, fake_extract):
    img = _appimage(tmp_path / "Applications" / "ryujinx-1.4.0-x64.AppImage")
    assert fork_ryubing.install_component(str(tmp_path), img) == "installed"
    comp = fork_ryubing.component_dir(str(tmp_path))
    assert sorted(os.listdir(os.path.join(comp, "bin"))) == ["Ryujinx", "Ryujinx.sh", "libSDL2.so"]
    assert not [n for n in os.listdir(comp) if n.startswith(".tender-")]
    assert fork_ryubing.install_component(str(tmp_path), img) == "current"
    assert len(fake_extract) == 1


def test_install_component_reports_a_bad_appimage(tmp_path, monkeypatch):
    img = _appimage(tmp_path / "Applications" / "ryujinx-1.4.0-x64.AppImage")

    class Bad(_Done):
        returncode = 1
        stderr = "not an AppImage"

    monkeypatch.setattr(fork_ryubing.subprocess, "run", lambda argv, **kw: Bad())
    with pytest.raises(RuntimeError, match="not an AppImage"):
        fork_ryubing.install_component(str(tmp_path), img)
    assert not os.path.exists(os.path.join(fork_ryubing.component_dir(str(tmp_path)), "bin"))


def test_launcher_written_and_flatpak_permission_taken_back(tmp_path, fake_extract):
    assert fork_ryubing.install_retrodeck_launcher(str(tmp_path)) == "installed"
    path = fork_ryubing.retrodeck_launcher_path(str(tmp_path))
    with open(path) as f:
        body = f.read()
    assert 'exec "$exe" --hide-updates --fullscreen "$@"' in body
    assert "flatpak-spawn" not in body
    assert os.stat(path).st_mode & 0o111
    assert fake_extract == [
        ["flatpak", "override", "--user", "--no-talk-name=org.freedesktop.Flatpak", "net.retrodeck.retrodeck"]
    ]


def test_launcher_rewrites_tenders_old_one_and_keeps_a_foreign_one(tmp_path, fake_extract):
    path = fork_ryubing.retrodeck_launcher_path(str(tmp_path))
    os.makedirs(os.path.dirname(path))
    with open(path, "w") as f:
        f.write("#!/bin/bash\n# tender-ryubing-launcher\nexec flatpak-spawn --host flatpak run x\n")
    assert fork_ryubing.install_retrodeck_launcher(str(tmp_path)) == "installed"
    with open(path, "w") as f:
        f.write("#!/bin/bash\nexec my-own-ryubing\n")
    assert fork_ryubing.install_retrodeck_launcher(str(tmp_path)) == "kept"
    with open(path) as f:
        assert "my-own-ryubing" in f.read()


def test_default_config_only_when_missing(tmp_path):
    base = tmp_path / "ryu"
    assert fork_ryubing.install_default_config(str(base), "/home/deck/retrodeck/roms") is True
    cfg = json.loads((base / "Config.json").read_text())
    assert cfg["game_dirs"] == ["/home/deck/retrodeck/roms/switch"]
    assert cfg["autoload_dirs"] == []
    assert cfg["check_updates_on_start"] is False
    pads = {i["player_index"]: i for i in cfg["input_config"] if i["backend"] == "GamepadSDL3"}
    assert set(pads) == {"Player1", "Handheld"}
    assert {i["id"] for i in pads.values()} == {"0-00000003-28de-0000-ff11-000001000000"}
    assert pads["Handheld"]["controller_type"] == "Handheld"
    assert cfg["docked_mode"] is False
    (base / "Config.json").write_text("{}")
    assert fork_ryubing.install_default_config(str(base), "/x") is False
    assert (base / "Config.json").read_text() == "{}"


def _server(tmp_path):
    src = tmp_path / "server"
    src.mkdir()
    (src / "prod.keys").write_text("header_key = 00ff\n")
    (src / "title.keys").write_text("0100000000000000 = 00\n")
    _zip(src / "Firmware 23.5.0.zip", {"00e7f53ae3ee4d6fd915b1ae26fbd1be.nca": b"n"})
    entries = [
        {"id": 1, "file_name": "prod.keys", "file_path": "bios/switch"},
        {"id": 2, "file_name": "title.keys", "file_path": "bios/switch"},
        {"id": 3, "file_name": "Firmware 23.5.0.zip", "file_path": "bios/switch"},
        {"id": 4, "file_name": "scph5500.bin", "file_path": "bios/psx"},
    ]
    by_id = {e["id"]: e for e in entries}

    def download(fid, name, dest, progress=None):
        assert by_id[fid]["file_name"] == name
        with open(src / name, "rb") as s, open(dest, "wb") as d:
            d.write(s.read())
        if progress:
            progress(5 * 1048576, 10 * 1048576)

    return (lambda: entries), download


def test_setup_installs_everything(tmp_path, fake_extract):
    _game(tmp_path)
    home = tmp_path / "home"
    _appimage(home / "Applications" / "ryujinx-1.4.0-x64.AppImage")
    listing, download = _server(tmp_path)
    r = fork_ryubing.setup(str(home), str(tmp_path / "roms"), listing, download)
    assert r["success"] is True
    assert (r["appimage"], r["component"], r["retrodeck"], r["config"]) == (
        "ryujinx-1.4.0-x64.AppImage",
        "installed",
        "installed",
        True,
    )
    assert r["keys"] == ["prod.keys", "title.keys"]
    assert r["firmware"] == {"name": "Firmware 23.5.0.zip", "ncas": 1}
    assert [g["title_id"] for g in r["games"]] == [BASE_TID]
    base = fork_ryubing.base_dir(str(home))
    assert os.path.isfile(os.path.join(base, "system", "prod.keys"))
    assert os.path.isfile(os.path.join(base, "games", BASE_TID, "updates.json"))
    assert not [n for n in os.listdir(base) if n.startswith(".tender-")]


def test_setup_without_appimage_says_where_to_put_it(tmp_path):
    _appimage(tmp_path / "Applications" / "ryujinx-1.4.0-arm64.AppImage", machine=0xB7)
    r = fork_ryubing.setup(str(tmp_path), "", list, lambda *a: None)
    assert r["success"] is False and r["reason"] == "no_appimage"
    assert "x64" in r["message"] and "ryujinx-1.4.0-arm64.AppImage" in r["message"]


def test_setup_fails_without_keys_on_server(tmp_path, fake_extract):
    _appimage(tmp_path / "Applications" / "ryujinx-1.4.0-x64.AppImage")
    r = fork_ryubing.setup(str(tmp_path), "", list, lambda *a: None)
    assert r["success"] is False and r["reason"] == "no_keys"


def test_start_setup_runs_in_background_and_reports_steps(tmp_path, fake_extract):
    home = tmp_path / "home"
    _appimage(home / "Applications" / "ryujinx-1.4.0-x64.AppImage")
    listing, download = _server(tmp_path)
    seen = []

    def download_and_look(fid, name, dest, progress=None):
        download(fid, name, dest, progress)
        if progress:
            seen.append(fork_ryubing.progress()["detail"])

    first = fork_ryubing.start_setup(str(home), "", listing, download_and_look)
    assert first["running"] is True
    for t in list(threading.enumerate()):
        if t.name == "tender-ryubing-setup":
            t.join(10)
    done = fork_ryubing.progress()
    assert done["running"] is False and done["result"]["success"] is True
    assert seen == ["5 / 10 MB"]


def test_download_hook_never_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(fork_ryubing, "_home", str(tmp_path / "home"))
    game = _game(tmp_path, {"contents/01001110232DA000/romfs/a": b"A"})
    monkeypatch.setattr(fork_ryubing, "install_mod_zip", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    fork_ryubing.link_downloaded_game(str(game))
    fork_ryubing.link_downloaded_game(str(tmp_path / "missing"))
