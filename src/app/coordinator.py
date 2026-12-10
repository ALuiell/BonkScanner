"""``AppCoordinator`` -- the owner of the runtime instances the GUI used to build
for itself.

Step 11 gave it the runtime instances; the 500 ms GUI timer still drove the tick
and the mixins reached those instances through the shared ``self``. Step 12a
moved the driver loop here (``start_refresh_loop`` / ``RefreshLoop``): the GUI now
supplies only the thread hop and the tick body, and the coordinator owns when to
run and reschedule.

Step 12b moved the memory-client storage here too (``client``,
``player_stats_client``, ``player_stats_game_data_client``). The scanner and
player-stats mixins still decide *when* to (re)open and close them in response to
scanner state and read failures, but the instances now have a single owner --
reached through property delegation on those mixins -- which is what lets step 12d
close them from one shutdown path.

``AppCoordinator`` imports no PySide6 and holds no widget.
"""
from __future__ import annotations

from typing import Any, Callable, Sequence

from app.refresh_coordinator import RefreshCoordinator
from app.map_transition import MapTransition
from app.settings import ConfigBuildProgressionSettings, ConfigOverlaySettings, ConfigRecordingSettings
from app.build_progression import BuildProgressionService, active_definition_from_config
from app.merchant_analytics import MerchantAnalyticsService
from app.roll_analytics import RollAnalyticsService
from app.snapshot_store import LiveSnapshotStore
from infra.overlay_server import LocalOverlayServer, OverlayStateStore
from infra.vod_storage import RECORDINGS_DIR, VodRecorder
from infra.recording_recovery import RecordingRecoveryStore, recovery_directory
from core.tracker.live_run import LiveRunTracker


class RefreshLoop:
    """The fast-tick driver loop, owned by ``AppCoordinator``.

    The GUI supplies only the mechanism: ``schedule`` is the thread hop
    (``MegabonkApp.after``) and ``tick`` is the per-tick body. The *policy* --
    the interval, the is-active gate, and the decision to reschedule -- lives
    here.  The explicit running flag is separate from the application's
    ``is_active`` gate: replacing or shutting down the coordinator invalidates
    callbacks that were already posted without relying on an external owner to
    change state first.
    """

    def __init__(
        self,
        *,
        tick: Callable[[], Any],
        schedule: Callable[[int, Callable[[], Any]], Any],
        is_active: Callable[[], bool],
        interval_ms: Callable[[], int],
    ) -> None:
        self._tick = tick
        self._schedule = schedule
        self._is_active = is_active
        self._interval_ms = interval_ms
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._step()

    def stop(self) -> None:
        """Make the current and every already-scheduled step a no-op."""
        self._running = False

    def _step(self) -> None:
        # Mirrors the two ``_is_shutting_down`` checks the GUI timer used to make:
        # do not tick once stopped, and do not reschedule after the tick if a
        # stop landed while it ran. A tick that raises still reschedules (the
        # ``finally``), exactly as the old ``update_player_stats_timer`` did.
        if not self._running or not self._is_active():
            return
        try:
            self._tick()
        finally:
            if self._running and self._is_active():
                self._schedule(int(self._interval_ms()), self._step)


