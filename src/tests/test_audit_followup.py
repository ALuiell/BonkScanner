"""Fixture-only follow-up checks for recording I/O and incremental projections."""
from concurrent.futures import Future
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import random

import pytest
import src  # noqa: F401

from app import config
from app.active_recording_feed import ActiveRecordingFeed
from app.prepared_recording import prepare_loaded_recording
from core.append_history import SnapshotHistory
from core.game_state import RuntimeGameMode
from core.powerup_history import PowerupHistory, PowerupObservation, RecordedEffect
from infra.vod_storage import LoadedVod, VodMetadata, VodSnapshot, VodStatValue, VodRecorder
from projections.live_recording import LiveRecordingProjection, _Caps
from projections.scrubber import CapStep, _absorb_cap_spikes
from projections.powerup_history import PowerupProjection
from tests.support.vod_capture import build_vod_capture


def metadata(path, count=0):
    return VodMetadata(path, "Fixture", "2026-01-01T12:00:00", 10, count*10, count)


def test_header_io_is_async_and_activation_requires_ack(tmp_path):
    recorder = VodRecorder(vods_dir=tmp_path, write_in_background=True)
    entered, release = Event(), Event()
    write = recorder._write_record
    def delayed(record, **kwargs):
        if record["type"] == "metadata":
            entered.set()
            assert release.wait(3)
        return write(record, **kwargs)
    with patch("infra.data_storage.require_profile_write"), patch.object(recorder, "_write_record", delayed):
        try:
            job = recorder.begin_start(seed=1)
            assert entered.wait(1)
            assert recorder.is_starting and not recorder.is_recording
            assert not job.done()
            with pytest.raises(RuntimeError):
                recorder.begin_start(seed=2)
            with pytest.raises(RuntimeError):
                recorder.finish_start(job)
            release.set()
            job.result(timeout=3)
            assert not recorder.is_recording
            recorder.finish_start(job)
            assert recorder.is_recording and not recorder.is_starting
            recorder.stop()
        finally:
            release.set()
            recorder.close()


def test_pending_start_can_be_transferred_to_shutdown_without_activation(tmp_path):
    recorder = VodRecorder(vods_dir=tmp_path, write_in_background=True)
    entered, release = Event(), Event()
    write = recorder._write_record
    def delayed(record, **kwargs):
        if record["type"] == "metadata":
            entered.set()
            assert release.wait(3)
        return write(record, **kwargs)
    with patch("infra.data_storage.require_profile_write"), patch.object(recorder, "_write_record", delayed):
        try:
            start = recorder.begin_start(seed=1)
            assert entered.wait(1)
            stop = recorder.begin_stop_after_start()
            assert recorder.begin_stop() is stop
            assert not recorder.is_recording
            release.set()
            stop.result(timeout=3)
            recorder.finish_stop(stop)
            assert not recorder.is_starting and not recorder.is_finalizing
            assert recorder._file is None and not recorder.is_recording
            assert start.done()
        finally:
            release.set()
            recorder.close()


class DelayedStop:
    def __init__(self):
        self.is_recording = True
        self.job = Future()
        self.starts = []
        self.finished = 0

    def begin_stop(self):
        self.is_recording = False
        return self.job

    def finish_stop(self, job):
        assert job is self.job and job.done()
        self.finished += 1
        return job.result()

    def start(self, *, seed=None, **_):
        self.is_recording = True
        self.starts.append(seed)
        return Path("fixture.jsonl")


def lifecycle(mode):
    return SimpleNamespace(
        state_for_refresh=lambda *_: SimpleNamespace(mode=mode[0]),
        state_or_unknown=lambda *_: SimpleNamespace(mode=mode[0]),
        set_completed=lambda *_: None, mark_completed_on_tracker=lambda: None)


def test_auto_stop_does_not_wait_for_disk_and_preserves_waiting_state():
    recorder, callbacks = DelayedStop(), []
    mode = [RuntimeGameMode.GAME_OVER]
    service, world = build_vod_capture(recorder=recorder, run_lifecycle=lifecycle(mode))
    service.configure_finalization_scheduler(lambda delay, cb: callbacks.append(cb))
    service.player_stats_recording_armed = True
    assert service.sync_run_state() == "waiting"
    assert service.is_finalizing() and recorder.finished == 0
    assert service.sync_run_state() is None
    recorder.job.set_result("kept")
    callbacks.pop(0)()
    assert recorder.finished == 1 and not service.is_finalizing()
    assert service.recording_waiting_mode == RuntimeGameMode.GAME_OVER.value
    assert service.is_recording_armed()


