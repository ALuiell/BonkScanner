"""CR-12/13 acceptance on immutable local recording fixtures."""
from concurrent.futures import Future
from threading import Event
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
import src  # noqa: F401

from app.active_recording_feed import ActiveRecordingFeed
from app.runtime import AppRuntime
from app.shutdown import ShutdownDeadline
from app.vod_library import VodLibrary
from core.powerup_history import PowerupObservation
from infra.recording_recovery import RecordingRecoveryStore
from infra.vod_storage import VodSnapshot, _snapshot_to_record, _dumps_record, load_vod, list_vods, load_vod_metadata
from tests.test_app_runtime import _Coordinator, _ports
from tests.test_review_round2_fixes import active_fixture


def shutdown_fixture(tmp_path):
    runtime = AppRuntime(_Coordinator([]), _ports([], []))
    store = RecordingRecoveryStore(tmp_path/"primary", tmp_path/"backup")
    runtime.vod_recorder.recovery_store = store
    feed = runtime.active_recording_feed
    meta = active_fixture(feed, store.primary/"fixture.jsonl")
    stop = Future()
    runtime.vod_capture.begin_stop_for_shutdown = lambda: stop
    now = [0.]
    deadline = ShutdownDeadline.after(15., clock=lambda: now[0])
    return runtime, store, feed, meta, stop, now, deadline


def test_checkpoint_retries_same_revision_after_transient_backup_failure(tmp_path):
    runtime, store, feed, meta, stop, now, deadline = shutdown_fixture(tmp_path)
    attempts = []
    healthy = [False]
    real_save = store.save_shutdown_checkpoint

    def save(vod):
        attempts.append(vod)
        if not healthy[0]:
            raise OSError("temporary backup error")
        return real_save(vod)

    with patch("infra.data_storage.require_profile_write"), patch.object(
            store, "save_shutdown_checkpoint", save):
        runtime.begin_shutdown_io(deadline)
        first = runtime._shutdown_checkpoint
        with pytest.raises(OSError):
            first[1].result(timeout=3)
        first[4].join(3)
        healthy[0] = True
        now[0] = .25
        assert not runtime.poll_shutdown_io(deadline)
        assert runtime._shutdown_checkpoint is first
        now[0] = .5
        assert not runtime.poll_shutdown_io(deadline)
        second = runtime._shutdown_checkpoint
        assert second is not first and second[0] is first[0]
        path = second[1].result(timeout=5)
        assert len(attempts) == 2
        assert attempts[0].snapshots is attempts[1].snapshots
        assert attempts[0].powerup_history is attempts[1].powerup_history
        for t in (1., 3., 10., 14.):
            now[0] = t
            assert not runtime.poll_shutdown_io(deadline)
        assert len(attempts) == 2
        now[0] = 15.
        assert runtime.poll_shutdown_io(deadline)
        report = runtime.shutdown(deadline)
        second[4].join(3)
        assert "vod_recorder" in report.timed_out_resources
        assert "vod-shutdown-checkpoint" not in report.timed_out_resources
        assert not feed.failed_states()
        assert load_vod(path).metadata.recovery_id == meta.recovery_id
        assert len(load_vod(path).snapshots) == 1


def test_failed_primary_keeps_polling_checkpoint_retry_until_saved(tmp_path):
    runtime, store, feed, meta, stop, now, deadline = shutdown_fixture(tmp_path)
    attempts = []
    real_save = store.save_shutdown_checkpoint

    def save(vod):
        attempts.append(vod)
        if len(attempts) == 1:
            raise OSError("temporary backup error")
        return real_save(vod)

    runtime.vod_capture.stop_recording = lambda **_kwargs: False
    with patch("infra.data_storage.require_profile_write"), patch.object(
            store, "save_shutdown_checkpoint", save):
        runtime.begin_shutdown_io(deadline)
        first = runtime._shutdown_checkpoint
        with pytest.raises(OSError):
            first[1].result(timeout=3)
        first[4].join(3)
        stop.set_exception(OSError("primary failed"))
        now[0] = .25
        assert not runtime.poll_shutdown_io(deadline)
        assert feed.failed_states()
        assert runtime._shutdown_checkpoint is first
        now[0] = .5
        runtime.poll_shutdown_io(deadline)
        second = runtime._shutdown_checkpoint
        path = second[1].result(timeout=5)
        second[4].join(3)
        assert runtime.poll_shutdown_io(deadline)
        assert len(attempts) == 2 and not feed.failed_states()
        assert path.exists() and len(load_vod(path).snapshots) == 1


