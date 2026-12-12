from __future__ import annotations

from concurrent.futures import Future
from dataclasses import replace
import threading
from pathlib import Path

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.map_transition import MapTransition
from app.runtime import AppRuntime, AppRuntimePorts
from app.shutdown import ShutdownDeadline
from core.game_state import RuntimeGameMode, RuntimeGameState


class _Recorder:
    def __init__(self, calls: list[str]) -> None:
        self.is_recording = False
        self._calls = calls

    def close(self) -> None:
        self._calls.append("vod")

    def stop(self) -> None:
        self._calls.append("vod_stop")


class _Coordinator:
    def __init__(self, calls: list[str]) -> None:
        self.snapshot_store = object()
        self.live_run_tracker = SimpleNamespace(character_passive_snapshot=lambda: None)
        self.vod_recorder = _Recorder(calls)
        self.build_progression_service = object()
        self.player_stats_client = None
        self.player_stats_game_data_client = None
        self.refresh_coordinator = None
        self.map_transition = MapTransition()
        self._calls = calls
        self.start_calls = 0

    def start_refresh_loop(self, **_kwargs) -> None:
        self.start_calls += 1

    def stop_refresh_loop(self) -> None:
        self._calls.append("refresh_loop")

    def shutdown(self) -> None:
        self._calls.append("coordinator")
        return ()


def _ports(
    calls: list[str],
    deadlines: list[object],
    *,
    scanner_result=True,
    merchant_analytics_active=False,
    roll_analytics_active=False,
) -> AppRuntimePorts:
    def with_deadline(name, result=None):
        def callback(deadline):
            calls.append(name)
            deadlines.append(deadline)
            return result

        return callback

    return AppRuntimePorts(
        shutdown_requested=lambda: False,
        live_stats_tab_active=lambda: False,
        twitch_bot_active=lambda: False,
        overlay_refresh_wanted=lambda: False,
        overlay_widget_refresh_active=lambda _widget_id: False,
        read_disabled_items_cache=lambda: None,
        write_disabled_items_cache=lambda _value: None,
        read_disabled_items_refresh_pending=lambda: False,
        write_disabled_items_refresh_pending=lambda _value: None,
        player_stats_view=lambda: None,
        overlay_view=lambda: None,
        recordings_list_view=lambda: None,
        snapshot_buffer=lambda: (),
        reset_snapshot_buffer=lambda: None,
        selected_snapshot_index=lambda: None,
        select_snapshot=lambda _value: None,
        snapshot_pinned=lambda: False,
        sync_overlay_state=lambda: None,
        sync_in_game_kps=lambda: None,
        refresh_session_tracked_items=lambda: None,
        merchant_analytics_collection_active=lambda: merchant_analytics_active,
        roll_analytics_collection_active=lambda: roll_analytics_active,
        log=lambda *_args, **_kwargs: None,
        stop_hotkeys=lambda: calls.append("hotkeys"),
        stop_in_game_overlay=with_deadline("in_game_overlay", ()),
        stop_scanner=with_deadline("scanner", scanner_result),
        stop_twitch=with_deadline("twitch", ()),
        wait_background_threads=with_deadline("background", ()),
        close_overlay_server=with_deadline("overlay", True),
    )