def test_split_reobserves_next_run_after_old_disk_job():
    recorder, callbacks = DelayedStop(), []
    mode, generation, seed = [RuntimeGameMode.IN_GAME], [0], [1]
    service, world = build_vod_capture(
        recorder=recorder, run_lifecycle=lifecycle(mode),
        recording_states=lambda *_: SimpleNamespace(map_seed=seed[0], current_stage_ptr=1, stage_index=0),
        run_timers=lambda *_: 2.0, recording_generation=lambda: generation[0])
    service.player_stats_recording_seed = 1
    service.player_stats_recording_stage_ptr = 1
    service.player_stats_recording_stage_index = 0
    service.configure_finalization_scheduler(lambda delay, cb: callbacks.append(cb))
    generation[0], seed[0] = 1, 2
    assert service.sync_run_state() == "finalizing"
    assert not recorder.starts
    generation[0], seed[0] = 2, 3
    recorder.job.set_result("kept")
    callbacks.pop(0)()
    assert service.sync_run_state() == "started"
    assert recorder.starts == [3]
    assert service.player_stats_recording_seed == 3


def test_unsaved_history_blocks_new_recordings_until_recovered(tmp_path):
    feed = ActiveRecordingFeed()
    path = tmp_path / "failed.jsonl"
    path.write_text("original", encoding="utf-8")
    feed.start(metadata(path))
    feed.append(metadata(path, 1), VodSnapshot(10, 10.0, {}))
    failed = feed.fail_finalize("disk full")
    service, world = build_vod_capture(active_recording_feed=feed)
    for _ in range(4):
        with pytest.raises(RuntimeError, match="awaiting recovery"):
            service.start_recording(seed=2)
    assert world.recorder.start_calls == []
    assert feed.state_for(path) is failed
    assert sum("recover the unsaved" in message for message, _ in world.log) == 1
    with patch("infra.data_storage.require_profile_write"):
        recovered = feed.recover_failed(path)
    assert recovered.exists()
    world.recorder.current_metadata = lambda: metadata(tmp_path / "new.jsonl")
    service.start_recording(seed=2)
    assert len(world.recorder.start_calls) == 1


def test_streaming_cap_lookahead_matches_batch_every_prefix():
    rng = random.Random(245)
    stream = _Caps()
    raw = []
    for i in range(400):
        value = rng.choice((None, 1.0, 2.0, 3.0))
        stream.append(i, value)
        if value is not None:
            if raw and raw[-1].end == i - 1 and raw[-1].value == value:
                raw[-1] = CapStep(raw[-1].start, i, value)
            else:
                raw.append(CapStep(i, i, value))
        assert tuple(stream.steps()) == _absorb_cap_spikes(tuple(raw))


