"""Fork addition (0.33.1-msu18): one-button Switch setup for Eden inside RetroDECK.

RetroDECK 0.10 lists "Eden (Standalone)" for the switch system but ships no
Eden; its ``es_find_rules.xml`` only accepts
``/var/data/retrodeck/external_components/eden/component_launcher.sh`` (seen on
a Deck, 0.10.10b). Ryubing set up the same way (``fork_ryubing``) lost its
window on a second start in Game Mode, so this offers Eden, the yuzu
continuation, instead.

What it does, all on the host, with paths as RetroDECK's sandbox sees them
(``XDG_DATA_HOME`` = ``~/.var/app/net.retrodeck.retrodeck/data``,
``XDG_CONFIG_HOME`` = ``…/config``), read from the Eden source at v0.2.1
(git.eden-emu.dev/eden-emu/eden):

- **Eden itself**: the newest Steam Deck AppImage from the official release
  feed (``Eden-Linux-*-steamdeck-*.AppImage`` on stable.eden-emu.dev), unless an
  x86-64 ``Eden*.AppImage`` already sits in ``~/Applications`` or
  ``~/Downloads``; unpacked with its own ``--appimage-extract`` into
  ``external_components/eden/app`` and started by the component launcher as
  ``AppRun -f -g <rom>`` (``main_window.cpp``: ``-f`` fullscreen, ``-g`` game).
- **Keys**: ``*.keys`` into ``<data>/eden/keys`` (``EdenPath::KeysDir``).
- **Firmware**: every ``.nca`` of the firmware zip copied, name kept, into
  ``<data>/eden/nand/system/Contents/registered`` after emptying it
  (``qt_common/util/content.cpp``, firmware install).
- **Updates**: nothing per game. ``external_content_dirs`` gets the
  ROM folder; Eden scans it recursively for update/DLC NSPs
  (``ExternalContentProvider``), so a game folder's ``update/`` is found.
- **Mods**: LayeredFS zips unpacked to ``<data>/eden/load/<TITLEID>/<name>/``
  (``bis_factory.cpp``: ``{:016X}``); enabled unless listed as disabled.
- **qt-config.ini**: in ``[UI]``, ``Paths\\gamedirs`` (Eden's default folders
  plus the ROM folder, deep scan) and ``Paths\\external_content_dirs`` (the ROM
  folder), added to whatever Eden already saved.

Controller mapping is left to Eden's own settings: picking the Steam
controller once under Controls maps every button.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import urllib.request
import zipfile
from typing import TYPE_CHECKING, Any

import fork_ryubing as _ryu

if TYPE_CHECKING:
    from collections.abc import Callable

RETRODECK_ID = "net.retrodeck.retrodeck"
RELEASES_API = "https://git.eden-emu.dev/api/v1/repos/eden-emu/eden/releases?limit=5"
MAX_APPIMAGE = 400 * 1024 * 1024
_APPIMAGE_RE = re.compile(r"^eden.*\.appimage$", re.I)
_DECK_ASSET_RE = re.compile(r"^Eden-Linux-.*steamdeck.*\.AppImage$")
_LAUNCHER_MARK = "# tender-eden-launcher"
_LAUNCHER = f"""#!/bin/bash
{_LAUNCHER_MARK} (written by Tender's Switch setup; delete to stop using it)
# Runs the Eden unpacked from its Steam Deck AppImage inside RetroDECK.
d="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
exec "$d/app/AppRun" -f -g "$@"
"""

_SLOT_LAUNCHER = f"""#!/bin/bash
{_LAUNCHER_MARK} (written by Tender's Switch setup into RetroDECK's Ryubing slot; delete to stop using it)
# RetroDECK 0.10.10b never finds "Eden (Standalone)" (duplicate EDEN find rules), so
# "Ryubing (Standalone)" starts the Eden unpacked beside this folder instead.
d="$(cd "$(dirname "${{BASH_SOURCE[0]}}")/../eden" && pwd)"
exec "$d/app/AppRun" -f -g "$@"
"""

_home: str | None = None


def configure(user_home: str) -> None:
    global _home
    _home = user_home


def _fail(reason: str, message: str) -> dict[str, Any]:
    return {"success": False, "reason": reason, "message": message}


# ── Where things live ────────────────────────────────────────────────


def data_dir(user_home: str) -> str:
    return os.path.join(user_home, ".var", "app", RETRODECK_ID, "data", "eden")


def config_path(user_home: str) -> str:
    return os.path.join(user_home, ".var", "app", RETRODECK_ID, "config", "eden", "qt-config.ini")


def component_dir(user_home: str) -> str:
    return os.path.join(user_home, ".var", "app", RETRODECK_ID, "data", "retrodeck", "external_components", "eden")


def launcher_path(user_home: str) -> str:
    return os.path.join(component_dir(user_home), "component_launcher.sh")


def is_installed(user_home: str) -> bool:
    return os.path.isfile(os.path.join(component_dir(user_home), "app", "AppRun")) or os.path.islink(
        os.path.join(component_dir(user_home), "app", "AppRun")
    )


# ── Getting Eden ─────────────────────────────────────────────────────


def find_appimage(user_home: str) -> tuple[str | None, list[str]]:
    """The newest x86-64 Eden AppImage in ``~/Applications`` or ``~/Downloads``; also names skipped ones."""
    good, other = [], []
    for folder in ("Applications", "Downloads", "다운로드"):
        for path in glob.glob(os.path.join(user_home, folder, "*")):
            name = os.path.basename(path)
            if not _APPIMAGE_RE.match(name) or not os.path.isfile(path):
                continue
            (good if _ryu._elf_machine(path) == _ryu._EM_X86_64 else other).append(path)
    best = max(good, key=lambda p: _ryu._version_key(os.path.basename(p))) if good else None
    return best, [os.path.basename(p) for p in other]


def _ssl_context() -> ssl.SSLContext:
    try:
        from lib.certifi_bundle import ca_bundle

        return ssl.create_default_context(cafile=ca_bundle())
    except Exception:  # outside Decky (tests) the default store is fine
        return ssl.create_default_context()


def latest_release_asset(fetch_json: Callable[[str], Any]) -> tuple[str, str, str]:
    """``(tag, asset name, url)`` of the newest release's Steam Deck AppImage."""
    for rel in fetch_json(RELEASES_API):
        if rel.get("draft") or rel.get("prerelease"):
            continue
        assets = [a for a in rel.get("assets", []) if _DECK_ASSET_RE.match(a.get("name", ""))]
        if assets:
            # clang-pgo is Eden's own pick for speed; gcc-standard is the fallback.
            assets.sort(key=lambda a: "clang-pgo" not in a["name"])
            return rel["tag_name"], assets[0]["name"], assets[0]["browser_download_url"]
    raise RuntimeError("no Steam Deck AppImage in Eden's releases")


def _fetch_json(url: str) -> Any:
    import json

    req = urllib.request.Request(url, headers={"User-Agent": "Tender"})
    with urllib.request.urlopen(req, timeout=30, context=_ssl_context()) as r:
        return json.load(r)


def download_appimage(user_home: str, report: Callable[[str, str], None]) -> str:
    """Download the newest Eden Steam Deck AppImage into ``~/Applications``; returns its path."""
    _tag, name, url = latest_release_asset(_fetch_json)
    if not _DECK_ASSET_RE.match(name) or "/" in name:
        raise RuntimeError(f"unexpected asset name {name!r}")
    dest_dir = os.path.join(user_home, "Applications")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, name)
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "Tender"})
    with urllib.request.urlopen(req, timeout=60, context=_ssl_context()) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            done += len(chunk)
            if done > MAX_APPIMAGE:
                raise RuntimeError("download too large")
            f.write(chunk)
            report("download", f"{done >> 20} / {total >> 20} MB" if total else f"{done >> 20} MB")
    if _ryu._elf_machine(tmp) != _ryu._EM_X86_64:
        os.remove(tmp)
        raise RuntimeError("the download is not an x86-64 AppImage")
    os.replace(tmp, dest)
    return dest


