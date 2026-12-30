import json
import struct

import fork_pc98_live
import fork_pc98_offline
import fork_pc98_saves
import hb_pc98_eval
import hb_pc98fs
from fork_ra_offline import Bridge


def fat_image(path):
    """Minimal real FAT12 disk with one byte in SAVE.DAT."""
    data = bytearray(1474560)
    data[0:3] = b"\xeb\x3c\x90"
    struct.pack_into("<HBHBHHBH", data, 11, 512, 1, 1, 2, 224, 2880, 0xF0, 9)
    for off in (512, 5120):
        data[off : off + 5] = b"\xf0\xff\xff\xff\x0f"
    root = 19 * 512
    data[root : root + 11] = b"SAVE    DAT"
    data[root + 11] = 32
    struct.pack_into("<H", data, root + 26, 2)
    struct.pack_into("<I", data, root + 28, 1)
    path.write_bytes(data)
    return 33 * 512


def make_bundle(path, rom_id=7):
    pristine = path.read_bytes()
    hashes = [fork_pc98_saves._bh(pristine[i : i + 65536]) for i in range(0, len(pristine), 65536)]
    aid = 900_000_000 + rom_id * 1000 + 1
    return {
        "ok": True,
        "enabled": True,
        "rom_id": rom_id,
        "user_id": 1,
        "user": "test",
        "version": 3,
        "game_id": 98_000_000 + rom_id,
        "mailbox": 0x3FF000,
        "files": {path.name: {"base": "base", "size": len(pristine), "blocks": hashes}},
        "targets": {path.name: hb_pc98fs.target_baseline(str(path), {"SAVE.DAT"})},
        "definition": {
            "regions": [{"files": ["SAVE.DAT"], "state": False}],
            "achievements": [{"k": 1, "title": "First", "desc": "flag", "logic": "0xH000000=1"}],
        },
        "patch": {"Success": True, "PatchData": {"ID": 98_000_000 + rom_id, "Achievements": [{"ID": aid}]}},
        "achievementsets": {
            "Success": True,
            "GameId": 98_000_000 + rom_id,
            "Sets": [{"Achievements": [{"ID": aid, "Points": 5}]}],
        },
        "unlocks": [],
    }


def test_disk_offline_watch_replays_exact_proof(tmp_path):
    image = tmp_path / "game.hdi"
    offset = fat_image(image)
    bundle = make_bundle(image)
    game = fork_pc98_offline.OfflineGame(tmp_path / "cache", 7)
    assert game.refresh(lambda _: bundle, 1)
    with image.open("r+b") as f:
        f.seek(offset)
        f.write(b"\x01")
    changes = fork_pc98_saves.diff(bundle["files"], {image.name: str(image)})
    # Local extraction must agree with the original + overlay server parser.
    pristine = tmp_path / "pristine.hdi"
    fat_image(pristine)
    expected = hb_pc98fs.changed_files(str(pristine), changes[image.name])
    assert game.changed_files({image.name: str(image)}) == expected == {"SAVE.DAT": b"\x01"}
    shown = []

    def must_not_post(_):
        raise AssertionError("airplane mode")

    watcher = fork_pc98_live.Watcher(
        7, bundle["files"], {image.name: str(image)}, must_not_post, shown.append, offline_game=game, settle=0
    )
    assert watcher.check()
    assert shown[0][0]["id"] == 900_007_001
    game = fork_pc98_offline.OfflineGame(tmp_path / "cache", 7)
    assert game.evaluate({image.name: str(image)}) == []
    sent = []
    assert game.flush(lambda _: {"ok": True}, lambda payload: sent.append(payload) or {"ok": True, "new": []})
    assert sent[0]["definition_version"] == 3
    assert sent[0]["zip"]
    assert not list((game.folder / "proofs").glob("*.json"))


def test_new_mutable_hash_is_local_and_waits_to_replay(tmp_path):
    image = tmp_path / "game.hdi"
    fat_image(image)
    bundle = make_bundle(image)
    bridge = Bridge(tmp_path / "bridge", "https://example.invalid/hb/ra")
    md5 = "a" * 32
    bridge.register_pc98(md5, bundle)
    user = {"u": "test", "t": "token"}
    with bridge.connect() as db:
        bridge.remember(db, {"r": "login2", **user}, {"Success": True, "Token": "token"})

    def no_network(*args):
        raise AssertionError("custom hash must not be forwarded")

    bridge.request = no_network
    assert bridge.handle({"r": "gameid", "m": md5})["GameID"] == bundle["game_id"]
    assert bridge.handle({"r": "achievementsets", **user, "m": md5})["Success"]
    assert bridge.handle({"r": "startsession", **user, "m": md5, "h": "0"})["Success"]
    assert bridge.handle({"r": "awardachievement", **user, "m": md5, "a": "900007001", "h": "0"})["Success"]
    bridge.retry_lock.acquire()
    bridge.retry()  # unregistered hash: no request
    with bridge.connect() as db:
        db.execute("UPDATE pc98_sets SET registered=1 WHERE hash=?", (md5,))
    calls = []
    bridge.request = lambda path, fields: calls.append(path) or json.dumps({"Success": True}).encode()
    bridge.retry_lock.acquire()
    bridge.retry()
    assert calls == ["/offline-award"]
