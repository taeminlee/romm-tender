"""Fork addition (0.33.1-msu16): the launcher clears a Ryubing left behind before a Switch game starts."""

import os
import pathlib
import subprocess

LAUNCHER = pathlib.Path(__file__).resolve().parent.parent / "bin" / "rom-launcher"
PATTERN = "retrodeck/external_components/(ryubing/bin/Ryujinx|eden/app/)"


def _fake_tools(tmp_path, running_checks):
    """pkill/pgrep stand-ins that log their arguments; pgrep reports a process for *running_checks* calls."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls"
    count = tmp_path / "count"
    count.write_text("0")
    (bin_dir / "pkill").write_text(f'#!/bin/sh\necho "pkill $*" >> {log}\nexit 0\n')
    (bin_dir / "pgrep").write_text(
        f'#!/bin/sh\necho "pgrep $*" >> {log}\nn=$(cat {count}); echo $((n+1)) > {count}\n'
        f'[ "$n" -lt {running_checks} ] && exit 0 || exit 1\n'
    )
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    return bin_dir, log


def _launch(tmp_path, bin_dir, rom):
    env = {"HOME": str(tmp_path / "nohome"), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    return subprocess.run(["bash", str(LAUNCHER), "echo", "RUN", rom], env=env, capture_output=True, text=True)


def test_switch_game_clears_a_leftover_ryujinx(tmp_path):
    bin_dir, log = _fake_tools(tmp_path, running_checks=0)
    out = _launch(tmp_path, bin_dir, "/home/deck/retrodeck/roms/switch/Game.nsp/Game.nsp")
    assert out.stdout.strip() == "RUN /home/deck/retrodeck/roms/switch/Game.nsp/Game.nsp"
    assert log.read_text().splitlines() == [f"pkill -f -- {PATTERN}", f"pgrep -f -- {PATTERN}"]


def test_a_ryujinx_that_ignores_sigterm_is_killed(tmp_path):
    bin_dir, log = _fake_tools(tmp_path, running_checks=99)
    out = _launch(tmp_path, bin_dir, "/home/deck/retrodeck/roms/switch/Game.nsp")
    assert out.returncode == 0 and out.stdout.strip().startswith("RUN")
    assert log.read_text().splitlines()[-1] == f"pkill -9 -f -- {PATTERN}"


def test_other_systems_are_left_alone(tmp_path):
    bin_dir, log = _fake_tools(tmp_path, running_checks=0)
    out = _launch(tmp_path, bin_dir, "/home/deck/retrodeck/roms/snes/Game.sfc")
    assert out.stdout.strip() == "RUN /home/deck/retrodeck/roms/snes/Game.sfc"
    assert not log.exists()
