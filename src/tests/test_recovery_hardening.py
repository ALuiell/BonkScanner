"""Local fixture-only acceptance of process recovery and durable VOD recovery."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
import json
import os
import pickle
import subprocess
import sys
import time
from uuid import uuid4

import pytest
import src  # noqa: F401

from app.player_stats_source import FullPlayerSample
from app.active_recording_feed import ActiveRecordingFeed
from core.powerup_history import PowerupObservation
from infra.restartable_worker import RestartableProcessWorker, WorkerDeadlineExceeded, WorkerProcessError
from infra.recording_recovery import RecordingRecoveryStore
from infra.vod_storage import VodRecorder, VodSnapshot, VodMetadata, load_vod, _dumps_record


class FixtureBackend:
    def __call__(self, operation):
        if operation == "delay":
            time.sleep(60)
        if operation == "exit":
            os._exit(7)
        return os.getpid(), operation


def assert_child_exited(pid):
    if os.name != "nt":
        return
    import win32api
    import win32con
    import win32event
    import pywintypes
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    except pywintypes.error as exc:
        if exc.winerror == 87:
            return  # process no longer exists
        raise
    try:
        assert win32event.WaitForSingleObject(handle, 1500) == win32event.WAIT_OBJECT_0
    finally:
        handle.Close()


def test_real_child_timeout_reaps_before_replacement():
    worker = RestartableProcessWorker(FixtureBackend, timeout_seconds=2.5, name="fixture-supervisor")
    try:
        first, _ = worker.submit("first").result(timeout=8)
        with pytest.raises(WorkerDeadlineExceeded):
            worker.submit("delay").result(timeout=8)
        second, value = worker.submit("second").result(timeout=8)
        assert first != second
        assert_child_exited(first)
        assert value == "second"
        with pytest.raises(WorkerProcessError):
            worker.submit("exit").result(timeout=8)
        third, _ = worker.submit("third").result(timeout=8)
        assert third != second
        assert_child_exited(second)
        assert worker.submit("reuse").result(timeout=8)[0] == third
    finally:
        assert worker.begin_close().result(timeout=5) is True


def test_closing_active_child_does_not_wait_for_its_operation():
    worker = RestartableProcessWorker(FixtureBackend, timeout_seconds=60.0, name="fixture-close")
    try:
        worker.submit("ready").result(timeout=8)
        pending = worker.submit("delay")
        deadline = time.monotonic() + 2
        while not pending.running() and time.monotonic() < deadline:
            time.sleep(.01)
        assert pending.running()
        assert worker.begin_close().result(timeout=4) is True
        with pytest.raises(WorkerProcessError):
            pending.result(timeout=1)
    finally:
        worker.begin_close().result(timeout=5)


def test_sample_crosses_local_pipe_without_losing_immutability():
    sample = FullPlayerSample({"fixture": 1}, (), True, (), False, (), False, (),
                              False, (), False, 1., 2., None, 3, 4, 5, 6, 0, (), False, False)
    copied = pickle.loads(pickle.dumps(sample))
    assert copied == sample
    with pytest.raises(TypeError):
        copied.stats["fixture"] = 2


def header(token):
    return {"type": "metadata", "version": 12, "name": "Fixture",
            "created_at": "2026-01-01T00:00:00", "snapshot_interval_seconds": 10,
            "recovery_id": token}


def wait_durable(journal, count):
    deadline = time.monotonic() + 8
    while journal.durable < count and time.monotonic() < deadline:
        if journal.error:
            pytest.fail(journal.error)
        time.sleep(.01)
    assert journal.durable == count


def test_journal_survives_primary_failure_and_is_recoverable(tmp_path):
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    store = RecordingRecoveryStore(primary, secondary)
    recorder = VodRecorder(vods_dir=primary, recovery_store=store, write_in_background=True)
    with patch("infra.data_storage.require_profile_write"):
        try:
            original = recorder.start(name="Fixture")
            journal = recorder._journal
            wait_durable(journal, 1)
            with patch.object(recorder, "_write_record", side_effect=OSError("primary unavailable")):
                recorder.observe_powerups(PowerupObservation(1., 1., 1., "fixture", True))
                wait_durable(journal, 2)
                with pytest.raises(OSError):
                    recorder.stop()
            assert journal.wait(3)
            assert journal.path.exists()
            before = original.read_bytes()
            recovered, = store.recover_pending()
            assert original.read_bytes() == before
            loaded = load_vod(recovered)
            assert loaded.metadata.recovery_id == journal.token
            assert len(loaded.powerup_history.observations) == 1
            assert not loaded.powerup_history.finalized
            assert not journal.path.exists()
            assert store.recover_pending() == ()
        finally:
            recorder.close()


def test_active_journal_is_not_promoted_and_clean_stop_removes_it(tmp_path):
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    store = RecordingRecoveryStore(primary, secondary)
    recorder = VodRecorder(vods_dir=primary, recovery_store=store, write_in_background=True)
    with patch("infra.data_storage.require_profile_write"):
        try:
            recorder.start(name="Fixture")
            journal = recorder._journal
            recorder.observe_powerups(PowerupObservation(1., 1., 1., "fixture", True))
            wait_durable(journal, 2)
            assert store.recover_pending() == ()
            assert journal.path.exists()
            recorder.stop()
            assert journal.wait(3)
            assert not journal.path.exists()
            assert not list(secondary.glob("*.jsonl"))
        finally:
            recorder.close()


def test_orphan_only_complete_lines_and_no_overwrite(tmp_path):
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    secondary.mkdir()
    token = uuid4().hex
    store = RecordingRecoveryStore(primary, secondary)
    journal = secondary / (token + ".pending")
    complete = (_dumps_record(header(token)) + "\n" +
        _dumps_record(PowerupObservation(1.,1.,1.,"fixture",True).to_record()) + "\n").encode()
    journal.write_bytes(complete + b'{"type":"powerup_sample"')
    target = secondary / f"recovered-{token}-journal.jsonl"
    target.write_bytes(b"unrelated file")
    with patch("infra.data_storage.require_profile_write"):
        assert store.recover_pending() == ()
        assert target.read_bytes() == b"unrelated file"
        assert journal.exists()
        target.unlink()
        assert store.recover_pending() == (target,)
        assert len(load_vod(target).powerup_history.observations) == 1
        assert not journal.exists()


def test_memory_copy_is_saved_on_secondary_when_primary_unavailable(tmp_path):
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    primary.mkdir()
    path = primary / "fixture.jsonl"
    token = uuid4().hex
    feed = ActiveRecordingFeed()
    m = VodMetadata(path, "Fixture", "2026-01-01T00:00:00", 10, 0, 0, recovery_id=token)
    feed.start(m)
    feed.append(m, VodSnapshot(10, 10., {}))
    feed.fail_finalize("disk unavailable")
    store = RecordingRecoveryStore(primary, secondary)
    with patch("infra.data_storage.require_profile_write"):
        recovered = feed.recover_failed(path, saver=store.save_failed)
        assert recovered.parent == secondary
        assert len(load_vod(recovered).snapshots) == 1
        assert not feed.failed_states()

def test_forced_exit_leaves_fsynced_recovery_prefix(tmp_path):
    script = tmp_path / "crash_fixture.py"
    script.write_text("""
