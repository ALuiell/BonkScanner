"""Regression cases from the 2026-12-09 engineering audit; fixture-only."""
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import src  # noqa: F401

from app import config
from app.active_recording_feed import ActiveRecordingFeed, FINALIZE_FAILED
from app.deferred_config import DeferredConfigSaves
from app.latest_wins_loader import LoadCancelled
from app.prepared_recording import prepare_loaded_recording
from app.snapshot_history import SnapshotHistory
from app.vod_library import VodLibrary
from infra.overlay_server import LocalOverlayServer
from infra.vod_storage import LoadedVod, VodMetadata, VodSnapshot, load_vod
from core.powerup_history import PowerupHistory
from tests.support.vod_capture import build_vod_capture


def metadata(path, count=0):
    return VodMetadata(path, "Fixture", "2026-01-01T12:00:00", 10, count * 10, count)


def snapshot(i):
    return VodSnapshot(i * 10, float(i), {}, game_time_seconds=i * 10.0)


def test_history_shares_prefix_and_preserves_all_old_revisions():
    history = SnapshotHistory()
    old = {}
    for i in range(10_000):
        history = history.append(i)
        if i in (0, 62, 63, 64, 4095):
            old[i] = history
    assert tuple(history) == tuple(range(10_000))
    assert history[-1] == 9999
    assert history[62:67] == (62, 63, 64, 65, 66)
    assert history[::-1000] == tuple(range(9999, -1, -1000))
    for i, version in old.items():
        assert tuple(version) == tuple(range(i + 1))
    assert len(history._tail) < 64
    assert len(history._roots) < 15


def test_recovery_is_non_destructive_and_releases_only_verified_history(tmp_path):
    path = tmp_path / "original.jsonl"
    path.write_text("partial original", encoding="utf-8")
    feed = ActiveRecordingFeed()
    library = VodLibrary(load_cached=tuple, refresh_index=tuple, active_recording_feed=feed)
    feed.start(metadata(path))
    feed.append(metadata(path, 1), snapshot(1))
    failed = feed.fail_finalize("disk error")
    second = tmp_path / "second.jsonl"
    feed.start(metadata(second))
    assert library.is_active_path(path)
    assert library.state_for(path) is failed
    assert path.resolve() in {m.path for m in library.index}
    with patch("infra.data_storage.require_profile_write"), patch("infra.vod_storage.os.link", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            feed.recover_failed(path)
    assert feed.state_for(path) is failed
    assert not list(tmp_path.glob("*.tmp"))
    with patch("infra.data_storage.require_profile_write"):
        recovered = feed.recover_failed(path)
    assert path.read_text(encoding="utf-8") == "partial original"
    assert recovered != path
    assert feed.state_for(path) is None
    loaded = load_vod(recovered)
    assert len(loaded.snapshots) == 1
    assert loaded.snapshots[0].elapsed_seconds == 10
    assert not loaded.powerup_history.finalized


def test_preparation_cooperatively_cancels_large_fixture(tmp_path):
    snapshots = tuple(snapshot(i) for i in range(2000))
    vod = LoadedVod(metadata(tmp_path / "fixture.jsonl", len(snapshots)), snapshots)
    count = 0
    def cancelled():
        nonlocal count
        count += 1
        return count >= 4
    with pytest.raises(LoadCancelled):
        prepare_loaded_recording(vod, cancelled=cancelled)
    assert count == 4
    normal = prepare_loaded_recording(vod)
    checked = prepare_loaded_recording(vod, cancelled=lambda: False)
    assert normal.scrubber_model == checked.scrubber_model
    assert normal.stage_summary == checked.stage_summary
    assert normal.time_index == checked.time_index
    assert normal.axis_projection.times is normal.time_index.times


class DelayedRecorder:
    def __init__(self):
        self.is_recording = True
        self.job = Future()
        self.calls = 0
        self.finished = 0

    def begin_stop(self):
        self.calls += 1
        self.is_recording = False
        return self.job

    def finish_stop(self, job):
        assert job is self.job and job.done()
        self.finished += 1
        return job.result()


def test_interactive_stop_never_waits_for_writer_and_repeated_click_is_inert():
    recorder = DelayedRecorder()
    now = [0.0]
    queued = []
    service, world = build_vod_capture(recorder=recorder, clock=lambda: now[0])
    service.configure_finalization_scheduler(lambda delay, callback: queued.append(callback))
    with patch.object(config, "AUTO_START_RECORDING", False):
        service.toggle_recording()
        assert service.is_finalizing()
        assert recorder.calls == 1 and recorder.finished == 0
        service.toggle_recording()
        assert recorder.calls == 1
        assert service.sync_run_state() is None
        now[0] = 16
        queued.pop(0)()
        assert any("waiting for disk" in text for text, _ in world.log)
        recorder.job.set_result("kept")
        queued.pop(0)()
        assert not service.is_finalizing()
        assert recorder.finished == 1
        assert len(world.snapshot_resets) == 1


def test_shutdown_takes_ownership_of_the_same_recording_job():
    recorder = DelayedRecorder()
    queued = []
    service, world = build_vod_capture(recorder=recorder)
    service.configure_finalization_scheduler(lambda delay, callback: queued.append(callback))
    with patch.object(config, "AUTO_START_RECORDING", False):
        service.toggle_recording()
        assert service.begin_stop_for_shutdown() is recorder.job
        recorder.job.set_exception(OSError("disk error"))
        queued.pop(0)()
        assert recorder.finished == 0
        service.stop_recording(completed_stop=recorder.job, finalize_snapshot=False,
                               refresh_live_stats=False, refresh_library=False)
    assert recorder.finished == 1
    assert not service.is_finalizing()
    assert any("disk error" in text for text, _ in world.log)


def test_overlay_stop_bounds_all_cleanup_and_does_not_replace_pending_owner():
    gate = Event()
    entered = Event()
    calls = []
    class DelayedServer:
        def shutdown(self):
            calls.append("shutdown")
            entered.set()
            gate.wait(3)
        def server_close(self):
            calls.append("close")
    server = LocalOverlayServer()
    server._server = DelayedServer()
    try:
        assert server.stop(timeout_seconds=.01) is False
        assert entered.wait(1)
        assert server.stop(timeout_seconds=.01) is False
        assert calls == ["shutdown"]
        with pytest.raises(RuntimeError):
            server.start()
    finally:
        gate.set()
    assert server.stop(timeout_seconds=2) is True
    assert calls == ["shutdown", "close"]


def test_overlay_stop_failure_is_not_success():
    def fail():
        raise OSError("cleanup error")
    server = LocalOverlayServer()
    server._server = SimpleNamespace(shutdown=fail, server_close=lambda: None)
    assert server.stop() is False
    assert "cleanup error" in server.last_error


def test_deferred_config_has_a_maximum_batch_age():
    saver = DeferredConfigSaves(delay=.3, max_age=1.0)
    with patch("app.deferred_config.threading.Thread"), patch("app.deferred_config.time.monotonic") as clock:
        for t in (0.0, .2, .4, .6, .8, .99, 1.2):
            clock.return_value = t
            saver.request(("a",), t)
        assert saver._due == 1.0
        assert saver._pending["a"][0] == 1.2