def test_checkpoint_does_not_retry_running_attempt_or_after_deadline(tmp_path):
    runtime, store, feed, meta, stop, now, deadline = shutdown_fixture(tmp_path)
    entered, release = Event(), Event()
    attempts = []

    def blocked(vod):
        attempts.append(vod)
        entered.set()
        assert release.wait(5)
        raise OSError("still unavailable")

    with patch.object(store, "save_shutdown_checkpoint", blocked):
        try:
            runtime.begin_shutdown_io(deadline)
            assert entered.wait(3)
            first = runtime._shutdown_checkpoint
            for t in (1., 3., 10., 14.):
                now[0] = t
                assert not runtime.poll_shutdown_io(deadline)
                assert runtime._shutdown_checkpoint is first
            now[0] = 15.
            assert runtime.poll_shutdown_io(deadline)
            report = runtime.shutdown(deadline)
            assert "vod-shutdown-checkpoint" in report.timed_out_resources
            assert len(attempts) == 1 and feed.failed_states()
        finally:
            release.set()
            runtime._shutdown_checkpoint[4].join(3)
        runtime._retry_shutdown_checkpoint(deadline)
        assert len(attempts) == 1


def test_confirmed_primary_cancels_future_checkpoint_attempts(tmp_path):
    runtime, store, feed, meta, stop, now, deadline = shutdown_fixture(tmp_path)
    attempts = []

    def fail(vod):
        attempts.append(vod)
        raise OSError("backup temporarily unavailable")

    def finish(**_kwargs):
        feed.finalize(meta)
        return True

    runtime.vod_capture.stop_recording = finish
    with patch.object(store, "save_shutdown_checkpoint", fail):
        runtime.begin_shutdown_io(deadline)
        item = runtime._shutdown_checkpoint
        with pytest.raises(OSError):
            item[1].result(timeout=3)
        item[4].join(3)
        stop.set_result("kept")
        now[0] = 1.
        assert runtime.poll_shutdown_io(deadline)
        assert runtime.shutdown(deadline).completed
        runtime._retry_shutdown_checkpoint(deadline)
        assert len(attempts) == 1


def partial_file(path, token, *, snapshots=(), effects=(), seed=None, torn=False,
                 interleaved=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"type":"metadata","version":12,"name":"Recovered partial: Fixture",
             "created_at":"2026-01-01","snapshot_interval_seconds":10,
             "recovery_id":token,"recovered_partial":True,"run_seed":seed}]
    stats = [_snapshot_to_record(VodSnapshot(value, float(value), {})) for value in snapshots]
    powerups = [PowerupObservation(float(value),float(value),float(value),
                                    "fixture",True).to_record() for value in effects]
    if interleaved:
        from itertools import zip_longest
        rows.extend(row for pair in zip_longest(stats, powerups) for row in pair if row is not None)
    else:
        rows.extend(stats)
        rows.extend(powerups)
    body = "\n".join(_dumps_record(row) for row in rows) + "\n"
    path.write_text(body + ('{"type":"snapshot"' if torn else ""), encoding="utf-8")
    return load_vod_metadata(path)


def test_equal_and_covered_recoveries_choose_deterministic_maximal_history(tmp_path):
    store = RecordingRecoveryStore(tmp_path/"primary", tmp_path/"backup")
    token = uuid4().hex
    a = partial_file(store.root/"recovered-a.jsonl", token, snapshots=(10,20), effects=(1,2,3))
    b = partial_file(store.root/"recovered-b.jsonl", token, snapshots=(10,20), effects=(1,2,3), interleaved=True)
    c = partial_file(store.root/"recovered-c.jsonl", token, snapshots=(10,), effects=(1,))
    before = {x.path:x.path.read_bytes() for x in (a,b,c)}
    assert store.confirmed_recovery_duplicates((c,b,a)) == {b.path:a.path,c.path:a.path}
    assert store.confirmed_recovery_duplicates((a,b,c)) == {b.path:a.path,c.path:a.path}
    assert all(path.read_bytes()==data for path,data in before.items())


def test_recovery_coverage_never_hides_divergent_or_incomparable_histories(tmp_path):
    store = RecordingRecoveryStore(tmp_path/"primary", tmp_path/"backup")
    token = uuid4().hex
    a = partial_file(store.root/"recovered-a.jsonl",token,snapshots=(10,20),effects=(1,))
    b = partial_file(store.root/"recovered-b.jsonl",token,snapshots=(10,),effects=(1,2))
    c = partial_file(store.root/"recovered-c.jsonl",token,snapshots=(10,30),effects=(1,))
    d = partial_file(store.root/"recovered-d.jsonl",token,snapshots=(10,),effects=(1,),seed=99)
    e = partial_file(store.root/"recovered-e.jsonl",uuid4().hex,snapshots=(10,),effects=(1,))
    assert store.confirmed_recovery_duplicates((a,b,c,d,e)) == {}
    # Both streams must match even when counts and identity are identical.
    f = partial_file(store.root/"recovered-f.jsonl",token,snapshots=(10,20),effects=(2,))
    assert store.confirmed_recovery_duplicates((a,f)) == {}


def test_recovery_duplicate_proof_invalidated_when_contents_change(tmp_path):
    store=RecordingRecoveryStore(tmp_path/"primary",tmp_path/"backup")
    token=uuid4().hex
    a=partial_file(store.root/"recovered-a.jsonl",token,snapshots=(10,20))
    b=partial_file(store.root/"recovered-b.jsonl",token,snapshots=(10,20))
    assert store.confirmed_recovery_duplicates((a,b)) == {b.path:a.path}
    # Changed contents with the same identity and number of snapshots.
    b=partial_file(b.path,token,snapshots=(10,30))
    assert store.confirmed_recovery_duplicates((a,b)) == {}


