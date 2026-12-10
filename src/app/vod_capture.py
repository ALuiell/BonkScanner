"""VOD capture lifecycle -- arming, auto-start, start, stop, and the periodic
run-state sync that decides when a recording must end on its own.

This is the other half of the line ``app/vod_library.py`` draws: the library
module manages recordings the user already has (load, rename, delete,
reindex); this module decides when one begins and ends. Split out of
``PlayerStatsMixin`` in step 14c, and converted from ``VodCaptureMixin`` into
an ordinary constructed service in step 20.

**The last edge of the step-20 fork closes here.** The fork decision was
"(c) for the state, (b) for the one edge that is genuinely a command".
``4f3d9ae`` executed the (c) half by extracting ``RunLifecycle``, which removed
two of the three VodCapture->Refresh edges by construction. The third,
``refresh_live_player_stats_now``, is one semantic operation -- *repaint now* --
and it arrives here as the ``refresh_now`` constructor argument. Refresh
implements it; Refresh->VodCapture stays a direct dependency; the cycle is gone.

``refresh_now`` is a plain callable rather than a one-method ``Protocol``
class. That follows ``RunLifecycle``, three commits old, whose two memory reads
are plain callables for the same reason: a Protocol with a single operation and
a single implementer, injected as a lambda that would not structurally satisfy
it anyway, is ceremony that names nothing the type of the argument does not.

**Every dependency is a callable, and that is not decoration.** A mixin method
reads ``self`` late, on each call; a constructor argument reads it once. Step 20
was bitten by exactly this twice in one commit -- ``clock=time.monotonic`` as a
*default argument* bound the function at import, and capturing the owner's
*bound methods* required both memory readers to exist the moment the service was
first touched. So the recorder, the lifecycle, the two view ports, the log and
the memory reads all arrive as zero-argument callables that re-resolve per call,
which is what ``self.<name>`` did. ``clock`` defaults to ``None`` and becomes
``lambda: time.monotonic()``, so the module-global ``time`` lookup still happens
at call time and ``mock.patch("app.vod_capture.time.monotonic")`` still bites.

**What this service does *not* own: the snapshot buffer.** ``vod_snapshots``,
``selected_snapshot_index`` and ``snapshot_pinned`` stay app state, as
``gui_app.py`` has recorded since step 19 and the roadmap re-confirmed for
``player_stats_selected_snapshot_index`` at ``4b0ed07``. Their readers are the
Live Stats tab and ``gui_layout``, not this module, and the tab *writes* two of
them back through a selection callback -- so moving them in here would put a UI
write into a service whose other nine fields are private recording lifecycle.
All three of this module's writes to them were the same semantic act ("a new
recording file begins, discard the previous one's buffer and selection"), so
they collapse into the single injected ``reset_snapshot_buffer`` command. That
collapse is also what empties the ``--clusters`` unowned-state row: this module
stops *writing* ``player_stats_selected_snapshot_index`` and starts *asking*.

``sync_run_state`` is what auto-stops a dead recording, which is why its refresh
task is unconditionally required rather than gated on consumer demand -- see
``app/refresh_tasks.py``.

**Pause is an active run, and the asymmetry here is deliberate.** Core tracking
continues while ``PAUSED_IN_GAME`` but capture does not: ``can_capture_recording``
requires ``IN_GAME`` strictly, and a paused recording reports status
``"paused"`` and writes nothing. Do not 'fix' this into symmetry.

This module renders through ``PlayerStatsView`` and ``RecordingsListView``
(``app/player_stats_view.py``), never through a widget.
``sync_run_state`` used to write the ``player_stats_status_label`` widget
directly -- a Qt write from the app layer, against a label owned by
``ui/tabs/player_stats/live_stats.py`` -- and that is now
``view.set_recording_status_text(...)``, implemented by the mixin that builds
the label.
"""
from __future__ import annotations


import time
from typing import Any, Callable

from app import config
from core.game_state import RuntimeGameMode
from core.run_summary import PLAYER_STATS_RUN_TIMER_RESET_TOLERANCE_SECONDS

# Moved here from gui_styles.py in step 17a; this module is its only consumer.
PLAYER_STATS_RECORDING_SEED_GRACE_SECONDS = 20