class AppRuntimeTests(unittest.TestCase):
    def test_transition_defers_optional_tasks_but_keeps_lifecycle_and_samples(self):
        coordinator = _Coordinator([])
        runtime = AppRuntime(coordinator, _ports([], [], roll_analytics_active=True))
        runtime.run_lifecycle = SimpleNamespace(is_active_run=lambda: True, completed_run=False)
        deferred = {"passive_items", "powerups", "expected_chest_inputs", "chest_counters",
                    "charge_shrines", "chaos_tome"}

        coordinator.vod_recorder.is_recording = True
        self.assertTrue(deferred <= {task.task_id for task in runtime.refresh_coordinator.diagnostics() if task.active})
        coordinator.map_transition.begin()
        active = {task.task_id for task in runtime.refresh_coordinator.diagnostics() if task.active}
        self.assertFalse(deferred & active)
        self.assertTrue({"run_lifecycle_probe", "recording_lifecycle", "full_player_snapshot"} <= active)

    def test_map_restart_invalidates_pending_sample(self):
        coordinator = _Coordinator([])
        runtime = AppRuntime(coordinator, _ports([], []))
        runtime.run_lifecycle = SimpleNamespace(state_for_refresh=lambda _context=None: RuntimeGameState(
            mode=RuntimeGameMode.IN_GAME, current_stage_ptr=42,
        ))
        work, queued = Future(), []
        service = runtime.player_stats_refresh
        service.use_background_sampler(SimpleNamespace(submit=lambda *_args: work), queued.append)
        with patch.object(service, "_apply_sample") as apply:
            result = service.refresh_now()
            coordinator.map_transition.begin()
            work.set_result((object(), {}))
            queued.pop()()
            self.assertFalse(result.result())
            apply.assert_not_called()

    def test_sample_from_previous_recording_does_not_reach_the_view(self):
        runtime = AppRuntime(_Coordinator([]), _ports([], []))
        recorder = runtime.vod_recorder
        recorder.is_recording = True
        recorder.path = Path("first.jsonl")
        runtime.run_lifecycle = SimpleNamespace(state_for_refresh=lambda _context=None: RuntimeGameState(
            mode=RuntimeGameMode.IN_GAME, current_stage_ptr=42,
        ))
        work, queued = Future(), []
        service = runtime.player_stats_refresh
        service.use_background_sampler(SimpleNamespace(submit=lambda *_args: work), queued.append)
        with patch.object(service, "_apply_sample") as apply:
            result = service.refresh_now()
            recorder.path = Path("second.jsonl")
            work.set_result((object(), {}))
            self.assertFalse(result.done())
            queued.pop()()
            self.assertFalse(result.result())
            apply.assert_not_called()

    def test_rejected_or_failing_ui_delivery_does_not_latch_pending_result(self):
        runtime = AppRuntime(_Coordinator([]), _ports([], []))
        runtime.run_lifecycle = SimpleNamespace(state_for_refresh=lambda _context=None: RuntimeGameState(
            mode=RuntimeGameMode.IN_GAME, current_stage_ptr=42,
        ))
        service = runtime.player_stats_refresh
        jobs = [Future(), Future(), Future()]
        submitted = []
        callbacks = []
        def submit(*_args):
            job = jobs[len(submitted)]
            submitted.append(job)
            return job
        def post(callback):
            callbacks.append(callback)
            if len(callbacks) == 1:
                return False
            if len(callbacks) == 2:
                raise RuntimeError("dispatcher unavailable")
            return True
        service.use_background_sampler(SimpleNamespace(submit=submit, begin_close=lambda: None), post)
        with patch.object(service, "_apply_sample") as apply:
            first = service.refresh_now()
            jobs[0].set_result((object(), {}))
            self.assertFalse(first.result())
            second = service.refresh_now()
            jobs[1].set_result((object(), {}))
            with self.assertRaisesRegex(RuntimeError, "dispatcher unavailable"):
                second.result()
            third = service.refresh_now()
            jobs[2].set_result((object(), {}))
            service.stop_sampling()
            self.assertFalse(third.result())
            for callback in callbacks:
                callback()
            apply.assert_not_called()
        self.assertEqual(len(submitted), 3)

    def test_lost_ui_dispatch_is_recovered_on_tick_exactly_once(self):
        runtime = AppRuntime(_Coordinator([]), _ports([], []))
        runtime.run_lifecycle = SimpleNamespace(state_for_refresh=lambda *_: RuntimeGameState(
            mode=RuntimeGameMode.IN_GAME, current_stage_ptr=42))
        service = runtime.player_stats_refresh
        work, callbacks = Future(), []
        service.use_background_sampler(SimpleNamespace(submit=lambda *_: work), callbacks.append)
        with patch.object(service, "_coordinator_tick"), patch.object(
                service._memory_service(), "accept_sample_match"), patch.object(
                service, "_apply_sample", return_value=True) as apply:
            result = service.refresh_now()
            work.set_result((SimpleNamespace(stage_ptr=42), {}))
            self.assertFalse(result.done())
            service.tick()
            self.assertTrue(result.result())
            callbacks.pop()()
            service.tick()
            apply.assert_called_once()

    def test_queued_timeout_cancels_and_running_timeout_never_overlaps(self):
        runtime = AppRuntime(_Coordinator([]), _ports([], []))
        runtime.run_lifecycle = SimpleNamespace(state_for_refresh=lambda *_: RuntimeGameState(
            mode=RuntimeGameMode.IN_GAME, current_stage_ptr=42))
        service = runtime.player_stats_refresh
        queued, running = Future(), Future()
        self.assertTrue(running.set_running_or_notify_cancel())
        jobs = iter((queued, running))
        service.use_background_sampler(SimpleNamespace(submit=lambda *_: next(jobs)), lambda cb: True)
        with patch.object(service, "_coordinator_tick"), patch.object(service, "_apply_sample") as apply, patch(
                "app.player_stats_refresh.time.monotonic", return_value=0.0) as clock:
            first = service.refresh_now()
            clock.return_value = 31.0
            service.tick()
            self.assertTrue(queued.cancelled())
            self.assertFalse(first.result())
            second = service.refresh_now()
            clock.return_value = 62.0
            service.tick()
            self.assertFalse(running.cancelled())
            self.assertIs(service.refresh_now(), second)
            running.set_result((SimpleNamespace(stage_ptr=42), {}))
            service.tick()
            self.assertFalse(second.result())
            apply.assert_not_called()

    def test_roll_collection_demands_context_without_live_tab_or_recording(self):
        runtime = AppRuntime(_Coordinator([]), _ports([], [], roll_analytics_active=True))
        with patch("app.runtime.in_game_overlay_requires_player_stats_refresh", return_value=False), patch(
            "app.runtime.config.AUTO_START_RECORDING", False
        ):
            self.assertTrue(runtime._player_stats_refresh_required())
            runtime.run_lifecycle = SimpleNamespace(completed_run=True)
            self.assertFalse(runtime._player_stats_refresh_required())

    def test_merchant_analytics_requests_player_context_only_while_active(self) -> None:
        inactive = AppRuntime(_Coordinator([]), _ports([], []))
        active = AppRuntime(
            _Coordinator([]),
            _ports([], [], merchant_analytics_active=True),
        )

        with patch("app.runtime.in_game_overlay_requires_player_stats_refresh", return_value=False), patch(
            "app.runtime.config.AUTO_START_RECORDING", False
        ):
            self.assertFalse(inactive._player_stats_refresh_required())
            self.assertTrue(active._player_stats_refresh_required())

    def test_create_is_the_production_coordinator_composition_root(self) -> None:
        calls: list[str] = []
        coordinator = _Coordinator(calls)
        ports = _ports(calls, [])
        with patch("app.runtime.AppCoordinator", return_value=coordinator) as constructor:
            runtime = AppRuntime.create(
                ports=ports,
                tracked_item_rules=("rule",),
                stale_after_seconds=25.0,
                overlay_host="127.0.0.1",
                overlay_port=17845,
                vod_interval_seconds=30.0,
            )

        self.assertIs(runtime.coordinator, coordinator)
        constructor.assert_called_once_with(
            tracked_item_rules=("rule",),
            stale_after_seconds=25.0,
            overlay_host="127.0.0.1",
            overlay_port=17845,
            vod_interval_seconds=30.0,
        )

    def test_start_is_idempotent_and_diagnostics_are_a_tuple(self) -> None:
        calls: list[str] = []
        coordinator = _Coordinator(calls)
        runtime = AppRuntime(coordinator, _ports(calls, []))

        runtime.start(schedule=lambda _delay, _callback: None, is_active=lambda: True, interval_ms=lambda: 10)
        runtime.start(schedule=lambda _delay, _callback: None, is_active=lambda: True, interval_ms=lambda: 10)

        self.assertEqual(coordinator.start_calls, 1)
        self.assertIsInstance(runtime.diagnostics(), tuple)

    def test_runtime_scheduler_relations_are_described_by_task_data(self) -> None:
        runtime = AppRuntime(_Coordinator([]), _ports([], []))

        order = [entry.task_id for entry in runtime.diagnostics()]

        self.assertLess(order.index("run_lifecycle_probe"), order.index("recording_lifecycle"))
        self.assertLess(order.index("recording_lifecycle"), order.index("full_player_snapshot"))
        self.assertLess(order.index("expected_chest_inputs"), order.index("chest_counters"))
        self.assertLess(order.index("charge_shrines"), order.index("chaos_tome"))

    def test_shutdown_closes_gates_first_and_shares_one_deadline(self) -> None:
        calls: list[str] = []
        deadlines: list[object] = []
        coordinator = _Coordinator(calls)
        runtime = AppRuntime(coordinator, _ports(calls, deadlines))
        deadline = ShutdownDeadline.after(15.0)

        report = runtime.shutdown(deadline)

        self.assertTrue(report.completed)
        self.assertEqual(
            calls,
            [
                "hotkeys",
                "refresh_loop",
                "in_game_overlay",
                "vod",
                "overlay",
                "scanner",
                "twitch",
                "background",
                "coordinator",
            ],
        )
        self.assertEqual(deadlines, [deadline, deadline, deadline, deadline, deadline])
        self.assertIs(runtime.shutdown(deadline), report)

    def test_native_hook_shutdown_reports_errors_but_accepts_an_exited_game(self):
        from infra.hook_loader import HookLoadError, HookProcessNotFoundError
        from tests.support.scanner import build_run_control

        for failure in (None, HookProcessNotFoundError("gone"), HookLoadError("disconnect failed")):
            with self.subTest(failure=failure):
                calls = []
                control = build_run_control()

                def disconnect():
                    calls.append("disconnect")
                    if failure:
                        raise failure

                control._native_hook_loader = SimpleNamespace(uninitialize=disconnect)
                ports = replace(_ports(calls, []), begin_native_hook_shutdown=control.begin_native_hook_shutdown)
                runtime = AppRuntime(_Coordinator(calls), ports)
                report = runtime.shutdown(ShutdownDeadline.after())
                self.assertEqual(report.completed, type(failure) is not HookLoadError)
                if not report.completed:
                    self.assertEqual(report.errors, (("native_hook", "HookLoadError: disconnect failed"),))
                self.assertIn("twitch", calls)
                self.assertIs(runtime.shutdown(ShutdownDeadline.after()), report)
                self.assertEqual(calls.count("disconnect"), 1)

    def test_native_hook_shutdown_bounds_lock_wait_and_disconnect(self):
        from tests.support.scanner import build_run_control

        for blocked in ("provider", "disconnect"):
            with self.subTest(blocked=blocked):
                control = build_run_control()
                ready, release, detached = threading.Event(), threading.Event(), threading.Event()

                def hold_provider():
                    with control._provider_lock:
                        ready.set()
                        release.wait(5)

                def disconnect():
                    if blocked == "disconnect":
                        release.wait(5)
                    detached.set()

                control._native_hook_loader = SimpleNamespace(uninitialize=disconnect)
                ports = replace(_ports([], []), begin_native_hook_shutdown=control.begin_native_hook_shutdown)
                runtime = AppRuntime(_Coordinator([]), ports)
                if blocked == "provider":
                    worker = threading.Thread(target=hold_provider)
                    worker.start()
                    self.assertTrue(ready.wait(2))
                try:
                    report = runtime.shutdown(ShutdownDeadline.after(0.05))
                    self.assertLess(report.elapsed_ms, 1000)
                    self.assertFalse(report.completed)
                    self.assertEqual(report.timed_out_resources, ("native_hook",))
                    self.assertTrue(control._native_hook_stopped)
                    self.assertFalse(detached.is_set())
                finally:
                    release.set()
                    if blocked == "provider":
                        worker.join(2)
                self.assertTrue(detached.wait(2))

    def test_unused_native_hook_does_not_time_out_with_an_expired_deadline(self):
        from tests.support.scanner import build_run_control

        control = build_run_control()
        ports = replace(_ports([], []), begin_native_hook_shutdown=control.begin_native_hook_shutdown)
        runtime = AppRuntime(_Coordinator([]), ports)
        ready, release = threading.Event(), threading.Event()

        def keyboard_restart():
            with control._provider_lock:
                ready.set()
                release.wait(5)

        worker = threading.Thread(target=keyboard_restart)
        worker.start()
        try:
            self.assertTrue(ready.wait(2))
            self.assertTrue(runtime.shutdown(ShutdownDeadline.after(0)).completed)
            self.assertTrue(control._native_hook_stopped)
        finally:
            release.set()
            worker.join(2)

    def test_shutdown_retries_a_failed_settings_disconnect(self):
        from unittest.mock import Mock
        from infra.hook_loader import HookLoadError
        from tests.support.scanner import build_run_control

        control = build_run_control()
        detach = Mock(side_effect=[HookLoadError("busy"), None])
        control._native_hook_loader = SimpleNamespace(uninitialize=detach)
        control.apply_run_control_mode()
        detach.assert_called_once_with()
        self.assertTrue(control.is_keyboard_run_control_active())
        ports = replace(_ports([], []), begin_native_hook_shutdown=control.begin_native_hook_shutdown)
        runtime = AppRuntime(_Coordinator([]), ports)
        self.assertTrue(runtime.shutdown(ShutdownDeadline.after()).completed)
        self.assertEqual(detach.call_count, 2)
        self.assertIsNone(control._native_hook_loader)

    def test_shutdown_reports_a_stuck_worker(self) -> None:
        calls: list[str] = []
        runtime = AppRuntime(_Coordinator(calls), _ports(calls, [], scanner_result=False))

        report = runtime.shutdown(ShutdownDeadline.after(0.0))

        self.assertEqual(report.timed_out_resources, ("scanner",))
        self.assertFalse(report.completed)

    def test_shutdown_io_waits_for_recording_and_sampling_without_blocking(self):
        runtime = AppRuntime(_Coordinator([]), _ports([], []))
        sampling, recording = Future(), Future()
        runtime.player_stats_refresh.stop_sampling = lambda: sampling
        runtime.vod_capture.begin_stop_for_shutdown = lambda: recording
        finished = []
        runtime._finish_recording_shutdown = lambda job, _deadline=None: finished.append(job)
        deadline = ShutdownDeadline.after()
        runtime.begin_shutdown_io(deadline)
        self.assertFalse(runtime.poll_shutdown_io(deadline))
        sampling.set_result(None)
        self.assertFalse(runtime.poll_shutdown_io(deadline))
        recording.set_result("kept")
        self.assertTrue(runtime.poll_shutdown_io(deadline))
        self.assertEqual(finished, [recording])
        self.assertTrue(runtime.shutdown(deadline).completed)

    def test_shutdown_io_reports_pending_workers_at_deadline(self):
        runtime = AppRuntime(_Coordinator([]), _ports([], []))
        runtime.player_stats_refresh.stop_sampling = Future
        runtime.vod_capture.begin_stop_for_shutdown = Future
        deadline = ShutdownDeadline.after(0)
        runtime.begin_shutdown_io(deadline)
        self.assertTrue(runtime.poll_shutdown_io(deadline))
        report = runtime.shutdown(deadline)
        self.assertEqual(report.timed_out_resources, ("player_sample", "vod_recorder"))
        self.assertFalse(report.completed)


if __name__ == "__main__":
    unittest.main()
