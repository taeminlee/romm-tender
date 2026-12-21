"""Fork msu40/msu41: the RomM server's NP2kai core installed (in Tender's hb-cores folder) before a PC-98 launch."""

from __future__ import annotations

import hashlib
import json
import os

import fork_eden
import fork_np2kai_core as nc
import fork_pc98_live
import pytest

STOCK = b"stock retrodeck np2kai core"
HB = b"patched hb np2kai core"
HB_SHA = hashlib.sha256(HB).hexdigest()
URL = "/hb/deck/np2kai-core.so"


def _info(sha=HB_SHA, name="np2kai_libretro.so", url=URL):
    return {"url": url, "sha256": sha, "name": name}


def _home(tmp_path, core: bytes | None = STOCK, cores_link: bool = False):
    """RetroDECK's config/retroarch with its cores entry: a plain folder holding *core*, or (like a real
    Deck) a link into the flatpak that does not resolve outside the sandbox."""
    home = str(tmp_path / "home")
    ra = os.path.join(home, ".var", "app", "net.retrodeck.retrodeck", "config", "retroarch")
    os.makedirs(ra)
    cores = os.path.join(ra, "cores")
    if cores_link:
        os.symlink("/app/share/libretro/cores", cores)
    else:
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


def test_install_goes_to_tenders_own_folder(tmp_path):
    home = _home(tmp_path)
    dl = Server()
    assert nc.ensure(home, _info(), dl) == "installed"
    assert _read(nc.core_path(home)) == HB
    assert nc.core_path(home).endswith("/config/retroarch/hb-cores/np2kai_libretro.so")
    assert _read(nc.retrodeck_core_path(home)) == STOCK  # RetroDECK's core untouched
    assert dl.calls[0][0] == URL and os.path.dirname(dl.calls[0][1]) == _dir(home)
    assert os.listdir(_dir(home)) == ["np2kai_libretro.so"]
    assert os.stat(nc.core_path(home)).st_mode & 0o777 == 0o755
    with open(os.path.join(home, ".config", "romm-tender", "np2kai-core.json")) as f:
        assert json.load(f)["sha256"] == HB_SHA


def test_cores_link_into_the_flatpak_works(tmp_path):
    """msu40 failed here with FileExistsError on every launch (seen on a real Deck)."""
    home = _home(tmp_path, cores_link=True)
    assert nc.ensure(home, _info(), Server()) == "installed"
    assert _read(nc.core_path(home)) == HB
    assert os.readlink(os.path.dirname(nc.retrodeck_core_path(home))) == "/app/share/libretro/cores"


def test_msu40_replacement_is_put_back(tmp_path):
    home = _home(tmp_path, core=HB)
    with open(nc.retrodeck_core_path(home) + ".retrodeck-orig", "wb") as f:
        f.write(STOCK)
    assert nc.ensure(home, _info(), Server()) == "installed"
    assert _read(nc.retrodeck_core_path(home)) == STOCK
    assert not os.path.exists(nc.retrodeck_core_path(home) + ".retrodeck-orig")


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
    home = _home(tmp_path)
    os.makedirs(_dir(home))
    with open(nc.core_path(home), "wb") as f:
        f.write(HB)
    dl = Server()
    assert nc.ensure(home, _info(), dl) == "current"
    assert dl.calls == []


def test_a_new_server_core_replaces_the_old_one(tmp_path):
    home = _home(tmp_path)
    assert nc.ensure(home, _info(), Server()) == "installed"
    new = b"rebuilt hb core"
    assert nc.ensure(home, _info(sha=hashlib.sha256(new).hexdigest()), Server(new)) == "installed"
    assert _read(nc.core_path(home)) == new


def test_sha_mismatch_leaves_the_old_core_and_no_temp(tmp_path):
    home = _home(tmp_path)
    assert nc.ensure(home, _info(), Server()) == "installed"
    r = nc.ensure(home, _info(sha="1" * 64), Server(b"corrupt download"))
    assert r.startswith("failed:")
    assert _read(nc.core_path(home)) == HB
    assert os.listdir(_dir(home)) == ["np2kai_libretro.so"]


def test_download_error_is_reported_not_raised(tmp_path):
    home = _home(tmp_path)

    def boom(url, dest):
        with open(dest, "wb") as f:
            f.write(b"part")
        raise OSError("connection reset")

    r = nc.ensure(home, _info(), boom)
    assert r.startswith("failed:") and "connection reset" in r
    assert not os.path.exists(nc.core_path(home))
    assert os.listdir(_dir(home)) == []


def test_retire_removes_the_core_and_state(tmp_path):
    home = _home(tmp_path)
    assert nc.ensure(home, _info(), Server()) == "installed"
    assert nc.retire(home) is True
    assert not os.path.exists(nc.core_path(home))
    assert not os.path.exists(os.path.join(home, ".config", "romm-tender", "np2kai-core.json"))
    assert nc.retire(home) is False
    assert _read(nc.retrodeck_core_path(home)) == STOCK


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
    assert dl.calls == [] and not os.path.exists(nc.core_path(home))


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

    def start(*a, **k):
        started.append(os.path.isfile(nc.core_path(home)))
        return {"started": False}

    monkeypatch.setattr(fork_pc98_live, "start", start)
    svc, _fake = make_service(tmp_path)
    if setting is not None:
        svc._config.settings["fork_np2kai_core"] = setting
    _install_rom(svc, tmp_path, system=system, file_name="game.hdi" if system == "pc98" else "pokemon.gba")
    offered = {"enabled": True, "host": "https://romm.example/hb/ra", "np2kai_core": _info()}
    client = Client(answer if answer is not None else offered)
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
    assert calls == [] and not os.path.exists(nc.core_path(home))


async def test_pre_launch_setting_off_removes_the_core(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    svc, home, calls, _s, _c = _svc(tmp_path, monkeypatch, "pc98", setting=False)
    os.makedirs(_dir(home))
    with open(nc.core_path(home), "wb") as f:
        f.write(HB)
    await svc.pre_launch_sync(42)
    assert calls == [] and not os.path.exists(nc.core_path(home))
    assert "NP2kai core: removed" in caplog.text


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
    assert calls == [] and not os.path.exists(nc.core_path(home))
