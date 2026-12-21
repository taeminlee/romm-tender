"""Fork msu40: the RomM server's NP2kai core installed before a PC-98 launch."""

from __future__ import annotations

import hashlib
import json
import os

import pytest

import fork_eden
import fork_np2kai_core as nc
import fork_pc98_live

STOCK = b"stock retrodeck np2kai core"
HB = b"patched hb np2kai core"
HB_SHA = hashlib.sha256(HB).hexdigest()
URL = "/hb/deck/np2kai-core.so"


def _info(sha=HB_SHA, name="np2kai_libretro.so", url=URL):
    return {"url": url, "sha256": sha, "name": name}


def _home(tmp_path, core: bytes | None = STOCK):
    home = str(tmp_path / "home")
    cores = os.path.join(home, ".var", "app", "net.retrodeck.retrodeck", "config", "retroarch", "cores")
    os.makedirs(cores)
    if core is not None:
        with open(os.path.join(cores, "np2kai_libretro.so"), "wb") as f:
            f.write(core)
    return home


class Server:
    def __init__(self, body: bytes = HB):
        self.body = body
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, dest: str) -> None:
        self.calls.append((url, dest))
        with open(dest, "wb") as f:
            f.write(self.body)


def _read(p):
    with open(p, "rb") as f:
        return f.read()


def _dir(home):
    return os.path.dirname(nc.core_path(home))


def test_install_keeps_the_stock_core_once(tmp_path):
    home = _home(tmp_path)
    dl = Server()
    assert nc.ensure(home, _info(), dl) == "installed"
    assert _read(nc.core_path(home)) == HB
    assert _read(nc.core_path(home) + ".retrodeck-orig") == STOCK
    assert dl.calls[0][0] == URL and os.path.dirname(dl.calls[0][1]) == _dir(home)
    assert sorted(os.listdir(_dir(home))) == ["np2kai_libretro.so", "np2kai_libretro.so.retrodeck-orig"]
    with open(os.path.join(home, ".config", "romm-tender", "np2kai-core.json")) as f:
        assert json.load(f)["sha256"] == HB_SHA


def test_install_without_a_stock_core_makes_no_backup(tmp_path):
    home = _home(tmp_path, core=None)
    assert nc.ensure(home, _info(), Server()) == "installed"
    assert os.listdir(_dir(home)) == ["np2kai_libretro.so"]


def test_already_current_downloads_nothing(tmp_path, monkeypatch):
    home = _home(tmp_path)
    assert nc.ensure(home, _info(), Server()) == "installed"
    dl = Server()
    hashed = []
    real = nc._digest
    monkeypatch.setattr(nc, "_digest", lambda p: hashed.append(p) or real(p))
    assert nc.ensure(home, _info(), dl) == "current"
    assert dl.calls == [] and hashed == []  # state file's size+mtime match: no re-hash


def test_current_without_state_is_hashed_once(tmp_path):
    home = _home(tmp_path, core=HB)
    dl = Server()
    assert nc.ensure(home, _info(), dl) == "current"
    assert dl.calls == []
    assert not os.path.exists(nc.core_path(home) + ".retrodeck-orig")


def test_stock_core_restored_by_an_update_is_replaced_again(tmp_path):
    home = _home(tmp_path)
    assert nc.ensure(home, _info(), Server()) == "installed"
    with open(nc.core_path(home), "wb") as f:  # RetroDECK update puts its own core back
        f.write(b"newer stock core")
    assert nc.ensure(home, _info(), Server()) == "installed"
    assert _read(nc.core_path(home)) == HB
    assert _read(nc.core_path(home) + ".retrodeck-orig") == STOCK  # first backup kept


def test_sha_mismatch_leaves_the_old_core_and_no_temp(tmp_path):
    home = _home(tmp_path)
    r = nc.ensure(home, _info(), Server(b"corrupt download"))
    assert r.startswith("failed:")
    assert _read(nc.core_path(home)) == STOCK
    assert os.listdir(_dir(home)) == ["np2kai_libretro.so"]


def test_download_error_is_reported_not_raised(tmp_path):
    home = _home(tmp_path)

    def boom(url, dest):
        with open(dest, "wb") as f:
            f.write(b"part")
        raise OSError("connection reset")

    r = nc.ensure(home, _info(), boom)
    assert r.startswith("failed:") and "connection reset" in r
    assert _read(nc.core_path(home)) == STOCK
    assert os.listdir(_dir(home)) == ["np2kai_libretro.so"]


