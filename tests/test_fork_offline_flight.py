import json

from fork_live_sram import SaveTracker
from fork_ra_offline import Bridge


def test_debounces_live_save_changes():
    tracker = SaveTracker((("a.srm", "old"),))
    changed = (("a.srm", "new"),)
    assert not tracker.offer(changed, 100)
    assert not tracker.offer(changed, 104)
    assert tracker.offer(changed, 105)
    tracker.complete(changed)
    assert not tracker.offer(changed, 111)


def test_offline_ra_cache_unlock_and_local_only_retry(tmp_path):
    bridge = Bridge(tmp_path, "https://example.invalid/hb/ra")
    user = {"u": "test", "t": "token"}
    game_hash = "1" * 32
    data = {
        "gameid": {"Success": True, "GameID": 42},
        "achievementsets": {"Success": True, "GameId": 42, "Sets": [{"Achievements": [{"ID": 7, "Points": 5}]}]},
        "startsession": {"Success": True, "Unlocks": [], "HardcoreUnlocks": []},
    }
    requests = [
        {"r": "gameid", "m": game_hash},
        {"r": "achievementsets", **user, "m": game_hash},
        {"r": "startsession", **user, "m": game_hash, "g": "42", "h": "0"},
    ]
    with bridge.connect() as db:
        for fields in requests:
            bridge.remember(db, fields, data[fields["r"]])

    def disconnected(*args):
        raise OSError("airplane mode")

    bridge.request = disconnected
    for fields in requests:
        assert bridge.handle(fields)["Success"]
    award = {"r": "awardachievement", **user, "m": game_hash, "a": "7", "h": "0"}
    assert bridge.handle(award)["AchievementID"] == 7
    assert bridge.handle(requests[-1])["Unlocks"][0]["ID"] == 7
    # Reopening the bridge after a restart retains the award and the set.
    bridge = Bridge(tmp_path, "https://example.invalid/hb/ra")
    called = []

    def reconnect(path, fields):
        called.append((path, fields))
        return json.dumps({"Success": False, "LocalOnly": True}).encode()

    bridge.request = reconnect
    bridge.retry_lock.acquire()
    bridge.retry()
    assert called == [("/offline-award", award)]
    with bridge.connect() as db:
        assert db.execute("SELECT sent FROM awards").fetchone()[0] == 1