class AppCoordinator:
    def __init__(
        self,
        *,
        tracked_item_rules: Sequence[Any],
        stale_after_seconds: float,
        overlay_host: str,
        overlay_port: int,
        vod_interval_seconds: float,
    ) -> None:
        # infra/ depends on the settings ports in core/; this is where the
        # config-backed implementations get injected (step 11c).
        self.overlay_settings = ConfigOverlaySettings()
        self.recording_settings = ConfigRecordingSettings()

        self.overlay_state_store = OverlayStateStore()
        self.live_run_tracker = LiveRunTracker(
            tracked_item_rules=tracked_item_rules,
            stale_after_seconds=stale_after_seconds,
        )
        self.build_progression_settings = ConfigBuildProgressionSettings()
        self.build_progression_service = BuildProgressionService(
            self.live_run_tracker,
            active_definition_from_config(self.build_progression_settings.read()),
        )
        self.overlay_server = LocalOverlayServer(
            host=overlay_host,
            port=overlay_port,
            state_store=self.overlay_state_store,
            settings=self.overlay_settings,
        )
        self.snapshot_store = LiveSnapshotStore()
        self.map_transition = MapTransition()
        recovery_store = None
        recovery_warning = None
        try:
            from infra.data_storage import register_profile_recovery_directory
            recovery_root = recovery_directory(
                RECORDINGS_DIR, self.recording_settings.read_recovery_directory(),
                profile_key=self.recording_settings.recovery_profile_key(RECORDINGS_DIR))
            register_profile_recovery_directory(RECORDINGS_DIR, recovery_root)
            recovery_store = RecordingRecoveryStore(RECORDINGS_DIR, recovery_root)
        except Exception as exc:
            recovery_warning = f"Recovery storage unavailable: {exc}"
        self.vod_recorder = VodRecorder(
            interval_seconds=vod_interval_seconds,
            settings=self.recording_settings,
            write_in_background=True,
            isolate_primary=True,
            recovery_store=recovery_store,
            recovery_warning=recovery_warning,
        )
        self.merchant_analytics = MerchantAnalyticsService()
        self.roll_analytics = RollAnalyticsService()

        # Memory-client instances (step 12b). The coordinator owns their storage;
        # MegabonkApp reaches them through property delegation. Creation and close
        # policy still lives in the scanner/player-stats mixins -- those decide
        # *when* to (re)open in response to scanner state and read failures -- but
        # the instances themselves now have a single owner, which is what lets
        # step 12d close them from one shutdown path.
        self.client = None
        self.player_stats_client = None
        self.player_stats_game_data_client = None


        # Filled by ``ensure_refresh_coordinator`` rather than here: the tasks it
        # registers are bound to the owner's methods, so the coordinator cannot
        # build it without the owner. Step 12 is where those tasks stop being
        # owner-bound and this can become a plain constructor call.
        self.refresh_coordinator: RefreshCoordinator | None = None

        # The fast-tick driver loop (step 12a). Held so ownership is real rather
        # than a fire-and-forget: the loop reschedules itself through the
        # injected ``schedule`` until ``is_active`` reports the app is stopping.
        self.refresh_loop: RefreshLoop | None = None

    def start_refresh_loop(
        self,
        *,
        tick: Callable[[], Any],
        schedule: Callable[[int, Callable[[], Any]], Any],
        is_active: Callable[[], bool],
        interval_ms: Callable[[], int],
    ) -> RefreshLoop:
        """Take ownership of the fast-tick driver loop and run its first tick.

        The GUI used to own this in ``update_player_stats_timer``'s
        ``try/finally``; now it hands the coordinator the thread hop
        (``schedule``) and the tick body, and the coordinator decides when to
        run and when to reschedule.
        """
        previous = self.refresh_loop
        if previous is not None:
            previous.stop()
        self.refresh_loop = RefreshLoop(
            tick=tick,
            schedule=schedule,
            is_active=is_active,
            interval_ms=interval_ms,
        )
        self.refresh_loop.start()
        return self.refresh_loop

    def rebuild_overlay_server(self, *, host: str, port: int) -> LocalOverlayServer:
        """Replace the overlay server with one bound to `port`.

        The server is not built once: the user can change the port in the UI and
        press start, and a bound server cannot be rebound. Ownership would be a
        lie if the rebuild happened anywhere else -- the coordinator's reference
        would go stale the first time the user restarted the server.
        """
        previous = self.overlay_server
        if previous is not None and previous.stop() is False:
            raise RuntimeError("Previous OBS overlay server has not stopped cleanly.")
        self.overlay_server = LocalOverlayServer(
            host=host,
            port=port,
            state_store=self.overlay_state_store,
            settings=self.overlay_settings,
        )
        return self.overlay_server

    def tick(self) -> None:
        if self.refresh_coordinator is not None:
            self.refresh_coordinator.tick()

    def diagnostics(self) -> tuple[Any, ...]:
        if self.refresh_coordinator is None:
            return ()
        return self.refresh_coordinator.diagnostics()

    def stop_refresh_loop(self) -> None:
        """Close the scheduling gate without tearing down memory clients."""
        refresh_loop, self.refresh_loop = getattr(self, "refresh_loop", None), None
        if refresh_loop is not None:
            refresh_loop.stop()

    def shutdown(self) -> tuple[tuple[str, str], ...]:
        """Release runtime memory clients and return contained close errors.

        Called from ``MegabonkApp.on_closing``. Closing them here -- rather than
        through three scattered mixin methods -- is what "the coordinator owns the
        lifecycle" means once step 12b gave it the instances: it holds them, so it
        closes them. The refresh loop is stopped explicitly before client
        teardown, so a callback already posted by the GUI becomes a no-op even
        when the supplied ``is_active`` predicate has not changed yet.
        """
        self.stop_refresh_loop()
        errors: list[tuple[str, str]] = []

        try:
            self.roll_analytics.close()
        except Exception as exc:
            errors.append(("roll_analytics", f"{type(exc).__name__}: {exc}"))

        try:
            self.merchant_analytics.close()
        except Exception as exc:
            errors.append(("merchant_analytics", f"{type(exc).__name__}: {exc}"))

        for attr in ("client", "player_stats_client", "player_stats_game_data_client"):
            instance = getattr(self, attr)
            if instance is None:
                continue
            try:
                instance.close()
            except Exception as exc:
                errors.append((attr, f"{type(exc).__name__}: {exc}"))
            setattr(self, attr, None)
        return tuple(errors)
