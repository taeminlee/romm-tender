"""Fork addition (0.33.1-msu10, reworked msu14): one-button Switch setup for Ryubing (the Ryujinx continuation).

RetroDECK 0.10 (0.10.5b and later) no longer ships a Switch emulator. Its
``es_find_rules.xml`` still lists "Ryubing (Standalone)", pointing only at a
component: ``/var/data/retrodeck/external_components/ryubing/component_launcher.sh``
(seen on a Deck, 0.10.10b). RetroDECK built that component, until it was
removed, from the official Ryubing AppImage: ``usr/bin`` copied to ``bin/`` and
``bin/Ryujinx.sh`` started from the launcher (RetroDECK/components,
archive_old/ryubing). This module does the same from an AppImage the user
downloaded, so Ryubing runs inside RetroDECK's sandbox like any of its
emulators: in Game Mode its window is the game's, and it gets the sandbox's
display and sound. (msu12/13 started the host flatpak through
``flatpak-spawn --host`` instead; on the Deck that window never appeared in Game
Mode and sound failed, so that path is gone.)

Inside the sandbox ``XDG_CONFIG_HOME`` is ``~/.var/app/net.retrodeck.retrodeck/config``,
so Ryubing's data lives in ``<that>/Ryujinx``. Files are placed in the layout
Ryubing itself writes (read from the Ryubing source, git.ryujinx.app/ryubing/ryujinx,
2026-12):

- **Keys**: ``*.keys`` into ``<base>/system`` (``ContentManager.InstallKeys``).
- **Firmware**: every ``.nca`` of the firmware zip, ``.cnmt`` dropped from the
  name, as ``<base>/bis/system/Contents/registered/<id>.nca/00``; the whole
  ``registered`` folder is replaced (``InstallFromZip`` + ``FinishInstallation``).
- **Updates**: ``<base>/games/<titleid>/updates.json`` = ``{"selected": path,
  "paths": [...]}`` (``TitleUpdatesHelper``; snake_case JSON).
- **Mods**: ``<base>/mods/contents/<titleid>/<name>/romfs|exefs`` — a mod with
  no ``mods.json`` entry is enabled (``ModLoader``: ``modData?.Enabled ?? true``).
- **Config.json**, only when there is none: RetroDECK's own Ryubing defaults
  (no update check, fullscreen), shipped beside this module as
  ``fork_ryubing_config.json`` (RetroDECK/components, GPL-3.0,
  archive_old/ryubing/rd_assets/rd_config/Config.json), changed in msu15 to what
  Ryubing 1.4.0 saved on the Deck in Game Mode: the controller is
  ``GamepadSDL3`` ``0-00000003-28de-0000-ff11-000001000000`` (RetroDECK's
  SDL2-era ``1-…`` matched nothing, so no button worked), bound as Player 1 and
  as Handheld, with docked mode off (720p, touch stays on).

Keys and firmware come from the RomM server's ``switch`` firmware entries. A
RomM Switch game laid out as ``<game>.nsp`` + ``update/*.nsp`` + ``mod/*.zip``
is linked the same way when it is downloaded, and again by the setup button.
Zip archives are untrusted: only known shapes are extracted, by name, with no
absolute paths, no ``..`` and no links.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import zipfile
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

RETRODECK_ID = "net.retrodeck.retrodeck"
MAX_MOD_BYTES = 8 * 1024 * 1024 * 1024
_NCA_RE = re.compile(r"^[0-9a-f]{32}\.nca$")
_TID_RE = re.compile(r"^[0-9a-f]{16}$")
_KEY_LINE = re.compile(r"^\s*[A-Za-z0-9_]+\s*=\s*[0-9A-Fa-f]+\s*$")
_MOD_DIRS = ("romfs", "exefs", "cheats")
_APPIMAGE_RE = re.compile(r"^ryujinx.*\.appimage$", re.I)
_EM_X86_64 = 0x3E
_CONFIG_DEFAULTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fork_ryubing_config.json")
_LAUNCHER_MARK = "# tender-ryubing-launcher"
_LAUNCHER = f"""#!/bin/bash
{_LAUNCHER_MARK} (written by Tender's Switch setup; delete to stop using it)
# Runs the Ryubing copied out of the user's AppImage inside RetroDECK, the way
# RetroDECK's own Ryubing component did. --hide-updates: the in-app updater
# cannot replace this copy, and its prompt crashed Ryubing 1.3.3 on the Deck.
d="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
exe="$d/bin/Ryujinx.sh"
[ -x "$exe" ] || exe="$d/bin/Ryujinx"
exec "$exe" --hide-updates --fullscreen "$@"
"""

_home: str | None = None


def configure(user_home: str) -> None:
    """Remember the deck user's home so the download hook can find Ryubing."""
    global _home
    _home = user_home


def _fail(reason: str, message: str) -> dict[str, Any]:
    return {"success": False, "reason": reason, "message": message}


# ── Where things live ────────────────────────────────────────────────


def base_dir(user_home: str) -> str:
    """Ryubing's data folder as RetroDECK's sandbox sees it (``$XDG_CONFIG_HOME/Ryujinx``)."""
    return os.path.join(user_home, ".var", "app", RETRODECK_ID, "config", "Ryujinx")


def component_dir(user_home: str) -> str:
    """Host path of RetroDECK's ``/var/data/retrodeck/external_components/ryubing``."""
    return os.path.join(user_home, ".var", "app", RETRODECK_ID, "data", "retrodeck", "external_components", "ryubing")


def retrodeck_launcher_path(user_home: str) -> str:
    return os.path.join(component_dir(user_home), "component_launcher.sh")


def _host_env(user_home: str) -> dict[str, str]:
    """Decky's frozen Python sets LD_LIBRARY_PATH for its own libraries; host tools must not see it."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LD_", "PYTHON"))}
    orig = os.environ.get("LD_LIBRARY_PATH_ORIG")
    if orig:
        env["LD_LIBRARY_PATH"] = orig
    env["HOME"] = user_home
    return env


# ── The Ryubing AppImage ─────────────────────────────────────────────


def _elf_machine(path: str) -> int | None:
    try:
        with open(path, "rb") as f:
            head = f.read(20)
    except OSError:
        return None
    if len(head) < 20 or head[:4] != b"\x7fELF":
        return None
    return struct.unpack_from("<H", head, 18)[0]


def _version_key(name: str) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", name)]


def find_appimage(user_home: str) -> tuple[str | None, list[str]]:
    """The newest x86-64 Ryubing AppImage in ``~/Applications`` or ``~/Downloads``.

    Returns ``(path or None, names of AppImages skipped for another CPU)``.
    """
    good, other = [], []
    for folder in ("Applications", "Downloads", "다운로드"):
        for path in glob.glob(os.path.join(user_home, folder, "*")):
            name = os.path.basename(path)
            if not _APPIMAGE_RE.match(name) or not os.path.isfile(path):
                continue
            (good if _elf_machine(path) == _EM_X86_64 else other).append(path)
    best = max(good, key=lambda p: _version_key(os.path.basename(p))) if good else None
    return best, [os.path.basename(p) for p in other]


def install_component(user_home: str, appimage: str) -> str:
    """Copy the AppImage's app folder (``usr/lib``) into RetroDECK's ``external_components/ryubing/bin``.

    Skipped when the same AppImage was installed before. Returns ``"installed"``
    or ``"current"``. ``--appimage-extract`` is the AppImage runtime's own
    unpacker; it needs no FUSE.
    """
    comp = component_dir(user_home)
    stamp = os.path.join(comp, "component_version")
    want = os.path.basename(appimage)
    try:
        with open(stamp, encoding="utf-8") as f:
            if f.read().strip() == want and os.path.isdir(os.path.join(comp, "bin")):
                return "current"
    except OSError:
        pass
    os.makedirs(comp, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".tender-", dir=comp)
    try:
        exe = os.path.join(work, "ryubing.AppImage")
        shutil.copyfile(appimage, exe)
        os.chmod(exe, 0o755)
        r = subprocess.run(
            [exe, "--appimage-extract"],
            cwd=work,
            env=_host_env(user_home),
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        root = os.path.join(work, "squashfs-root", "usr")
        # Current builds keep the app in usr/lib (usr/bin/Ryujinx is a symlink to it,
        # distribution/linux/appimage/build-appimage.sh); older ones had it in usr/bin.
        src = next(
            (
                d
                for d in (os.path.join(root, "lib"), os.path.join(root, "bin"))
                if os.path.isfile(os.path.join(d, "Ryujinx")) and not os.path.islink(os.path.join(d, "Ryujinx"))
            ),
            None,
        )
        if r.returncode != 0 or src is None:
            raise RuntimeError((r.stderr or r.stdout or "no Ryujinx binary in the AppImage").strip()[-200:])
        dest = os.path.join(comp, "bin")
        shutil.rmtree(dest, ignore_errors=True)
        os.rename(src, dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    with open(stamp, "w", encoding="utf-8") as f:
        f.write(want + "\n")
    return "installed"


def install_retrodeck_launcher(user_home: str) -> str:
    """Write the component launcher (unless someone else's is there).

    Also takes back the ``org.freedesktop.Flatpak`` permission msu12/13 gave
    RetroDECK for ``flatpak-spawn --host``, which this launcher no longer uses.
    Returns ``"installed"`` or ``"kept"`` (a launcher not written by Tender).
    """
    path = retrodeck_launcher_path(user_home)
    try:
        with open(path, encoding="utf-8") as f:
            if _LAUNCHER_MARK not in f.read():
                return "kept"
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(_LAUNCHER)
    os.chmod(tmp, 0o755)
    os.replace(tmp, path)
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["flatpak", "override", "--user", "--no-talk-name=org.freedesktop.Flatpak", RETRODECK_ID],
            env=_host_env(user_home),
            capture_output=True,
            timeout=60,
            check=False,
        )
    return "installed"


def install_default_config(base: str, roms_path: str) -> bool:
    """Write RetroDECK's Ryubing ``Config.json`` when Ryubing has none yet; returns whether it did."""
    target = os.path.join(base, "Config.json")
    if os.path.exists(target):
        return False
    with open(_CONFIG_DEFAULTS, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["game_dirs"] = [os.path.join(roms_path, "switch")] if roms_path else []
    cfg["autoload_dirs"] = []
    os.makedirs(base, exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, target)
    return True


# ── Keys and firmware ────────────────────────────────────────────────


def valid_keys_file(path: str) -> bool:
    try:
        with open(path, encoding="ascii") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip() and not ln.lstrip().startswith(("#", ";"))]
    except (OSError, UnicodeDecodeError):
        return False
    return bool(lines) and all(_KEY_LINE.match(ln) for ln in lines)


def install_keys(paths: list[str], base: str) -> list[str]:
    """Copy valid ``*.keys`` files into ``<base>/system``; returns the names installed."""
    dest = os.path.join(base, "system")
    os.makedirs(dest, exist_ok=True)
    done = []
    for p in paths:
        name = os.path.basename(p)
        if not name.endswith(".keys") or not valid_keys_file(p):
            continue
        tmp = os.path.join(dest, f".{name}.tmp")
        shutil.copyfile(p, tmp)
        os.replace(tmp, os.path.join(dest, name))
        done.append(name)
    return done


def install_firmware_zip(zip_path: str, base: str) -> int:
    """Install a firmware zip the way Ryubing's "Install firmware" does; returns the NCA count."""
    contents = os.path.join(base, "bis", "system", "Contents")
    registered = os.path.join(contents, "registered")
    temp = os.path.join(contents, "temp")
    os.makedirs(contents, exist_ok=True)
    shutil.rmtree(temp, ignore_errors=True)
    count = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            parts = info.filename.replace("\\", "/").replace(".cnmt", "").split("/")
            nca = parts[-2] if parts[-1] == "00" and len(parts) > 1 else parts[-1]
            if info.is_dir() or not _NCA_RE.match(nca.lower()):
                continue
            out_dir = os.path.join(temp, nca.lower())
            os.makedirs(out_dir, exist_ok=True)
            with z.open(info) as src, open(os.path.join(out_dir, "00"), "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            count += 1
    if count == 0:
        shutil.rmtree(temp, ignore_errors=True)
        raise ValueError("no firmware NCAs in the archive")
    shutil.rmtree(registered, ignore_errors=True)
    os.rename(temp, registered)
    return count


# ── Games: title id, updates, mods ───────────────────────────────────


def pfs0_names(path: str) -> list[str]:
    """Entry names of an NSP (PFS0); [] when the file is not one."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            if len(head) < 16 or head[:4] != b"PFS0":
                return []
            count, table = struct.unpack_from("<II", head, 4)
            if count > 4096 or table > 1 << 20:
                return []
            rest = f.read(count * 24 + table)
    except OSError:
        return []
    strings = rest[count * 24 :]
    names = []
    for i in range(count):
        off = struct.unpack_from("<I", rest, i * 24 + 16)[0]
        names.append(strings[off:].split(b"\0", 1)[0].decode("utf-8", "replace"))
    return names


def title_id(path: str) -> str | None:
    """The title id of an NSP: its ticket's rights id, else a ``[0100…]`` tag in the file name."""
    for n in pfs0_names(path):
        if n.lower().endswith(".tik") and len(n) >= 20:
            tid = n[:16].lower()
            if _TID_RE.match(tid):
                return tid
    m = re.search(r"\[(0100[0-9A-Fa-f]{12})\]", os.path.basename(path))
    return m.group(1).lower() if m else None


def _version(path: str) -> int:
    m = re.search(r"\[v(\d+)\]", os.path.basename(path))
    return int(m.group(1)) if m else 0


def link_updates(base: str, tid: str, update_paths: list[str]) -> str | None:
    """Add update NSPs to ``updates.json`` and select the newest; returns the selected path."""
    ours = [p for p in update_paths if (title_id(p) or "")[:13] == tid[:13] and title_id(p) != tid]
    if not ours:
        return None
    path = os.path.join(base, "games", tid, "updates.json")
    data: dict[str, Any] = {"selected": "", "paths": []}
    try:
        with open(path, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict) and isinstance(loaded.get("paths"), list):
            data = {"selected": str(loaded.get("selected") or ""), "paths": [str(p) for p in loaded["paths"]]}
    except (OSError, ValueError):
        pass
    for p in ours:
        if p not in data["paths"]:
            data["paths"].append(p)
    newest = max(ours, key=_version)
    data["selected"] = newest
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
    return newest


def _mod_member_target(name: str, tid: str) -> str | None:
    """Where a zip member goes inside the mod folder, or None to skip it."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts or name.startswith("/"):
        return None
    low = [p.lower() for p in parts]
    for i in range(len(low) - 2):
        if low[i] == "contents" and low[i + 1] == tid and low[i + 2] in _MOD_DIRS:
            return "/".join(parts[i + 2 :])
    if low[0] in _MOD_DIRS:
        return "/".join(parts)
    return None


def install_mod_zip(base: str, tid: str, zip_path: str) -> str | None:
    """Unpack a LayeredFS mod zip into Ryubing's mod folder; returns the mod name used."""
    name = re.sub(
        r"\s*\((?:LayeredFS|atmosphere)[^)]*\)", "", os.path.splitext(os.path.basename(zip_path))[0], flags=re.I
    )
    name = re.sub(r"[^\w .()+-]", "_", name).strip(" .") or "mod"
    mod_root = os.path.join(base, "mods", "contents", tid)
    staging = tempfile.mkdtemp(prefix=".tender-", dir=_ensure(mod_root))
    total = 0
    try:
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                if info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                rel = _mod_member_target(info.filename, tid)
                if rel is None:
                    continue
                total += info.file_size
                if total > MAX_MOD_BYTES:
                    raise ValueError("mod archive too large")
                out = os.path.join(staging, *rel.split("/"))
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with z.open(info) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
        if not os.listdir(staging):
            shutil.rmtree(staging)
            return None
        dest = os.path.join(mod_root, name)
        shutil.rmtree(dest, ignore_errors=True)
        os.rename(staging, dest)
        return name
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _ensure(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def _files_under(folder: str, exts: tuple[str, ...]) -> list[str]:
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.join(folder, n) for n in os.listdir(folder) if n.lower().endswith(exts))


def link_game(game_dir: str, base: str) -> dict[str, Any] | None:
    """Link one game folder's ``update/`` NSPs and ``mod/`` zips into Ryubing; None when there is nothing to do."""
    games = [p for p in _files_under(game_dir, (".nsp", ".xci")) if title_id(p)]
    if not games:
        return None
    tid = title_id(max(games, key=os.path.getsize))
    if tid is None or not tid.endswith("000"):
        return None
    updates = _files_under(os.path.join(game_dir, "update"), (".nsp",))
    mods = _files_under(os.path.join(game_dir, "mod"), (".zip",))
    if not updates and not mods:
        return None
    selected = link_updates(base, tid, updates)
    installed = [m for m in (install_mod_zip(base, tid, z) for z in mods) if m]
    return {"title_id": tid, "update": os.path.basename(selected) if selected else None, "mods": installed}


def link_all(switch_roms: str, base: str) -> list[dict[str, Any]]:
    if not os.path.isdir(switch_roms):
        return []
    out = []
    for n in sorted(os.listdir(switch_roms)):
        d = os.path.join(switch_roms, n)
        if os.path.isdir(d):
            try:
                r = link_game(d, base)
            except (OSError, ValueError, zipfile.BadZipFile):
                r = None
            if r:
                out.append(r)
    return out


def link_downloaded_game(game_dir: str, logger: Any = None) -> None:
    """Download hook: link a freshly unpacked Switch game; never raises."""
    if not _home:
        return
    try:
        r = link_game(game_dir, base_dir(_home))
        if r and logger:
            logger.info(f"Ryubing: linked {r}")
    except Exception as e:  # a failed link must not fail the download
        if logger:
            logger.warning(f"Ryubing: could not link {game_dir}: {e}")


# ── The setup button ─────────────────────────────────────────────────


def _no_report(step: str, detail: str) -> None:
    """Default for :func:`setup`'s *report*."""


def setup(
    user_home: str,
    roms_path: str,
    list_firmware: Callable[[], list[dict[str, Any]]],
    download_firmware: Callable[..., None],
    report: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Put Ryubing into RetroDECK, then keys, firmware and every downloaded game's update and mod.

    *download_firmware* is ``(id, file_name, dest, progress)`` where progress is
    ``(done_bytes, total_bytes)``. *report* gets ``(step, detail)`` as work
    moves on. Returns ``{success: True, component, retrodeck, config, keys,
    firmware, games}`` or the ``{success: False, reason, message}`` failure shape.
    """
    if report is None:
        report = _no_report
    report("check", "")
    appimage, skipped = find_appimage(user_home)
    if appimage is None:
        hint = f" ({', '.join(skipped)} 는 스팀덱용이 아닙니다)" if skipped else ""
        return _fail(
            "no_appimage",
            "ryujinx.app 에서 Linux x64 AppImage 를 받아 ~/Applications 나 다운로드 폴더에 두세요" + hint + ".",
        )
    report("component", os.path.basename(appimage))
    try:
        component = install_component(user_home, appimage)
    except Exception as e:
        return _fail("install_failed", f"Ryubing 을 RetroDECK 에 넣지 못했습니다: {e}")
    launcher = install_retrodeck_launcher(user_home)
    base = base_dir(user_home)
    os.makedirs(base, exist_ok=True)
    config = install_default_config(base, roms_path)

    report("keys", "")
    try:
        entries = [e for e in list_firmware() if str(e.get("file_path", "")).rstrip("/").endswith("/switch")]
    except Exception as e:
        return _fail("server_error", f"RomM 펌웨어 목록을 받지 못했습니다: {e}")
    keys_src = [e for e in entries if str(e.get("file_name", "")).endswith(".keys")]
    fw_src = [e for e in entries if str(e.get("file_name", "")).lower().endswith(".zip")]
    if not any(e["file_name"] == "prod.keys" for e in keys_src):
        return _fail("no_keys", "RomM 에 스위치 prod.keys 가 없습니다. 서버의 bios/switch 에 올려 주세요.")

    def mb(done: int, total: int) -> None:
        report("firmware_download", f"{done // 1048576} / {total // 1048576} MB" if total else f"{done // 1048576} MB")

    work = tempfile.mkdtemp(prefix=".tender-switch-", dir=base)
    try:
        paths = []
        for e in keys_src:
            p = os.path.join(work, os.path.basename(e["file_name"]))
            download_firmware(int(e["id"]), e["file_name"], p, None)
            paths.append(p)
        keys = install_keys(paths, base)
        if "prod.keys" not in keys:
            return _fail("bad_keys", "prod.keys 형식이 올바르지 않습니다.")
        firmware = None
        if fw_src:
            newest = max(fw_src, key=lambda e: _version_key(e["file_name"]) or [0])
            p = os.path.join(work, "firmware.zip")
            report("firmware_download", newest["file_name"])
            download_firmware(int(newest["id"]), newest["file_name"], p, mb)
            report("firmware_install", newest["file_name"])
            firmware = {"name": newest["file_name"], "ncas": install_firmware_zip(p, base)}
    except Exception as e:
        return _fail("install_failed", f"키·펌웨어를 설치하지 못했습니다: {e}")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    report("games", "")
    games = link_all(os.path.join(roms_path, "switch"), base) if roms_path else []
    return {
        "success": True,
        "appimage": os.path.basename(appimage),
        "component": component,
        "retrodeck": launcher,
        "config": config,
        "keys": keys,
        "firmware": firmware,
        "games": games,
    }


# ── Running it in the background ─────────────────────────────────────
# The first run downloads the flatpak runtime and a ~340 MB firmware zip, far
# longer than a panel should sit on one call; the panel polls progress() instead.

_lock = threading.Lock()
_state: dict[str, Any] = {"running": False, "step": "", "detail": "", "result": None}


def progress() -> dict[str, Any]:
    with _lock:
        return dict(_state)


def start_setup(*args: Any) -> dict[str, Any]:
    """Start :func:`setup` on a worker thread unless one is already running; returns progress()."""
    with _lock:
        if _state["running"]:
            return dict(_state)
        _state.update(running=True, step="check", detail="", result=None)

    def report(step: str, detail: str) -> None:
        with _lock:
            _state.update(step=step, detail=detail)

    def run() -> None:
        try:
            result = setup(*args, report=report)
        except Exception as e:  # the panel must always get an answer
            result = _fail("install_failed", f"설정 중 오류: {e}")
        with _lock:
            _state.update(running=False, result=result)

    threading.Thread(target=run, name="tender-ryubing-setup", daemon=True).start()
    return progress()
