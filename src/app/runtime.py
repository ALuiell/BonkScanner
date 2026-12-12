"""Explicit application composition root and runtime lifecycle owner."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, wait
import threading
import time
from dataclasses import dataclass
import inspect
from typing import Any, Callable

from app import config
from app.active_recording_feed import ActiveRecordingFeed
from app.coordinator import AppCoordinator
from app.player_stats_memory import PlayerStatsMemory
from app.player_stats_refresh import PlayerStatsRefresh
from app.player_sample_worker import PlayerSampleWorker
from app.refresh_tasks import (
    RefreshTasks,
    build_refresh_coordinator,
    in_game_overlay_requires_player_stats_refresh,
)
from app.run_lifecycle import RunLifecycle
from app.shutdown import ShutdownDeadline, ShutdownReport
from app.snapshot_selection import player_stats_snapshot_is_pinned
from app.vod_capture import VodCapture
from app.vod_library import VodLibrary
from infra.crash_journal import log_runtime_event


@dataclass(frozen=True)
class AppRuntimePorts:
    shutdown_requested: Callable[[], bool]
    live_stats_tab_active: Callable[[], bool]
    twitch_bot_active: Callable[[], bool]
    overlay_refresh_wanted: Callable[[], bool]
    overlay_widget_refresh_active: Callable[[str], bool]
    read_disabled_items_cache: Callable[[], Any]
    write_disabled_items_cache: Callable[[Any], None]
    read_disabled_items_refresh_pending: Callable[[], bool]
    write_disabled_items_refresh_pending: Callable[[bool], None]
    player_stats_view: Callable[[], Any]
    overlay_view: Callable[[], Any]
    recordings_list_view: Callable[[], Any]
    snapshot_buffer: Callable[[], Any]
    reset_snapshot_buffer: Callable[[], None]
    selected_snapshot_index: Callable[[], Any]
    select_snapshot: Callable[[Any], None]
    snapshot_pinned: Callable[[], bool]
    sync_overlay_state: Callable[[], None]
    sync_in_game_kps: Callable[[], None]
    refresh_session_tracked_items: Callable[[], None]
    merchant_analytics_collection_active: Callable[[], bool]
    log: Callable[..., None]
    stop_hotkeys: Callable[[], Any]
    stop_in_game_overlay: Callable[..., Any]
    stop_scanner: Callable[..., Any]
    stop_twitch: Callable[..., Any]
    wait_background_threads: Callable[..., Any]
    close_overlay_server: Callable[..., Any]
    roll_analytics_collection_active: Callable[[], bool] = lambda: False
    post_to_ui: Callable[[Callable[[], None]], bool] | None = None
    begin_native_hook_shutdown: Callable[[], Future[None] | None] | None = None


class AppRuntime:
    """Own every non-widget runtime service and its teardown order."""

    def __init__(self, coordinator: Any, ports: AppRuntimePorts) -> None:
        self.coordinator = coordinator
        self._map_transition = coordinator.map_transition
        self.ports = ports
        self.snapshot_store = coordinator.snapshot_store
        self.live_run_tracker = coordinator.live_run_tracker
        self.vod_recorder = coordinator.vod_recorder
        self.active_recording_feed = ActiveRecordingFeed()
        self.vod_library: VodLibrary | None = None
        self._started = False
        self._shutdown_report: ShutdownReport | None = None
        self._shutdown_errors: list[tuple[str, str]] = []
        self._shutdown_jobs: dict[str, Any] | None = None
        self._shutdown_io_finished = False
        self._shutdown_timeouts: list[str] = []
        self._shutdown_checkpoint = None

        self.player_stats_memory = PlayerStatsMemory(
            read_stats_client=lambda: coordinator.player_stats_client,
            write_stats_client=lambda value: setattr(coordinator, "player_stats_client", value),
            read_game_data_client=lambda: coordinator.player_stats_game_data_client,
            write_game_data_client=lambda value: setattr(
                coordinator, "player_stats_game_data_client", value
            ),
            snapshot_store=lambda: self.snapshot_store,
            recording_active=lambda: bool(self.vod_recorder.is_recording),
            live_stats_tab_active=ports.live_stats_tab_active,
            twitch_bot_active=ports.twitch_bot_active,
            overlay_refresh_wanted=ports.overlay_refresh_wanted,
            read_disabled_items_cache=ports.read_disabled_items_cache,
            write_disabled_items_cache=ports.write_disabled_items_cache,
            read_disabled_items_refresh_pending=ports.read_disabled_items_refresh_pending,
            write_disabled_items_refresh_pending=ports.write_disabled_items_refresh_pending,
            map_transition_recovery_grace=self._map_transition.recovery_grace_active,
        )
        self.run_lifecycle = RunLifecycle(
            read_activity_state=lambda context=None: self.player_stats_memory._read_player_stats_runtime_activity_state_safe(context),
            read_game_state=lambda context=None: self.player_stats_memory._read_player_stats_runtime_game_state_safe(context),
            live_run_tracker=lambda: self.live_run_tracker,
        )
        self.vod_capture = VodCapture(
            recorder=lambda: self.vod_recorder,
            read_recording_state=lambda context=None: self.player_stats_memory._read_player_stats_recording_state_safe(context),
            read_run_timer=lambda context=None: self.player_stats_memory._read_player_stats_recording_run_timer_safe(context),
            close_game_data_client=self.player_stats_memory.close_player_stats_game_data_client,
            run_lifecycle=lambda: self.run_lifecycle,
            refresh_now=lambda **kwargs: self.player_stats_refresh.refresh_now(**kwargs),
            player_stats_view=ports.player_stats_view,
            recordings_list_view=ports.recordings_list_view,
            is_live_stats_tab_active=ports.live_stats_tab_active,
            log=ports.log,
            reset_snapshot_buffer=ports.reset_snapshot_buffer,
            read_character_identity=self._read_character_identity,
            active_recording_feed=lambda: self.active_recording_feed,
            recording_generation=self._map_transition.recording_generation,
            abandoned_restart_count=self._map_transition.abandoned_restart_count,
        )
        self.refresh_tasks = RefreshTasks(
            memory=lambda: self.player_stats_memory,
            lifecycle=lambda: self.run_lifecycle,
            view=ports.player_stats_view,
            capture=lambda: self.vod_capture,
            tracker=lambda: self.live_run_tracker,
            vod_recorder=lambda: self.vod_recorder,
            tab_active=ports.live_stats_tab_active,
            twitch_active=ports.twitch_bot_active,
            pinned=ports.snapshot_pinned,
            widget_refresh_active=ports.overlay_widget_refresh_active,
            sync_overlay_state=ports.sync_overlay_state,
            sync_in_game_kps=ports.sync_in_game_kps,
            refresh_session_tracked_items=ports.refresh_session_tracked_items,
            refresh_required=self._player_stats_refresh_required,
            build_progression_service=lambda: coordinator.build_progression_service,
            roll_analytics_service=lambda: coordinator.roll_analytics,
            roll_analytics_collection_active=ports.roll_analytics_collection_active,
            map_transition_active=self._map_transition.active,
        )
        self.refresh_coordinator = build_refresh_coordinator(
            self.refresh_tasks,
            refresh_full_snapshot=lambda **kwargs: self.player_stats_refresh.refresh_now(**kwargs),
        )
        coordinator.refresh_coordinator = self.refresh_coordinator
        self.player_stats_refresh = PlayerStatsRefresh(
            shutdown_requested=ports.shutdown_requested,
            lifecycle_service=lambda: self.run_lifecycle,
            coordinator_tick=self.refresh_coordinator.tick,
            memory_service=lambda: self.player_stats_memory,
            store=lambda: self.snapshot_store,
            live_stats_view=ports.player_stats_view,
            overlay=ports.overlay_view,
            recordings_list=ports.recordings_list_view,
            capture_service=lambda: self.vod_capture,
            live_tracker=lambda: self.live_run_tracker,
            recorder_handle=lambda: self.vod_recorder,
            tab_is_active=ports.live_stats_tab_active,
            snapshot_is_pinned=ports.snapshot_pinned,
            snapshot_buffer=ports.snapshot_buffer,
            select_snapshot=ports.select_snapshot,
            game_data_client=lambda: coordinator.player_stats_game_data_client,
            set_game_data_client=lambda value: setattr(
                coordinator, "player_stats_game_data_client", value
            ),
            active_recording_feed=lambda: self.active_recording_feed,
            map_generation=self._map_transition.generation,
        )
        coordinator.player_stats_memory = self.player_stats_memory
        coordinator.run_lifecycle = self.run_lifecycle
        coordinator.vod_capture = self.vod_capture
        coordinator.refresh_tasks = self.refresh_tasks
        coordinator.player_stats_refresh = self.player_stats_refresh

    @classmethod
    def create(
        cls,
        *,
        ports: AppRuntimePorts,
        tracked_item_rules,
        stale_after_seconds: float,
        overlay_host: str,
        overlay_port: int,
        vod_interval_seconds: float,
    ) -> "AppRuntime":
        """Production composition root; concrete service creation stops here."""

        coordinator = AppCoordinator(
            tracked_item_rules=tracked_item_rules,
            stale_after_seconds=stale_after_seconds,
            overlay_host=overlay_host,
            overlay_port=overlay_port,
            vod_interval_seconds=vod_interval_seconds,
        )
        return cls(coordinator, ports)

    def start(
        self,
        *,
        schedule: Callable[[int, Callable[[], None]], Any],
        is_active: Callable[[], bool],
        interval_ms: Callable[[], int],
    ) -> None:
        if self._started:
            return
        self._started = True
        self.vod_capture.configure_finalization_scheduler(schedule)
        if self.ports.post_to_ui is not None:
            self.player_stats_refresh.use_background_sampler(
                PlayerSampleWorker(map_transition_recovery_grace=self._map_transition.recovery_grace_active),
                self.ports.post_to_ui,
            )
        self.coordinator.start_refresh_loop(
            tick=self._refresh_tick,
            schedule=schedule,
            is_active=is_active,
            interval_ms=interval_ms,
        )

    def _refresh_tick(self):
        try:
            self.player_stats_refresh.tick()
        finally:
            if self.vod_library is not None:
                self.vod_library.ensure_failed_recovery()

    def create_vod_library(
        self,
        *,
        schedule: Callable[[Callable[[], None]], Any],
    ) -> VodLibrary:
        if self.vod_library is None:
            self.vod_library = VodLibrary(
                settings=self.coordinator.recording_settings,
                schedule=schedule,
                active_recording_feed=self.active_recording_feed,
                recovery_store=getattr(self.vod_recorder, "recovery_store", None),
                recording_start_pending=lambda: self.vod_capture.is_starting()
                    or bool(getattr(self.vod_recorder, "is_starting", False)),
            )
        return self.vod_library

    def diagnostics(self) -> tuple[Any, ...]:
        return self.refresh_coordinator.diagnostics()

    def begin_shutdown_io(self, deadline: ShutdownDeadline) -> None:
        if self._shutdown_jobs is not None:
            return
        self._step("refresh_loop", self.coordinator.stop_refresh_loop)
        self._shutdown_jobs = {
            "player_sample": self._step("player_sample", self.player_stats_refresh.stop_sampling),
            "vod_recorder": self._step("vod_recorder", self.vod_capture.begin_stop_for_shutdown),
        }
        self._start_shutdown_checkpoint(self._shutdown_jobs["vod_recorder"], deadline)

    def _start_shutdown_checkpoint(self, job, deadline):
        # Capture custody while there is still time to save, not when the
        # shared shutdown deadline expires. No application or GUI disk I/O.
        if self._shutdown_checkpoint is not None or deadline.expired():
            return
        if job is not None and job.done():
            try:
                job.result()
                return  # Normal primary acknowledgement is already available.
            except Exception:
                pass
        state = self.active_recording_feed.active_state
        if state is None:
            return
        history = getattr(self.vod_recorder, "powerup_history", None)
        if history is not None:
            state = self.active_recording_feed.update_powerups(history) or state
        if not state.snapshots and not (state.powerup_history and state.powerup_history.observations):
            return
        store = getattr(self.vod_recorder, "recovery_store", None)
        if store is None and self.vod_library is not None:
            store = getattr(self.vod_library, "_recovery_store", None)
        # Each retry owns a unique checkpoint file, but every attempt
        # exports this same frozen revision. Never overlap attempts.
        decision = threading.Event()
        disposition = {"primary_confirmed": False, "attempt": 0,
                       "next_retry_ms": 0, "store": store}
        self._launch_shutdown_checkpoint(state, decision, disposition, deadline)

    def _launch_shutdown_checkpoint(self, state, decision, disposition, deadline):
        result = Future()
        store = disposition["store"]
        disposition["attempt"] += 1
        # Bounded backoff (0.5, 1, then 2 seconds). The shutdown clock,
        # not a new per-attempt deadline, determines all future admission.
        delay_ms = min(2000, 500 * (2 ** min(disposition["attempt"] - 1, 2)))
        disposition["next_retry_ms"] = deadline.elapsed_ms() + delay_ms

        def work():
            from infra.vod_storage import save_recovery_copy, delete_vod
            try:
                path = (store.save_shutdown_checkpoint(state.loaded_vod) if store is not None
                        else save_recovery_copy(state.loaded_vod, shutdown_checkpoint=True))
            except Exception as exc:
                result.set_exception(exc)
                return
            result.set_result(path)
            # A process exit before this decision leaves a recoverable copy.
            if decision.wait(deadline.remaining_seconds() + .25) and disposition["primary_confirmed"]:
                try:
                    delete_vod(path)
                except Exception as exc:
                    log_runtime_event("recording.shutdown_checkpoint_cleanup_failed",
                                      error=type(exc).__name__)

        thread = threading.Thread(target=work, name="vod-shutdown-checkpoint", daemon=True)
        self._shutdown_checkpoint = (state, result, decision, disposition, thread)
        try:
            thread.start()
        except Exception as exc:
            result.set_exception(exc)

    def _retry_shutdown_checkpoint(self, deadline):
        item = self._shutdown_checkpoint
        if item is None or deadline.expired():
            return
        state, result, decision, disposition, thread = item
        if (disposition["primary_confirmed"] or not result.done()
                or thread.is_alive() or deadline.elapsed_ms() < disposition["next_retry_ms"]):
            return
        try:
            result.result()
        except Exception:
            # Only a terminal failed attempt is retryable. A still-running
            # disk operation retains ownership even if the GUI would prefer
            # to retry it. Never overwrite a previously published file.
            self._launch_shutdown_checkpoint(state, decision, disposition, deadline)

    def _settle_shutdown_checkpoint(self, *, primary_confirmed=False, deadline=None):
        item = self._shutdown_checkpoint
        if item is None:
            return True
        state, result, decision, disposition, thread = item
        if primary_confirmed:
            disposition["primary_confirmed"] = True
            decision.set()
            return True
        # On timeout/failure preserve the exact frozen revision, even if
        # the primary worker never returns or returns after its deadline.
        decision.set()
        if result.done():
            try:
                result.result()
            except Exception as exc:
                # A failed attempt is not a final decision while the shared
                # budget still permits another attempt. The GUI poll retries.
                if deadline is not None and not deadline.expired():
                    return False
                if not disposition.get("failure_reported"):
                    disposition["failure_reported"] = True
                    log_runtime_event("recording.shutdown_checkpoint_failed", error=type(exc).__name__)
            else:
                self.active_recording_feed.acknowledge_checkpoint(state)
            return True
        if deadline is not None and deadline.expired():
            if "vod-shutdown-checkpoint" not in self._shutdown_timeouts:
                self._shutdown_timeouts.append("vod-shutdown-checkpoint")
            return True
        return False

    def _mark_shutdown_recording_failed(self, message):
        if self.active_recording_feed.active_state is not None:
            self.active_recording_feed.fail_finalize(message)

    def poll_shutdown_io(self, deadline: ShutdownDeadline) -> bool:
        jobs = self._shutdown_jobs
        other_pending = False
        for name in ("player_sample", "vod_recorder"):
            if name not in jobs:
                continue
            job = jobs[name]
            if job is not None and not job.done():
                if not deadline.expired():
                    other_pending = True
                    continue
                self._shutdown_timeouts.append(name)
                if name == "vod_recorder":
                    self._mark_shutdown_recording_failed("Primary recording exceeded shutdown deadline.")
                    self._settle_shutdown_checkpoint(deadline=deadline)
            elif name == "vod_recorder":
                self._finish_recording_shutdown(job, deadline)
            elif job is not None:
                self._step(name, job.result)
            del jobs[name]
        self._retry_shutdown_checkpoint(deadline)
        checkpoint = self._shutdown_checkpoint
        if checkpoint is not None:
            _, _, decision, disposition, _ = checkpoint
            if decision.is_set() and not disposition["primary_confirmed"]:
                other_pending |= not self._settle_shutdown_checkpoint(deadline=deadline)
        self._shutdown_io_finished = not other_pending
        return self._shutdown_io_finished

    def _finish_recording_shutdown(self, job, deadline=None):
        if job is None and (self.vod_recorder.is_recording
                or self.vod_capture.is_finalizing() or self.vod_capture.is_starting()
                or self.active_recording_feed.active_state is not None):
            self._shutdown_timeouts.append("vod_recorder")
            self._mark_shutdown_recording_failed("Primary recording shutdown could not start.")
            self._settle_shutdown_checkpoint(deadline=deadline)
            return
        if job is not None:
            status = self._step("vod_recorder.write", job.result)
            published = self._step("vod_recorder", lambda: self.vod_capture.stop_recording(
                refresh_live_stats=False,
                finalize_snapshot=False,
                refresh_library=False,
                completed_stop=job,
            ))
            if status in {"kept", "deleted_empty", "deleted_short"} and published is True:
                self._settle_shutdown_checkpoint(primary_confirmed=True)
            else:
                self._mark_shutdown_recording_failed("Primary finalization was not confirmed.")
                self._settle_shutdown_checkpoint(deadline=deadline)
        self._step("vod_recorder.close", self.vod_recorder.close)

    def _wait_shutdown_job(self, name, job, deadline):
        if job is None:
            return True
        done, _ = wait((job,), timeout=deadline.remaining_seconds())
        if done:
            return True
        self._shutdown_timeouts.append(name)
        return False

    def shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        if self._shutdown_report is not None:
            return self._shutdown_report
        # A direct/system close must give the active recording the same
        # early checkpoint opportunity as the asynchronous window-close path.
        if self._shutdown_jobs is None and hasattr(self.vod_recorder, "begin_stop") and (
                self.vod_recorder.is_recording or self.vod_capture.is_starting()
                or self.vod_capture.is_finalizing()):
            self.begin_shutdown_io(deadline)
        # A system quit can leave the polling loop before the close job finishes.
        # The normal window-close path reaches this point with every job settled.
        if self._shutdown_jobs is not None and not self._shutdown_io_finished:
            while not self.poll_shutdown_io(deadline):
                pending = [job for job in self._shutdown_jobs.values() if job is not None and not job.done()]
                if self._shutdown_checkpoint is not None:
                    result = self._shutdown_checkpoint[1]
                    if not result.done():
                        pending.append(result)
                # A retry can be waiting for its backoff even though no
                # Future is pending. Avoid a busy loop in direct shutdown.
                interval = min(.05, deadline.remaining_seconds())
                if pending:
                    wait(pending, timeout=interval, return_when=FIRST_COMPLETED)
                else:
                    time.sleep(interval)
        timed_out: list[str] = []
        self._step("hotkeys", self.ports.stop_hotkeys)
        if self._shutdown_jobs is None:
            self._step("refresh_loop", self.coordinator.stop_refresh_loop)
            sampling = self._step("player_sample", self.player_stats_refresh.stop_sampling)
            if sampling is not None and self._wait_shutdown_job("player_sample", sampling, deadline):
                self._step("player_sample", sampling.result)
        overlay_result = self._step(
            "in_game_overlay", lambda: self._with_deadline(self.ports.stop_in_game_overlay, deadline)
        )
        timed_out.extend(f"in_game_overlay.{name}" for name in self._pending(overlay_result))
        if self._shutdown_jobs is None:
            if ((self.vod_recorder.is_recording or self.vod_capture.is_finalizing() or self.vod_capture.is_starting())
                    and hasattr(self.vod_recorder, "begin_stop")):
                job = self._step("vod_recorder", self.vod_capture.begin_stop_for_shutdown)
                if self._wait_shutdown_job("vod_recorder", job, deadline):
                    self._finish_recording_shutdown(job, deadline)
                else:
                    self._mark_shutdown_recording_failed("Primary recording exceeded shutdown deadline.")
                    self._settle_shutdown_checkpoint(deadline=deadline)
            elif self.vod_recorder.is_recording:
                self._step("vod_recorder", lambda: self.vod_capture.stop_recording(
                    refresh_live_stats=False, refresh_library=False,
                ))
            else:
                self._step("vod_recorder", self.vod_recorder.close)
        if self.vod_library is not None:
            library_result = self._step(
                "vod_library", lambda: self.vod_library.shutdown(deadline)
            )
            timed_out.extend(
                f"vod_library.{name}" for name in self._pending(library_result)
            )
        unrecovered = self.active_recording_feed.failed_states()
        if unrecovered:
            self._shutdown_errors.append(("vod_recovery",
                f"{len(unrecovered)} recording(s) could not be recovered to disk."))
        server_result = self._step(
            "overlay_server",
            lambda: self._with_deadline(self.ports.close_overlay_server, deadline),
        )
        if server_result is False:
            timed_out.append("overlay_server")
        scanner_result = self._step(
            "scanner", lambda: self._with_deadline(self.ports.stop_scanner, deadline)
        )
        if scanner_result is False:
            timed_out.append("scanner")
        if self.ports.begin_native_hook_shutdown is not None:
            hook = self._step("native_hook", self.ports.begin_native_hook_shutdown)
            if hook is not None and self._wait_shutdown_job("native_hook", hook, deadline):
                self._step("native_hook", hook.result)
        twitch_result = self._step(
            "twitch", lambda: self._with_deadline(self.ports.stop_twitch, deadline)
        )
        timed_out.extend(f"twitch.{name}" for name in self._pending(twitch_result))
        background_result = self._step(
            "background_threads",
            lambda: self._with_deadline(self.ports.wait_background_threads, deadline),
        )
        timed_out.extend(f"background.{name}" for name in self._pending(background_result))
        coordinator_errors = self._step("coordinator", self.coordinator.shutdown)
        if isinstance(coordinator_errors, (tuple, list)):
            self._shutdown_errors.extend(
                (f"coordinator.{name}", str(detail))
                for name, detail in coordinator_errors
            )
        self._shutdown_report = ShutdownReport(
            errors=tuple(self._shutdown_errors),
            timed_out_resources=tuple(dict.fromkeys(timed_out + self._shutdown_timeouts)),
            elapsed_ms=deadline.elapsed_ms(),
        )
        return self._shutdown_report

    def _player_stats_refresh_required(self) -> bool:
        return not self.run_lifecycle.completed_run and (
            self.ports.live_stats_tab_active()
            or self.vod_recorder.is_recording
            or self.vod_capture.is_recording_armed()
            or bool(getattr(config, "AUTO_START_RECORDING", False))
            or self.ports.merchant_analytics_collection_active()
            or self.ports.roll_analytics_collection_active()
            or any(
                self.ports.overlay_widget_refresh_active(widget_id)
                for widget_id in (
                    "stage_summary",
                    "tracked_items",
                    "stats",
                    "banishes",
                    "build_progression",
                )
            )
            or in_game_overlay_requires_player_stats_refresh()
            or self.ports.twitch_bot_active()
        )

    def _read_character_identity(self) -> tuple[int, str] | None:
        try:
            client = self.player_stats_memory._get_player_stats_client()
            owner_stats = client.resolve_owner_stats()
            reader = getattr(client, "get_character_identity", None)
            if callable(reader):
                character_id, character_name = reader(owner_stats)
            else:
                reading = client.get_character_passive_reading(owner_stats)
                character_id, character_name = reading.character_id, reading.character_name
            if int(character_id) >= 0 and str(character_name).strip():
                return int(character_id), str(character_name).strip()
        except Exception:
            pass
        reader = getattr(self.live_run_tracker, "character_passive_snapshot", None)
        snapshot = reader() if callable(reader) else None
        if snapshot is not None and int(getattr(snapshot, "character_id", -1)) >= 0:
            name = str(getattr(snapshot, "character_name", "") or "").strip()
            if name:
                return int(snapshot.character_id), name
        return None

    def _step(self, name: str, callback: Callable[[], Any]) -> Any:
        try:
            return callback()
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            self._shutdown_errors.append((name, detail))
            log_runtime_event("application.shutdown.step_failed", step=name, error=detail)
            return None

    @staticmethod
    def _with_deadline(callback: Callable[..., Any], deadline: ShutdownDeadline) -> Any:
        try:
            parameters = tuple(inspect.signature(callback).parameters.values())
        except (TypeError, ValueError):
            return callback(deadline)
        return callback() if not parameters else callback(deadline)

    @staticmethod
    def _pending(result: Any) -> tuple[str, ...]:
        if result is False:
            return ("timeout",)
        if isinstance(result, (tuple, list, set)):
            return tuple(str(name) for name in result if name)
        return ()
