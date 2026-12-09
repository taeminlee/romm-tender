"""Fork addition (0.33.1-msu26): one-button PC-98 setup for RetroDECK's RetroArch (np2kai core).

PC-98 adventure games want a keyboard and a mouse. This sets the np2kai core so
the Deck plays them from its buttons:

- CPU clock multiplier 16 (2.4576 MHz x 16, about 39 MHz): the core's 4 made
  EVE burst error crawl on the Deck.
- ``np2kai_joymode = "Arrows"``: the core turns the RetroPad into keys
  (D-pad = cursor keys, A=x, B=z, X=Space, Y=Ctrl, L=BackSpace, R=Shift,
  Select=ESC, Start=Return; ``j2k_key_arrow`` in ``sdl/libretro/libretro.c``).
- A core remap (``config/remaps/<core>/<core>.rmp``) moves the Deck's buttons
  onto those: A=Return, B=ESC, X=Space, Y=BackSpace, R2=mouse left click
  (RetroPad R3, the core's right-stick-mouse click), L2=ESC (cancel, what a
  right click does in most of these games).
- The right stick moves the mouse (``np2kai_stick2mouse = "R-stick"``), and the
  NP2 menu moves from L2 to L3 (``np2kai_joynp2menu``).

Options go into every RetroArch options file that holds np2kai options (the
global ``retroarch-core-options.cfg`` RetroDECK uses, and per-core or per-game
``.opt`` files), or a new per-core file when there is none. RetroArch rewrites
options on exit, so nothing is changed while it runs.
"""

from __future__ import annotations

import glob
import os
from typing import Any

import fork_game_config

CORE = "Neko Project II kai"

OPTIONS = {
    "np2kai_clk_mult": "16",
    "np2kai_joymode": "Arrows",
    "np2kai_joynp2menu": "L3",
    "np2kai_stick2mouse": "R-stick",
    "np2kai_stick2mouse_shift": "R1",
    "np2kai_inputmouse": "ON",
}

# RetroPad ids: B=0 Y=1 SELECT=2 START=3 UP=4 DOWN=5 LEFT=6 RIGHT=7 A=8 X=9 L=10 R=11 L2=12 R2=13 L3=14 R3=15.
# The Deck's A/B/X/Y are RetroPad B/A/Y/X.
REMAP = {
    "input_libretro_device_p1": "1",
    "input_remap_port_p1": "0",
    "input_player1_btn_b": "3",  # Deck A -> Start -> Return
    "input_player1_btn_a": "2",  # Deck B -> Select -> ESC
    "input_player1_btn_y": "9",  # Deck X -> X -> Space
    "input_player1_btn_x": "10",  # Deck Y -> L -> BackSpace
    "input_player1_btn_r2": "15",  # R2 -> R3 -> mouse left click
    "input_player1_btn_l2": "2",  # L2 -> Select -> ESC
}


def retroarch_dir(user_home: str) -> str:
    return os.path.join(user_home, ".var", "app", "net.retrodeck.retrodeck", "config", "retroarch")


def retroarch_running() -> bool:
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv0 = f.read().split(b"\0", 1)[0]
        except OSError:
            continue
        if os.path.basename(argv0) == b"retroarch":
            return True
    return False


def set_keys(path: str, values: dict[str, str]) -> bool:
    """Set ``key = "value"`` lines in a RetroArch cfg file, keeping the rest; True when it changed."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    seen: set[str] = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in values:
            if key in seen:
                continue
            seen.add(key)
            line = f'{key} = "{values[key]}"'
        out.append(line)
    out.extend(f'{k} = "{v}"' for k, v in values.items() if k not in seen)
    if out == lines:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tender-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)
    return True


def option_files(user_home: str) -> list[str]:
    """RetroArch options files that hold np2kai options; the per-core file when none does."""
    ra = retroarch_dir(user_home)
    found = []
    per_core = glob.glob(os.path.join(ra, "config", "*", "*.opt")) + glob.glob(
        os.path.join(ra, "config", "*", "*", "*.opt")
    )
    # Game files written from the server's per-game settings (fork_game_config, msu28) are that
    # game's own (a shooter's keypad layout); leave them out.
    from_server = set(fork_game_config._load_state(user_home))
    for p in [os.path.join(ra, "retroarch-core-options.cfg"), *sorted(per_core)]:
        if os.path.splitext(os.path.basename(p))[0] in from_server:
            continue
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                if "np2kai_" in f.read():
                    found.append(p)
        except OSError:
            continue
    return found or [os.path.join(ra, "config", CORE, f"{CORE}.opt")]


def remap_path(user_home: str) -> str:
    return os.path.join(retroarch_dir(user_home), "config", "remaps", CORE, f"{CORE}.rmp")


def setup(user_home: str) -> dict[str, Any]:
    if not os.path.isdir(retroarch_dir(user_home)):
        return {
            "success": False,
            "message": "RetroDECK 의 RetroArch 설정이 없습니다. RetroDECK 을 먼저 한 번 실행하세요.",
        }
    if retroarch_running():
        return {"success": False, "message": "RetroArch 가 실행 중입니다. 게임을 끄고 다시 누르세요."}
    files = option_files(user_home)
    for p in files:
        set_keys(p, OPTIONS)
    set_keys(remap_path(user_home), REMAP)
    return {"success": True, "options": len(files)}
