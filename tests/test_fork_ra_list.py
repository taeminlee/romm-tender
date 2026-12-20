"""Fork addition (0.33.2-msu37): achievements for ROMs RomM RA serves itself."""

import time

import fork_ra_list as rl


def _reset(fetch):
    rl._state.update(at=0.0, roms={}, busy=False)
    rl.configure(fetch)


def test_map_is_fetched_in_background_and_cached():
    calls = []

    def fetch(path):
        calls.append(path)
        return {"ok": True, "roms": {"49": 4879, "178": 98000178}}

    _reset(fetch)
    rl.game_id(49)  # first look starts the refresh
    for _ in range(100):
        if rl._state["roms"]:
            break
        time.sleep(0.01)
    assert rl.game_id(49) == 4879
    assert rl.game_id("178") == 98000178
    assert rl.game_id(16) is None
    assert calls == ["/hb/ra/deck/maps"]  # cached within the TTL


def test_server_without_addon_means_no_data():
    def fetch(path):
        raise OSError("404")

    _reset(fetch)
    rl.refresh()
    assert rl.game_id(49) is None
    assert rl.fetch_achievements(49) is None


def test_achievements_answer_is_checked():
    answers = {
        "/hb/ra/deck/achievements?rom_id=49": {
            "ok": True, "mapped": True, "achievements": [{"badge_id": "1"}],
            "progress": {"earned": 1, "total": 1, "earned_achievements": [{"id": "1"}]},
        },
        "/hb/ra/deck/achievements?rom_id=16": {"ok": True, "mapped": False},
    }
    _reset(answers.get)
    assert rl.fetch_achievements(49)["progress"]["earned"] == 1
    assert rl.fetch_achievements(16) is None
    assert rl.fetch_achievements(99) is None


def test_unconfigured_does_nothing():
    _reset(None)
    assert rl.game_id(1) is None
    assert rl.fetch_achievements(1) is None
