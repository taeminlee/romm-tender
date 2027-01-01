"""Save-sync aggregate root and facade for the Decky callable surface.

Composes the save-sync sub-services (sync_engine, status, versions,
slots, rom_info, prune_support) over the SQLite ``rom_save_sync_states`` aggregate (reached
through the injected Unit-of-Work factory) and exposes the public
methods the frontend reaches through callables. The five save-sync
feature toggles and the device label live in ``settings.json`` and are
read/written here directly. Most methods are thin delegations;
orchestration that genuinely spans multiple sub-services lives here,
single-sub-service logic does not.
"""

from __future__ import annotations

import asyncio
import os
import urllib.parse
from typing import TYPE_CHECKING, Any

import fork_autostates
import fork_azahar_saves
import fork_dolphin_saves
import fork_eden
import fork_eden_saves
import fork_game_config
import fork_live_sram
import fork_np2kai_core
import fork_pc98_live
import fork_pc98_offline
import fork_pc98_saves
import fork_pcsx2_saves
import fork_ps2_card
import fork_ra_host
import fork_ryubing
import fork_states
import fork_web_channel_saves

from domain.iso_time import epoch_to_iso
from domain.rom_save_sync_state import RomSaveSyncState
from lib.list_result import ErrorCode
from services.saves._config import SaveServiceConfig
from services.saves._messages import DEVICE_SYNC_DISABLED
from services.saves._settings import (
    ALLOWED_SETTINGS_KEYS,
    sanitize_setting,
    save_sync_enabled,
    save_sync_settings_view,
)
from services.saves.copies import SaveCopyService, SaveCopyServiceConfig
from services.saves.prune_support import PruneSaveSupport, PruneSaveSupportConfig
from services.saves.rom_info import RomInfoService, RomInfoServiceConfig
from services.saves.slots import SlotsService, SlotsServiceConfig
from services.saves.status import StatusService, StatusServiceConfig
from services.saves.sync_engine import SyncEngine, SyncEngineConfig
from services.saves.sync_engine._shape_refusal import live_save_answer
from services.saves.sync_engine.devices import DeviceRegistry
from services.saves.versions import VersionsService, VersionsServiceConfig

if TYPE_CHECKING:
    from models.sync import ClientSaveState

    from domain.save_answer import SaveAnswer
    from domain.save_layout import InSaveDir
    from services.protocols import UnitOfWorkFactory


