"""Regressions for CR-01 through CR-06, using only local synthetic data."""
from functools import partial
from pathlib import Path
from queue import Empty
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import json
import time

import pytest
import src  # noqa: F401

from app.active_recording_feed import ActiveRecordingFeed
from app.settings import ConfigRecordingSettings
from app.shutdown import ShutdownDeadline
from app.vod_library import VodLibrary
from core.powerup_history import PowerupObservation
from infra.recording_disk import PrimaryRecordingWriter, _PrimaryFile
from infra.recording_recovery import RecordingJournal, RecordingRecoveryStore, recovery_directory
from infra.vod_storage import VodRecorder, VodMetadata, VodSnapshot, load_vod
from tests.test_recovery_hardening import assert_child_exited


def test_accepted_tail_is_drained_after_empty_timeout_and_finish(tmp_path):
    store = RecordingRecoveryStore(tmp_path / "primary", tmp_path / "backup")
    token = uuid4().hex
    journal = RecordingJournal(store, token, {
        "type": "metadata", "version": 12, "recovery_id": token,
    }, json.dumps)
    gap, release = Event(), Event()
    original_get = journal._queue.get

    def controlled_get(*args, **kwargs):
        try:
            return original_get(*args, **kwargs)
        except Empty:
            gap.set()
            assert release.wait(5)
            raise

    journal._queue.get = controlled_get
    with patch("infra.data_storage.require_profile_write"):
        try:
            journal.start()
            assert gap.wait(5)
            assert journal.durable == 1
            assert journal.offer(lambda: {"type": "snapshot", "fixture": True})
            journal.finish(False)
            release.set()
            assert journal.wait(5)
            assert journal.accepted == journal.durable == 2
            assert len(journal.path.read_text().splitlines()) == 2
            assert journal.error is None
        finally:
            release.set()
            journal.finish(False)
            if journal.thread.is_alive():
                journal.wait(5)


class HungFinishBackend(_PrimaryFile):
    def __init__(self, directory):
        super().__init__(directory)
        self.hang = False

    def __call__(self, operation, *args):
        if operation == "open":
            self.hang = json.loads(args[1])["name"] == "hang"
        if operation == "finish" and self.hang:
            time.sleep(60)
        return super().__call__(operation, *args)


def test_stalled_primary_finalization_retires_owner_and_allows_next_run(tmp_path):
    primary, secondary = tmp_path / "primary", tmp_path / "backup"
    writer = PrimaryRecordingWriter(primary, timeout=2.5,
                                    factory=partial(HungFinishBackend, primary))
    store = RecordingRecoveryStore(primary, secondary)
    settings = SimpleNamespace(read_minimum_snapshot_count=lambda: 0)
    recorder = VodRecorder(vods_dir=primary, recovery_store=store, settings=settings,
                           write_in_background=True, primary_writer=writer)
    with patch("infra.data_storage.require_recording_primary_owner"), patch(
            "infra.data_storage.require_profile_write"):
        try:
            old_path = recorder.start(name="hang")
            child = writer._worker._child.process.pid
            recorder.observe_powerups(PowerupObservation(1.,1.,1.,"fixture",True))
            job = recorder.begin_stop()
            with pytest.raises(OSError):
                job.result(timeout=10)
            with pytest.raises(OSError):
                recorder.finish_stop(job)
            assert_child_exited(child)
            assert not recorder.is_recording and not recorder.is_finalizing
            assert recorder._journal.wait(3)
            recovered, = store.recover_pending()
            assert len(load_vod(recovered).powerup_history.observations) == 1
            assert not load_vod(recovered).powerup_history.finalized
            assert old_path.exists()
            new_path = recorder.start(name="healthy")
            assert new_path != old_path
            assert writer._worker._child.process.pid != child
            assert recorder.stop() == "kept"
            assert load_vod(new_path).powerup_history.finalized
        finally:
            recorder.close()
            writer.close()


def test_recovery_is_not_blocked_by_primary_index(tmp_path):
    feed = ActiveRecordingFeed()
    store = RecordingRecoveryStore(tmp_path / "primary", tmp_path / "backup")
    entered, release = Event(), Event()
    library = VodLibrary(load_cached=tuple, active_recording_feed=feed,
                         recovery_store=store, schedule=lambda cb: cb())

    def blocked_index():
        entered.set()
        assert release.wait(10)
        return ()

    library._refresh_index = blocked_index
    with patch("infra.data_storage.require_profile_write"):
        try:
            library.ensure_refresh()
            assert entered.wait(3)
            if library._recovery_thread is not None:
                library._recovery_thread.join(3)
            meta = VodMetadata(store.primary / "fixture.jsonl", "Fixture",
                               "2026-01-01", 10, 10, 1, recovery_id=uuid4().hex)
            feed.start(meta)
            feed.append(meta, VodSnapshot(10,10.,{}))
            feed.fail_finalize("fixture unavailable primary")
            library.ensure_failed_recovery()
            assert library._recovery_thread is not None
            library._recovery_thread.join(5)
            library.poll_completed()
            assert not feed.failed_states()
            assert library._thread.is_alive() and library._refreshing
            assert len(list(store.root.glob("*.jsonl"))) == 1
            assert any(v.path.parent == store.root for v in library.index)
        finally:
            release.set()
            library.shutdown(ShutdownDeadline.after(3))


