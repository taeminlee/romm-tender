"""Fork addition (0.33.2-msu39): RomM web-player saves adopted into the Deck's slot."""

import logging

import fork_web_channel_saves as wc

CH = "01a28321-29f2-4c1e-9d0a-000000000001"


def _deck(id_, at, channel: str | None = CH, slot="autosave", h=None):
    return {
        "id": id_,
        "slot": slot,
        "emulator": "retroarch-mgba",
        "channel_id": channel,
        "updated_at": at,
        "file_name": "Game.srm",
        "content_hash": h or f"deck{id_}",
    }


def _web(id_, at, channel: str | None = CH, slot=None, emulator="mgba", h=None):
    return {
        "id": id_,
        "slot": slot,
        "emulator": emulator,
        "channel_id": channel,
        "updated_at": at,
        "file_name": "Game.srm",
        "content_hash": h or f"web{id_}",
    }


# rom 85 on the server: Deck autosaves 147/153/154, web saves 148-151 in between and after.
ROM85 = [
    _deck(147, "2026-12-20T10:00:00Z"),
    _web(148, "2026-12-20T11:00:00Z"),
    _web(149, "2026-12-20T11:30:00Z"),
    _deck(153, "2026-12-20T12:00:00Z"),
    _deck(154, "2026-12-20T13:00:00+00:00"),
    _web(150, "2026-12-21T09:00:00Z"),
    _web(151, "2026-12-21T09:30:00Z"),
]


def test_newer_same_channel_web_save_with_unchanged_local_is_adopted():
    d = wc.decide(ROM85, "autosave", local_unchanged=True)
    assert d["action"] == "adopt"
    assert d["web"]["id"] == 151
    assert d["slot_save"]["id"] == 154


def test_local_changed_is_left_for_a_manual_choice():
    d = wc.decide(ROM85, "autosave", local_unchanged=False)
    assert d["action"] == "manual"
    assert d["web"]["id"] == 151


def test_other_channel_is_ignored():
    saves = [_deck(1, "2026-12-20T10:00:00Z"), _web(2, "2026-12-21T10:00:00Z", channel="other")]
    assert wc.decide(saves, "autosave", True)["action"] == "none"


def test_older_web_save_is_ignored():
    saves = [_deck(1, "2026-12-21T10:00:00Z"), _web(2, "2026-12-20T10:00:00Z")]
    d = wc.decide(saves, "autosave", True)
    assert (d["action"], d["reason"]) == ("none", "no_newer_web_save")


def test_slot_save_without_channel_id_does_nothing():
    saves = [_deck(1, "2026-12-20T10:00:00Z", channel=None), _web(2, "2026-12-21T10:00:00Z", channel=None)]
    d = wc.decide(saves, "autosave", True)
    assert (d["action"], d["reason"]) == ("none", "no_channel")


def test_no_slot_save_or_no_named_slot_does_nothing():
    assert wc.decide([_web(2, "2026-12-21T10:00:00Z")], "autosave", True)["action"] == "none"
    assert wc.decide(ROM85, None, True)["action"] == "none"
    assert wc.decide(ROM85, "", True)["action"] == "none"


def test_web_save_in_another_named_slot_is_not_a_candidate():
    saves = [_deck(1, "2026-12-20T10:00:00Z"), _web(2, "2026-12-21T10:00:00Z", slot="quicksave")]
    assert wc.decide(saves, "autosave", True)["action"] == "none"


def test_content_already_in_the_slot_is_not_copied_again():
    saves = [_deck(1, "2026-12-20T10:00:00Z", h="same"), _web(2, "2026-12-21T10:00:00Z", h="same")]
    d = wc.decide(saves, "autosave", True)
    assert (d["action"], d["reason"]) == ("none", "already_in_slot")


def test_fork_save_kinds_and_other_file_types_are_skipped():
    pc98 = dict(_deck(1, "2026-12-20T10:00:00Z"), emulator="np2kai-disk", file_name="g.zip")
    assert wc.decide([pc98, _web(2, "2026-12-21T10:00:00Z")], "autosave", True)["reason"] == "not_retroarch"
    web_state = _web(2, "2026-12-21T10:00:00Z", emulator="np2kai")
    assert wc.decide([_deck(1, "2026-12-20T10:00:00Z"), web_state], "autosave", True)["action"] == "none"
    other = dict(_web(2, "2026-12-21T10:00:00Z"), file_name="Game.sav")
    d = wc.decide([_deck(1, "2026-12-20T10:00:00Z"), other], "autosave", True)
    assert (d["action"], d["reason"]) == ("none", "other_file_type")


def test_local_unchanged_compares_with_last_sync_hash():
    files = [{"path": "/s/Game.srm", "filename": "Game.srm"}]
    hashes = {"/s/Game.srm": "abc"}
    assert wc.local_unchanged(files, {"Game.srm": "abc"}, hashes.__getitem__)
    assert not wc.local_unchanged(files, {"Game.srm": "old"}, hashes.__getitem__)
    assert not wc.local_unchanged(files, {}, hashes.__getitem__)  # never synced
    assert wc.local_unchanged([], {"Game.srm": "abc"}, hashes.__getitem__)  # nothing on disk to lose