def _stage_index_signals_new_run(
    previous_index: int | None,
    current_index: int | None,
    previous_run_time_seconds: float | None,
    current_run_time_seconds: float | None,
) -> bool | None:
    """Decide "same run" vs. "new run" from stage_index direction.

    stage_index is a MapController static-field ordinal that survives the
    loading screen, unlike the run timer this replaced (step 8b): a failed
    timer read used to be treated as "different run" and split a recording
    on an ordinary map transition.

    Returns True to split, False to continue the current recording, or
    None when the index could not be read this tick -- the caller must not
    decide from that, only wait for the next sample.

    A module-level function rather than the ``staticmethod`` it was: it reads
    nothing off the service, and a free function has no class to be orphaned
    from -- the failure mode ``test_componentization_inventory`` ratchets, and
    the one that stranded the Chaos Tome panel for two commits at 14b.
    """
    if current_index is None:
        return None
    if previous_index is None:
        # No baseline yet (the index was unreadable when this recording
        # started). Adopt it without splitting; there is nothing to compare.
        return False
    if current_index > previous_index:
        return False  # map transition within the same run (e.g. 1 -> 2 -> 3)
    if current_index < previous_index:
        return True  # index reset -- a new run started
    # Unchanged. Live-verified (Graveyard, and the virtual stage-4 boss
    # room): this game never changes stage_ptr or seed without stage_index
    # also moving, except when a new run starts at the same index a
    # finished run held (typically 0). The run timer resetting confirms
    # that case. Missing timer data must not manufacture a split -- that is
    # exactly the failure this guard replaces -- so treat it as "continue".
    if current_run_time_seconds is None or previous_run_time_seconds is None:
        return False
    return (
        current_run_time_seconds + PLAYER_STATS_RUN_TIMER_RESET_TOLERANCE_SECONDS
        < previous_run_time_seconds
    )


def _looks_like_active_run_for_auto_recording(
    *,
    stats,
    run_timer_seconds: float | None,
    player_level: int | None,
    map_seed: int | None,
    stage_ptr: int,
) -> bool:
    if run_timer_seconds is None or float(run_timer_seconds) <= 0:
        return False
    if map_seed is not None:
        return True
    if int(stage_ptr or 0) > 0:
        return True
    if player_level is not None and int(player_level) > 0:
        return True
    return bool(stats)