def test_accepted_lost_completion_is_applied_once_on_gui_poll(tmp_path):
    callbacks, scans, paints = [], [], []
    def scan():
        scans.append(len(scans) + 1)
        return (VodMetadata(tmp_path / "fixture.jsonl", str(scans[-1]),
                            "2026-01-01",10,0,0),)

    library = VodLibrary(load_cached=tuple, refresh_index=scan, schedule=callbacks.append)
    library.subscribe(invalidate=lambda:None,repaint=lambda:paints.append(library.index[0].name))
    try:
        library.ensure_refresh()
        library._thread.join(3)
        assert library._refreshing and len(callbacks) == 1
        library.poll_completed()
        assert not library._refreshing and paints == ["1"]
        callbacks.pop(0)()
        assert paints == ["1"]
        library.ensure_refresh()
        library._thread.join(3)
        library.poll_completed()
        assert paints == ["1", "2"]
        callbacks.pop(0)()
        assert paints == ["1", "2"]
    finally:
        library.shutdown(ShutdownDeadline.after(3))


def test_migrated_profile_keeps_the_existing_recovery_directory(tmp_path):
    from app import config
    old = tmp_path / "old" / "stats_recordings"
    new = tmp_path / "new" / "stats_recordings"
    backup = tmp_path / "backup"
    state = {}
    def commit(mutate):
        mutate(state)
        return SimpleNamespace(success=True)
    settings = ConfigRecordingSettings(index_path=tmp_path / "index.json")
    with patch.object(config,"user_config",state), patch.object(config,"update_config",commit), patch(
            "infra.data_storage.profile_read_only_reason",return_value=""):
        identity = settings.recovery_profile_key(old)
        legacy = recovery_directory(old,backup)
        root = recovery_directory(old,backup,profile_key=identity)
        assert root == legacy
        root.mkdir(parents=True)
        token = uuid4().hex
        pending = root / (token + ".pending")
        pending.write_text(json.dumps({"type":"metadata","version":12,
            "name":"Fixture","created_at":"2026-01-01","snapshot_interval_seconds":10,
            "recovery_id":token}) + "\n",encoding="utf-8")
        migrated_state = json.loads(json.dumps(state))
    with patch.object(config,"user_config",migrated_state), patch.object(
            config,"update_config",side_effect=AssertionError("Identity changed")):
        after = settings.recovery_profile_key(new)
        assert after == identity
        relocated = recovery_directory(new,backup,profile_key=after)
        assert relocated == root
    with patch("infra.data_storage.require_profile_write"):
        restored, = RecordingRecoveryStore(new,relocated).recover_pending()
    assert restored.parent == root and load_vod(restored).metadata.recovery_id == token
    assert not pending.exists()

def test_primary_writer_accepts_large_snapshot_and_reloads_it(tmp_path):
    from core.vod_capture import VodCapturePayload
    primary = tmp_path / "primary"
    writer = PrimaryRecordingWriter(primary, timeout=4.)
    recorder = VodRecorder(vods_dir=primary, write_in_background=True,
                           settings=SimpleNamespace(read_minimum_snapshot_count=lambda:0),
                           primary_writer=writer)
    items = tuple("Fixture " + str(i) + "-" + ("x"*100) for i in range(120))
    with patch("infra.data_storage.require_recording_primary_owner"):
        try:
            path = recorder.start(name="Large fixture")
            recorder.capture(VodCapturePayload(stats={},items=items))
            assert recorder.stop() == "kept"
            assert load_vod(path).snapshots[0].items == items
            assert len(path.read_bytes()) > 4096
        finally:
            recorder.close()
            writer.close()


def test_migrated_clone_cannot_take_existing_recovery_owner(tmp_path):
    from infra import data_storage as storage
    first, second = tmp_path / "first", tmp_path / "second"
    backup = tmp_path / "backup"
    first.mkdir()
    second.mkdir()
    backup.mkdir()
    first_context = storage.StorageContext("local",first,first,None,None)
    second_context = storage.StorageContext("local",second,second,None,None)
    first_lock = SimpleNamespace(path=first/storage.DATA_LOCK_NAME)
    second_lock = SimpleNamespace(path=second/storage.DATA_LOCK_NAME)
    with patch.object(storage,"_context",first_context), patch.object(
            storage,"_active_lock",first_lock), patch.object(
            storage,"_profile_recovery_root",None), patch.object(storage,"_profile_recovery_lock",None):
        primary = first/"stats_recordings"
        storage.register_profile_recovery_directory(primary,backup)
        storage.acquire_profile_recovery_lock(primary,backup)
        owned = storage._profile_recovery_lock
        try:
            with patch.object(storage,"_context",second_context), patch.object(
                    storage,"_active_lock",second_lock), patch.object(
                    storage,"_profile_recovery_root",None), patch.object(storage,"_profile_recovery_lock",None):
                new_primary = second/"stats_recordings"
                storage.register_profile_recovery_directory(new_primary,backup)
                with pytest.raises(PermissionError):
                    storage.acquire_profile_recovery_lock(new_primary,backup)
                with pytest.raises(PermissionError):
                    storage.require_profile_write(backup/"recovered.jsonl")
        finally:
            owned.release()
