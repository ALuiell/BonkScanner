"""The player-stats refresh orchestration -- the fast-tick body and
``refresh_live_player_stats_now``, the seam that turns one memory read into a
tracker update and a UI render.

Split out of ``PlayerStatsMixin`` in step 14c, alongside
``app/player_stats_memory.py``; the two moved together because twelve
class-qualified ``_record_player_stats_game_data_memory_*`` call sites spanned
both, and a qualified call left pointing at a class its target has left is a
silent ``AttributeError`` (see the Chaos Tome regression fixed earlier in that
step). **Step 20 retired all twelve**: both recorders are module-level
functions now, so the two modules are no longer welded together by a call
spelling.

**Step 20e moved four demand predicates out of here** and into
``app/refresh_tasks.py``: ``_player_stats_refresh_required``,
``_overlay_requires_player_snapshot``,
``_in_game_overlay_requires_player_stats_refresh`` and the ``@staticmethod``
``_in_game_overlay_widget_enabled``. The first had **zero** callers in this
module and one there; the last had three here and six there and never read
``self`` at all. This module is the top of the app import DAG -- it imports
``refresh_tasks``, ``vod_capture`` and ``run_lifecycle``, and nothing in
``app/`` imports it -- so every one of those names was a read pointing against
the import arrow, and converting either mixin with them still here would have
had to close that loop through a module-level import.

**Step 20g converted ``PlayerStatsRefreshMixin`` into the ``PlayerStatsRefresh``
service below -- the seventh and last of the app-side MRO bases, taking
``MegabonkApp`` to nine and the app-layer hidden-dependency slice to zero.**
Every dependency is an injected zero-argument callable for the reason
``player_stats_memory.py``'s header spells out: a mixin method resolves ``self``
late, on every call, and a constructor argument resolves it once. Step 20
shipped that difference as a bug twice, so nothing here is captured -- only
re-resolved. ``self.live_run_tracker`` in particular was read eleven times in
one method body and ``MegabonkApp`` replaces the tracker per run.

**The two methods stay on ``MegabonkApp`` as thin delegators, and that is the
measurement, not a concession.** ``RefreshTasksMixin``'s six method pairs had
*zero* callers outside their own module, so the service absorbed them outright.
Both of this mixin's methods are the opposite: ``refresh_live_player_stats_now``
is called on the owner from ``gui_layout.py``, ``gui_twitch.py``,
``app/refresh_tasks.py`` and ``app/vod_capture.py``, and
``update_player_stats_timer`` is ``gui_app.py``'s ``tick=``. That is genuine
``MegabonkApp`` surface -- the same finding the ``player_stats_client``
properties got in ``da7fdc6`` -- so ``gui_app.py`` keeps two one-line methods
that resolve this service and forward. The two ``app/`` call sites already
receive the command as an ``owner``-resolved lambda and did not change: an
``import app.player_stats_refresh`` from inside ``app/`` would close the loop
20e and 20f spent two commits opening.

**Known debt, carried not deepened:** ``refresh_now`` still drives seven UI
operations. They are injected view ports now rather than reads off a shared
``self``, but the ordering between them is still this method's, which is the
same Qt leak step 6 carried into ``app/refresh_tasks.py``.

The four module-level ``record_player_stats_*`` adapters in
``app/player_stats_memory.py`` lost their last production caller here: the
service holds the memory service directly and calls
``record_memory_success``/``record_memory_failure`` on it, as ``RefreshTasks``
already did. They are **deliberately not deleted** -- ``tools/step20_memory_
trace.py`` drives the streak through that spelling against both trees and
``step20_player_stats_memory_smoke.py`` asserts on it, so removing them costs
the primary verification apparatus for no production gain. That deletion
belongs with the memory trace's retirement.

``ModuleNotFoundError`` is ``infra.memory.reader``'s, not the builtin. It
shadows it, and the ``except`` clauses depend on that.
"""
from __future__ import annotations

from concurrent.futures import Future, InvalidStateError
from infra.restartable_worker import WorkerProcessError
from dataclasses import replace
import time
from typing import Any, Callable