def test_duplicate_recovery_reconciliation_independent_of_blocked_primary(tmp_path):
    store=RecordingRecoveryStore(tmp_path/"primary",tmp_path/"backup")
    feed=ActiveRecordingFeed()
    meta=active_fixture(feed,store.primary/"fixture.jsonl")
    state=feed.active_state
    entered,release=Event(),Event()
    library=VodLibrary(load_cached=tuple,active_recording_feed=feed,recovery_store=store,
                       schedule=lambda cb:cb())
    def blocked():
        entered.set()
        assert release.wait(10)
        return ()
    library._refresh_index=blocked
    with patch("infra.data_storage.require_profile_write"):
        try:
            checkpoint=store.save_shutdown_checkpoint(state.loaded_vod)
            header={"type":"metadata","version":12,"name":"Fixture","created_at":"2026-01-01",
                    "snapshot_interval_seconds":10,"recovery_id":meta.recovery_id}
            pending=store.root/(meta.recovery_id+".pending")
            pending.write_text(_dumps_record(header)+"\n"+_dumps_record(_snapshot_to_record(
                state.snapshots[0]))+"\n",encoding="utf-8")
            library.ensure_refresh()
            assert entered.wait(3)
            library._recovery_thread.join(5)
            library.poll_completed()
            assert library._refreshing and library._thread.is_alive()
            assert len(library._recovered_index)==2
            copies=[entry for entry in library.index if entry.recovered_partial]
            assert len(copies)==1
            assert len(load_vod(copies[0].path).snapshots)==1
            paths={entry.path for entry in library._recovered_index}
            assert checkpoint in paths and all(path.exists() for path in paths)
            # Removing a representative must reveal its surviving peer,
            # without waiting for the still-blocked primary index.
            removed=copies[0].path
            removed.unlink()
            library._next_recovery_poll=0.
            library.ensure_failed_recovery()
            library._recovery_thread.join(5)
            library.poll_completed()
            visible=[entry for entry in library.index if entry.recovered_partial]
            assert len(visible)==1 and visible[0].path!=removed
        finally:
            release.set()
            library.shutdown(ShutdownDeadline.after(3))


def test_cross_volume_recoveries_reconcile_without_finalized_original(tmp_path):
    store=RecordingRecoveryStore(tmp_path/"primary",tmp_path/"backup")
    token=uuid4().hex
    a=partial_file(store.primary/"recovered-fallback.jsonl",token,snapshots=(10,))
    b=partial_file(store.root/"recovered-backup.jsonl",token,snapshots=(10,20))
    library=VodLibrary(load_cached=tuple,refresh_index=lambda:(a,),recovery_store=store,
                       schedule=lambda cb:cb())
    library._recovered_index=(b,)
    try:
        library.ensure_refresh()
        library._thread.join(5)
        library.poll_completed()
        assert tuple(v.path for v in library.index)==(b.path,)
        assert a.path.exists() and b.path.exists()
    finally:
        library.shutdown(ShutdownDeadline.after(3))

def test_torn_recovery_cannot_hide_or_be_hidden(tmp_path):
    store=RecordingRecoveryStore(tmp_path/"primary",tmp_path/"backup")
    token=uuid4().hex
    a=partial_file(store.root/"recovered-a.jsonl",token,snapshots=(10,20))
    b=partial_file(store.root/"recovered-b.jsonl",token,snapshots=(10,20))
    assert store.confirmed_recovery_duplicates((a,b))=={b.path:a.path}
    with a.path.open("ab") as stream:
        stream.write(b'{"type":"snapshot"')
    # Previously cached proof cannot suppress the remaining good copy or
    # the damaged file; both require an independent recovery decision.
    assert store.confirmed_recovery_duplicates((a,b))=={}


def test_combined_duplicate_proof_chains_and_cycles_preserve_visible_history(tmp_path):
    store=RecordingRecoveryStore(tmp_path/"primary",tmp_path/"backup")
    token=uuid4().hex
    a=partial_file(store.root/"recovered-a.jsonl",token,snapshots=(10,))
    b=partial_file(store.root/"recovered-b.jsonl",token,snapshots=(10,20))
    c=partial_file(store.primary/"recovered-c.jsonl",token,snapshots=(10,20,30))
    library=VodLibrary(load_cached=lambda:(c,),refresh_index=tuple,recovery_store=store)
    library._recovered_index=(a,b)
    try:
        library._backup_duplicates={a.path:b.path}
        library._confirmed_duplicates={b.path:c.path}
        assert tuple(v.path for v in library.index)==(c.path,)
        library._confirmed_duplicates={}
        assert {v.path for v in library.index}=={b.path,c.path}
        library._confirmed_duplicates={b.path:a.path}
        assert {v.path for v in library.index}=={a.path,b.path,c.path}
        library._recovered_index=(a,)
        assert {v.path for v in library.index}=={a.path,c.path}
    finally:
        library.shutdown(ShutdownDeadline.after(1))