@pytest.mark.parametrize("hours", [1, 3, 10])
def test_live_projections_touch_only_new_snapshot_and_match_batch(hours, tmp_path):
    n = hours * 360
    path = tmp_path / "fixture.jsonl"
    history = SnapshotHistory()
    def make(i):
        return VodSnapshot(i*10, float(i), {"Difficulty": VodStatValue(float(i%50), str(i%50))},
            game_time_seconds=float(i*10), mob_kills=i*3, stage_index=min(i//180,2),
            stage_ptr=min(i//180,2)+1, stage_time_seconds=float(i%180)*10,
            items=("Burgers x2",) if i%3 else (), banishes=("example",) if i>5 else ())
    for i in range(n):
        history = history.append(make(i))
    keys = ("@kills", "@items", "Difficulty", "Powerup Drop Chance")
    previous = prepare_loaded_recording(LoadedVod(metadata(path,n), history), series_keys=keys)
    extended = history.append(make(n))
    old_append = LiveRecordingProjection._append
    with patch.object(LiveRecordingProjection, "_append", autospec=True, side_effect=old_append) as append:
        current = prepare_loaded_recording(LoadedVod(metadata(path,n+1), extended),
                                           series_keys=keys, previous=previous)
        assert append.call_count == 1
    batch = prepare_loaded_recording(LoadedVod(metadata(path,n+1), tuple(extended)), series_keys=keys)
    assert current.scrubber_model == batch.scrubber_model
    assert current.stage_summary == batch.stage_summary
    assert tuple(current.axis_projection.times) == batch.axis_projection.times
    assert tuple(current.axis_projection.positions) == batch.axis_projection.positions
    assert current.time_index.nearest(n*9.25) == batch.time_index.nearest(n*9.25)
    assert previous.scrubber_model.count == n and len(previous.vod.snapshots) == n


@pytest.mark.parametrize("hours", [1, 3, 10])
def test_effect_projection_reuses_structurally_shared_history(hours):
    n = hours * 7200
    history = SnapshotHistory()
    for i in range(n):
        t = i * .5
        history = history.append(PowerupObservation(t,t,t,"fixture",True,
            (RecordedEffect(1,t-(i%20)*.5,t-(i%20)*.5+5),) if i%20<10 else ()))
    previous = PowerupProjection(PowerupHistory(history))
    t = n * .5
    updated_history = history.append(PowerupObservation(t,t,t,"fixture",True,()))
    continuous = PowerupProjection._continuous
    with patch.object(PowerupProjection, "_continuous", side_effect=continuous) as check:
        updated = PowerupProjection(PowerupHistory(updated_history), previous=previous)
        assert check.call_count < 10
    full = PowerupProjection(PowerupHistory(tuple(updated_history)))
    assert updated.intervals == full.intervals
    assert updated.totals(t) == full.totals(t)
    assert updated.counts(t) == full.counts(t)
    assert updated.active(t-.25) == full.active(t-.25)
    assert len(previous.observations) == n


def test_expired_start_header_never_publishes_stale_run(tmp_path):
    recorder = VodRecorder(vods_dir=tmp_path, write_in_background=True)
    feed = ActiveRecordingFeed()
    entered, release = Event(), Event()
    callbacks, generation = [], [0]
    mode, seed = [RuntimeGameMode.IN_GAME], [1]
    service, _ = build_vod_capture(
        recorder=recorder, active_recording_feed=feed, run_lifecycle=lifecycle(mode),
        recording_states=lambda *_: SimpleNamespace(map_seed=seed[0], current_stage_ptr=1, stage_index=0),
        run_timers=lambda *_: 2.0, recording_generation=lambda: generation[0])
    service.configure_finalization_scheduler(lambda delay, cb: callbacks.append(cb))
    write = recorder._write_record
    def delayed(record, **kwargs):
        if record["type"] == "metadata":
            entered.set()
            assert release.wait(3)
        return write(record, **kwargs)
    with patch("infra.data_storage.require_profile_write"), patch.object(recorder, "_write_record", delayed):
        try:
            service.start_recording(seed=1, stage_ptr=1, stage_index=0, run_time_seconds=2.0)
            assert entered.wait(1)
            start = service._start_job
            old_callback = callbacks.pop(0)
            generation[0], seed[0] = 1, 2
            release.set()
            start.result(timeout=3)
            old_callback()
            assert not service.is_starting()
            if service.is_finalizing():
                stop = service._manual_stop_job
                stop.result(timeout=3)
                service._poll_interactive_stop(schedule_next=False, expected_job=stop)
            assert not recorder.is_recording
            assert not service.is_finalizing()
            assert not feed.failed_states()
            assert service.player_stats_recording_seed is None
            old_callback()
            assert not service.is_starting()
        finally:
            release.set()
            recorder.close()


def test_shutdown_gives_failed_history_final_recovery_attempt(tmp_path):
    from app.shutdown import ShutdownDeadline
    from app.vod_library import VodLibrary

    feed = ActiveRecordingFeed()
    path = tmp_path / "failed.jsonl"
    path.write_text("original", encoding="utf-8")
    library = VodLibrary(load_cached=tuple, active_recording_feed=feed,
                         schedule=lambda _: False)
    feed.start(metadata(path))
    feed.append(metadata(path, 1), VodSnapshot(10, 10.0, {}))
    feed.fail_finalize("disk full")
    with patch("infra.data_storage.require_profile_write"):
        assert library.shutdown(ShutdownDeadline.after(3)) == ()
    assert feed.state_for(path) is None
    assert path.read_text(encoding="utf-8") == "original"
    assert len(list(tmp_path.glob("*.jsonl"))) == 2
