"""CR-07 through CR-11 regressions; only temporary recording fixtures."""
from concurrent.futures import Future
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import time

import pytest
import src  # noqa: F401

from app.active_recording_feed import ActiveRecordingFeed
from app.runtime import AppRuntime
from app.shutdown import ShutdownDeadline
from app.vod_library import VodLibrary
from core.powerup_history import PowerupObservation
from infra import recording_recovery, vod_storage
from infra.recording_recovery import RecordingRecoveryStore
from infra.vod_storage import VodMetadata, VodSnapshot, load_vod, load_vod_metadata, list_vods
from tests.test_app_runtime import _Coordinator, _ports


def active_fixture(feed, path):
    meta = VodMetadata(path, "Fixture", "2026-01-01", 10, 10, 1,
                       recovery_id=uuid4().hex)
    feed.start(meta)
    feed.append(meta, VodSnapshot(10, 10., {}))
    return meta


def write_fixture(path, token, *, finalized=False, observation_time=1., recovered=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    header = {"type":"metadata", "version":12, "name":"Fixture",
              "created_at":"2026-01-01", "snapshot_interval_seconds":10,
              "recovery_id":token}
    if recovered:
        header["recovered_partial"] = True
    rows = [header, PowerupObservation(observation_time, observation_time,
                                        observation_time,"fixture",True).to_record()]
    if finalized:
        rows.append({"type":"summary","name":"Fixture","duration_seconds":10,
                     "snapshot_count":0,"mob_kills":0})
    path.write_text("\n".join(vod_storage._dumps_record(row) for row in rows) + "\n",
                    encoding="utf-8")
    return load_vod_metadata(path)


def test_shutdown_timeout_preserves_early_checkpoint_and_acknowledges_exact_revision(tmp_path):
    runtime = AppRuntime(_Coordinator([]), _ports([], []))
    store = RecordingRecoveryStore(tmp_path/"primary", tmp_path/"backup")
    runtime.vod_recorder.recovery_store = store
    feed = runtime.active_recording_feed
    meta = active_fixture(feed, store.primary/"fixture.jsonl")
    stop = Future()
    runtime.vod_capture.begin_stop_for_shutdown = lambda: stop
    now = [0.]
    deadline = ShutdownDeadline.after(15., clock=lambda:now[0])
    with patch("infra.data_storage.require_profile_write"):
        runtime.begin_shutdown_io(deadline)
        checkpoint = runtime._shutdown_checkpoint
        assert checkpoint is not None
        saved = checkpoint[1].result(timeout=5)
        assert len(load_vod(saved).snapshots) == 1
        assert feed.active_state is not None
        assert not runtime.poll_shutdown_io(deadline)
        now[0] = 15.
        assert runtime.poll_shutdown_io(deadline)
        report = runtime.shutdown(deadline)
        checkpoint[4].join(3)
        assert "vod_recorder" in report.timed_out_resources
        assert "vod-shutdown-checkpoint" not in report.timed_out_resources
        assert not feed.failed_states() and feed.active_state is None
        assert saved.exists() and load_vod(saved).metadata.recovery_id == meta.recovery_id
        assert not any(name == "vod_recovery" for name, _ in report.errors)


def test_normal_shutdown_removes_only_its_own_checkpoint(tmp_path):
    runtime = AppRuntime(_Coordinator([]), _ports([], []))
    store = RecordingRecoveryStore(tmp_path/"primary", tmp_path/"backup")
    runtime.vod_recorder.recovery_store = store
    feed = runtime.active_recording_feed
    meta = active_fixture(feed, store.primary/"fixture.jsonl")
    with patch("infra.data_storage.require_profile_write"):
        earlier = store.save_failed(feed.active_state.loaded_vod)
        stop = Future()
        runtime.vod_capture.begin_stop_for_shutdown = lambda:stop
        def finish(**kwargs):
            assert kwargs["completed_stop"] is stop
            feed.finalize(meta)
            return True
        runtime.vod_capture.stop_recording = finish
        deadline = ShutdownDeadline.after(15.)
        runtime.begin_shutdown_io(deadline)
        checkpoint = runtime._shutdown_checkpoint
        current = checkpoint[1].result(timeout=5)
        assert current != earlier
        stop.set_result("kept")
        assert runtime.poll_shutdown_io(deadline)
        checkpoint[4].join(3)
        assert not current.exists()
        assert earlier.exists()
        assert runtime.shutdown(deadline).completed


def test_failed_checkpoint_does_not_release_a_different_revision(tmp_path):
    feed = ActiveRecordingFeed()
    meta = active_fixture(feed, tmp_path/"fixture.jsonl")
    old = feed.active_state
    feed.append(meta, VodSnapshot(20, 20., {}))
    failed = feed.fail_finalize("fixture")
    assert not feed.acknowledge_checkpoint(old)
    assert feed.state_for(meta.path) is failed
    assert feed.acknowledge_checkpoint(failed)
    assert not feed.failed_states()


def test_primary_fallback_hang_does_not_hold_backup_retry(tmp_path):
    from app import vod_library as module
    store = RecordingRecoveryStore(tmp_path/"primary", tmp_path/"backup")
    feed = ActiveRecordingFeed()
    meta = active_fixture(feed, store.primary/"fixture.jsonl")
    feed.fail_finalize("primary failure")
    callbacks = []
    library = VodLibrary(load_cached=tuple, active_recording_feed=feed,
                         recovery_store=store, schedule=callbacks.append)
    clock = [10.]
    entered, release = Event(), Event()
    healthy = [False]
    real_require = recording_recovery._require_writable
    real_save = vod_storage.save_recovery_copy
    attempts = []

    def check(primary, root):
        if not healthy[0]:
            attempts.append("backup-failed")
            raise OSError("temporary backup failure")
        return real_require(primary, root)

    def save(vod, *, destination=None, **kwargs):
        if destination is None:
            attempts.append("primary")
            entered.set()
            assert release.wait(10)
            raise OSError("primary unavailable")
        attempts.append("backup")
        return real_save(vod, destination=destination, **kwargs)

    try:
        with patch("infra.data_storage.require_profile_write"), patch.object(
                recording_recovery,"_require_writable",check), patch.object(
                vod_storage,"save_recovery_copy",save), patch.object(
                module,"time",SimpleNamespace(monotonic=lambda:clock[0])):
            library.ensure_failed_recovery()
            library._recovery_thread.join(3)
            library.poll_completed()
            library.ensure_failed_recovery()
            assert entered.wait(3)
            assert feed.failed_states()
            healthy[0] = True
            clock[0] += 31.
            library.ensure_failed_recovery()
            library._recovery_thread.join(5)
            library.poll_completed()
            assert library._primary_recovery_thread.is_alive()
            assert not feed.failed_states()
            copies = list_vods(store.root)
            assert len(copies) == 1 and copies[0].recovery_id == meta.recovery_id
            assert len(load_vod(copies[0].path).snapshots) == 1
            assert "backup" in attempts
            release.set()
            library._primary_recovery_thread.join(3)
    finally:
        release.set()
        library.shutdown(ShutdownDeadline.after(3))


@pytest.mark.parametrize("matching", [True, False])
def test_duplicate_display_requires_full_finalized_primary_coverage(tmp_path, matching):
    primary, backup = tmp_path/"primary", tmp_path/"backup"
    store = RecordingRecoveryStore(primary, backup)
    token = uuid4().hex
    original = write_fixture(primary/"fixture.jsonl", token, finalized=True)
    pending = backup/(token+".pending")
    backup.mkdir()
    header = {"type":"metadata","version":12,"name":"Fixture","created_at":"2026-01-01",
              "snapshot_interval_seconds":10,"recovery_id":token}
    effect_time = 1. if matching else 2.
    effect = PowerupObservation(effect_time,effect_time,effect_time,"fixture",True).to_record()
    pending.write_text(vod_storage._dumps_record(header)+"\n"+vod_storage._dumps_record(effect)+"\n",
                       encoding="utf-8")
    with patch("infra.data_storage.require_profile_write"):
        recovered, = store.recover_pending()
    callbacks = []
    library = VodLibrary(load_cached=tuple, refresh_index=lambda: list_vods(primary),
                         recovery_store=store, schedule=callbacks.append)
    library._recovered_index = tuple(list_vods(backup))
    try:
        library.ensure_refresh()
        library._thread.join(5)
        library.poll_completed()
        assert len(library.index) == (1 if matching else 2)
        assert recovered.exists() and original.path.exists()
        # Even an equal prefix may not hide the backup without a complete
        # primary summary; a subsequent refresh must reveal it.
        write_fixture(original.path, token, finalized=False)
        library.ensure_refresh()
        library._thread.join(5)
        library.poll_completed()
        assert len(library.index) == 2
        assert recovered.exists()
    finally:
        library.shutdown(ShutdownDeadline.after(3))


def test_bulk_cleanup_only_uses_confirmed_paths_and_keeps_recoveries(tmp_path):
    primary, backup = tmp_path/"primary", tmp_path/"backup"
    feed = ActiveRecordingFeed()
    store = RecordingRecoveryStore(primary, backup)
    short = write_fixture(primary/"short.jsonl", uuid4().hex)
    soon_active = write_fixture(primary/"soon-active.jsonl", uuid4().hex)
    recovered_primary = write_fixture(primary/"recovered-original.jsonl",uuid4().hex,recovered=True)
    recovered_backup = write_fixture(backup/"renamed.jsonl",uuid4().hex,recovered=True)
    callbacks = []
    library = VodLibrary(load_cached=lambda:(short, soon_active,recovered_primary),
                         refresh_index=tuple, active_recording_feed=feed,
                         recovery_store=store,schedule=callbacks.append)
    library._recovered_index=(recovered_backup,)
    try:
        preview=library.cleanup_candidates()
        assert set(v.path for v in preview)=={short.path,soon_active.path}
        feed.start(soon_active)
        late = write_fixture(primary/"late.jsonl",uuid4().hex)
        with patch("infra.data_storage.require_profile_write"):
            result=vod_storage.delete_vods_below_snapshot_count(
                1,candidates=preview,is_protected=library.cleanup_protected)
        assert result.removed==1 and result.skipped_active==1
        assert not short.path.exists()
        assert all(v.path.exists() for v in (soon_active,late,recovered_primary,recovered_backup))
    finally:
        library.shutdown(ShutdownDeadline.after(2))


def test_authoritative_guard_works_before_gui_delivery_and_during_start(tmp_path):
    feed=ActiveRecordingFeed()
    queued=[]
    starting=[True]
    library=VodLibrary(load_cached=tuple,refresh_index=tuple,active_recording_feed=feed,
                       schedule=queued.append,recording_start_pending=lambda:starting[0])
    try:
        assert library.is_active_path(tmp_path/"unknown-starting.jsonl")
        starting[0]=False
        meta=active_fixture(feed,tmp_path/"fixture.jsonl")
        assert library.active_state is None and queued
        assert library.is_active_path(meta.path) and library.is_live_path(meta.path)
        feed.fail_finalize("fixture")
        assert library.is_active_path(meta.path) and not library.is_live_path(meta.path)
    finally:
        library.shutdown(ShutdownDeadline.after(1))

def test_shutdown_checkpoint_timeout_keeps_unacknowledged_history(tmp_path):
    runtime = AppRuntime(_Coordinator([]), _ports([], []))
    store = RecordingRecoveryStore(tmp_path/"primary", tmp_path/"backup")
    runtime.vod_recorder.recovery_store = store
    feed = runtime.active_recording_feed
    meta = active_fixture(feed, store.primary/"fixture.jsonl")
    entered, release = Event(), Event()
    def blocked(_vod):
        entered.set()
        assert release.wait(5)
        raise OSError("fixture failed checkpoint")
    stop = Future()
    runtime.vod_capture.begin_stop_for_shutdown=lambda:stop
    now=[0.]
    deadline=ShutdownDeadline.after(15.,clock=lambda:now[0])
    with patch.object(store,"save_shutdown_checkpoint",blocked):
        try:
            runtime.begin_shutdown_io(deadline)
            assert entered.wait(3)
            now[0]=15.
            assert runtime.poll_shutdown_io(deadline)
            report=runtime.shutdown(deadline)
            assert "vod-shutdown-checkpoint" in report.timed_out_resources
            assert feed.state_for(meta.path).status=="finalize_failed"
            assert len(feed.state_for(meta.path).snapshots)==1
            assert any(name=="vod_recovery" for name,_ in report.errors)
        finally:
            release.set()
            runtime._shutdown_checkpoint[4].join(3)


def test_stalled_primary_refresh_reveals_verified_backup(tmp_path):
    from app import vod_library as module
    primary, backup = tmp_path/"primary", tmp_path/"backup"
    store=RecordingRecoveryStore(primary,backup)
    token=uuid4().hex
    original=write_fixture(primary/"fixture.jsonl",token,finalized=True)
    copy=write_fixture(backup/"recovered.jsonl",token,recovered=True)
    entered,release=Event(),Event()
    blocked=[False]
    def scan():
        if blocked[0]:
            entered.set()
            assert release.wait(5)
        return (original,)
    callbacks=[]
    library=VodLibrary(load_cached=tuple,refresh_index=scan,recovery_store=store,
                       schedule=callbacks.append)
    library._recovered_index=(copy,)
    now=[0.]
    try:
        with patch.object(module,"time",SimpleNamespace(monotonic=lambda:now[0])):
            library.ensure_refresh()
            library._thread.join(3)
            library.poll_completed()
            assert len(library.index)==1
            blocked[0]=True
            library.ensure_refresh()
            assert entered.wait(3)
            now[0]=6.
            library.ensure_failed_recovery()
            assert library._refreshing and len(library.index)==2
    finally:
        release.set()
        library.shutdown(ShutdownDeadline.after(3))

def test_legacy_recovery_marker_upgrade_preserves_preexisting_identical_copy(tmp_path):
    primary, backup = tmp_path/"primary",tmp_path/"backup"
    backup.mkdir()
    token=uuid4().hex
    header={"type":"metadata","version":12,"name":"Fixture","created_at":"2026-01-01",
            "snapshot_interval_seconds":10,"recovery_id":token}
    effect=PowerupObservation(1.,1.,1.,"fixture",True).to_record()
    encode=vod_storage._dumps_record
    pending=backup/(token+".pending")
    pending.write_text(encode(header)+"\n"+encode(effect)+"\n",encoding="utf-8")
    target=backup/f"recovered-{token}-journal.jsonl"
    prior=dict(header,name="Recovered partial: Fixture")
    target.write_text(encode(prior)+"\n"+encode(effect)+"\n",encoding="utf-8")
    before=target.read_bytes()
    store=RecordingRecoveryStore(primary,backup)
    with patch("infra.data_storage.require_profile_write"):
        assert store.recover_pending()==(target,)
        assert not pending.exists() and target.read_bytes()==before
        renamed=vod_storage.rename_vod(target,"Renamed backup")
        assert renamed.recovered_partial
        assert load_vod(renamed.path).metadata.recovered_partial