def test_setting_defaults_on():
    assert wc.enabled({})
    assert not wc.enabled({"fork_web_channel_bridge": False})


async def _run(saves, unchanged, copy_result=None, list_error=None):
    copies = []
    hashed = []

    async def list_saves():
        if list_error:
            raise list_error
        return saves

    async def is_unchanged():
        hashed.append(1)
        return unchanged

    async def copy(save_id, slot):
        copies.append((save_id, slot))
        return copy_result or {"status": "ok"}

    d = await wc.run(
        85,
        active_slot="autosave",
        list_saves=list_saves,
        is_unchanged=is_unchanged,
        copy=copy,
        logger=logging.getLogger("t"),
    )
    return d, copies, hashed


async def test_run_adopts_through_the_copy_path(caplog):
    caplog.set_level(logging.INFO)
    d, copies, _ = await _run(ROM85, True)
    assert copies == [(151, "autosave")]
    assert d["copy"] == {"status": "ok"}
    assert "web save 151 from channel" in caplog.text and "adopted into slot 'autosave'" in caplog.text


async def test_run_keeps_a_changed_local_and_logs(caplog):
    caplog.set_level(logging.INFO)
    d, copies, _ = await _run(ROM85, False)
    assert copies == []
    assert d["action"] == "manual"
    assert "choose one by hand" in caplog.text


async def test_run_skips_hashing_when_there_is_nothing_to_adopt():
    _, copies, hashed = await _run([_deck(1, "2026-12-21T10:00:00Z")], True)
    assert copies == [] and hashed == []


async def test_run_never_raises():
    d, copies, _ = await _run(ROM85, True, list_error=OSError("offline"))
    assert d["reason"] == "error" and copies == []


# ── through SaveService.pre_launch_sync, with the fake RomM server ──────────

from tests.services.saves._helpers import (  # noqa: E402
    _create_save,
    _enable_sync_with_device,
    _file_md5,
    _install_rom,
    _seed_save_state_dict,
    _server_save_with_syncs,
    make_service,
)


def _rom42(tmp_path, local=b"deck-bytes", baseline=b"deck-bytes", bridge=True):
    svc, fake = make_service(tmp_path)
    path = _create_save(tmp_path, content=local)
    base = str(tmp_path / "baseline")
    with open(base, "wb") as f:
        f.write(baseline)
    _install_rom(svc, tmp_path)
    _enable_sync_with_device(svc)
    svc._config.settings["fork_web_channel_bridge"] = bridge
    _seed_save_state_dict(
        svc,
        42,
        {
            "system": "gba",
            "active_slot": "autosave",
            "slot_confirmed": True,
            "files": {"pokemon.srm": {"tracked_save_id": 100, "last_sync_hash": _file_md5(base)}},
        },
    )
    at = "2026-12-20T10:00:00Z"
    deck = _server_save_with_syncs(
        save_id=100,
        slot="autosave",
        updated_at=at,
        device_syncs=[{"device_id": "device-1", "is_current": True, "last_synced_at": at}],
    )
    deck.update(emulator="retroarch-mgba", channel_id=CH, content_hash=_file_md5(base))
    fake.saves[100] = deck
    fake.stage_device_sync(100, "device-1", at)  # this Deck is current on the slot head
    fake.set_server_save_content(100, baseline)
    web = _web(10, "2026-12-21T09:30:00Z")
    web.update(rom_id=42, file_name="pokemon.srm", download_path="/saves/pokemon.srm", file_size_bytes=9)
    fake.saves[10] = web
    fake.set_server_save_content(10, b"web-bytes")
    return svc, fake, path


async def test_pre_launch_adopts_the_web_save(tmp_path):
    svc, fake, path = _rom42(tmp_path)
    await svc.pre_launch_sync(42)
    assert path.read_bytes() == b"web-bytes"
    assert 10 in fake.saves and fake.saves[10].get("slot") is None  # source kept
    assert [s for s in fake.saves.values() if s.get("slot") == "autosave" and s["id"] != 100]


async def test_pre_launch_keeps_a_changed_local(tmp_path):
    svc, fake, path = _rom42(tmp_path, local=b"played-offline")
    await svc.pre_launch_sync(42)
    assert path.read_bytes() == b"played-offline"
    assert not [c for c in fake.call_log if c[0] == "download_save" and c[1][:1] == (10,)]


async def test_setting_off_leaves_the_web_save_in_legacy(tmp_path):
    svc, _fake, path = _rom42(tmp_path, bridge=False)
    await svc.pre_launch_sync(42)
    assert path.read_bytes() == b"deck-bytes"


async def test_whole_device_sync_adopts_the_web_save(tmp_path):
    svc, _fake, path = _rom42(tmp_path)
    await svc.sync_all_saves()
    assert path.read_bytes() == b"web-bytes"