class VodCapture:
    """The recording lifecycle, constructible without Qt or ``MegabonkApp``.

    The nine fields below were nine names on the shared ``self``, initialised in
    ``MegabonkApp.__init__``. They keep their old spellings deliberately: the
    differential trace and the mutation harness both anchor on them, and
    renaming state that is not moving between owners would cost a re-proof for
    no gain. The *methods* did lose their ``_player_stats_`` prefixes, because
    three of them are called from outside this module and a service named
    ``VodCapture`` with a private-looking ``_is_player_stats_recording_armed``
    is the half-converted shape this step exists to remove.

    ``player_stats_recording_stage_index`` is the one field that was **not**
    initialised in ``MegabonkApp.__init__`` -- it was only ever assigned by
    start/stop, and every read of it sits behind ``is_recording``, so the
    uninitialised path was unreachable. It is initialised to ``None`` here,
    which is what start and stop already set it to. That is a deliberate,
    tiny widening: on the old shape an unreachable read would have fallen
    through ``MegabonkApp.__getattr__`` to the window and raised.
    """

    def __init__(
        self,
        *,
        recorder: Callable[[], Any],
        read_recording_state: Callable[[], Any],
        read_run_timer: Callable[[], float | None],
        close_game_data_client: Callable[[], None],
        run_lifecycle: Callable[[], Any],
        refresh_now: Callable[..., Any],
        player_stats_view: Callable[[], Any],
        recordings_list_view: Callable[[], Any],
        is_live_stats_tab_active: Callable[[], bool],
        log: Callable[..., None],
        reset_snapshot_buffer: Callable[[], None],
        read_character_identity: Callable[[], tuple[int, str] | None] | None = None,
        active_recording_feed: Callable[[], Any] | None = None,
        clock: Callable[[], float] | None = None,
        recording_generation: Callable[[], int | None] = lambda: 0,
        abandoned_restart_count: Callable[[], int] = lambda: 0,
    ) -> None:
        self._recorder = recorder
        self._read_recording_state = read_recording_state
        self._read_run_timer = read_run_timer
        self._close_game_data_client = close_game_data_client
        self._run_lifecycle = run_lifecycle
        self._refresh_now = refresh_now
        self._player_stats_view = player_stats_view
        self._recordings_list_view = recordings_list_view
        self._is_live_stats_tab_active = is_live_stats_tab_active
        self._log = log
        self._reset_snapshot_buffer = reset_snapshot_buffer
        self._read_character_identity = read_character_identity or (lambda: None)
        self._active_recording_feed = active_recording_feed or (lambda: None)
        self._recording_generation = recording_generation
        self._recorded_generation = recording_generation()
        self._abandoned_restart_count = abandoned_restart_count
        self._recorded_abandoned_restarts = abandoned_restart_count()
        # Not `clock=time.monotonic` in the signature: a default argument binds
        # the function at import, where the code this replaces looked `time` up
        # on the module every call. Step 20 shipped that bug once already.
        self._clock = clock if clock is not None else (lambda: time.monotonic())

        self.player_stats_recording_armed = False
        self.player_stats_recording_waiting_mode = None
        self.player_stats_auto_recording_suppressed = False
        self.player_stats_recording_seed = None
        self.player_stats_recording_stage_ptr = 0
        self.player_stats_recording_stage_index = None
        self.player_stats_recording_seed_missing_since = None
        self.player_stats_recording_run_time_seconds = None
        self.player_stats_auto_start_detection_streak = 0
        self._finalization_scheduler = None
        self._manual_stop_job = None
        self._manual_stop_started_at = None
        self._manual_stop_warned = False
        self._manual_stop_transferred = False
        self._stop_options = None
        self._resume_after_split = False
        self._recovery_block_reported = False
        self._last_recovery_warning = None
        self._start_job = None
        self._start_context = None
        self._start_retry_at = 0.0
        self._start_wait_since = None
        self._start_warned = False

    # -- read-only views the UI needs -------------------------------------

    @property
    def recording_waiting_mode(self):
        """What the Live Stats tab shows while a recording is armed but idle.

        ``gui_layout`` read this off the shared ``self`` behind a ``getattr``
        default. The service always has the field, so the default is gone --
        which is the point: a missing value is now a loud ``AttributeError``
        rather than a silent "not waiting".
        """
        return self.player_stats_recording_waiting_mode

    def is_recording_armed(self) -> bool:
        auto_recording_enabled = bool(getattr(config, "AUTO_START_RECORDING", False))
        return bool(self.player_stats_recording_armed or self._resume_after_split) or bool(
            auto_recording_enabled and not self.player_stats_auto_recording_suppressed
        )

    def clear_auto_recording_suppression(self) -> None:
        """Settings just turned ``AUTO_START_RECORDING`` back on.

        ``gui_dialogs.py`` did this by assigning the flag on the app behind
        ``hasattr(self.master, "player_stats_auto_recording_suppressed")``.
        That site is in no step-20 inventory -- not the brief's, not
        ``--clusters`` (which scans only the five app modules), not
        ``test_view_ports`` (which scans only ``app/``). It is the step-19
        blind spot exactly: after this conversion the ``hasattr`` would have
        gone **quietly false**, and re-enabling auto-start in Settings would
        have silently failed to clear a suppression left by a manual stop --
        no exception, no failing test, no trace difference. The user-visible
        symptom would have been "auto-record is on and does nothing until I
        restart".
        """
        self.player_stats_auto_recording_suppressed = False

    # -- the recording lifecycle ------------------------------------------

    def observe_powerups(self, snapshot, run_id=None) -> None:
        from core.powerup_history import observation_from_snapshot

        recorder = self._recorder()
        if not recorder.is_recording or not callable(getattr(recorder, "observe_powerups", None)):
            return
        captured_at = getattr(getattr(snapshot, "timing_health", None), "captured_at", None)
        observation = observation_from_snapshot(
            snapshot, run_id, captured_at=captured_at or self._clock())
        try:
            recorder.observe_powerups(observation)
        except OSError as exc:
            self._log(f"Could not write power-up history: {exc}", tag="error")
        finally:
            feed = self._active_recording_feed()
            if feed is not None:
                feed.update_powerups(recorder.powerup_history)

    def configure_finalization_scheduler(self, schedule) -> None:
        self._finalization_scheduler = schedule

    def is_finalizing(self) -> bool:
        return self._manual_stop_job is not None

    def is_starting(self) -> bool:
        return self._start_job is not None

    def _poll_start(self, *, schedule_next=True, expected_job=None):
        job = self._start_job
        if job is None or (expected_job is not None and expected_job is not job):
            return
        if not job.done():
            if not self._start_warned and self._clock() - self._start_wait_since >= 15.0:
                self._start_warned = True
                self._log("Recording startup is still waiting for disk I/O.", tag="warning")
            if schedule_next:
                try:
                    self._finalization_scheduler(50, lambda job=job: self._poll_start(expected_job=job))
                except Exception:
                    # The unconditional lifecycle tick is the fallback.
                    pass
            return
        context = self._start_context
        self._start_job = self._start_context = None
        recorder = self._recorder()
        try:
            path = recorder.finish_start(job)
        except Exception as exc:
            self._start_retry_at = self._clock() + 30.0
            message = f"Could not start recording: {exc}"
            self._log(message, tag="error")
            self._player_stats_view().set_recording_status_text(message)
            self._player_stats_view().refresh_player_stats_timeline_ui()
            return
        seed, stage_ptr, stage_index, run_time, generation, abandoned = context
        try:
            state = self._run_lifecycle().state_for_refresh()
            still_current = (self._recording_generation() == generation
                             and self._abandoned_restart_count() == abandoned
                             and state.mode in (RuntimeGameMode.IN_GAME, RuntimeGameMode.PAUSED_IN_GAME))
            if still_current:
                current = self._read_recording_state()
                timer = self._read_run_timer()
                # An unacknowledged header contains no observations. When
                # identity is uncertain, close that empty file and re-arm.
                if seed is not None and (current is None or current.map_seed != seed):
                    still_current = False
                if stage_ptr and (current is None or current.current_stage_ptr != stage_ptr):
                    still_current = False
                if run_time is not None and (timer is None or
                        timer + PLAYER_STATS_RUN_TIMER_RESET_TOLERANCE_SECONDS < run_time):
                    still_current = False
                still_current = (still_current and self._recording_generation() == generation
                                 and self._abandoned_restart_count() == abandoned)
        except Exception:
            still_current = False
        if not still_current:
            # No sample may enter a file that started after its run disappeared.
            self._resume_after_split = True
            self.stop_recording(refresh_live_stats=False, finalize_snapshot=False,
                                log_message="Recording start expired before activation.")
            return
        try:
            self._publish_started(seed, stage_ptr, stage_index, run_time, generation, abandoned)
        except Exception as exc:
            self._log(f"Could not publish recording start: {exc}", tag="error")
            self._start_retry_at = self._clock() + 30.0
            self.stop_recording(refresh_live_stats=False, finalize_snapshot=False)
            return
        self._log(f"[*] Player stats recording started: {path.name}", tag="success")
        self._player_stats_view().refresh_player_stats_timeline_ui()
        self._refresh_now()
        self._recordings_list_view()._refresh_vods_list_if_visible()

    def _begin_finalization(self, options):
        try:
            job = self._recorder().begin_stop()
        except Exception as exc:
            self._log(f"Could not begin recording finalization: {exc}", tag="error")
            self._player_stats_view().set_recording_status_text(str(exc))
            return False
        self._start_job = self._start_context = None
        self._manual_stop_job = job
        self._stop_options = options
        self._manual_stop_started_at = self._clock()
        self._manual_stop_warned = False
        self._manual_stop_transferred = False
        self._player_stats_view().refresh_player_stats_timeline_ui()
        self._poll_interactive_stop()
        return True

    def _recovery_allows_start(self):
        feed = self._active_recording_feed()
        if feed is None or not feed.failed_states():
            self._recovery_block_reported = False
            return True
        # Never accumulate successive unsaved runs. The existing failed
        # history remains available until its verified recovery succeeds.
        if not self._recovery_block_reported:
            message = "Recording paused: recover the unsaved recording before starting another."
            self._log(message, tag="warning")
            self._player_stats_view().set_recording_status_text(message)
            self._recovery_block_reported = True
            self._recordings_list_view()._refresh_vods_list_if_visible()
        return False

    def _poll_interactive_stop(self, *, schedule_next=True, expected_job=None):
        job = self._manual_stop_job
        if job is None or self._manual_stop_transferred or (expected_job is not None and expected_job is not job):
            return
        if job.done():
            options, self._stop_options = self._stop_options or {}, None
            self.stop_recording(finalize_snapshot=False, completed_stop=job, **options)
            self._player_stats_view().refresh_player_stats_timeline_ui()
            return
        if not self._manual_stop_warned and self._clock() - self._manual_stop_started_at >= 15.0:
            self._manual_stop_warned = True
            self._log("Recording finalization is still waiting for disk I/O.", tag="warning")
        if schedule_next:
            try:
                self._finalization_scheduler(50, lambda job=job: self._poll_interactive_stop(expected_job=job))
            except Exception as exc:
                # The regular lifecycle tick remains a completion fallback.
                self._log(f"Could not schedule recording finalization: {exc}", tag="warning")

    def toggle_recording(self):
        if self.is_finalizing():
            return
        if self.is_starting():
            self.player_stats_recording_armed = False
            self._resume_after_split = False
            self.player_stats_auto_recording_suppressed = bool(getattr(config, "AUTO_START_RECORDING", False))
            # Cancellation transfers the same disk owner into finalization;
            # the outstanding start is never published to the live feed.
            if self._begin_finalization(dict(log_message="Recording start cancelled.",
                    refresh_live_stats=False, refresh_library=True)):
                self._start_job = self._start_context = None
            return
        recorder = self._recorder()
        if recorder.is_recording or self.is_recording_armed():
            self.player_stats_recording_armed = False
            self._resume_after_split = False
            self.player_stats_recording_waiting_mode = None
            if bool(getattr(config, "AUTO_START_RECORDING", False)):
                self.player_stats_auto_recording_suppressed = True
            self.stop_recording(log_message="[*] Player stats recording stopped.")
        else:
            self.player_stats_recording_armed = True
            self.player_stats_auto_recording_suppressed = False
            runtime_state = self._run_lifecycle().state_or_unknown()
            generation = self._recording_generation()
            if runtime_state.mode is RuntimeGameMode.IN_GAME and generation is not None:
                state = self._read_recording_state()
                seed = state.map_seed if state is not None else None
                stage_ptr = state.current_stage_ptr if state is not None else 0
                stage_index = state.stage_index if state is not None else None
                run_time_seconds = self._read_run_timer()
                if self._recording_generation() != generation:
                    self._player_stats_view().refresh_player_stats_timeline_ui()
                    return
                try:
                    vod_path = self.start_recording(
                        seed=seed,
                        stage_ptr=stage_ptr,
                        stage_index=stage_index,
                        run_time_seconds=run_time_seconds,
                    )
                except Exception as exc:
                    # This is a Qt button callback. A read-only directory, full
                    # disk, or failed metadata flush must become visible state,
                    # not an exception escaping the signal into Qt.
                    self.player_stats_recording_armed = False
                    self.player_stats_recording_waiting_mode = None
                    self._log(
                        f"Could not start player stats recording: {exc}",
                        tag="error",
                    )
                    self._player_stats_view().set_recording_status_text(
                        f"Could not start recording: {exc}"
                    )
                    self._player_stats_view().refresh_player_stats_timeline_ui()
                    return
                if vod_path is None:
                    return
                self._log(f"[*] Player stats recording started: {vod_path.name}", tag="success")
            else:
                self.player_stats_recording_waiting_mode = runtime_state.mode.value
                self._log(
                    "[*] Player stats recording armed; waiting for an active run.",
                    tag="success",
                )
            self._refresh_now(
                waiting_status_text="Recording stats; waiting for game/player stats...",
                unavailable_status_prefix="Recording stats; player stats unavailable",
            )
            self._recordings_list_view()._refresh_vods_list_if_visible()

        self._player_stats_view().refresh_player_stats_timeline_ui()

    def start_recording(
        self,
        *,
        seed: int | None = None,
        stage_ptr: int = 0,
        stage_index: int | None = None,
        run_time_seconds: float | None = None,
    ):
        if self.is_finalizing() or self.is_starting():
            raise RuntimeError("Wait for the previous recording operation to finish.")
        if not self._recovery_allows_start():
            raise RuntimeError("An unsaved recording is awaiting recovery.")
        generation = self._recording_generation()
        abandoned_restarts = self._abandoned_restart_count()
        identity = None
        try:
            identity = self._read_character_identity()
        except Exception:
            identity = None
        recorder = self._recorder()
        options = {"seed": seed}
        if identity is not None:
            options.update(character_id=identity[0], character_name=identity[1])
        if self._finalization_scheduler is not None and callable(getattr(recorder, "begin_start", None)):
            self._start_context = (seed, stage_ptr, stage_index, run_time_seconds, generation, abandoned_restarts)
            self._start_job = recorder.begin_start(**options)
            self._start_wait_since = self._clock()
            self._start_warned = False
            self._player_stats_view().refresh_player_stats_timeline_ui()
            self._poll_start()
            return None
        vod_path = recorder.start(**options)
        self._publish_started(seed, stage_ptr, stage_index, run_time_seconds, generation, abandoned_restarts)
        return vod_path

    def _publish_started(self, seed, stage_ptr, stage_index, run_time_seconds, generation, abandoned_restarts):
        self._last_recovery_warning = None
        self._reset_snapshot_buffer()
        feed = self._active_recording_feed()
        if feed is not None:
            feed.start(self._recorder().current_metadata())
        self.player_stats_recording_seed = seed
        self._recorded_generation = generation
        self._recorded_abandoned_restarts = abandoned_restarts
        self.player_stats_recording_stage_ptr = stage_ptr
        self.player_stats_recording_stage_index = stage_index
        self.player_stats_recording_seed_missing_since = None
        self.player_stats_recording_run_time_seconds = run_time_seconds
        self.player_stats_recording_waiting_mode = None
        self._resume_after_split = False
        self.player_stats_auto_recording_suppressed = False
        self.player_stats_auto_start_detection_streak = 0
        self._start_retry_at = 0.0

    def recording_is_on_current_map(self) -> bool:
        generation = self._recording_generation()
        return (
            generation is not None
            and generation == self._recorded_generation
            and self._abandoned_restart_count() == self._recorded_abandoned_restarts
        )

    def begin_stop_for_shutdown(self):
        if self._start_job is not None:
            job = self._recorder().begin_stop_after_start()
            self._start_job = self._start_context = None
            self._resume_after_split = False
            return job
        if self._manual_stop_job is not None:
            self._manual_stop_transferred = True
            self._resume_after_split = False
            self._stop_options = None
            return self._manual_stop_job
        recorder = self._recorder()
        if not recorder.is_recording:
            return None
        try:
            self._refresh_now(finalize_recording_capture=True)
        except Exception:
            pass
        return recorder.begin_stop()

    def stop_recording(
        self,
        *,
        log_message: str | None = None,
        log_tag: str | None = None,
        refresh_live_stats: bool = True,
        finalize_snapshot: bool = True,
        refresh_library: bool = True,
        completed_stop=None,
        waiting_mode=None,
    ) -> bool:
        recorder = self._recorder()
        if completed_stop is None and self.is_finalizing():
            return False
        if finalize_snapshot and recorder.is_recording:
            try:
                self._refresh_now(finalize_recording_capture=True)
            except Exception:
                # Stopping must remain reliable even if the process disappears
                # before the last best-effort memory snapshot can be built.
                pass
        if (completed_stop is None and recorder.is_recording
                and self._finalization_scheduler is not None
                and callable(getattr(recorder, "begin_stop", None))):
            self._begin_finalization(dict(log_message=log_message, log_tag=log_tag,
                                          refresh_live_stats=refresh_live_stats,
                                          refresh_library=refresh_library,
                                          waiting_mode=waiting_mode))
            return False
        stop_error = None
        stop_status = None
        try:
            if completed_stop is None:
                stop_status = recorder.stop()
            elif callable(getattr(recorder, "finish_stop", None)):
                stop_status = recorder.finish_stop(completed_stop)
            else:
                stop_status = completed_stop.result()
        except Exception as exc:
            stop_error = exc
            try:
                recorder.is_recording = False
            except Exception:
                pass
        finally:
            if completed_stop is self._manual_stop_job:
                self._manual_stop_job = None
            # Recorder.stop() can fail while flushing a summary or closing a
            # full/removed file. The logical recording still has to end, or
            # every later refresh keeps treating a broken writer as active.
            feed = self._active_recording_feed()
            if feed is not None and feed.active_state is not None:
                try:
                    history = getattr(recorder, "powerup_history", None)
                    if history is not None:
                        feed.update_powerups(history)
                    if stop_error is not None:
                        feed.fail_finalize(stop_error)
                    elif stop_status in {"deleted_empty", "deleted_short"}:
                        feed.discard(stop_status)
                    else:
                        feed.finalize(recorder.current_metadata())
                except Exception as exc:
                    self._log(
                        f"Could not publish finalized recording state: {exc}",
                        tag="warning",
                    )
            self._reset_snapshot_buffer()
            self.player_stats_recording_seed = None
            self.player_stats_recording_stage_ptr = 0
            self.player_stats_recording_stage_index = None
            self.player_stats_recording_seed_missing_since = None
            self.player_stats_recording_run_time_seconds = None
            self.player_stats_recording_waiting_mode = waiting_mode
            self.player_stats_auto_start_detection_streak = 0
            self._close_game_data_client()
        if stop_error is not None:
            self._log(
                f"Could not finalize player stats recording: {stop_error}",
                tag="error",
            )
        elif log_message:
            self._log(log_message, tag=log_tag)
        if refresh_live_stats:
            self._refresh_now()
            if stop_error is not None:
                self._player_stats_view().set_recording_status_text(
                    f"Recording stopped, but the file could not be finalized: {stop_error}"
                )
        if refresh_library:
            self._recordings_list_view()._refresh_vods_list_if_visible()
        return stop_error is None

    def sync_run_state(self, context=None) -> str | None:
        """``context`` is the current ``RefreshTickContext`` when this runs from
        the ``recording_lifecycle`` task, and ``None`` off-tick.

        It reaches the injected `_read_run_timer` reader, which is called from
        three places: `toggle_recording` (:262, a user action and therefore
        genuinely off-tick, so it keeps passing nothing), and the two
        auto-start paths below, both of which are only ever reached from this
        method and so carry the pass down (section 12.8, 28c commit 2).
        """
        if self.is_starting():
            self._poll_start(schedule_next=False)
            return None
        if self.is_finalizing():
            self._poll_interactive_stop(schedule_next=False)
            return None
        recorder = self._recorder()
        if recorder.is_recording:
            warning = getattr(recorder, "recovery_warning", None)
            if isinstance(warning, str) and warning and warning != self._last_recovery_warning:
                self._last_recovery_warning = warning
                self._log(f"Recording backup degraded: {warning}", tag="warning")
        if recorder.is_recording and getattr(recorder, "write_failed", False) is True:
            self.stop_recording(log_message="Recording writer failed.",
                                refresh_live_stats=False, finalize_snapshot=False)
            self._player_stats_view().refresh_player_stats_timeline_ui()
            return "stopped"
        # Reuses the lifecycle state the 500 ms driver already refreshes once a
        # second, rather than issuing its own uncached get_runtime_game_state().
        # At this task's old 10 s cadence that extra heavy read was affordable;
        # at 1 s it would be ten times a second, for a mode the cheaper cached
        # reader computes identically (verified exhaustively -- the extra
        # `and not is_game_over` in get_runtime_game_state is unreachable).
        # Only `.mode` is used here, which is all the cached state carries.
        lifecycle = self._run_lifecycle()
        runtime_state = lifecycle.state_for_refresh(context)
        recorder = self._recorder()
        generation = self._recording_generation()
        if runtime_state.mode is RuntimeGameMode.GAME_OVER:
            lifecycle.set_completed(True)
            # Unguarded, unlike `RunLifecycle.refresh()`, which marks only on
            # the transition. Inherited verbatim: making the two symmetric is a
            # behaviour change and this commit is not one.
            lifecycle.mark_completed_on_tracker()
        if recorder.is_recording and self._abandoned_restart_count() != self._recorded_abandoned_restarts:
            # A reset was sent, but the scanner stopped waiting for its result.
            # End the existing file without appending a snapshot of an unknown map.
            self.stop_recording(
                log_message="[*] Player stats recording stopped: restart outcome was not confirmed.",
                log_tag="warning",
                refresh_live_stats=False,
                finalize_snapshot=False,
            )
            self._player_stats_view().refresh_player_stats_timeline_ui()
            return "stopped"
        if runtime_state.mode is RuntimeGameMode.IN_GAME:
            lifecycle.set_completed(False)
            was_paused = self.player_stats_recording_waiting_mode == RuntimeGameMode.PAUSED_IN_GAME.value
            self.player_stats_recording_waiting_mode = None
            if was_paused and recorder.is_recording:
                self._player_stats_view().refresh_player_stats_timeline_ui()
                if self._is_live_stats_tab_active():
                    self._player_stats_view().set_recording_status_text("Live player stats (recording)")
            if generation is not None and self.is_recording_armed() and not recorder.is_recording:
                if self._clock() < self._start_retry_at or not self._recovery_allows_start():
                    return None
                current_state = self._read_recording_state(context)
                current_seed = current_state.map_seed if current_state is not None else None
                current_stage_ptr = (
                    current_state.current_stage_ptr if current_state is not None else 0
                )
                current_stage_index = (
                    getattr(current_state, "stage_index", None) if current_state is not None else None
                )
                current_run_time_seconds = self._read_run_timer(context)
                if self._recording_generation() != generation:
                    return None
                vod_path = self.start_recording(
                    seed=current_seed,
                    stage_ptr=current_stage_ptr,
                    stage_index=current_stage_index,
                    run_time_seconds=current_run_time_seconds,
                )
                if vod_path is None:
                    return "starting"
                self._log(
                    f"[*] Player stats recording started from waiting mode: {vod_path.name}",
                    tag="success",
                )
                self._player_stats_view().refresh_player_stats_timeline_ui()
                return "started"

        if not recorder.is_recording:
            return None

        if runtime_state.mode is RuntimeGameMode.PAUSED_IN_GAME:
            was_paused = self.player_stats_recording_waiting_mode == runtime_state.mode.value
            self.player_stats_recording_waiting_mode = runtime_state.mode.value
            if not was_paused:
                self._player_stats_view().refresh_player_stats_timeline_ui()
                if self._is_live_stats_tab_active():
                    self._player_stats_view().set_recording_status_text("Live player stats (recording paused)")
            return "paused"
        if runtime_state.mode in {RuntimeGameMode.GAME_OVER, RuntimeGameMode.MAIN_MENU}:
            mode_text = "game over" if runtime_state.mode is RuntimeGameMode.GAME_OVER else "main menu"
            should_remain_armed = self.is_recording_armed()
            self.player_stats_recording_waiting_mode = runtime_state.mode.value
            self.stop_recording(
                log_message=f"[*] Player stats recording waiting: {mode_text}.",
                log_tag="warning",
                refresh_live_stats=False,
                waiting_mode=runtime_state.mode.value,
            )
            if not should_remain_armed:
                self.player_stats_recording_armed = False
            self.player_stats_recording_waiting_mode = runtime_state.mode.value
            self._player_stats_view().refresh_player_stats_timeline_ui()
            return "waiting"
        if runtime_state.mode is RuntimeGameMode.UNKNOWN:
            self.player_stats_recording_waiting_mode = runtime_state.mode.value
            return None
        if generation is None:
            self.player_stats_recording_seed_missing_since = None
            return None

        now = self._clock()
        current_state = self._read_recording_state(context)
        current_seed = current_state.map_seed if current_state is not None else None
        current_stage_ptr = (
            current_state.current_stage_ptr if current_state is not None else 0
        )
        current_stage_index = (
            getattr(current_state, "stage_index", None) if current_state is not None else None
        )
        current_run_time_seconds = self._read_run_timer(context)
        if self._recording_generation() != generation:
            return None
        if current_seed is None:
            if self.player_stats_recording_seed_missing_since is None:
                self.player_stats_recording_seed_missing_since = now
                return None
            if now - self.player_stats_recording_seed_missing_since < PLAYER_STATS_RECORDING_SEED_GRACE_SECONDS:
                return None
            self.player_stats_recording_armed = False
            self.stop_recording(
                log_message="[*] Player stats recording auto-stopped: run seed disappeared.",
                log_tag="warning",
                refresh_live_stats=False,
            )
            self._player_stats_view().refresh_player_stats_timeline_ui()
            return "stopped"

        self.player_stats_recording_seed_missing_since = None
        if self.player_stats_recording_seed is None:
            self.player_stats_recording_seed = current_seed
            self.player_stats_recording_stage_ptr = current_stage_ptr
            self.player_stats_recording_stage_index = current_stage_index
        same_generation = generation == self._recorded_generation
        if (
            same_generation
            and current_seed == self.player_stats_recording_seed
            and current_stage_ptr == self.player_stats_recording_stage_ptr
        ):
            self.player_stats_recording_run_time_seconds = current_run_time_seconds
            return None

        previous_seed = self.player_stats_recording_seed
        previous_run_time_seconds = self.player_stats_recording_run_time_seconds
        decision = not same_generation or _stage_index_signals_new_run(
            self.player_stats_recording_stage_index,
            current_stage_index,
            previous_run_time_seconds,
            current_run_time_seconds,
        )
        if decision is None:
            # stage_index unreadable this tick. Absence of data is not an
            # answer -- the bug this guard replaces -- so wait for the next
            # sample instead of deciding from it.
            return None
        if not decision:
            self.player_stats_recording_seed = current_seed
            self.player_stats_recording_stage_ptr = current_stage_ptr
            self.player_stats_recording_stage_index = current_stage_index
            self.player_stats_recording_run_time_seconds = current_run_time_seconds
            return None

        # The state already belongs to the new run. Capturing it before the
        # split would append the new run's first sample to the old JSONL.
        if self._finalization_scheduler is not None and callable(getattr(recorder, "begin_stop", None)):
            # Do not keep a stale map identity across an arbitrarily slow disk
            # operation. The next lifecycle tick re-observes the current run.
            self._resume_after_split = True
            self.stop_recording(refresh_live_stats=False, finalize_snapshot=False,
                                log_message="[*] Previous recording finalized for auto-split.")
            return "finalizing"
        if not self.stop_recording(refresh_live_stats=False, finalize_snapshot=False):
            self._resume_after_split = True
            return "stopped"
        vod_path = self.start_recording(
            seed=current_seed,
            stage_ptr=current_stage_ptr,
            stage_index=current_stage_index,
            run_time_seconds=current_run_time_seconds,
        )
        self._log(
            f"[*] Player stats recording auto-split: seed {previous_seed} -> {current_seed}; new file {vod_path.name}",
            tag="success",
        )
        self._player_stats_view().refresh_player_stats_timeline_ui()
        return "split"

    def note_run_not_in_game(self) -> None:
        """The run is not IN_GAME this tick, so the auto-start streak restarts.

        Was `app/player_stats_refresh.py` assigning
        `self.player_stats_auto_start_detection_streak = 0` directly. That
        counter is this module's -- every other read and write of it is here,
        and `maybe_auto_start` is the only thing that interprets it -- so the
        refresh tick was reaching across a boundary to reset another feature's
        state.

        Worth noting what the headline metric says about this change: it says
        it made things *worse*. `arch_metrics` scores a write as "owned" and a
        method call as a hidden read, so trading the assignment for this call
        moved `app/player_stats_refresh.py` from 10 to 11. That is the same
        blind spot `test_mixin_attribute_collisions.py` was written for --
        "a collision looks like good hygiene to that metric, because the file
        that reads them also assigns them". Writing another service's state is
        strictly worse than calling its method, and the cluster scan
        (`tools/step20_metrics.py --clusters`) is the measure that says so:
        unowned state 2 -> 1. This conversion takes it to 0.
        """
        self.player_stats_auto_start_detection_streak = 0

    def maybe_auto_start(
        self,
        *,
        stats,
        run_timer_seconds: float | None,
        player_level: int | None,
        map_seed: int | None,
        stage_ptr: int,
        stage_index: int | None = None,
    ) -> bool:
        if (self.is_finalizing() or self.is_starting() or self._clock() < self._start_retry_at
                or self._recording_generation() is None or self._recorder().is_recording):
            self.player_stats_auto_start_detection_streak = 0
            return False
        if bool(self.player_stats_auto_recording_suppressed) or not self._recovery_allows_start():
            self.player_stats_auto_start_detection_streak = 0
            return False
        if not bool(getattr(config, "AUTO_START_RECORDING", False)):
            self.player_stats_auto_start_detection_streak = 0
            return False
        if not _looks_like_active_run_for_auto_recording(
            stats=stats,
            run_timer_seconds=run_timer_seconds,
            player_level=player_level,
            map_seed=map_seed,
            stage_ptr=stage_ptr,
        ):
            self.player_stats_auto_start_detection_streak = 0
            return False

        self.player_stats_auto_start_detection_streak = int(
            self.player_stats_auto_start_detection_streak
        ) + 1
        if self.player_stats_auto_start_detection_streak < 2:
            return False

        vod_path = self.start_recording(
            seed=map_seed,
            stage_ptr=stage_ptr,
            stage_index=stage_index,
            run_time_seconds=run_timer_seconds,
        )
        if vod_path is None:
            return False
        self._log(f"[*] Player stats recording auto-started: {vod_path.name}", tag="success")
        return True