def test_existing_backup_is_never_overwritten(tmp_path):
    home = _home(tmp_path)
    backup = nc.core_path(home) + ".retrodeck-orig"
    with open(backup, "wb") as f:
        f.write(b"the real original")
    assert nc.ensure(home, _info(), Server()) == "installed"
    assert _read(backup) == b"the real original"
    assert _read(nc.core_path(home)) == HB


@pytest.mark.parametrize(
    "info",
    [
        None,
        "x",
        {},
        _info(sha="abc"),
        _info(sha="z" * 64),
        _info(name="other_libretro.so"),
        _info(name="../np2kai_libretro.so"),
        _info(url="https://evil.example/core.so"),
        {"sha256": HB_SHA, "name": "np2kai_libretro.so"},
    ],
)
def test_missing_or_malformed_info_is_skipped(tmp_path, info):
    home = _home(tmp_path)
    dl = Server()
    assert nc.ensure(home, info, dl) == "skipped"
    assert dl.calls == [] and _read(nc.core_path(home)) == STOCK


def test_no_retrodeck_is_skipped(tmp_path):
    dl = Server()
    assert nc.ensure(str(tmp_path / "nohome"), _info(), dl) == "skipped"
    assert dl.calls == []


def test_setting_default_and_off():
    assert nc.enabled({}) is True
    assert nc.enabled({"fork_np2kai_core": False}) is False


# ── through SaveService.pre_launch_sync ──────────────────────────────────

from tests.services.saves._helpers import _install_rom, make_service  # noqa: E402


class Client:
    def __init__(self, answer):
        self.answer = answer
        self.paths: list[str] = []

    def request_once(self, path, timeout=None):
        self.paths.append(path)
        return self.answer

    def download(self, path, dest):
        Server()(path, dest)


def _svc(tmp_path, monkeypatch, system, answer=None, setting=None):
    home = _home(tmp_path)
    monkeypatch.setattr(fork_eden, "_home", home)
    calls: list[tuple] = []
    real = nc.ensure
    monkeypatch.setattr(nc, "ensure", lambda *a: calls.append(a) or real(*a))
    started: list[bool] = []
    monkeypatch.setattr(fork_pc98_live, "start", lambda *a, **k: started.append(os.path.isfile(nc.core_path(home) + ".retrodeck-orig")) or {"started": False})
    svc, _fake = make_service(tmp_path)
    if setting is not None:
        svc._config.settings["fork_np2kai_core"] = setting
    _install_rom(svc, tmp_path, system=system, file_name="game.hdi" if system == "pc98" else "pokemon.gba")
    client = Client(answer if answer is not None else {"enabled": True, "host": "https://romm.example/hb/ra", "np2kai_core": _info()})
    svc._config.romm_api._client = client
    return svc, home, calls, started, client


async def test_pre_launch_installs_the_core_for_pc98(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    svc, home, calls, started, client = _svc(tmp_path, monkeypatch, "pc98")
    await svc.pre_launch_sync(42)
    assert len(calls) == 1 and calls[0][0] == home
    assert _read(nc.core_path(home)) == HB
    assert client.paths.count("/hb/deck/ra-config") == 1  # reuses fork_ra_host's answer
    assert started == [True]  # done before the PC-98 hooks and the launch that follow
    assert "NP2kai core: installed" in caplog.text


async def test_pre_launch_leaves_other_systems_alone(tmp_path, monkeypatch):
    svc, home, calls, _s, _c = _svc(tmp_path, monkeypatch, "gba")
    await svc.pre_launch_sync(42)
    assert calls == [] and _read(nc.core_path(home)) == STOCK


async def test_pre_launch_setting_off(tmp_path, monkeypatch):
    svc, home, calls, _s, _c = _svc(tmp_path, monkeypatch, "pc98", setting=False)
    await svc.pre_launch_sync(42)
    assert calls == [] and _read(nc.core_path(home)) == STOCK


@pytest.mark.parametrize(
    "answer",
    [
        {"enabled": False, "np2kai_core": _info()},
        {"enabled": True, "host": "https://romm.example/hb/ra"},
    ],
)
async def test_pre_launch_needs_enabled_and_an_offered_core(tmp_path, monkeypatch, answer):
    svc, home, calls, _s, _c = _svc(tmp_path, monkeypatch, "pc98", answer=answer)
    await svc.pre_launch_sync(42)
    assert calls == [] and _read(nc.core_path(home)) == STOCK