class SaveService:
    """Aggregate root for bidirectional save file sync between RetroDECK and RomM.

    Composes the save-sync sub-services (sync_engine, status, versions, slots,
    rom_info, prune_support) over the SQLite ``rom_save_sync_states`` aggregate. Exposes the callable
    surface consumed by the Decky entrypoints — every public method delegates to
    a sub-service or reads ``settings.json``. Bulk local-save deletion is the
    only flow whose orchestration lives directly on the aggregate root because it
    spans :class:`RomInfoService` (file discovery), the on-disk save files (via
    the injected ``SaveFileStore``), and the ``rom_save_sync_states`` repository
    (file-tracking state hygiene) without belonging to any single sub-service.

    Parameters
    ----------
    config:
        Construction-time wiring bundle. See :class:`SaveServiceConfig` for
        the per-field rationale.
    """

    def __init__(self, *, config: SaveServiceConfig) -> None:
        self._config = config
        self._settings = config.settings
        self._save_file_store = config.save_file_store
        self._uow_factory: UnitOfWorkFactory = config.uow_factory
        self._settings_persister = config.settings_persister
        # Held for the one read this façade offloads itself: the per-platform
        # save count walks the filesystem once per installed ROM, and the page
        # asks it on every selection.
        self._loop = config.loop
        # Resolve plugin version once at construction; the DeviceRegistry and
        # any other consumer receive the resolved string, not the Protocol.
        plugin_version = config.plugin_metadata.read_version(config.plugin_dir)

        # The single owner of the server device id (kv_config["device_id"]).
        # Built once here and shared into every sub-service that needs the id
        # (sync_engine, status, versions, slots) — the same-bounded-context
        # peer-ref carve-out — so the id is read once and cached, never
        # re-queried per flow through a fresh UoW. The device label stays in
        # settings.json (ADR-0003).
        self._device_registry = DeviceRegistry(
            uow_factory=config.uow_factory,
            settings=config.settings,
            romm_api=config.romm_api,
            retry=config.retry,
            logger=config.logger,
            log_debug=config.log_debug,
            settings_persister=config.settings_persister,
            plugin_version=plugin_version,
        )

        self._rom_info = RomInfoService(
            config=RomInfoServiceConfig(
                uow_factory=config.uow_factory,
                save_file_store=config.save_file_store,
                retrodeck_paths=config.retrodeck_paths,
                active_core=config.active_core,
                save_locations=config.save_locations,
                resolve_system=config.resolve_system,
                get_core_name=config.get_core_name,
                logger=config.logger,
            ),
        )

        self._sync_engine = SyncEngine(
            config=SyncEngineConfig(
                settings=config.settings,
                uow_factory=config.uow_factory,
                rom_info=self._rom_info,
                device_registry=self._device_registry,
                romm_api=config.romm_api,
                retry=config.retry,
                resolve_upload_conflict=config.resolve_upload_conflict,
                compute_sync_action=config.compute_sync_action,
                loop=config.loop,
                logger=config.logger,
                clock=config.clock,
                save_file_store=config.save_file_store,
                log_debug=config.log_debug,
                active_core=config.active_core,
                hostname_provider=config.hostname_provider,
                machine_id_provider=config.machine_id_provider,
                detect_sort_change=config.detect_sort_change,
                is_retrodeck_migration_pending=config.is_retrodeck_migration_pending,
                build_inventory=self.build_save_inventory,
            ),
        )

        self._status = StatusService(
            config=StatusServiceConfig(
                settings=config.settings,
                uow_factory=config.uow_factory,
                sync_engine=self._sync_engine,
                device_registry=self._device_registry,
                rom_info=self._rom_info,
                romm_api=config.romm_api,
                retry=config.retry,
                loop=config.loop,
                logger=config.logger,
                log_debug=config.log_debug,
                active_core=config.active_core,
                emit=config.emit,
                get_save_layout=config.get_save_layout,
            ),
        )

        self._versions = VersionsService(
            config=VersionsServiceConfig(
                settings=config.settings,
                uow_factory=config.uow_factory,
                sync_engine=self._sync_engine,
                device_registry=self._device_registry,
                rom_info=self._rom_info,
                resolve_core=self._sync_engine.resolve_core,
                romm_api=config.romm_api,
                retry=config.retry,
                loop=config.loop,
                logger=config.logger,
                log_debug=config.log_debug,
            ),
        )

        self._copies = SaveCopyService(
            config=SaveCopyServiceConfig(
                settings=config.settings,
                uow_factory=config.uow_factory,
                sync_engine=self._sync_engine,
                device_registry=self._device_registry,
                rom_info=self._rom_info,
                resolve_core=self._sync_engine.resolve_core,
                romm_api=config.romm_api,
                retry=config.retry,
                loop=config.loop,
                logger=config.logger,
                log_debug=config.log_debug,
            ),
        )

        self._sync_engine.fork_before_rom_sync = self._fork_web_channel_bridge  # fork (msu39)

        self._slots = SlotsService(
            config=SlotsServiceConfig(
                settings=config.settings,
                uow_factory=config.uow_factory,
                sync_engine=self._sync_engine,
                device_registry=self._device_registry,
                status_service=self._status,
                rom_info=self._rom_info,
                resolve_core=self._sync_engine.resolve_core,
                romm_api=config.romm_api,
                retry=config.retry,
                loop=config.loop,
                logger=config.logger,
                clock=config.clock,
                save_file_store=config.save_file_store,
                log_debug=config.log_debug,
            ),
        )

        self._prune_support = PruneSaveSupport(
            config=PruneSaveSupportConfig(
                uow_factory=config.uow_factory,
                save_file_store=config.save_file_store,
                retrodeck_paths=config.retrodeck_paths,
                clock=config.clock,
                rom_info=self._rom_info,
                sync_engine=self._sync_engine,
            ),
        )

    @property
    def prune_support(self) -> PruneSaveSupport:
        """The save-side collaborator the composition root wires as ``PruneSaveCoordinator``."""
        return self._prune_support

    # ------------------------------------------------------------------
    # Device registration (delegated to SyncEngine)
    # ------------------------------------------------------------------

    async def ensure_device_registered(self) -> dict[str, Any]:
        """Ensure this device is registered with the RomM server for save sync tracking."""
        return await self._sync_engine.ensure_device_registered()

    async def list_devices(self) -> dict[str, Any]:
        """List all devices registered with the RomM server for this user."""
        return await self._sync_engine.list_devices()

    # ------------------------------------------------------------------
    # Status (delegated to StatusService)
    # ------------------------------------------------------------------

    async def get_save_status(self, rom_id: int) -> dict[str, Any]:
        """Get save sync status for a ROM (local files, server saves, conflict state)."""
        return await self._status.get_save_status(rom_id)

    async def check_save_status_background(self, rom_id: int) -> None:
        """Run full save status check in background and emit result to frontend."""
        await self._status.check_save_status_background(rom_id)

    def check_core_change(self, rom_id: int) -> dict[str, Any]:
        """Check if emulator core changed since last sync for a ROM."""
        return self._status.check_core_change(rom_id)

    def has_tracked_save(self, rom_id: int) -> bool:
        """Return True when this ROM has at least one tracked save (slot or file).

        Reads the ``rom_save_sync_states`` aggregate through its own narrow read
        UoW — no network. Used by the launch gate to decide whether a
        ``get_save_status`` failure should surface as a soft ``warn`` verdict
        (tracked saves exist — silent allow would risk data loss on an unseen
        conflict) or stay a silent ``allow`` (no tracked saves — nothing to
        corrupt).
        """
        with self._uow_factory() as uow:
            save_entry = uow.rom_save_sync_states.get(int(rom_id))
        if save_entry is None:
            return False
        return bool(save_entry.files) or bool(save_entry.slots)

    def find_local_save_files(self, rom_id: int) -> list[dict[str, str]]:
        """Enumerate the ROM's local save files (``[{"path", "filename"}]``).

        Delegates to the shared ``RomInfoService.find_save_files`` discovery —
        the same enumeration the sync/status path uses — so the launch gate's
        drift check sees exactly the files a real sync would. Returns ``[]``
        when the ROM is not installed or no save files are present. Satisfies
        the ``LaunchGateDriftReader`` seam.
        """
        return self._rom_info.find_save_files(int(rom_id))

    def quarantine_local_file(self, saves_dir: str, filename: str) -> bool:
        """Move a local save aside into ``.romm-backup`` before something destroys it.

        Delegates to the shared ``MatrixExecutor.quarantine_local_file`` — the
        single source of truth for the backup discipline — so a consumer that has
        to destroy a save reaches the same funnel the sync's own overwrite and
        slot-switch paths do (#965). Satisfies the ``SaveQuarantineFn`` seam.
        """
        return self._sync_engine.quarantine_local_file(saves_dir, filename)

    def current_save_sorting(self) -> InSaveDir:
        """Return the subdirectory sorting savefile paths are resolved with right now.

        Delegates to the shared ``RomInfoService.current_save_sorting`` — the
        same decision the sync's own path resolution runs on — so a consumer that
        has to address a save on disk can never disagree with where the sync
        looks for it. Satisfies the ``SaveSortingProvider`` seam.
        """
        return self._rom_info.current_save_sorting()

    def last_sync_hashes(self, rom_id: int) -> dict[str, str | None]:
        """Return the per-file ``last_sync_hash`` baselines for a ROM.

        Reads the ``rom_save_sync_states`` aggregate through a narrow read UoW —
        no network — and projects each tracked file's baseline hash onto a
        ``{filename: last_sync_hash}`` map (``None`` for a file with no
        baseline yet). An untracked ROM yields ``{}``. Satisfies the
        ``LaunchGateDriftReader`` seam.
        """
        with self._uow_factory() as uow:
            save_entry = uow.rom_save_sync_states.get(int(rom_id))
        if save_entry is None:
            return {}
        return {filename: state.last_sync_hash for filename, state in save_entry.files.items()}

    # ------------------------------------------------------------------
    # Sync orchestration (delegated to SyncEngine)
    # ------------------------------------------------------------------

    async def pre_launch_sync(self, rom_id: int) -> dict[str, Any]:
        """Download newer saves from server before game launch."""
        await self._fork_eden_saves(rom_id, fork_eden_saves.before_launch)
        await self._fork_pc98_saves(rom_id, fork_pc98_saves.before_launch)
        await self._fork_dir_saves(rom_id, "before")
        await self._fork_game_config(rom_id)
        await self._fork_ra_host(rom_id)
        await self._fork_pc98_live(rom_id, start=True)
        result = await self._sync_engine.pre_launch_sync(rom_id)
        if result.get("success") and result.get("message") != DEVICE_SYNC_DISABLED and not result.get("conflicts"):
            await self.prepare_local_launch(rom_id)
        return result

    async def post_exit_sync(self, rom_id: int) -> dict[str, Any]:
        """Upload changed saves after game exit."""
        was_live = fork_live_sram.active(int(rom_id))
        await asyncio.to_thread(fork_live_sram.stop, int(rom_id))
        await asyncio.to_thread(fork_autostates.stop, int(rom_id))
        result = await self._sync_engine.post_exit_sync(rom_id)
        if was_live and fork_eden._home:
            if result.get("success") and not result.get("conflicts"):
                fork_live_sram.clear_pending(fork_eden._home, int(rom_id))
            else:
                fork_live_sram.mark_pending(fork_eden._home, int(rom_id))
        await self._fork_eden_saves(rom_id, fork_eden_saves.after_exit)
        await self._fork_pc98_live(rom_id, start=False)
        await self._fork_pc98_saves(rom_id, fork_pc98_saves.after_exit)
        await self._fork_pc98_live(rom_id, start=False, check_state=True)
        await self._fork_dir_saves(rom_id, "after")
        return result

    async def prepare_local_launch(self, rom_id: int) -> dict[str, Any]:
        """Local-only setup, including launches that skip the online preflight."""
        await self._fork_dir_saves(rom_id, "card")
        await self._fork_pc98_live(rom_id, start=True, cached_only=True)
        await self._fork_auto_states(rom_id)
        return {"success": True}

    async def retry_pending_sram(self) -> None:
        home = fork_eden._home
        if not home or not self._sync_engine.is_save_sync_enabled():
            return
        for rom_id in fork_live_sram.pending_ids(home):
            if fork_live_sram.active(rom_id):
                continue
            result = await self._sync_engine.post_exit_sync(rom_id, upload_only=True)
            if result.get("success") and not result.get("conflicts") and not result.get("errors"):
                fork_live_sram.clear_pending(home, rom_id)
            elif result.get("reason") in {"offline", "server_unreachable"}:
                break

    async def retry_pc98_offline(self) -> None:
        root = fork_pc98_offline.cache_root(fork_eden._home, self._settings)
        if root is None:
            return
        with self._uow_factory() as uow:
            installed = [rom for rom in uow.rom_installs.iter_all() if rom.system == "pc98"]
        games = fork_pc98_offline.cached_games(root)
        if not installed and not games:
            return
        client = self._config.romm_api._client
        try:
            await asyncio.to_thread(client.request_once, "/api/heartbeat", timeout=3)
        except Exception:
            return
        for game in games:
            try:
                def notify(new, rom_id=game.rom_id):
                    if not fork_pc98_live.announce(rom_id, new):
                        asyncio.run_coroutine_threadsafe(
                            self._config.emit("fork_ra_unlock", {"rom_id": rom_id, "new": new}), self._loop
                        )
                await asyncio.to_thread(
                    game.flush,
                    lambda payload: client.post_json("/hb/ra/pc98/hash", payload),
                    lambda payload: client.post_json("/hb/ra/pc98/live", payload),
                    notify,
                )
                if (game.folder / "save-pending.json").is_file() and not fork_pc98_live.active(game.rom_id):
                    await self._fork_pc98_saves(game.rom_id, fork_pc98_saves.after_exit)
                    await self._fork_pc98_live(game.rom_id, start=False, check_state=True)
            except Exception as error:
                self._config.logger.info(f"PC-98 offline retry pending: {error}")
                break
        refresh = [rom.rom_id for rom in installed if not fork_pc98_live.active(rom.rom_id)
                   and fork_pc98_offline.needs_refresh(root, rom.rom_id)]
        for rom_id in refresh[:4]:
            game = fork_pc98_offline.OfflineGame(root, rom_id)
            try:
                await asyncio.to_thread(
                    game.refresh, lambda path: client.request_once(path, timeout=5),
                    self._settings.get("romm_user_id"),
                )
            except Exception as error:
                self._config.logger.info(f"PC-98 offline pre-cache pending: {error}")
                break

    async def _fork_auto_states(self, rom_id: int) -> None:
        """Start the RetroArch-only checkpoint worker without delaying the launch."""
        try:
            home = fork_eden._home
            def enabled() -> bool:
                return self._sync_engine.is_save_sync_enabled() and bool(
                    self._settings.get("fork_auto_states", True)
                )
            if not home or not self._sync_engine.is_save_sync_enabled():
                return
            if fork_live_sram.active(int(rom_id)):
                return
            with self._uow_factory() as uow:
                install = uow.rom_installs.get(int(rom_id))
            if install is None or not install.file_path:
                return
            core, _label = self._config.active_core.active_core_for_rom(rom_id)
            if not core:
                return
            stem = fork_states.launch_stem(install.file_path, install.rom_dir if install.system == "pc98" else None)
            if not stem:
                return
            device_id = self._device_registry.get_device_id()
            if not device_id:
                return
            cfg = fork_ra_host.cfg_path(home)
            if not os.path.isfile(cfg):
                return
            if fork_ra_host.read_key(cfg, "network_cmd_enable") != "true":
                await asyncio.to_thread(fork_ra_host.write_key, cfg, "network_cmd_enable", "true")
            def upload_live_sram():
                return asyncio.run_coroutine_threadsafe(
                    self._sync_engine.post_exit_sync(rom_id, upload_only=True), self._loop
                )

            port = fork_ra_host.command_port(home)
            interval = fork_ra_host.read_key(cfg, "autosave_interval")
            try:
                current_interval = int(interval or 0)
            except ValueError:
                current_interval = 0
            if current_interval <= 0 or current_interval > 2:
                await asyncio.to_thread(fork_ra_host.write_key, cfg, "autosave_interval", "2")
            paths = await asyncio.to_thread(self._rom_info.expected_save_files, rom_id)
            await asyncio.to_thread(
                fork_live_sram.start, home, int(rom_id), [entry["path"] for entry in paths],
                lambda: fork_autostates.matches_content(fork_autostates.command(port, "GET_STATUS"), stem),
                self._sync_engine.is_save_sync_enabled, upload_live_sram, self._config.logger,
            )
            if not enabled():
                return
            await asyncio.to_thread(
                fork_autostates.start, home, int(rom_id), stem, str(core),
                fork_ra_host.command_port(home), self._config.romm_api._client,
                self._config.logger, enabled, device_id, upload_live_sram,
            )
        except Exception as error:
            self._config.logger.warning("Tender checkpoint setup failed: %s", error)

    async def _fork_eden_saves(self, rom_id: int, step: Any) -> None:
        """Fork addition (msu23): carry an Eden Switch game's saves (``fork_eden_saves``); never raises."""
        try:
            home = fork_eden._home
            if not home or not fork_eden.is_installed(home) or not self._sync_engine.is_save_sync_enabled():
                return
            with self._uow_factory() as uow:
                install = uow.rom_installs.get(int(rom_id))
            if install is None or install.system != "switch":
                return
            tid = fork_ryubing.title_id(install.file_path)
            if not tid:
                return
            r = await asyncio.to_thread(
                step, fork_eden.data_dir(home), tid, int(rom_id), self._config.romm_api, self._config.logger
            )
            self._config.logger.info(f"Eden saves for rom {rom_id}: {r}")
        except Exception as e:  # a failed Switch save sync must not block the game
            self._config.logger.warning(f"Eden saves for rom {rom_id} failed: {e}")

    async def _fork_pc98_saves(self, rom_id: int, step: Any) -> None:
        """Fork addition (msu31): carry a PC-98 game's disk-image changes (``fork_pc98_saves``); never raises."""
        try:
            home = fork_eden._home
            if not home or not self._sync_engine.is_save_sync_enabled():
                return
            with self._uow_factory() as uow:
                install = uow.rom_installs.get(int(rom_id))
            if install is None or install.system != "pc98" or not install.file_path:
                return
            client = self._config.romm_api._client

            def fetch(path: str) -> Any:
                return client.request_once(path, timeout=60)

            root = fork_pc98_offline.cache_root(home, self._settings)
            pending = fork_pc98_offline.OfflineGame(root, rom_id) if root else None
            if pending and step is fork_pc98_saves.after_exit:
                pending.mark_save()
            r = await asyncio.to_thread(
                step,
                home,
                int(rom_id),
                install.file_path,
                install.rom_dir,
                self._config.romm_api,
                fetch,
                self._config.logger,
            )
            if pending and step is fork_pc98_saves.after_exit and (
                r.get("uploaded") or r.get("reason") in ("unchanged", "pristine")
            ):
                pending.clear_save()
            self._config.logger.info(f"PC-98 disk saves for rom {rom_id}: {r}")
            if step is fork_pc98_saves.after_exit:  # msu32: RetroArch save states, upload only
                r = await asyncio.to_thread(
                    fork_states.after_exit,
                    home,
                    int(rom_id),
                    install.file_path,
                    install.rom_dir,
                    client,
                    self._config.logger,
                )
                self._config.logger.info(f"PC-98 save states for rom {rom_id}: {r}")
        except Exception as e:  # a failed PC-98 save sync must not block the game
            self._config.logger.warning(f"PC-98 disk saves for rom {rom_id} failed: {e}")

    async def _fork_dir_saves(self, rom_id: int, phase: str) -> None:
        """Fork addition (msu33): Dolphin / Azahar / PCSX2 saves, one zip per game; never raises.

        The same modules run in the Mac's HB Play, so a game continues on either machine.
        """
        try:
            home = fork_eden._home
            if not home or not self._sync_engine.is_save_sync_enabled():
                return
            with self._uow_factory() as uow:
                install = uow.rom_installs.get(int(rom_id))
            if install is None or not install.file_path or install.system not in ("gc", "wii", "n3ds", "ps2"):
                return
            core = None
            if install.system == "n3ds":  # msu34: Azahar's RetroArch core keeps the SD card under the RA save dir
                core = await asyncio.to_thread(self._fork_n3ds_core, int(rom_id))
            elif install.system == "ps2":  # msu50: PCSX2's RetroArch core only reads a memory card image
                core = await asyncio.to_thread(self._fork_ps2_core, int(rom_id))
            if phase == "card" and (install.system != "ps2" or core is None):
                return
            r = await asyncio.to_thread(
                fork_dir_saves_step,
                home,
                install.system,
                install.file_path,
                int(rom_id),
                phase,
                self._config.romm_api,
                self._config.logger,
                core,
            )
            self._config.logger.info(f"{install.system} saves for rom {rom_id} ({phase}): {r}")
        except Exception as e:  # a failed save sync must not block the game
            self._config.logger.warning(f"{phase} dir saves for rom {rom_id} failed: {e}")

    def _fork_n3ds_core(self, rom_id: int) -> tuple[str, str | None] | None:
        """Fork addition (msu34): ``(core, RetroArch save dir)`` when this 3DS game launches in a libretro core.

        ``None`` for the standalone emulator. The save dir is the one RetroArch hands the core
        (sort-by-content / sort-by-core folders included), the same one the RetroArch save sync uses.
        """
        core_so, _label = self._config.active_core.active_core_for_rom(rom_id)
        if not core_so:
            return None
        info = self._rom_info.get_rom_save_info(rom_id) or {}
        return (str(core_so), info.get("saves_dir"))

    def _fork_ps2_core(self, rom_id: int) -> tuple[str, str | None] | None:
        """Fork addition (msu50): ``(core, slot 1 card image)`` when this PS2 game launches in LRPS2.

        ``None`` for standalone PCSX2 and for other cores. The path is the save answer's: the shared
        ``Mcd001.ps2``, or ``<rom>.ps2`` when the core's "Shared Memory Cards" option is off. The
        answer names nothing for a core build it has not audited; the core's own rule is used then.
        """
        core_so, _label = self._config.active_core.active_core_for_rom(rom_id)
        if not core_so or os.path.basename(core_so).removesuffix(".so") != fork_ps2_card.LIBRETRO_CORE:
            return None
        cards = [c for c in self._rom_info.save_answer(rom_id).components if c.role == "memory-card"]
        slot1 = next((c for c in cards if c.name == "Mcd001.ps2"), cards[0] if cards else None)
        if slot1:
            return (str(core_so), os.path.join(slot1.directory, slot1.name))
        info = self._rom_info.get_rom_save_info(rom_id) or {}
        image = fork_ps2_card.core_image_path(
            os.path.join(fork_eden._home or "", *_RD, "config", "retroarch"),
            self._config.retrodeck_paths.bios_path(),
            info.get("saves_dir"),
            info.get("file_path"),
        )
        return (str(core_so), image)

    async def _fork_game_config(self, rom_id: int) -> None:
        """Fork addition (msu28): put the server's per-game emulator settings in place; never raises."""
        try:
            home = fork_eden._home
            if not home:
                return
            with self._uow_factory() as uow:
                install = uow.rom_installs.get(int(rom_id))
            if install is None or not install.file_path:
                return
            client = self._config.romm_api._client
            system = install.system or ""

            def fetch(name: str) -> Any:
                q = "/hb/deck/game-config?name=" + urllib.parse.quote(name, safe="")
                if system == "pc98":  # msu29: also ask for the game's font.bmp
                    q += "&system=pc98"
                return client.request_once(q, timeout=5)

            def fetch_font(sha: str) -> Any:
                return client.request_once("/hb/deck/pc98-font?sha=" + urllib.parse.quote(sha, safe=""), timeout=20)

            r = await asyncio.to_thread(fork_game_config.sync, home, install.file_path, fetch, fetch_font)
            if (
                r.get("written")
                or r.get("reason") not in ("ok", "no_config")
                or r.get("font") not in (None, "same", "none")
            ):
                self._config.logger.info(f"Game config for rom {rom_id}: {r}")
        except Exception as e:  # settings must never block the game
            self._config.logger.warning(f"Game config for rom {rom_id} failed: {e}")

    async def _fork_pc98_live(self, rom_id: int, start: bool, check_state: bool = False, cached_only: bool = False) -> None:
        """Fork addition (msu35): watch a PC-98 game's disk while it runs for RomM RA recall
        achievements (``fork_pc98_live``); after exit, once the save state is up, ask the server
        to judge it too (progress the player never saved to disk); never raises."""
        try:
            if check_state:
                with self._uow_factory() as uow:
                    install = uow.rom_installs.get(int(rom_id))
                if install is None or install.system != "pc98":
                    return
                client = self._config.romm_api._client
                ans = await asyncio.to_thread(
                    client.request_once, f"/hb/ra/pc98/check?rom_id={int(rom_id)}", timeout=60
                )
                new = ans.get("new") if isinstance(ans, dict) else None
                if isinstance(new, list) and new:
                    await self._config.emit("fork_ra_unlock", {"rom_id": int(rom_id), "new": new})
                return
            if not start:
                r = await asyncio.to_thread(fork_pc98_live.stop, int(rom_id))
                if r.get("stopped"):
                    self._config.logger.info(f"RomM RA live for rom {rom_id}: {r}")
                return
            if fork_pc98_live.active(rom_id):
                return
            with self._uow_factory() as uow:
                install = uow.rom_installs.get(int(rom_id))
            if install is None or install.system != "pc98" or not install.file_path:
                return
            client = self._config.romm_api._client
            root = fork_pc98_offline.cache_root(fork_eden._home, self._settings)
            offline_game = fork_pc98_offline.OfflineGame(root, rom_id) if root else None
            if offline_game and not cached_only and not offline_game.fresh(300):
                try:
                    await asyncio.to_thread(
                        offline_game.refresh, lambda path: client.request_once(path, timeout=5),
                        self._settings.get("romm_user_id"),
                    )
                except Exception as error:
                    self._config.logger.info(f"PC-98 offline definition refresh pending: {error}")
            loop = self._config.loop
            config = self._config

            def fetch(path: str) -> Any:
                return client.request_once(path, timeout=30)

            def post(payload: dict[str, Any]) -> Any:
                return client.post_json("/hb/ra/pc98/live", payload)

            def post_hash(payload: dict[str, Any]) -> Any:
                return client.post_json("/hb/ra/pc98/hash", payload)

            home = fork_eden._home
            port = fork_ra_host.command_port(home) if home else None

            def notify(new: list[dict[str, Any]]) -> None:
                event = {"rom_id": int(rom_id), "new": new}
                asyncio.run_coroutine_threadsafe(config.emit("fork_ra_unlock", event), loop)

            r = await asyncio.to_thread(
                fork_pc98_live.start,
                int(rom_id),
                install.file_path,
                install.rom_dir,
                fetch,
                post,
                notify,
                self._config.logger,
                post_hash,
                port,
                offline_game,
                cached_only,
            )
            self._config.logger.info(f"RomM RA live for rom {rom_id}: {r}")
        except Exception as e:  # achievements must never block the game
            self._config.logger.warning(f"RomM RA live for rom {rom_id} failed: {e}")

    async def _fork_ra_host(self, rom_id: int | None = None) -> None:
        """Fork addition (msu35): RetroArch's RetroAchievements server from the RomM server; never raises.

        msu40: the same ra-config answer then feeds ``_fork_np2kai_core`` for a PC-98 launch.
        """
        answer: list[Any] = []
        try:
            home = fork_eden._home
            if not home:
                return
            client = self._config.romm_api._client

            def fetch() -> Any:
                answer.append(client.request_once("/hb/deck/ra-config", timeout=5))
                return answer[-1]

            def download(path: str, dest: str) -> Any:
                return client.download(path, dest)

            r = await asyncio.to_thread(fork_ra_host.sync, home, fetch, download, offline=True)
            if r.get("changed") or r.get("reason") not in ("ok", "disabled", "no_addon"):
                self._config.logger.info(f"RomM RA host: {r}")
        except Exception as e:  # settings must never block the game
            self._config.logger.warning(f"RomM RA host failed: {e}")
            return
        if rom_id is not None and answer:
            await self._fork_np2kai_core(int(rom_id), home, answer[-1], download)

    async def _fork_np2kai_core(self, rom_id: int, home: str, answer: Any, download: Any) -> None:
        """Fork addition (msu40, msu41): the server's NP2kai core in Tender's ``retroarch/hb-cores`` folder
        before a PC-98 game starts (``fork_np2kai_core``; ``bin/rom-launcher`` then runs PC-98 with it);
        runs on every PC-98 launch; never raises. Setting off removes it again."""
        try:
            if not fork_np2kai_core.enabled(self._settings):
                if await asyncio.to_thread(fork_np2kai_core.retire, home):
                    self._config.logger.info("NP2kai core: removed (fork_np2kai_core off)")
                return
            if not isinstance(answer, dict) or not answer.get("enabled") or not answer.get("np2kai_core"):
                return
            with self._uow_factory() as uow:
                install = uow.rom_installs.get(int(rom_id))
            if install is None or install.system != "pc98":
                return
            r = await asyncio.to_thread(fork_np2kai_core.ensure, home, answer["np2kai_core"], download)
            if r == "installed":
                self._config.logger.info(f"NP2kai core: installed the RomM server's core for rom {rom_id}")
            elif r.startswith("failed"):
                self._config.logger.warning(f"NP2kai core for rom {rom_id}: {r}")
        except Exception as e:  # the stock core still runs the game
            self._config.logger.warning(f"NP2kai core for rom {rom_id} failed: {e}")

    async def sync_rom_saves(self, rom_id: int) -> dict[str, Any]:
        """Bidirectional sync for a single ROM (manual trigger from game detail)."""
        return await self._sync_engine.sync_rom_saves(rom_id)

    async def sync_all_saves(self) -> dict[str, Any]:
        """Manual full sync of all ROMs with shortcuts (both directions)."""
        return await self._sync_engine.sync_all_saves()

    async def _fork_web_channel_bridge(self, rom_id: int, save_answer: SaveAnswer | None = None) -> None:
        """Fork addition (msu39): adopt a newer RomM web-player save into the slot (``fork_web_channel_saves``).

        The sync engine awaits it under the ROM's lock, after its own gates, right
        before the pre-launch, single-ROM and whole-device syncs of a ROM. Never raises.
        """
        try:
            if not fork_web_channel_saves.enabled(self._settings):
                return
            rom_id = int(rom_id)
            with self._uow_factory() as uow:
                state = uow.rom_save_sync_states.get(rom_id)
            if state is None or not (state.slot_confirmed and state.active_slot):
                return
            answer = save_answer or await asyncio.to_thread(live_save_answer, self._rom_info, rom_id)
            if answer is None or not answer.syncable:
                return
            api = self._config.romm_api
            device_id = self._device_registry.get_device_id()

            async def list_saves() -> list[dict[str, Any]]:
                return await asyncio.to_thread(lambda: api.list_saves(rom_id, device_id=device_id))

            def unchanged_io() -> bool:
                baselines = self.last_sync_hashes(rom_id)
                files = self._rom_info.find_save_files(rom_id, save_answer=answer)
                return fork_web_channel_saves.local_unchanged(files, baselines, self._save_file_store.content_hash)

            async def is_unchanged() -> bool:
                return await asyncio.to_thread(unchanged_io)

            await fork_web_channel_saves.run(
                rom_id,
                active_slot=state.active_slot,
                list_saves=list_saves,
                is_unchanged=is_unchanged,
                copy=lambda save_id, slot: self._copies.copy_save_to_slot_locked(rom_id, save_id, slot),
                logger=self._config.logger,
            )
        except Exception as e:  # the normal sync must run regardless
            self._config.logger.warning(f"web channel bridge failed for rom {rom_id}: {e}")

    async def resolve_sync_conflict(
        self,
        rom_id: int,
        filename: str,
        server_save_id: int,
        action: str,
    ) -> dict[str, Any]:
        """Resolve a pending sync conflict (true two-sided divergence)."""
        return await self._sync_engine.resolve_sync_conflict(rom_id, filename, server_save_id, action)

    # ------------------------------------------------------------------
    # Slots (delegated to SlotsService)
    # ------------------------------------------------------------------

    async def get_save_slots(self, rom_id: int) -> dict[str, Any]:
        """List available save slots for a ROM."""
        return await self._slots.get_save_slots(rom_id)

    async def get_slot_saves(self, rom_id: int, slot: str) -> dict[str, Any]:
        """Fetch server save files for a specific slot."""
        return await self._slots.get_slot_saves(rom_id, slot)

    async def switch_slot(self, rom_id: int, new_slot: str) -> dict[str, Any]:
        """Switch the active save slot with immediate state sync."""
        return await self._slots.switch_slot(rom_id, new_slot)

    def is_save_tracking_configured(self, rom_id: int) -> dict[str, Any]:
        """Check if save slot tracking is configured for a game."""
        return self._slots.is_save_tracking_configured(rom_id)

    async def get_save_setup_info(self, rom_id: int) -> dict[str, Any]:
        """Get info needed for the first-sync setup wizard."""
        return await self._slots.get_save_setup_info(rom_id)

    async def confirm_slot_choice(
        self,
        rom_id: int,
        chosen_slot: str | None,
        migrate: bool = False,
        migrate_from_slot: str | None = None,
        use_server_on_conflict: bool = False,
    ) -> dict[str, Any]:
        """Confirm which slot to use for a game's save sync.

        ``chosen_slot`` is the slot name. Migration runs only when ``migrate`` is
        true, copying the newest legacy save per canonical target from
        ``migrate_from_slot`` (``None`` = the legacy no-slot source) into
        ``chosen_slot`` (#1498). A differing local save is held for the user's
        decision unless ``use_server_on_conflict`` resolves it in the server's
        favour.
        """
        return await self._slots.confirm_slot_choice(
            rom_id, chosen_slot, migrate, migrate_from_slot, use_server_on_conflict
        )

    async def get_slot_delete_info(self, rom_id: int, slot: str) -> dict[str, Any]:
        """Return info about what deleting a slot would do, for the confirmation modal."""
        return await self._slots.get_slot_delete_info(rom_id, slot)

    async def delete_slot(self, rom_id: int, slot: str) -> dict[str, Any]:
        """Delete a save slot and all its saves (local state + server if applicable)."""
        return await self._slots.delete_slot(rom_id, slot)

    # ------------------------------------------------------------------
    # Versions (delegated to VersionsService)
    # ------------------------------------------------------------------

    async def list_file_versions(self, rom_id: int, slot: str, filename: str) -> dict[str, Any]:
        """List server-side versions of *filename* in the active slot."""
        return await self._versions.list_file_versions(rom_id, slot, filename)

    async def rollback_to_version(self, rom_id: int, slot: str, save_id: int) -> dict[str, Any]:
        """Switch the local + tracked save to a chosen older server version."""
        return await self._versions.rollback_to_version(rom_id, slot, save_id)

    # ------------------------------------------------------------------
    # Copy-to-slot (delegated to SaveCopyService)
    # ------------------------------------------------------------------

    async def copy_save_to_slot(self, rom_id: int, save_id: int, target_slot: str) -> dict[str, Any]:
        """Copy a specific server save into another slot (which becomes active)."""
        return await self._copies.copy_save_to_slot(rom_id, save_id, target_slot)

    # ------------------------------------------------------------------
    # Settings (settings.json — read/written directly)
    # ------------------------------------------------------------------

    def is_save_sync_enabled(self) -> bool:
        """Whether the save-sync feature toggle is on."""
        return save_sync_enabled(self._settings)

    def get_save_sync_settings(self) -> dict[str, Any]:
        """Return current save sync settings as the frontend dict shape."""
        return save_sync_settings_view(self._settings)

    def update_save_sync_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Update save sync settings (sync toggles, slot, etc.) in settings.json."""
        for key, value in settings.items():
            if key not in ALLOWED_SETTINGS_KEYS:
                continue
            coerced, skip = sanitize_setting(key, value)
            if skip:
                continue
            self._settings[key] = coerced

        self._settings_persister.save_settings()
        return {"success": True, "settings": save_sync_settings_view(self._settings)}

    def get_device_name(self) -> str | None:
        """Return the user-set device label from settings.json (``None`` if unset)."""
        return self._settings.get("device_name")

    def set_device_name(self, name: str) -> None:
        """Persist the device label to settings.json, atomic on failure.

        Mutates the in-memory settings dict and triggers the persist; if the
        persist raises, the in-memory dict is rolled back to its prior value so
        an unsaved label never lingers in memory (a later unrelated
        ``save_settings`` would otherwise commit it), then the failure
        re-raises.
        """
        had_name = "device_name" in self._settings
        prior = self._settings.get("device_name")
        self._settings["device_name"] = name
        try:
            self._settings_persister.save_settings()
        except Exception:
            if had_name:
                self._settings["device_name"] = prior
            else:
                self._settings.pop("device_name", None)
            raise

    def forget_device(self) -> None:
        """Drop the registered server device id on a server-origin change.

        Delegates to the DeviceRegistry — the single owner of
        ``kv_config["device_id"]``. The composition root wires this as the
        ``DeviceForgetFn`` handed to ConnectionService, which invokes it after
        a successful sign-in to a different origin so the stale id cannot 404
        against the new server's negotiate.
        """
        self._device_registry.forget_device()

    def get_device_id(self) -> str | None:
        """Return the registered server device id (``None`` when unregistered).

        Delegates to the DeviceRegistry — the single owner of
        ``kv_config["device_id"]``. The composition root wires this as the
        ``DeviceIdProvider`` handed to PlaytimeService, which reads the id to
        attribute native play-session ingests and gate the offline outbox.
        """
        return self._device_registry.get_device_id()

    # ------------------------------------------------------------------
    # Negotiate inventory (Phase 1c)
    # ------------------------------------------------------------------

    def build_save_inventory(
        self, rom_id: int | None = None, *, save_answer: SaveAnswer | None = None
    ) -> list[ClientSaveState]:
        """Build the negotiate inventory of this device's local save files.

        Gathers one :class:`ClientSaveState` per local save file belonging to a
        ROM whose slot is **confirmed** and whose ``active_slot`` is a real
        (non-legacy) slot — ``slot_confirmed`` is true and ``active_slot`` is
        truthy (excludes both ``None`` and the legacy ``""``). A confirmed ROM
        with no local files contributes nothing; per-file granularity means
        each local file yields its own entry.

        ``rom_id`` scopes the inventory: ``None`` (the default) builds the
        whole-device inventory for the bulk ``sync_all_saves`` pre-negotiate; a
        concrete id restricts it to that one ROM for the single-ROM negotiate
        trigger. The in-scope predicate is unchanged either way.

        ``save_answer`` is that one ROM's save reading where the caller already
        took one, and it spares this build a second live reading of the machine.
        It applies to the scoped form only: the whole-device inventory runs
        BEFORE the sweep's per-ROM loop, so no answer exists yet for any of the
        ROMs it walks, and one ROM's answer says nothing about another's.

        ``content_hash`` is always set via :meth:`SaveFileStore.content_hash`
        (the zip-aware RomM-parity hash — never ``checksum_md5``), and
        ``updated_at`` is the local file's mtime rendered as a UTC ISO-8601
        string.

        Single-file-first: the multi-file-per-slot collision case (several local
        files mapping to one slot) is a Phase 4 concern tracked in #1235.
        """
        with self._uow_factory() as uow:
            confirmed = [
                (rid, state)
                for rid, state in uow.rom_save_sync_states.iter_all()
                if state.slot_confirmed and state.active_slot and (rom_id is None or rid == rom_id)
            ]

        inventory: list[ClientSaveState] = []
        for rid, state in confirmed:
            scoped_answer = save_answer if rom_id is not None and rid == rom_id else None
            for f in self._rom_info.find_save_files(rid, save_answer=scoped_answer):
                path = f["path"]
                entry: ClientSaveState = {
                    "rom_id": rid,
                    "file_name": f["filename"],
                    "slot": state.active_slot,
                    "emulator": state.emulator,
                    "content_hash": self._save_file_store.content_hash(path),
                    "updated_at": epoch_to_iso(self._save_file_store.get_mtime(path)),
                    "file_size_bytes": self._save_file_store.get_size(path),
                }
                inventory.append(entry)
        return inventory

    # ------------------------------------------------------------------
    # Bulk local-save deletion
    # ------------------------------------------------------------------

    def _delete_saves_for_roms(self, rom_ids: list[int]) -> tuple[int, list[str]]:
        """Delete local save files for the given ROM IDs and clear file tracking state.

        For each ROM ID, enumerates files via ``RomInfoService.find_save_files``,
        removes them on disk (counting successes and collecting per-file error
        strings), and clears the ROM's per-file tracking dict via the aggregate's
        ``clear_baselines`` verb. Slot config (``active_slot``, ``slot_confirmed``,
        ``emulator``, ``last_synced_core``, ``own_upload_ids``, ``slots``,
        ``system``) is preserved. Each ROM's state is persisted in its own short
        write UoW.

        Returns a ``(total_deleted, errors)`` tuple.
        """
        total_deleted = 0
        errors: list[str] = []
        for rom_id in rom_ids:
            files = self._rom_info.find_save_files(rom_id)
            for f in files:
                try:
                    self._save_file_store.remove_file(f["path"])
                    total_deleted += 1
                except Exception as e:
                    errors.append(f"{f['filename']}: {e}")
            with self._uow_factory() as uow:
                save_state = uow.rom_save_sync_states.get(rom_id)
                # Nothing to clear when the ROM has neither tracked save state
                # nor any local save files (e.g. a non-installed ROM with no
                # roms row — persisting an empty aggregate would violate the FK).
                if save_state is None and not files:
                    continue
                if save_state is None:
                    save_state = RomSaveSyncState()
                save_state.clear_baselines()
                uow.rom_save_sync_states.save(rom_id, save_state)

        return total_deleted, errors

    def delete_local_saves(self, rom_id: int) -> dict[str, Any]:
        """Delete local save files (.srm, .rtc) for a ROM."""
        rom_id = int(rom_id)

        deleted, errors = self._delete_saves_for_roms([rom_id])

        if deleted == 0 and not errors:
            return {"success": True, "deleted_count": 0, "message": "No local save files found"}

        if errors:
            return {
                "success": False,
                "reason": ErrorCode.UNKNOWN.value,
                "deleted_count": deleted,
                "message": f"Deleted {deleted} file(s), {len(errors)} error(s)",
            }
        return {
            "success": True,
            "deleted_count": deleted,
            "message": f"Deleted {deleted} save file(s)",
        }

    def _installed_rom_ids_on_platform(self, platform_slug: str) -> list[int]:
        """Read installed-ROM ids on *platform_slug* from the rom_installs aggregate (WS3)."""
        with self._uow_factory() as uow:
            return [install.rom_id for install in uow.rom_installs.iter_all() if install.platform_slug == platform_slug]

    async def count_platform_saves(self, platform_slug: str) -> dict[str, Any]:
        """How many local save files the installed ROMs on *platform_slug* hold.

        The read half of :meth:`delete_platform_saves`, over the same two steps
        in the same order — the platform's installed ROM ids, then each one's
        save files — so the number a button offers is the number the delete would
        remove. It only looks: nothing here unlinks a file or writes a row.

        The Library page's platform detail asks it once per selected platform,
        beside the core read, and puts the count on Delete _N_ save files. That
        button disables at zero rather than disappearing, so a platform whose
        shortcuts are gone and whose saves remain still offers the one action
        that can reach them.

        **The walk is per INSTALLED ROM and each one asks the save resolver**,
        which reads the machine — roughly 170 ms warm on the reference device.
        Four installed games on a platform is well under a second; fifty is
        several. The answer is deliberately not cached: this count exists so the
        number the button offers equals the number the delete removes, and
        caching one side of that pair breaks the guarantee the sentence above
        makes. A cached answer on a destructive path is worse than a slow one.
        """
        return await self._loop.run_in_executor(None, self._count_platform_saves_io, platform_slug)

    def _count_platform_saves_io(self, platform_slug: str) -> dict[str, Any]:
        rom_ids = self._installed_rom_ids_on_platform(platform_slug)
        # The file walk runs after the id read's UoW has closed, for the reason
        # the delete does the same: a Unit of Work never spans file I/O.
        return {"count": sum(len(self._rom_info.find_save_files(rom_id)) for rom_id in rom_ids)}

    def delete_platform_saves(self, platform_slug: str) -> dict[str, Any]:
        """Delete local save files for all installed ROMs on a platform."""
        rom_ids = self._installed_rom_ids_on_platform(platform_slug)

        rom_count = len(rom_ids)
        total_deleted, total_errors = self._delete_saves_for_roms(rom_ids)

        if total_errors:
            return {
                "success": False,
                "reason": ErrorCode.UNKNOWN.value,
                "deleted_count": total_deleted,
                "message": (f"Deleted {total_deleted} file(s) from {rom_count} ROM(s), {len(total_errors)} error(s)"),
            }
        return {
            "success": True,
            "deleted_count": total_deleted,
            "message": f"Deleted {total_deleted} save file(s) from {rom_count} ROM(s)",
        }


__all__ = ["SaveService", "SaveServiceConfig"]


_RD = (".var", "app", "net.retrodeck.retrodeck")


def fork_dir_saves_step(
    home: str,
    system: str,
    file_path: str,
    rom_id: int,
    phase: str,
    romm_api: Any,
    logger: Any,
    core: tuple[str, str | None] | None = None,
) -> dict[str, Any]:
    """Fork addition (msu33): one before/after step of the Dolphin / Azahar / PCSX2 save sync (blocking).

    ``core`` (msu34, 3DS only): ``(libretro core, RetroArch save dir)`` when the game runs in a
    RetroArch core instead of the standalone emulator. Azahar's core (``azahar_libretro``) keeps
    its SD card in ``<save dir>/Azahar/sdmc`` and is synced in the same zip as standalone Azahar;
    other 3DS cores are left alone.

    ``core`` (msu50, PS2): ``(pcsx2_libretro, its memory card image)``. The folder card stays the one
    that syncs with RomM; ``fork_ps2_card`` keeps the core's image the same: from the image after the
    game (before the upload), into the image in the ``card`` phase, the last local step before launch.
    """
    rd = os.path.join(home, *_RD)
    before = phase == "before"
    if system in ("gc", "wii"):
        key = fork_dolphin_saves.game_key(file_path)
        if not key:
            return {"reason": "no_game_id"}
        step = fork_dolphin_saves.before_launch if before else fork_dolphin_saves.after_exit
        r = step(
            os.path.join(rd, "data", "dolphin-emu"),
            key,
            rom_id,
            romm_api,
            logger,
            config_path=os.path.join(rd, "config", "dolphin-emu", "Dolphin.ini"),
        )
    elif system == "n3ds" and core is not None:
        core_so, save_dir = core
        if os.path.basename(core_so).removesuffix(".so") != fork_azahar_saves.LIBRETRO_CORE:
            return {"reason": "unsupported_core", "core": core_so}
        if not save_dir:
            return {"reason": "no_save_dir", "core": core_so}
        tid = fork_azahar_saves.game_key(file_path)
        if not tid:
            return {"reason": "no_title_id"}
        step = fork_azahar_saves.before_launch if before else fork_azahar_saves.after_exit
        key = tid
        r = step(
            fork_azahar_saves.libretro_user_dir(save_dir),
            tid,
            rom_id,
            romm_api,
            logger,
            sdmc=fork_azahar_saves.libretro_sdmc(save_dir),
        )
        r = dict(r, core=core_so)
    elif system == "n3ds":
        tid = fork_azahar_saves.game_key(file_path)
        if not tid:
            return {"reason": "no_title_id"}
        cfg = next(
            (
                p
                for p in (os.path.join(rd, "config", d, "qt-config.ini") for d in ("azahar-emu", "azahar"))
                if os.path.isfile(p)
            ),
            None,
        )
        if cfg is None:
            return {"reason": "no_azahar_config"}
        step = fork_azahar_saves.before_launch if before else fork_azahar_saves.after_exit
        key = tid
        r = step(os.path.join(rd, "data", "azahar-emu"), tid, rom_id, romm_api, logger, config_path=cfg)
    else:
        root = os.path.join(rd, "config", "PCSX2")
        if not os.path.isfile(fork_pcsx2_saves.ini_path(root)):
            return {"reason": "no_pcsx2_config"}
        card = None if phase == "after" else fork_pcsx2_saves.ensure_folder_card(root)
        key, why = fork_pcsx2_saves.game_key_detail(file_path, root)
        if not key:
            return {"reason": "no_serial", "detail": why, "card": card}
        if phase == "card":
            fork_pcsx2_saves.adopt_file_card(root, key, logger)
            return dict(fork_pcsx2_saves.sync_core_card(root, key, core, logger), key=key)
        if not before and core is not None:
            fork_pcsx2_saves.sync_core_card(root, key, core, logger)
        step = fork_pcsx2_saves.before_launch if before else fork_pcsx2_saves.after_exit
        r = step(root, key, rom_id, romm_api, logger)
        if before:
            fork_pcsx2_saves.adopt_file_card(root, key, logger)
        if card and card.get("changed"):
            r = dict(r, card=card)
    return dict(r, key=key)
