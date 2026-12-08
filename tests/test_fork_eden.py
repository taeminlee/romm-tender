"""Fork addition (0.33.1-msu18): fork_eden puts Eden, keys, firmware, paths and mods where Eden reads them."""

import os
import pathlib
import struct
import threading
import zipfile

import fork_eden
import pytest

BASE_TID = "01001110232da000"


def _nsp(path, names):
    table = b""
    offsets = []
    for n in names:
        offsets.append(len(table))
        table += n.encode() + b"\0"
    head = b"PFS0" + struct.pack("<II", len(names), len(table)) + b"\0" * 4
    entries = b"".join(struct.pack("<QQII", 0, 0, o, 0) for o in offsets)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + entries + table)


def _zip(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return str(path)


def _game(roms):
    game = roms / "switch" / "Game.nsp"
    _nsp(game / "Game [01001110232DA000] [v0].nsp", [f"{BASE_TID}0000000000000012.tik"])
    _nsp(game / "update" / "Game [01001110232DA800][v65536].nsp", ["01001110232da8000000000000000012.tik"])
    _zip(game / "mod" / "Korean (LayeredFS).zip", {"contents/01001110232DA000/romfs/Data/a.assets": b"A"})
    return game


def _appimage(path, machine=0x3E):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x7fELF" + b"\0" * 14 + struct.pack("<H", machine) + b"\0" * 64)
    return str(path)


class _Done:
    returncode = 0
    stdout = ""
    stderr = ""


@pytest.fixture
def fake_extract(monkeypatch):
    """Stand in for ``<AppImage> --appimage-extract``: an AppDir with AppRun."""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[0] == "flatpak":
            return _Done()
        root = os.path.join(kw["cwd"], "squashfs-root")
        os.makedirs(os.path.join(root, "bin"))
        with open(os.path.join(root, "AppRun"), "w") as f:
            f.write("#!/bin/sh\n")
        return _Done()

    monkeypatch.setattr(fork_eden.subprocess, "run", run)
    return calls


def test_paths_are_retrodecks(tmp_path):
    rd = os.path.join(str(tmp_path), ".var", "app", "net.retrodeck.retrodeck")
    assert fork_eden.data_dir(str(tmp_path)) == os.path.join(rd, "data", "eden")
    assert fork_eden.config_path(str(tmp_path)) == os.path.join(rd, "config", "eden", "qt-config.ini")
    assert fork_eden.launcher_path(str(tmp_path)) == os.path.join(
        rd, "data", "retrodeck", "external_components", "eden", "component_launcher.sh"
    )


def test_find_appimage_takes_x64_only(tmp_path):
    _appimage(tmp_path / "Applications" / "Eden-Linux-v0.2.1-aarch64-clang-pgo.AppImage", machine=0xB7)
    good = _appimage(tmp_path / "Downloads" / "Eden-Linux-v0.2.1-steamdeck-clang-pgo.AppImage")
    assert fork_eden.find_appimage(str(tmp_path)) == (good, ["Eden-Linux-v0.2.1-aarch64-clang-pgo.AppImage"])


def test_latest_release_prefers_steamdeck_clang_pgo():
    rels = [
        {"tag_name": "v0.3.0-rc1", "prerelease": True, "assets": []},
        {
            "tag_name": "v0.2.1",
            "assets": [
                {"name": "Eden-Linux-steamdeck-clang-pgo.AppImage.zsync", "browser_download_url": "z"},
                {"name": "Eden-Linux-v0.2.1-steamdeck-gcc-standard.AppImage", "browser_download_url": "g"},
                {"name": "Eden-Linux-v0.2.1-steamdeck-clang-pgo.AppImage", "browser_download_url": "c"},
                {"name": "Eden-Linux-v0.2.1-amd64-clang-pgo.AppImage", "browser_download_url": "a"},
            ],
        },
    ]
    assert fork_eden.latest_release_asset(lambda url: rels) == (
        "v0.2.1",
        "Eden-Linux-v0.2.1-steamdeck-clang-pgo.AppImage",
        "c",
    )


def test_install_component_and_launcher(tmp_path, fake_extract):
    img = _appimage(tmp_path / "Applications" / "Eden-Linux-v0.2.1-steamdeck-clang-pgo.AppImage")
    assert fork_eden.install_component(str(tmp_path), img) == "installed"
    assert fork_eden.is_installed(str(tmp_path))
    assert fork_eden.install_component(str(tmp_path), img) == "current"
    assert len([c for c in fake_extract if c[0] != "flatpak"]) == 1
    assert fork_eden.install_launcher(str(tmp_path)) == "installed"
    with open(fork_eden.launcher_path(str(tmp_path))) as f:
        assert 'exec "$d/app/AppRun" -f -g "$@"' in f.read()
    with open(fork_eden.ryubing_slot_path(str(tmp_path))) as f:
        slot = f.read()
    assert '/../eden" && pwd)' in slot and 'exec "$d/app/AppRun" -f -g "$@"' in slot


def test_ryubing_slot_takes_over_tenders_ryubing_launcher_only(tmp_path):
    slot = fork_eden.ryubing_slot_path(str(tmp_path))
    os.makedirs(os.path.dirname(slot))
    pathlib.Path(slot).write_text("#!/bin/bash\n# tender-ryubing-launcher (test5: headless)\nexec x\n")
    assert fork_eden.install_launcher(str(tmp_path)) == "installed"
    pathlib.Path(slot).write_text("#!/bin/bash\nexec my-own\n")
    assert fork_eden.install_launcher(str(tmp_path)) == "kept"
    assert "my-own" in pathlib.Path(slot).read_text()


def test_paths_created_then_extended(tmp_path):
    cfg = str(tmp_path / "qt-config.ini")
    assert fork_eden.ensure_paths(cfg, "/home/deck/retrodeck/roms/switch/") == "created"
    text = pathlib.Path(cfg).read_text()
    assert text.startswith("[UI]\n")
    assert "Paths\\external_content_dirs\\1\\path=/home/deck/retrodeck/roms/switch\n" in text
    assert "Paths\\external_content_dirs\\size=1" in text
    assert "Paths\\gamedirs\\4\\deep_scan\\default=false\nPaths\\gamedirs\\4\\deep_scan=true" in text
    assert fork_eden.ensure_paths(cfg, "/home/deck/retrodeck/roms/switch") == "present"


def test_paths_fix_the_old_top_level_section_and_extend_edens_own(tmp_path):
    cfg = tmp_path / "qt-config.ini"
    cfg.write_text(
        "[UI]\ntheme=dark\nPaths\\gamedirs\\1\\path=SDMC\nPaths\\gamedirs\\size=1\n"
        "Paths\\external_content_dirs\\1\\path=/other\nPaths\\external_content_dirs\\size=1\n"
        "[Paths]\nexternal_content_dirs\\1\\path=/roms/switch\nexternal_content_dirs\\size=1\n"
        "[Controls]\ny=2\n"
    )
    assert fork_eden.ensure_paths(str(cfg), "/roms/switch") == "added"
    text = cfg.read_text()
    assert "[Paths]" not in text and "[Controls]\ny=2" in text and "theme=dark" in text
    assert "Paths\\gamedirs\\2\\path=/roms/switch" in text and "Paths\\gamedirs\\size=2" in text
    assert "Paths\\external_content_dirs\\2\\path=/roms/switch" in text
    assert text.count("Paths\\external_content_dirs\\size=") == 1 and "Paths\\external_content_dirs\\size=2" in text


def test_firmware_keys_and_mods(tmp_path):
    data = str(tmp_path / "eden")
    fw = _zip(
        tmp_path / "fw.zip",
        {
            "00e7f53ae3ee4d6fd915b1ae26fbd1be.cnmt.nca": b"m",
            "x/02d227be9dd2682bc52551bd10cbe992.nca": b"n",
            "a.txt": b"t",
        },
    )
    assert fork_eden.install_firmware_zip(fw, data) == 2
    reg = os.path.join(data, "nand", "system", "Contents", "registered")
    assert sorted(os.listdir(reg)) == [
        "00e7f53ae3ee4d6fd915b1ae26fbd1be.cnmt.nca",
        "02d227be9dd2682bc52551bd10cbe992.nca",
    ]
    k = tmp_path / "prod.keys"
    k.write_text("header_key = 00ff\n")
    assert fork_eden.install_keys([str(k)], data) == ["prod.keys"]
    assert os.path.isfile(os.path.join(data, "keys", "prod.keys"))
    game = _game(tmp_path / "roms")
    assert fork_eden.install_mods(str(game), data) == {"title_id": BASE_TID, "mods": ["Korean"]}
    assets = pathlib.Path(data, "load", BASE_TID.upper(), "Korean", "romfs", "Data", "a.assets")
    assert assets.read_bytes() == b"A"
    assert not os.path.exists(os.path.join(data, "load", "mods"))


def _server(tmp_path):
    src = tmp_path / "server"
    src.mkdir()
    (src / "prod.keys").write_text("header_key = 00ff\n")
    _zip(src / "Firmware 23.5.0.zip", {"00e7f53ae3ee4d6fd915b1ae26fbd1be.nca": b"n"})
    entries = [
        {"id": 1, "file_name": "prod.keys", "file_path": "bios/switch"},
        {"id": 3, "file_name": "Firmware 23.5.0.zip", "file_path": "bios/switch"},
    ]
    by_id = {e["id"]: e for e in entries}

    def download(fid, name, dest, progress=None):
        with open(src / by_id[fid]["file_name"], "rb") as s, open(dest, "wb") as d:
            d.write(s.read())

    return (lambda: entries), download


def test_setup_downloads_eden_when_missing_and_installs_everything(tmp_path, fake_extract, monkeypatch):
    home = tmp_path / "home"
    roms = tmp_path / "roms"
    _game(roms)

    def fake_download(user_home, report):
        report("download", "1 / 1 MB")
        return _appimage(home / "Applications" / "Eden-Linux-v0.2.1-steamdeck-clang-pgo.AppImage")

    monkeypatch.setattr(fork_eden, "download_appimage", fake_download)
    listing, download = _server(tmp_path)
    r = fork_eden.setup(str(home), str(roms), listing, download)
    assert r["success"] is True and r["downloaded"] is True
    assert (r["component"], r["launcher"], r["config"], r["sleep"]) == ("installed", "installed", "created", True)
    assert [
        "flatpak",
        "override",
        "--user",
        "--system-talk-name=org.freedesktop.login1",
        "net.retrodeck.retrodeck",
    ] in fake_extract
    assert r["keys"] == ["prod.keys"] and r["firmware"]["ncas"] == 1
    assert r["games"] == [{"title_id": BASE_TID, "mods": ["Korean"]}]


def test_setup_reports_a_failed_download(tmp_path, monkeypatch):
    monkeypatch.setattr(fork_eden, "download_appimage", lambda h, r: (_ for _ in ()).throw(OSError("offline")))
    r = fork_eden.setup(str(tmp_path), "", list, lambda *a: None)
    assert r["success"] is False and r["reason"] == "download_failed" and "offline" in r["message"]


def test_start_setup_runs_in_background(tmp_path, fake_extract):
    home = tmp_path / "home"
    _appimage(home / "Applications" / "Eden-Linux-v0.2.1-steamdeck-clang-pgo.AppImage")
    listing, download = _server(tmp_path)
    assert fork_eden.start_setup(str(home), "", listing, download)["running"] is True
    for t in list(threading.enumerate()):
        if t.name == "tender-eden-setup":
            t.join(10)
    assert fork_eden.progress()["result"]["success"] is True


def test_download_hook_is_quiet_without_eden(tmp_path, monkeypatch):
    monkeypatch.setattr(fork_eden, "_home", str(tmp_path))
    fork_eden.link_downloaded_game(str(_game(tmp_path / "roms")))
    assert not os.path.exists(fork_eden.data_dir(str(tmp_path)))


def test_ensure_setting_marks_it_non_default_and_respects_the_user(tmp_path):
    cfg = str(tmp_path / "qt-config.ini")
    fork_eden.ensure_paths(cfg, "/roms/switch")
    assert fork_eden.ensure_setting(cfg, "Miscellaneous", "log_filter", "*:Info Service.FS:Debug") is True
    text = pathlib.Path(cfg).read_text()
    assert "[Miscellaneous]\nlog_filter\\default=false\nlog_filter=*:Info Service.FS:Debug" in text
    assert "Paths\\gamedirs\\4\\deep_scan\\default=false" in text
    assert fork_eden.ensure_setting(cfg, "Miscellaneous", "log_filter", "x") is False