from app import config
from app.read_sources import MAP_ACTIVITY_VALUES, read_source
from core.game_state import MapStat, RuntimeGameMode
from infra.memory.game_data_client import GameDataClient
from infra.memory.reader import MemoryReadError
from core.tracker.live_run import LiveRunSnapshot, PowerupMapContext
from projections.vod import build_vod_capture_payload
from projections import formatting

# The per-source failure ledger's key for the map-activity read. Its own name
# rather than reusing `MAP_ACTIVITY_VALUES`: that key identifies a fact inside
# one read pass, this one identifies a health streak across passes, and giving
# them the same string would tie two unrelated lifetimes together.
_MAP_ACTIVITY_SOURCE = "map_activity"

# `CORE_LIFECYCLE_PROBE_INTERVAL_SECONDS` moved to `app/run_lifecycle.py`,
# with the probe that applies it. It is deliberately **not** re-exported
# here: nothing imported it from this module, and a re-export with no
# consumer is the kind of compatibility surface step 20 has been deleting.
# `app/refresh_tasks.py` names it in a comment only.


class PlayerStatsRefresh:
    """The refresh tick and the live-stats repaint, constructible without Qt or
    ``MegabonkApp``.

    Seventeen collaborators, all callables. ``_memory_service``/
    ``_lifecycle_service``/``_capture_service``/``_store`` return the sibling
    services; ``_live_stats_view``/``_overlay``/``_recordings_list`` are the
    three view ports step 19 split apart; the rest are the owner's tracker,
    recorder, snapshot buffer, predicates and the two coordinator commands.

    **The private names are checked against the other three services'.**
    ``PlayerStatsMemory``, ``VodCapture`` and ``RefreshTasks`` each spell a
    live-stats-tab predicate and a view handle, and when the memory conversion
    reused ``VodCapture``'s ``_is_live_stats_tab_active`` the cluster scanner
    reported two services' private callables as one piece of unowned state.
    ``_tab_is_active``/``_live_tracker``/``_live_stats_view`` and friends are
    distinct from every name already taken.

    The production caller attaches a worker for full samples. The worker owns
    its memory handles. This service applies its result on the UI thread while
    the tracker, recording state, and views still describe the same run.
    """

    def __init__(
        self,
        *,
        shutdown_requested: Callable[[], bool],
        lifecycle_service: Callable[[], Any],
        coordinator_tick: Callable[[], None],
        memory_service: Callable[[], Any],
        store: Callable[[], Any],
        live_stats_view: Callable[[], Any],
        overlay: Callable[[], Any],
        recordings_list: Callable[[], Any],
        capture_service: Callable[[], Any],
        live_tracker: Callable[[], Any],
        recorder_handle: Callable[[], Any],
        tab_is_active: Callable[[], bool],
        snapshot_is_pinned: Callable[[], bool],
        snapshot_buffer: Callable[[], Any],
        select_snapshot: Callable[[Any], None],
        game_data_client: Callable[[], Any],
        set_game_data_client: Callable[[Any], None],
        active_recording_feed: Callable[[], Any] | None = None,
        map_generation: Callable[[], int] = lambda: 0,
    ) -> None:
        self._shutdown_requested = shutdown_requested
        self._lifecycle_service = lifecycle_service
        self._coordinator_tick = coordinator_tick
        self._memory_service = memory_service
        self._store = store
        self._live_stats_view = live_stats_view
        self._overlay = overlay
        self._recordings_list = recordings_list
        self._capture_service = capture_service
        self._live_tracker = live_tracker
        self._recorder_handle = recorder_handle
        self._tab_is_active = tab_is_active
        self._snapshot_is_pinned = snapshot_is_pinned
        self._snapshot_buffer = snapshot_buffer
        self._select_snapshot = select_snapshot
        self._game_data_client = game_data_client
        self._set_game_data_client = set_game_data_client
        self._active_recording_feed = active_recording_feed or (lambda: None)
        self._map_generation = map_generation
        self._sampler = None
        self._post_sample = None
        self._pending_sample = None
        self._pending_source = None
        self._pending_apply = None
        self._pending_started_at = None
        self._sampling_stopped = False

    def use_background_sampler(self, sampler, post_to_ui) -> None:
        self._sampler = sampler
        self._post_sample = post_to_ui

    def stop_sampling(self):
        self._sampling_stopped = True
        pending, self._pending_sample = self._pending_sample, None
        self._pending_source = self._pending_apply = self._pending_started_at = None
        if pending is not None:
            try:
                pending.set_result(False)
            except InvalidStateError:
                pass  # The worker already completed this exact request.
        if self._sampler is not None:
            return self._sampler.begin_close()
        return None

    def _sample_identity(self, context=None):
        state = self._lifecycle_service().state_for_refresh(context)
        recorder = self._recorder_handle()
        return (
            state.mode,
            state.current_stage_ptr,
            recorder.path if recorder.is_recording else None,
            self._map_generation(),
        )

    def _request_sample(self, status_text, context):
        if self._pending_sample is not None and not self._pending_sample.done():
            return self._pending_sample
        identity = self._sample_identity(context)
        active_run = identity[0] in (RuntimeGameMode.IN_GAME, RuntimeGameMode.PAUSED_IN_GAME)
        request = self._sampler.submit(self._memory_service().optional_full_stats_requested(), active_run)
        applied = self._pending_sample = Future()
        self._pending_source = request
        self._pending_started_at = time.monotonic()

        def settle(value=False, *, error=None):
            try:
                if error is None:
                    applied.set_result(value)
                else:
                    applied.set_exception(error)
            except InvalidStateError:
                pass  # Another terminal path won (including shutdown).

        def apply():
            if applied.done() or self._pending_sample is not applied or not request.done():
                return
            try:
                if (self._sampling_stopped or self._shutdown_requested()
                        or self._sample_identity() != identity
                        or time.monotonic() - self._pending_started_at >= 30.0):
                    settle(False)
                    return
                try:
                    sample, activity = request.result()
                except Exception as exc:
                    self._mark_unavailable()
                    if isinstance(exc, WorkerProcessError):
                        settle(error=exc)
                    else:
                        settle(False)
                    return
                if identity[1] and sample.stage_ptr and sample.stage_ptr != identity[1]:
                    settle(False)
                    return
                self._memory_service().accept_sample_match(sample)
                settle(self._apply_sample(sample, status_text, activity=activity))
            except Exception as exc:
                settle(error=exc)
            finally:
                if self._pending_sample is applied:
                    self._pending_sample = None
                    self._pending_source = self._pending_apply = self._pending_started_at = None

        self._pending_apply = apply

        def deliver(_job):
            if applied.done():
                return
            try:
                if self._post_sample(apply) is False:
                    settle(False)
            except Exception as exc:
                settle(error=exc)

        request.add_done_callback(deliver)
        return applied

    def tick(self) -> None:
        """The per-tick body of the fast refresh loop.

        The loop itself -- the interval, the is-active gate, and the ``after``
        thread hop that reschedules it -- is owned by
        ``AppCoordinator.start_refresh_loop`` (step 12a). This method is only the
        work done on each tick. Every cadence still lives in a registered task's
        ``interval_ms``, not here: this only ticks. Recording lifecycle work that
        used to sit in a second 10 s timer is the ``recording_lifecycle`` task.

        ``MegabonkApp.update_player_stats_timer`` is the one-line delegator
        ``gui_app.py`` passes to ``start_refresh_loop`` as ``tick=``.
        """
        if self._shutdown_requested():
            return
        # If the dispatcher accepted a callback but lost it, the GUI's
        # ordinary tick consumes the already-completed source exactly once.
        # An unfinished native call remains owned by its original worker.
        source = self._pending_source
        if (source is not None and not source.done() and self._pending_started_at is not None
                and time.monotonic() - self._pending_started_at >= 30.0):
            # Cancellation succeeds only if the physical work never started.
            # Never replace a running native call with an overlapping one.
            source.cancel()
        if source is not None and source.done():
            if self._pending_sample is not None and not self._pending_sample.done():
                self._pending_apply()
            elif self._pending_sample is not None:
                self._pending_sample = None
                self._pending_source = self._pending_apply = self._pending_started_at = None
        self._coordinator_tick()

    def refresh_now(
        self,
        *,
        status_text: str = "Live player stats",
        waiting_status_text: str = "Waiting for game/player stats...",
        unavailable_status_prefix: str = "Player stats unavailable",
        context=None,
        finalize_recording_capture: bool = False,
    ) -> bool | Future:
        """``context`` is the current ``RefreshTickContext`` when this runs from
        the ``full_player_snapshot`` task, and ``None`` for every manual and
        off-tick caller (``gui_layout``/``gui_twitch`` reach this through
        ``MegabonkApp.refresh_live_player_stats_now``).

        Threaded through so the run timer this path reads resolves through the
        pass rather than taking a third physical read of the same four bytes
        (step_28_plan.md section 12.8, 28c commit 2). ``None`` preserves the
        off-tick behaviour exactly; no second pass is invented for it, which
        stop condition 4 forbids.
        """
        if finalize_recording_capture:
            # Stopping a recording must not depend on another complete memory
            # sample succeeding after GAME_OVER. The fast tasks have already
            # folded their latest values (including shrines) into this immutable
            # runtime boundary, so append it directly while the file is open.
            recorder = self._recorder_handle()
            if not recorder.is_recording or not self._capture_service().recording_is_on_current_map():
                return False
            runtime_snapshot = self._live_tracker().runtime_snapshot()
            chaos_snapshot_reader = getattr(
                self._live_tracker(), "chaos_tome_snapshot", None
            )
            chaos_tome_snapshot = (
                chaos_snapshot_reader()
                if callable(chaos_snapshot_reader)
                else runtime_snapshot.chaos_tome
            )
            capture_payload = build_vod_capture_payload(
                runtime_snapshot,
                chaos_tome=chaos_tome_snapshot,
            )
            if capture_payload is None:
                return False
            snapshot = recorder.capture(capture_payload)
            feed = self._active_recording_feed()
            if feed is not None and feed.active_state is not None:
                feed.append(recorder.current_metadata(), snapshot)
            return True
        if self._sampler is not None:
            if self._sampling_stopped or self._shutdown_requested():
                return False
            return self._request_sample(status_text, context)
        generation = self._map_generation()
        try:
            sample = self._memory_service().read_full_sample(context)
        except Exception as exc:
            self._memory_service().record_memory_failure(exc)
            self._mark_unavailable()
            return False
        self._memory_service().record_memory_success()
        if self._map_generation() != generation:
            return False
        return self._apply_sample(sample, status_text, context)

    def _mark_unavailable(self):
        try:
            self._overlay().mark_overlay_read_failed(no_game=False)
        except Exception:
            pass

    def _apply_sample(self, sample, status_text, context=None, *, activity=None):
        generation = self._map_generation()
        # The source DTO exposes an immutable mapping. Runtime snapshots are
        # deep-copied by the tracker, so cross that boundary as a plain dict.
        stats = dict(sample.stats)
        items, items_available = sample.items, sample.items_available
        weapons, weapons_available = sample.weapons, sample.weapons_available
        tomes, tomes_available = sample.tomes, sample.tomes_available
        banishes, banishes_available = sample.banishes, sample.banishes_available
        damage_sources = sample.damage_sources
        damage_sources_available = sample.damage_sources_available
        run_timer_seconds = sample.run_timer_seconds
        stage_timer_seconds = sample.stage_timer_seconds
        stage_duration_seconds = sample.stage_duration_seconds
        mob_kills, player_level = sample.mob_kills, sample.player_level
        map_seed, stage_ptr, stage_index = sample.map_seed, sample.stage_ptr, sample.stage_index
        disabled_items = sample.disabled_items
        disabled_items_available = sample.disabled_items_available
        is_final_boss_stage = sample.is_final_boss_stage
        items_text = None if items_available else "Items unavailable"
        snapshot_store = self._store()

        is_live_tab_active = self._tab_is_active()
        map_stats = {}
        map_chests_total = None
        map_pots_total = None
        map_activity_max = {}
        try:
            map_activity_values = activity
            if map_activity_values is None:
                if self._game_data_client() is None:
                    self._set_game_data_client(GameDataClient(config.PROCESS_NAME))
                map_activity_values = (
                    read_source(
                        context,
                        MAP_ACTIVITY_VALUES,
                        self._game_data_client().get_map_activity_values,
                    )
                    or {}
                )
                if not map_activity_values and self._lifecycle_service().is_active_run():
                    # An empty dictionary is not an exception: `get_map_activity_values`
                    # returns `{}` whenever any pointer in its chain reads zero, so
                    # a client that has gone stale answers "no activities" forever
                    # without ever advancing the reconnect streak. During a run
                    # there are always activities on the map, so empty here means
                    # the chain did not resolve. Outside a run -- menu, loading --
                    # empty is legitimate, which is what the lifecycle gate is for.
                    raise MemoryReadError(
                        "Map activity dictionary resolved empty during an active run."
                    )
                self._memory_service().record_game_data_success()
                self._memory_service().record_game_data_source_success(_MAP_ACTIVITY_SOURCE)
            map_activity_max = {
                label: int(value.max)
                for label, value in map_activity_values.items()
            }
            map_stats = {
                stat: value
                for label, value in map_activity_values.items()
                if (stat := GameDataClient.LABEL_TO_STAT.get(label)) is not None
            }
            chest_stat = map_stats.get(MapStat.CHESTS)
            if chest_stat is not None:
                map_chests_total = chest_stat.max
            pots_stat = map_stats.get(MapStat.POTS)
            if pots_stat is not None:
                map_pots_total = pots_stat.max
        except Exception as exc:
            self._memory_service().record_game_data_failure(exc)
            # The shared streak above is reset by every *other* game-data read
            # that succeeds in this tick, so on its own it can never recycle a
            # client for one persistently failing source. This one counts only
            # this read.
            self._memory_service().record_game_data_source_failure(
                _MAP_ACTIVITY_SOURCE, exc
            )
            map_stats = {}
            map_activity_max = {}
        if self._map_generation() != generation:
            return False

        merged_items = snapshot_store.merge_items(items, items_available)
        effective_items = merged_items.effective
        items_available = merged_items.available

        merged_weapons = snapshot_store.merge_weapons(weapons, weapons_available)
        effective_weapons = merged_weapons.effective
        weapons_available = merged_weapons.available
        effective_weapons_available = merged_weapons.effective_available

        merged_tomes = snapshot_store.merge_tomes(tomes, tomes_available)
        effective_tomes = merged_tomes.effective
        tomes_available = merged_tomes.available
        effective_tomes_available = merged_tomes.effective_available

        merged_damage_sources = snapshot_store.merge_damage_sources(damage_sources, damage_sources_available)
        effective_damage_sources = merged_damage_sources.effective
        damage_sources_available = merged_damage_sources.available
        effective_damage_sources_available = merged_damage_sources.effective_available

        merged_banishes = snapshot_store.merge_banishes(
            banishes,
            banishes_available,
            merge_fn=formatting.merge_banish_appearance_order,
        )
        banishes = merged_banishes.banishes
        banishes_available = merged_banishes.available

        live_snapshot = LiveRunSnapshot(
            captured_at=time.monotonic(),
            stats=stats,
            items=effective_items,
            items_available=items_available,
            weapons=effective_weapons,
            # This immutable snapshot is the rendering boundary, so its
            # availability describes the effective last-known tuple rather
            # than only the newest physical read. The latter remains local to
            # this refresh for health/status accounting above.
            weapons_available=effective_weapons_available,
            tomes=effective_tomes,
            tomes_available=tomes_available,
            banishes=banishes,
            disabled_items=disabled_items if disabled_items_available else (),
            disabled_items_available=disabled_items_available,
            damage_sources=effective_damage_sources,
            damage_sources_available=damage_sources_available,
            # Filled from the tracker's unrounded 60 s KPS below, once the
            # complete candidate also carries the timer/seed needed to reject a
            # previous run's history.
            chests_per_minute=None,
            game_time_seconds=run_timer_seconds,
            stage_timer_seconds=stage_timer_seconds,
            stage_time_seconds=stage_timer_seconds,
            stage_duration_seconds=stage_duration_seconds,
            mob_kills=mob_kills,
            player_level=player_level,
            map_seed=map_seed,
            stage_ptr=stage_ptr,
            stage_index=stage_index,
            chests_total=map_chests_total,
            pots_total=map_pots_total,
            is_final_boss_stage=is_final_boss_stage,
        )
        minute_kps_rate_reader = getattr(
            self._live_tracker(),
            "current_minute_avg_kps_rate",
            None,
        )
        minute_kps_rate = (
            minute_kps_rate_reader(live_snapshot)
            if callable(minute_kps_rate_reader)
            else None
        )
        chests_per_minute = formatting.calculate_player_chests_per_minute(
            stats,
            kills_per_second=minute_kps_rate,
        )
        live_snapshot = replace(
            live_snapshot,
            chests_per_minute=chests_per_minute,
        )
        self._live_tracker().update(live_snapshot)

        # Published *after* `update`, not before it.
        #
        # `update` calls `_reset_for_new_run` on the first snapshot of a run,
        # and that blanks `_powerup_map_context`. Publishing above meant the
        # context was written and then destroyed on the same tick, leaving the
        # first ten seconds of every run with no map context at all -- which is
        # exactly the state in which powerups can only show seconds remaining,
        # because `resolve_ui_context` has no timer limit without it. Nothing
        # between the read and here consumes the context, so moving the publish
        # below the reset costs nothing.
        if map_activity_max and hasattr(
            self._live_tracker(),
            "update_powerup_map_context",
        ):
            self._live_tracker().update_powerup_map_context(
                PowerupMapContext.from_activity_max(
                    map_activity_max,
                    captured_at=time.monotonic(),
                )
            )

        # Update chests and keys without replacing valid data after a transient read failure.
        previous_chests = (0, 46, 0, 0, {}, {})
        get_chests_and_keys = getattr(self._live_tracker(), "get_chests_and_keys", None)
        if callable(get_chests_and_keys):
            previous_chests = get_chests_and_keys()
        chests_opened, chests_total, keys_count = previous_chests[:3]
        should_update_chests_and_keys = False

        if items_available:
            keys_count = 0
            for item_str in effective_items:
                if item_str == "Key":
                    keys_count = 1
                    break
                elif item_str.startswith("Key x"):
                    try:
                        keys_count = int(item_str.split(" x")[-1])
                    except ValueError:
                        keys_count = 0
                    break
            should_update_chests_and_keys = True

        chest_stat = map_stats.get(MapStat.CHESTS) if map_stats else None
        if chest_stat is not None:
            chests_opened = chest_stat.current
            chests_total = chest_stat.max
            should_update_chests_and_keys = True
        if should_update_chests_and_keys:
            self._live_tracker().update_chests_and_keys(chests_opened, chests_total, keys_count)

        view = self._live_stats_view()
        overlay = self._overlay()
        if hasattr(overlay, "refresh_session_tracked_item_stats_ui"):
            overlay.refresh_session_tracked_item_stats_ui()
        chaos_snapshot_reader = getattr(self._live_tracker(), "chaos_tome_snapshot", None)
        chaos_tome_snapshot = chaos_snapshot_reader() if callable(chaos_snapshot_reader) else None
        shrine_snapshot_reader = getattr(self._live_tracker(), "charge_shrine_snapshot", None)
        shrine_snapshot = shrine_snapshot_reader() if callable(shrine_snapshot_reader) else None
        overlay.update_overlay_state_from_tracker()
        live_stage_summary_rows = self._live_tracker().stage_summary_rows()
        runtime_state = self._lifecycle_service().state_for_refresh(context)
        if runtime_state.mode is RuntimeGameMode.IN_GAME:
            self._capture_service().maybe_auto_start(
                stats=stats,
                run_timer_seconds=run_timer_seconds,
                player_level=player_level,
                map_seed=map_seed,
                stage_ptr=stage_ptr,
                stage_index=runtime_state.current_stage_index,
            )
        else:
            self._capture_service().note_run_not_in_game()

        can_capture_recording = (
            self._recorder_handle().is_recording
            and runtime_state.mode is RuntimeGameMode.IN_GAME
            and self._capture_service().recording_is_on_current_map()
        )
        if can_capture_recording and self._recorder_handle().should_capture():
            capture_payload = build_vod_capture_payload(
                self._live_tracker().runtime_snapshot(),
                chaos_tome=chaos_tome_snapshot,
            )
            if capture_payload is None:
                return False
            snapshot = self._recorder_handle().capture(capture_payload)
            pinned = self._snapshot_is_pinned()
            self._snapshot_buffer().append(snapshot)
            feed = self._active_recording_feed()
            if feed is not None:
                feed.append(self._recorder_handle().current_metadata(), snapshot)
            if not pinned:
                self._select_snapshot(len(self._snapshot_buffer()) - 1)
            if is_live_tab_active:
                view.refresh_player_stats_timeline_ui()
            if is_live_tab_active and not pinned:
                # The newest capture is still the live view. Keep its Stage
                # Summary on the same fast tracker projection OBS just received;
                # only a manually pinned historical snapshot should fold the
                # slower VOD timeline independently.
                view.display_player_stats_snapshot(
                    snapshot,
                    items_text=items_text,
                    stage_summary_rows=live_stage_summary_rows,
                    live_capture=True,
                )
            return True

        if is_live_tab_active:
            view.refresh_player_stats_timeline_ui()
            current_ui_kps_reader = getattr(self._live_tracker(), "current_ui_kps", None)
            current_minute_kps_reader = getattr(self._live_tracker(), "current_minute_avg_kps", None)
            current_five_minute_kps_reader = getattr(self._live_tracker(), "current_five_minute_avg_kps", None)
            if self._recorder_handle().is_recording:
                if runtime_state is not None and runtime_state.mode is RuntimeGameMode.PAUSED_IN_GAME:
                    status_text_val = "Live player stats (recording paused)"
                else:
                    status_text_val = "Live player stats (recording)"
            elif self._capture_service().is_recording_armed():
                status_text_val = "Live player stats (recording armed)"
            else:
                status_text_val = status_text
            if self._snapshot_is_pinned():
                # The user scrubbed the timeline to a specific snapshot. Leave
                # their reading on screen instead of repainting live values over
                # it one tick later. Unpinning is `_select_snapshot` returning to
                # the newest snapshot, or the recording stopping.
                return True
            self._select_snapshot(None)
            character_passive_reader = getattr(
                self._live_tracker(), "character_passive_snapshot", None
            )
            view.display_player_stats(
                stats,
                effective_items,
                weapons=effective_weapons,
                tomes=effective_tomes,
                chaos_tome=chaos_tome_snapshot,
                shrines=shrine_snapshot,
                character_passive=(
                    character_passive_reader()
                    if callable(character_passive_reader)
                    else None
                ),
                banishes=banishes,
                damage_sources=effective_damage_sources,
                weapons_available=effective_weapons_available,
                tomes_available=effective_tomes_available,
                damage_sources_available=effective_damage_sources_available,
                status_text=status_text_val,
                chests_per_minute=chests_per_minute,
                items_text=items_text,
                game_time_seconds=run_timer_seconds,
                mob_kills=mob_kills,
                kps=current_ui_kps_reader() if callable(current_ui_kps_reader) else None,
                minute_avg_kps=(
                    current_minute_kps_reader() if callable(current_minute_kps_reader) else None
                ),
                five_minute_avg_kps=(
                    current_five_minute_kps_reader() if callable(current_five_minute_kps_reader) else None
                ),
                player_level=player_level,
                stage_summary_rows=live_stage_summary_rows,
            )
        return True