def install_component(user_home: str, appimage: str) -> str:
    """Unpack the AppImage into ``external_components/eden/app``; ``"installed"`` or ``"current"``."""
    comp = component_dir(user_home)
    stamp = os.path.join(comp, "component_version")
    want = os.path.basename(appimage)
    try:
        with open(stamp, encoding="utf-8") as f:
            if f.read().strip() == want and is_installed(user_home):
                return "current"
    except OSError:
        pass
    os.makedirs(comp, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".tender-", dir=comp)
    try:
        exe = os.path.join(work, "eden.AppImage")
        shutil.copyfile(appimage, exe)
        os.chmod(exe, 0o755)
        r = subprocess.run(
            [exe, "--appimage-extract"],
            cwd=work,
            env=_ryu._host_env(user_home),
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        os.remove(exe)
        root = next(
            (
                os.path.join(work, n)
                for n in sorted(os.listdir(work))
                if os.path.lexists(os.path.join(work, n, "AppRun"))
            ),
            None,
        )
        if r.returncode != 0 or root is None:
            raise RuntimeError((r.stderr or r.stdout or "no AppRun in the AppImage").strip()[-200:])
        dest = os.path.join(comp, "app")
        shutil.rmtree(dest, ignore_errors=True)
        os.rename(root, dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    with open(stamp, "w", encoding="utf-8") as f:
        f.write(want + "\n")
    return "installed"


def ryubing_slot_path(user_home: str) -> str:
    """RetroDECK's Ryubing component launcher, which Tender points at Eden (see :func:`install_launcher`)."""
    return os.path.join(
        user_home,
        ".var",
        "app",
        RETRODECK_ID,
        "data",
        "retrodeck",
        "external_components",
        "ryubing",
        "component_launcher.sh",
    )


def _write_launcher(path: str, body: str, ours: tuple[str, ...]) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            current = f.read()
        if not any(m in current for m in ours):
            return "kept"
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    os.chmod(tmp, 0o755)
    os.replace(tmp, path)
    return "installed"


def install_launcher(user_home: str) -> str:
    """Make RetroDECK start Eden; returns ``"installed"`` or ``"kept"`` for the launcher RetroDECK actually uses.

    RetroDECK 0.10.10b cannot start "Eden (Standalone)": its ``es_find_rules.xml``
    has two ``EDEN`` emulator entries, and ``run_game.sh``'s ``find_emulator``
    pipes both through ``xmllint --xpath … -``, which rejects two root elements
    ("Extra content at the end of the document"), so no path is ever found.
    The single ``RYUBING`` entry works, so its component launcher (which Tender
    wrote for Ryubing in msu10-17) now starts Eden; the ``eden`` launcher is
    written too, for a RetroDECK that fixes the lookup. A launcher Tender did
    not write is left alone.
    """
    _write_launcher(launcher_path(user_home), _LAUNCHER, (_LAUNCHER_MARK,))
    return _write_launcher(ryubing_slot_path(user_home), _SLOT_LAUNCHER, (_LAUNCHER_MARK, "# tender-ryubing-launcher"))


def allow_sleep_signal(user_home: str) -> bool:
    """Let RetroDECK hear logind's PrepareForSleep, so Eden pauses before the Deck sleeps.

    Eden pauses on ``org.freedesktop.login1.Manager.PrepareForSleep(true)`` and
    resumes on ``false`` (``MainWindow::SetupPrepareForSleep``), but RetroDECK's
    sandbox has no system bus ("QDBusConnection system bus is not connected" in
    the log), so it kept running through sleep and froze on wake (seen on the
    Deck). This grants only that one system-bus name, per user.
    """
    try:
        r = subprocess.run(
            ["flatpak", "override", "--user", "--system-talk-name=org.freedesktop.login1", RETRODECK_ID],
            env=_ryu._host_env(user_home),
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


# ── Eden's settings: [Paths] only ────────────────────────────────────


def _ini_section(lines: list[str], name: str) -> tuple[int, int]:
    """``(start, end)`` line indices of ``[name]``'s body; ``(-1, -1)`` when absent."""
    start = -1
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            if start >= 0:
                return start, i
            if s[1:-1] == name:
                start = i + 1
    return (start, len(lines)) if start >= 0 else (-1, -1)


def _read_lines(cfg_file: str) -> list[str]:
    if not os.path.exists(cfg_file):
        return []
    with open(cfg_file, encoding="utf-8") as f:
        return f.read().splitlines()


def _write_lines(cfg_file: str, lines: list[str]) -> None:
    os.makedirs(os.path.dirname(cfg_file), exist_ok=True)
    tmp = cfg_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, cfg_file)


def _array_paths(body: list[str], name: str) -> tuple[list[str], int]:
    prefix = f"Paths\\{name}\\"
    paths = [ln.split("=", 1)[1].rstrip("/") for ln in body if re.match(re.escape(prefix) + r"\d+\\path=", ln)]
    size = 0
    for ln in body:
        if ln.startswith(prefix + "size="):
            size = int(ln.split("=", 1)[1] or 0)
    return paths, size


def ensure_paths(cfg_file: str, rom_dir: str) -> str:
    """Make Eden list and scan *rom_dir*; returns ``"created"``, ``"added"`` or ``"present"``.

    Eden reads the paths inside ``[UI]`` with a ``Paths\\`` prefix
    (``QtConfig::ReadUIValues`` calls ``ReadPathValues`` within the UI group),
    e.g. ``Paths\\external_content_dirs\\1\\path``. msu18-21 wrote a top-level
    ``[Paths]`` that Eden never reads; it is removed here.
    """
    rom_dir = rom_dir.rstrip("/")
    lines = _read_lines(cfg_file)
    existed = bool(lines)
    start, end = _ini_section(lines, "Paths")
    if start >= 0:  # drop the header line too
        del lines[start - 1 : end]
    start, end = _ini_section(lines, "UI")
    if start < 0:
        lines += ["[UI]"] if not lines else ["", "[UI]"]
        start = end = len(lines)
    body = lines[start:end]
    changed = False

    games, gsize = _array_paths(body, "gamedirs")
    if gsize == 0:
        body = [ln for ln in body if not ln.startswith("Paths\\gamedirs\\")]
        for i, path in enumerate(("SDMC", "UserNAND", "SysNAND", rom_dir), start=1):
            body += [f"Paths\\gamedirs\\{i}\\path={path}", f"Paths\\gamedirs\\{i}\\expanded=true"]
        body += [
            "Paths\\gamedirs\\4\\deep_scan\\default=false",
            "Paths\\gamedirs\\4\\deep_scan=true",
            "Paths\\gamedirs\\size=4",
        ]
        changed = True
    elif rom_dir not in games:
        n = gsize + 1
        body = [ln for ln in body if not ln.startswith("Paths\\gamedirs\\size=")]
        body += [
            f"Paths\\gamedirs\\{n}\\path={rom_dir}",
            f"Paths\\gamedirs\\{n}\\deep_scan\\default=false",
            f"Paths\\gamedirs\\{n}\\deep_scan=true",
            f"Paths\\gamedirs\\{n}\\expanded=true",
            f"Paths\\gamedirs\\size={n}",
        ]
        changed = True

    ext, esize = _array_paths(body, "external_content_dirs")
    if rom_dir not in ext:
        n = esize + 1
        body = [ln for ln in body if not ln.startswith("Paths\\external_content_dirs\\size=")]
        body += [f"Paths\\external_content_dirs\\{n}\\path={rom_dir}", f"Paths\\external_content_dirs\\size={n}"]
        changed = True

    lines[start:end] = body
    if changed or start >= 0:
        _write_lines(cfg_file, lines)
    if not existed:
        return "created"
    return "added" if changed else "present"


def ensure_setting(cfg_file: str, section: str, key: str, value: str) -> bool:
    """Set ``key`` in ``[section]`` unless the user already chose a value; returns whether it wrote.

    A setting with a default is read from the file only when ``key\\default=false``
    is there too (``Config::ReadStringSetting``); otherwise Eden uses its default.
    """
    lines = []
    if os.path.exists(cfg_file):
        with open(cfg_file, encoding="utf-8") as f:
            lines = f.read().splitlines()
    start, end = _ini_section(lines, section)
    if start < 0:
        lines += ["", f"[{section}]"]
        start = end = len(lines)
    body = lines[start:end]
    if any(ln == f"{key}\\default=false" for ln in body):
        return False
    body = [ln for ln in body if not ln.startswith((f"{key}=", f"{key}\\default="))]
    body += [f"{key}\\default=false", f"{key}={value}"]
    lines[start:end] = body
    os.makedirs(os.path.dirname(cfg_file), exist_ok=True)
    tmp = cfg_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, cfg_file)
    return True


# ── Keys, firmware, mods ─────────────────────────────────────────────


def install_keys(paths: list[str], data: str) -> list[str]:
    dest = os.path.join(data, "keys")
    os.makedirs(dest, exist_ok=True)
    done = []
    for p in paths:
        name = os.path.basename(p)
        if name.endswith(".keys") and _ryu.valid_keys_file(p):
            shutil.copyfile(p, os.path.join(dest, name + ".tmp"))
            os.replace(os.path.join(dest, name + ".tmp"), os.path.join(dest, name))
            done.append(name)
    return done


def install_firmware_zip(zip_path: str, data: str) -> int:
    """Copy the zip's NCAs, names kept, into ``nand/system/Contents/registered``; returns the count."""
    contents = os.path.join(data, "nand", "system", "Contents")
    registered = os.path.join(contents, "registered")
    temp = os.path.join(contents, ".tender-registered")
    shutil.rmtree(temp, ignore_errors=True)
    os.makedirs(temp)
    count = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
            if info.is_dir() or not re.match(r"^[0-9a-f]{32}(\.cnmt)?\.nca$", name):
                continue
            with z.open(info) as src, open(os.path.join(temp, name), "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            count += 1
    if count == 0:
        shutil.rmtree(temp, ignore_errors=True)
        raise ValueError("no firmware NCAs in the archive")
    shutil.rmtree(registered, ignore_errors=True)
    os.rename(temp, registered)
    return count


def install_mods(game_dir: str, data: str) -> dict[str, Any] | None:
    """Unpack a game folder's ``mod/*.zip`` into Eden's ``load/<TITLEID>/``; None when nothing to do."""
    games = [p for p in _ryu._files_under(game_dir, (".nsp", ".xci")) if _ryu.title_id(p)]
    mods = _ryu._files_under(os.path.join(game_dir, "mod"), (".zip",))
    if not games or not mods:
        return None
    tid = _ryu.title_id(max(games, key=os.path.getsize))
    if tid is None or not tid.endswith("000"):
        return None
    load_root = os.path.join(data, "load")
    installed = []
    for z in mods:
        # fork_ryubing unpacks into <base>/mods/contents/<tid>/<name>; Eden wants load/<TID>/<name>.
        name = _ryu.install_mod_zip(load_root, tid, z)
        if name:
            src = os.path.join(load_root, "mods", "contents", tid, name)
            dest = os.path.join(load_root, tid.upper(), name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.rmtree(dest, ignore_errors=True)
            os.rename(src, dest)
            installed.append(name)
    shutil.rmtree(os.path.join(load_root, "mods"), ignore_errors=True)
    return {"title_id": tid, "mods": installed}


def install_all_mods(switch_roms: str, data: str) -> list[dict[str, Any]]:
    if not os.path.isdir(switch_roms):
        return []
    out = []
    for n in sorted(os.listdir(switch_roms)):
        d = os.path.join(switch_roms, n)
        if os.path.isdir(d):
            try:
                r = install_mods(d, data)
            except (OSError, ValueError, zipfile.BadZipFile):
                r = None
            if r:
                out.append(r)
    return out


def link_downloaded_game(game_dir: str, logger: Any = None) -> None:
    """Download hook: unpack a fresh Switch game's mods for Eden when Eden is set up; never raises."""
    if not _home or not is_installed(_home):
        return
    try:
        r = install_mods(game_dir, data_dir(_home))
        if r and logger:
            logger.info(f"Eden: mods {r}")
    except Exception as e:
        if logger:
            logger.warning(f"Eden: could not unpack mods for {game_dir}: {e}")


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
    """Put Eden into RetroDECK, then its keys, firmware, paths and every game's mods.

    Returns ``{success: True, appimage, downloaded, component, launcher, config,
    keys, firmware, games}`` or the ``{success: False, reason, message}`` shape.
    """
    if report is None:
        report = _no_report
    report("check", "")
    appimage, _skipped = find_appimage(user_home)
    downloaded = False
    if appimage is None:
        report("download", "")
        try:
            appimage = download_appimage(user_home, report)
        except Exception as e:
            return _fail("download_failed", f"Eden 을 받지 못했습니다: {e}")
        downloaded = True
    report("component", os.path.basename(appimage))
    try:
        component = install_component(user_home, appimage)
    except Exception as e:
        return _fail("install_failed", f"Eden 을 RetroDECK 에 넣지 못했습니다: {e}")
    launcher = install_launcher(user_home)
    sleep = allow_sleep_signal(user_home)
    data = data_dir(user_home)
    os.makedirs(data, exist_ok=True)
    config = ensure_paths(config_path(user_home), os.path.join(roms_path, "switch")) if roms_path else "skipped"
    # File-system debug lines show which update/DLC files Eden finds; harmless otherwise.
    ensure_setting(config_path(user_home), "Miscellaneous", "log_filter", "*:Info Service.FS:Debug")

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
        report("firmware_download", f"{done >> 20} / {total >> 20} MB" if total else f"{done >> 20} MB")

    work = tempfile.mkdtemp(prefix=".tender-switch-", dir=data)
    try:
        paths = []
        for e in keys_src:
            p = os.path.join(work, os.path.basename(e["file_name"]))
            download_firmware(int(e["id"]), e["file_name"], p, None)
            paths.append(p)
        keys = install_keys(paths, data)
        if "prod.keys" not in keys:
            return _fail("bad_keys", "prod.keys 형식이 올바르지 않습니다.")
        firmware = None
        if fw_src:
            newest = max(fw_src, key=lambda e: _ryu._version_key(e["file_name"]) or [0])
            p = os.path.join(work, "firmware.zip")
            report("firmware_download", newest["file_name"])
            download_firmware(int(newest["id"]), newest["file_name"], p, mb)
            report("firmware_install", newest["file_name"])
            firmware = {"name": newest["file_name"], "ncas": install_firmware_zip(p, data)}
    except Exception as e:
        return _fail("install_failed", f"키·펌웨어를 설치하지 못했습니다: {e}")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    report("games", "")
    games = install_all_mods(os.path.join(roms_path, "switch"), data) if roms_path else []
    return {
        "success": True,
        "appimage": os.path.basename(appimage),
        "downloaded": downloaded,
        "component": component,
        "launcher": launcher,
        "sleep": sleep,
        "config": config,
        "keys": keys,
        "firmware": firmware,
        "games": games,
    }


# ── Background run (same shape as fork_ryubing) ─────────────────────

_lock = threading.Lock()
_state: dict[str, Any] = {"running": False, "step": "", "detail": "", "result": None}


def progress() -> dict[str, Any]:
    with _lock:
        return dict(_state)


def start_setup(*args: Any) -> dict[str, Any]:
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
        except Exception as e:
            result = _fail("install_failed", f"설정 중 오류: {e}")
        with _lock:
            _state.update(running=False, result=result)

    threading.Thread(target=run, name="tender-eden-setup", daemon=True).start()
    return progress()
