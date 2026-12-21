"""Fork addition (0.33.2-msu41): rom-launcher runs PC-98 games with Tender's HB NP2kai core while it exists."""

import os
import pathlib
import subprocess

LAUNCHER = pathlib.Path(__file__).resolve().parent.parent / "bin" / "rom-launcher"
HB_BOX = "/var/config/retroarch/hb-cores/np2kai_libretro.so"
STOCK_BOX = "/var/config/retroarch/cores/np2kai_libretro.so"
APP = "net.retrodeck.retrodeck"


def _env(tmp_path, with_core=True):
    home = tmp_path / "home"
    core = home / ".var/app/net.retrodeck.retrodeck/config/retroarch/hb-cores/np2kai_libretro.so"
    core.parent.mkdir(parents=True)
    if with_core:
        core.write_bytes(b"hb")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "flatpak").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
    (bin_dir / "flatpak").chmod(0o755)
    return {"HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}"}


def _run(env, *args):
    out = subprocess.run(["bash", str(LAUNCHER), "flatpak", *args], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.splitlines()


def test_core_in_the_override_is_swapped(tmp_path):
    rom = "/home/deck/retrodeck/roms/pc98/G.hdi"
    got = _run(_env(tmp_path), "run", APP, "-e", f"%EMULATOR_RETROARCH% -L {STOCK_BOX} %ROM%", rom)
    assert got == ["run", APP, "-e", f"%EMULATOR_RETROARCH% -L {HB_BOX} %ROM%", rom]


def test_plain_launch_gets_the_override(tmp_path):
    rom = "/home/deck/retrodeck/roms/pc98/G.hdi/G.hdi"
    assert _run(_env(tmp_path), "run", APP, rom) == ["run", APP, "-e", f"%EMULATOR_RETROARCH% -L {HB_BOX} %ROM%", rom]


def test_without_the_core_nothing_changes(tmp_path):
    rom = "/home/deck/retrodeck/roms/pc98/G.hdi"
    assert _run(_env(tmp_path, with_core=False), "run", APP, rom) == ["run", APP, rom]


def test_other_systems_and_other_cores_are_left_alone(tmp_path):
    env = _env(tmp_path)
    snes = "/home/deck/retrodeck/roms/snes/G.sfc"
    assert _run(env, "run", APP, snes) == ["run", APP, snes]
    other = "%EMULATOR_RETROARCH% -L /var/config/retroarch/cores/other_libretro.so %ROM%"
    pc98 = "/home/deck/retrodeck/roms/pc98/G.hdi"
    assert _run(env, "run", APP, "-e", other, pc98) == ["run", APP, "-e", other, pc98]