import json, os, sys, time
from pathlib import Path
from infra.recording_recovery import RecordingRecoveryStore
root, token = Path(sys.argv[1]), sys.argv[2]
store = RecordingRecoveryStore(root / "primary", root / "secondary")
journal = store.begin(token, {
    "type": "metadata", "version": 12, "name": "Crash fixture",
    "created_at": "2026-01-01T00:00:00", "snapshot_interval_seconds": 10,
    "recovery_id": token,
}, lambda record: json.dumps(record, separators=(",", ":")))
assert journal.offer(lambda: {
    "type": "powerup_sample", "captured_at": 1.0, "my_time": 1.0,
    "axis_time": 1.0, "run_id": "fixture", "valid": True, "effects": []
})
deadline = time.monotonic() + 8
while journal.durable < 2 and time.monotonic() < deadline:
    assert not journal.error, journal.error
    time.sleep(.01)
assert journal.durable == 2
os._exit(0)
""", encoding="utf-8")
    token = uuid4().hex
    proc = subprocess.run([sys.executable, "-B", str(script), str(tmp_path), token],
                          capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    store = RecordingRecoveryStore(primary, secondary)
    assert (secondary / (token + ".pending")).exists()
    assert not primary.exists()
    with patch("infra.data_storage.require_profile_write"):
        recovered, = store.recover_pending()
    vod = load_vod(recovered)
    assert len(vod.powerup_history.observations) == 1
    assert vod.metadata.recovery_id == token
    assert not vod.powerup_history.finalized


def test_recovery_destination_requires_the_owning_profile_lock(tmp_path):
    from dataclasses import replace
    from types import SimpleNamespace
    from infra import data_storage as storage
    profile = tmp_path / "profile"
    primary, secondary = profile / "stats_recordings", tmp_path / "secondary"
    profile.mkdir()
    secondary.mkdir()
    context = storage.StorageContext("local", profile, profile, None, None)
    lock = SimpleNamespace(path=profile / storage.DATA_LOCK_NAME)
    with patch.object(storage, "_context", context), patch.object(storage, "_active_lock", lock), patch.object(
            storage, "_profile_recovery_root", None), patch.object(
            storage, "_profile_recovery_lock", None):
        storage.register_profile_recovery_directory(primary, secondary)
        storage.acquire_profile_recovery_lock(primary, secondary)
        recovery_lock = storage._profile_recovery_lock
        try:
            # Authorization must not resolve the unavailable primary volume.
            with patch.object(storage, "_normalized_path", side_effect=AssertionError("primary probe")):
                storage.require_recording_recovery_write(primary, secondary)
                storage.require_profile_write(secondary / "recovered.jsonl")
            with patch.object(storage, "_context", replace(context, read_only=True)):
                with pytest.raises(PermissionError):
                    storage.require_recording_recovery_write(primary, secondary)
                with pytest.raises(PermissionError):
                    storage.require_profile_write(secondary / "recovered.jsonl")
            with patch.object(storage, "_active_lock", None):
                with pytest.raises(PermissionError):
                    storage.require_recording_recovery_write(primary, secondary)
        finally:
            recovery_lock.release()


def test_memory_recovery_deduplicates_only_identical_durable_prefix(tmp_path):
    from infra.vod_storage import _snapshot_to_record
    primary, secondary = tmp_path / "primary", tmp_path / "secondary"
    secondary.mkdir()
    token = uuid4().hex
    store = RecordingRecoveryStore(primary, secondary)
    m = VodMetadata(primary / "fixture.jsonl", "Fixture", "2026-01-01T00:00:00", 10, 10, 1,
                    recovery_id=token)
    snap = VodSnapshot(10, 10., {})
    feed = ActiveRecordingFeed()
    feed.start(m)
    feed.append(m, snap)
    feed.fail_finalize("disk failure")
    journal = secondary / (token + ".pending")
    journal.write_text(_dumps_record(header(token)) + "\n" + _dumps_record(_snapshot_to_record(snap)) + "\n",
                       encoding="utf-8")
    with patch("infra.data_storage.require_profile_write"):
        saved = feed.recover_failed(m.path, saver=store.save_failed)
        assert store.recover_pending() == (saved,)
    assert not journal.exists()
    assert list(secondary.glob("*.jsonl")) == [saved]


def test_child_bootstrap_is_read_only_and_does_not_initialize_profile(tmp_path):
    script = tmp_path / "worker_fixture.py"
    script.write_text("""
from pathlib import Path
import sys
from functools import partial
from infra.data_storage import StorageContext
from app.player_sample_worker import _SampleBackend
from infra.restartable_worker import RestartableProcessWorker

class Fixture:
    def __init__(self, context):
        self.backend = _SampleBackend(context)
    def __call__(self):
        from infra import data_storage
        return data_storage.storage_context().read_only, data_storage._active_lock is None
    def close(self):
        self.backend.close()

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    profile = Path(sys.argv[1])
    context = StorageContext("source", profile, profile, None, None)
    worker = RestartableProcessWorker(partial(Fixture, context), timeout_seconds=8)
    try:
        assert worker.submit().result(timeout=12) == (True, True)
    finally:
        worker.begin_close().result(timeout=5)
""", encoding="utf-8")
    profile = tmp_path / "profile-not-created"
    proc = subprocess.run([sys.executable, "-B", str(script), str(profile)],
                          capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not profile.exists()
