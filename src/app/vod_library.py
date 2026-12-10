"""Access to the stored-recordings library, for the UI.

The layering table forbids ``ui/ -> infra/``: the UI must not decide how a
recording is stored or where. ``ui/tabs/compare_runs/`` needs to load a VOD the
user picked, so the dependency goes through here instead of reaching into
``infra/vod_storage`` directly.

Thin on purpose. This is the seam, not a place for logic -- every name here is a
re-export, and adding a decision to one of them is how a seam turns into a
second implementation.

**Library management, not capture.** Loading, renaming, deleting and reindexing
recordings the user already has is this module's scope. Deciding *when* to start
or stop recording is the capture lifecycle, which belongs to ``app/vod_capture.py``
-- keep the two apart, or the UI ends up driving capture through here.

Step 14 widened this from read-only to the four management calls the Recordings
tab makes. It was originally scoped to reading because ``ui/tabs/compare_runs/``
only reads; the Recordings tab renames and deletes as well, and routing those
back through ``infra`` would have reintroduced exactly the edge this exists to
prevent.

Step 21 -- ``VodLibrary``, and why the seam grew a class
=======================================================

The re-exports above stayed thin for six steps. ``VodLibrary`` is the one thing
that is not a re-export, and it is here because of a **measurement**, not a
preference.

The metadata index (``_vod_metadata_index``) was a plain ``MegabonkApp``
attribute read by both the Recordings tab and the Compare Runs tab and written
by one of them. Its refresh completion callback, on the Recordings mixin,
cleared **both** tabs' list signatures and repainted **both** lists, while
``ui/tabs/compare_runs/tab.py`` called back into that same Recordings method to
start the refresh. Two tabs, one cache, a cycle through a shared ``self``.

The measurement that chose this shape (all 30 pieces of tab state, scanned for
production readers outside their own tab module):

* **Every** other name -- ``loaded_vod``, the four ``compare_run_*`` slots, both
  chooser flags, both list signatures, all four generation counters -- has
  **zero** production readers outside its own tab. Their only non-tab mention is
  the single initialising line in ``gui_app.__init__``.
* ``_vod_metadata_index`` and its two refresh guards are the **only** state both
  tabs touch.

So the shared thing is exactly one cache and one refresh cycle, and nothing
else. That is what gets an owner. The two list signatures did *not* move here:
each is read by exactly one tab, and the only reason the other tab wrote it was
to force a repaint after the index changed. Making that a **notification**
instead of a write is what removes the cross-tab edge -- moving both signatures
onto this object would have kept the coupling and merely relocated it, which is
what the roadmap warns the wrong ordering produces.

Notification is two-phase (all subscribers invalidated, *then* all repainted)
because that is what the callback it replaces did: it cleared both signatures
before repainting either. One-phase notification would repaint the Recordings
list while the Compare Runs signature was still stale, which happens to be
harmless today and is exactly the kind of ordering a rewrite silently changes.

Thread marshalling is **injected**, not discovered. The old callback reached for
``self.after`` and ``self._invoker`` off the shared namespace; ``schedule`` is a
constructor argument, so an owner that cannot marshal (a test double, a torn-down
window) is a fact about the caller rather than a ``getattr`` that quietly went
``None``.
"""
from __future__ import annotations

from pathlib import Path
import os
import threading
import time
from weakref import WeakValueDictionary

from infra import vod_storage
from typing import Callable, Sequence

from app import config
from app.active_recording_feed import (
    DISCARDED,
    FINALIZED,
    FINALIZE_FAILED,
    RECORDING,
    ActiveRecordingState,
)
from app.settings import ConfigRecordingSettings
from projections.recording_sort import normalize_recording_sort_mode

from infra.vod_storage import (
    delete_vod,
    delete_vods_below_snapshot_count,
    load_vod,
    rename_vod,
)

_load_cached_vods = vod_storage.load_cached_vods
_refresh_vod_metadata_index = vod_storage.refresh_vod_metadata_index

__all__ = [
    "VodLibrary",
    "delete_vod",
    "delete_vods_below_snapshot_count",
    "load_cached_vods",
    "load_vod",
    "minimum_snapshot_count",
    "refresh_vod_metadata_index",
    "recording_library_open",
    "recording_library_width",
    "recording_sort_mode",
    "recording_timeline_size",
    "rename_vod",
    "set_minimum_snapshot_count",
    "set_recording_library_open",
    "set_recording_library_width",
    "set_recording_sort_mode",
    "set_recording_timeline_size",
]


#: Where the library's sort order is remembered. One key, not two: the
#: Recordings tab and the Compare Runs chooser show the *same* library, and a
#: list that sits third in one and seventh in the other is not flexibility.
RECORDING_SORT_CONFIG_KEY = "RECORDING_SORT_MODE"


def recording_sort_mode() -> str:
    """The saved order, normalised -- an unknown value falls back to newest."""
    return normalize_recording_sort_mode(config.user_config.get(RECORDING_SORT_CONFIG_KEY))


def set_recording_sort_mode(mode: str):
    config.user_config[RECORDING_SORT_CONFIG_KEY] = normalize_recording_sort_mode(mode)
    return config.save_config(config.user_config)


TIMELINE_EXPANDED = "expanded"
TIMELINE_STANDARD = "standard"
TIMELINE_COMPACT = "compact"
RECORDING_TIMELINE_SIZE_CONFIG_KEY = "RECORDING_TIMELINE_SIZE"


def normalize_timeline_size(value: object, *, default: str = TIMELINE_STANDARD) -> str:
    if isinstance(value, str) and value in (TIMELINE_EXPANDED, TIMELINE_STANDARD, TIMELINE_COMPACT):
        return value
    return default


def recording_timeline_size() -> str:
    return normalize_timeline_size(config.user_config.get(RECORDING_TIMELINE_SIZE_CONFIG_KEY))


def set_recording_timeline_size(mode: str):
    mode = normalize_timeline_size(mode)
    return config.update_config(
        lambda candidate: candidate.update({RECORDING_TIMELINE_SIZE_CONFIG_KEY: mode})
    )


#: Where the Recordings tab remembers its library drawer -- whether it is open,
#: and how wide the user dragged it.
#:
#: Deliberately *not* shared with the Compare Runs chooser the way the sort key
#: above is, and the difference is the point: sort order is a property of the
#: library, so two views of one library must agree on it. Open-ness and width
#: are properties of one tab's layout. Compare Runs keeps its own
#: open-on-demand behaviour and reads neither of these.
RECORDING_LIBRARY_OPEN_CONFIG_KEY = "RECORDINGS_LIBRARY_OPEN"
RECORDING_LIBRARY_WIDTH_CONFIG_KEY = "RECORDINGS_LIBRARY_WIDTH"


def recording_library_open() -> bool:
    """Whether the Recordings library drawer was left open. Closed by default."""
    return bool(config.user_config.get(RECORDING_LIBRARY_OPEN_CONFIG_KEY, False))


def set_recording_library_open(is_open: bool):
    config.user_config[RECORDING_LIBRARY_OPEN_CONFIG_KEY] = bool(is_open)
    return config.save_config(config.user_config)


def recording_library_width() -> int | None:
    """The saved drawer width, or ``None`` for "use the layout's default".

    Not clamped here. The bounds are ``RECORDINGS_LIST_MIN/MAX_WIDTH``, which
    live in ``ui/`` and which ``app/`` may not import; the drawer clamps what
    it reads, which is also where a hand-edited config gets caught.
    """
    try:
        width = int(config.user_config.get(RECORDING_LIBRARY_WIDTH_CONFIG_KEY))
    except (TypeError, ValueError):
        return None
    return width if width > 0 else None


def set_recording_library_width(width: int):
    config.user_config[RECORDING_LIBRARY_WIDTH_CONFIG_KEY] = max(0, int(width))
    return config.save_config(config.user_config)


def set_minimum_snapshot_count(value: int, *, on_error=None):
    """Persist the auto-filter threshold through the recording settings.

    Here rather than in ``infra.vod_storage`` beside its reader, because the
    layering table forbids ``ui/ -> infra/`` and this seam is what the
    Recordings tab is allowed to call. The reader is re-exported above for the
    same reason.
    """
    from app.deferred_config import request_config_save

    normalized = max(0, int(value))
    key = ConfigRecordingSettings._MINIMUM_SNAPSHOT_COUNT_KEY
    config.user_config[key] = normalized
    request_config_save((key,), normalized, on_error)


def minimum_snapshot_count() -> int:
    return ConfigRecordingSettings().read_minimum_snapshot_count()


def load_cached_vods(settings=None):
    return _load_cached_vods(settings or ConfigRecordingSettings())


def refresh_vod_metadata_index(settings=None):
    return _refresh_vod_metadata_index(settings or ConfigRecordingSettings())


class VodLibrary:
    """The recording-metadata index, its refresh cycle, and who to tell.

    Constructed once, by ``gui_app.MegabonkApp.__init__``. Both tabs receive
    *this object*; neither holds a reference to the other.
    """

    def __init__(
        self,
        *,
        settings=None,
        load_cached: Callable[[], Sequence] | None = None,
        refresh_index: Callable[[], Sequence] | None = None,
        schedule: Callable[[Callable[[], None]], None] | None = None,
        active_recording_feed=None,
        recovery_store=None,
        recording_start_pending=lambda: False,
    ) -> None:
        self._settings = settings or ConfigRecordingSettings()
        if load_cached is None:
            load_cached = lambda: _load_cached_vods(self._settings)
        self._recover_failed_on_refresh = refresh_index is None
        self._last_recovery_attempts = {}
        self._primary_recovery_thread = None
        self._primary_recovery_requested = threading.Event()
        self._primary_recovery_ready = threading.Event()
        self._next_primary_recovery_poll = 0.0
        self._backup_recovery_started = None
        self._next_recovery_poll = 0.0
        self._shutdown_recovery_attempted = False
        self._recovery_store = recovery_store
        self._recording_start_pending = recording_start_pending
        self._recovery_poll_needed = recovery_store is not None
        if refresh_index is None:
            refresh_index = lambda: _refresh_vod_metadata_index(self._settings)
        self._index = tuple(load_cached())
        self._recovered_index = ()
        self._combined_cache = None
        self._confirmed_duplicates = {}
        self._backup_duplicates = {}
        self._reconcile_requested = False
        self._delivery_lock = threading.Lock()
        self._completed = {}
        self._recovery_thread = None
        self._recovering = False
        self._recovery_generation = 0
        self._active_feed = active_recording_feed
        self._active_state: ActiveRecordingState | None = None
        self._feed_token: int | None = None
        self._refresh_index = refresh_index
        self._schedule = schedule
        self._refreshing = False
        self._index_refresh_started = None
        self._refresh_generation = 0
        self._disposed = False
        self._thread = None
        # Share files that another recording pane already owns. Weak values
        # never keep a closed run's snapshots alive just to warm a cache.
        self._open_recordings: WeakValueDictionary = WeakValueDictionary()
        self._open_recordings_lock = threading.Lock()
        self._subscribers: list[
            tuple[Callable[[], None], Callable[[], None], Callable[[], None] | None]
        ] = []
        self._failure_listeners: list[Callable[[BaseException], None]] = []
        if self._active_feed is not None:
            self._feed_token = self._active_feed.subscribe(
                self._on_active_state,
                lambda callback: self._marshal(callback),
                coalesce_powerups=True,
            )

    @property
    def index(self) -> tuple:
        """The cached metadata, newest known state. Never ``None``."""
        state = self._active_state
        failed = self._active_feed.failed_states() if self._active_feed is not None else ()
        states = {entry.path: entry for entry in failed}
        if state is not None and state.status not in {DISCARDED, FINALIZE_FAILED}:
            states[state.path] = state
        combined = self._combined_index()
        if not states:
            return combined
        result = []
        for metadata in combined:
            current = states.pop(self._path_key(metadata.path), None)
            result.append(current.metadata if current is not None else metadata)
        return (*[entry.metadata for entry in states.values()], *result)

    def _combined_index(self):
        if not self._recovered_index and not self._confirmed_duplicates:
            return self._index
        cached = self._combined_cache
        if (cached is not None and cached[0] is self._index
                and cached[1] is self._recovered_index
                and cached[2] is self._confirmed_duplicates
                and cached[3] is self._backup_duplicates):
            return cached[4]
        entries = {self._path_key(entry.path): entry for entry in self._index}
        entries.update((self._path_key(entry.path), entry) for entry in self._recovered_index)
        # Independent proofs can form chains (a partial backup is covered by
        # another backup that is itself covered by a finalized original).
        # Hide only when the chain reaches a visible, enumerated file; retain
        # every member of an inconsistent/cyclic proof rather than losing it.
        edges = {}
        for proofs in (self._backup_duplicates, self._confirmed_duplicates):
            for copy, target in proofs.items():
                source_key, target_key = self._path_key(copy), self._path_key(target)
                if source_key != target_key and source_key in entries and target_key in entries:
                    edges[source_key] = target_key
        hidden = set()
        for source in edges:
            visited = set()
            node = source
            while node in edges:
                if node in visited:
                    break
                visited.add(node)
                node = edges[node]
            else:
                hidden.add(source)
        combined = tuple(sorted((entry for key, entry in entries.items() if key not in hidden),
                                key=lambda entry: entry.created_at, reverse=True))
        self._combined_cache = (self._index, self._recovered_index, self._confirmed_duplicates,
                                self._backup_duplicates, combined)
        return combined

    @staticmethod
    def _path_key(path):
        return Path(os.path.abspath(path))

    @property
    def active_state(self) -> ActiveRecordingState | None:
        return self._active_state

    def state_for(self, path) -> ActiveRecordingState | None:
        key = self._path_key(path)
        if self._active_feed is not None:
            return self._active_feed.state_for(key)
        state = self._active_state
        if state is not None and state.path == key and state.status != FINALIZE_FAILED:
            return state
        return None

    def is_active_path(self, path) -> bool:
        """Whether storage mutations must be blocked for this in-memory path."""
        if self._recording_start_pending():
            return True  # The primary child may already have created its path.
        state = self.state_for(path)
        return bool(state is not None and state.status in {RECORDING, FINALIZE_FAILED})

    def cleanup_protected(self, path) -> bool:
        if self.is_active_path(path):
            return True
        store = self._recovery_store
        if store is not None:
            key = self._path_key(path)
            root = self._path_key(store.root)
            if key == root or root in key.parents:
                return True
        return False

    def cleanup_candidates(self):
        # Recovered data is deliberately excluded from bulk destruction.
        return tuple(entry for entry in self.index
                     if not getattr(entry, "recovered_partial", False)
                     and not self.cleanup_protected(entry.path))

    def is_live_path(self, path) -> bool:
        state = self.state_for(path)
        return bool(
            state is not None
            and state.status == RECORDING
            and state.path == self._path_key(path)
        )

    def subscribe(
        self,
        *,
        invalidate: Callable[[], None],
        repaint: Callable[[], None],
        live_repaint: Callable[[], None] | None = None,
        failed: Callable[[BaseException], None] | None = None,
    ) -> None:
        """Register one tab's reaction to the index changing.

        ``invalidate`` drops whatever the tab caches about the old index (its
        list signature); ``repaint`` redraws from the new one. They are separate
        because all subscribers are invalidated before any is repainted -- see
        the module header.
        """
        self._subscribers.append((invalidate, repaint, live_repaint))
        if failed is not None:
            self._failure_listeners.append(failed)

    def load_recording(self, path, *, cancelled=None, progress=None):
        """Reuse an unchanged file already held by another recording pane.

        Cache access is short and never covers file parsing or callbacks. Two
        cold requests remain independently cancellable on their own workers.
        Live recordings still use the feed, outside this disk-loading path.
        """
        from app.latest_wins_loader import LoadCancelled

        def check_cancelled():
            if cancelled is not None and cancelled():
                raise LoadCancelled()

        path = Path(path).resolve()

        def signature():
            stat = path.stat()
            return (path, stat.st_mtime_ns, stat.st_size, stat.st_ino)

        check_cancelled()
        before = signature()
        with self._open_recordings_lock:
            cached = self._open_recordings.get(before)
        if cached is not None and signature() == before:
            check_cancelled()
            return cached

        loaded = load_vod(path, cancelled=cancelled, progress=progress)
        check_cancelled()
        try:
            unchanged = signature() == before
        except OSError:
            unchanged = False
        if unchanged:
            with self._open_recordings_lock:
                if not self._disposed:
                    self._open_recordings[before] = loaded
        return loaded

    def _recover_failed_records(self, *, force=False):
        if not self._recover_failed_on_refresh or self._active_feed is None:
            return
        from infra.crash_journal import log_runtime_event
        for failed in self._active_feed.failed_states():
            if self._disposed and not force:
                break
            now = time.monotonic()
            last = self._last_recovery_attempts.get(failed.path)
            if not force and last is not None and now - last < 30:
                continue
            self._last_recovery_attempts[failed.path] = now
            try:
                if self._recovery_store is None:
                    self._active_feed.recover_failed(failed.path)
                else:
                    self._active_feed.recover_failed(failed.path, saver=self._recovery_store.save_failed, lane="backup")
            except Exception as exc:
                if self._recovery_store is not None:
                    self._primary_recovery_requested.set()
                log_runtime_event("recording.recovery_failed", error=type(exc).__name__)
            else:
                self._last_recovery_attempts.pop(failed.path, None)

    def _ensure_primary_recovery(self, *, force=False):
        # One independently owned fallback per primary volume. A stuck
        # fallback never prevents the backup lane from starting another attempt.
        if self._recovery_store is None or self._active_feed is None:
            return
        if self._disposed and not force:
            return
        thread = self._primary_recovery_thread
        if thread is not None and thread.is_alive():
            return
        failed = self._active_feed.failed_states()
        if not failed:
            self._primary_recovery_requested.clear()
            return
        now = time.monotonic()
        backup_stalled = (self._backup_recovery_started is not None
                          and now - self._backup_recovery_started >= 5.0)
        if not force and (now < self._next_primary_recovery_poll
                or not (self._primary_recovery_requested.is_set() or backup_stalled)):
            return
        self._next_primary_recovery_poll = now + 30.0

        def work():
            from infra.crash_journal import log_runtime_event
            for state in failed:
                try:
                    self._active_feed.recover_failed(state.path, lane="primary")
                except Exception as exc:
                    log_runtime_event("recording.primary_recovery_failed", error=type(exc).__name__)
                else:
                    # A GUI-owned completion consumes this even if an older
                    # index callback arrives later.
                    self._primary_recovery_ready.set()
            self._recovery_poll_needed = True

        try:
            self._primary_recovery_thread = threading.Thread(
                target=work, name="vod-primary-recovery", daemon=True)
            self._primary_recovery_thread.start()
        except Exception as exc:
            self._primary_recovery_thread = None
            self._notify_failed(exc)

    def ensure_failed_recovery(self) -> None:
        """Independent recovery lane, driven even while primary indexing stalls."""
        self.poll_completed()
        if self._disposed:
            return
        if (self._confirmed_duplicates and self._index_refresh_started is not None
                and time.monotonic() - self._index_refresh_started >= 5.0):
            # A stalled primary refresh is not evidence that a formerly
            # verified original is still accessible. Retain independent
            # backup-to-backup coverage proofs, not primary-dependent ones.
            self._confirmed_duplicates = {}
            self._notify_index_changed()
        if not self._recover_failed_on_refresh:
            return
        self._ensure_primary_recovery()
        if self._primary_recovery_ready.is_set():
            self._primary_recovery_ready.clear()
            self._reconcile_requested = True
        if self._reconcile_requested and not self._refreshing:
            self._reconcile_requested = False
            self.ensure_refresh()
        failed = self._active_feed is not None and bool(self._active_feed.failed_states())
        if not failed and not self._recovery_poll_needed:
            self._next_recovery_poll = 0.0
            return
        now = time.monotonic()
        if self._recovering or now < self._next_recovery_poll:
            return
        self._next_recovery_poll = now + 30.0
        self._start_recovery()

    def _start_recovery(self, *, force=False):
        if self._recovering or (self._disposed and not force):
            return
        self._recovering = True
        self._backup_recovery_started = time.monotonic()
        self._recovery_generation += 1
        generation = self._recovery_generation

        def work():
            from infra.crash_journal import log_runtime_event
            recovered = None
            try:
                self._recover_failed_records(force=force)
                if self._recovery_store is not None and not force:
                    try:
                        self._recovery_store.recover_pending()
                        self._recovery_poll_needed = self._recovery_store.pending_exists()
                    except PermissionError:
                        self._recovery_poll_needed = False
                    except Exception as exc:
                        self._recovery_poll_needed = True
                        log_runtime_event("recording.recovery_scan_failed", error=type(exc).__name__)
                    rows = tuple(vod_storage.list_vods(self._recovery_store.root))
                    duplicates = self._recovery_store.confirmed_recovery_duplicates(rows, lane="backup")
                    recovered = (rows, duplicates)
                    # Refresh hidden copies periodically even if no journal
                    # is pending, so removal/change of their representative
                    # can reveal the remaining history.
                    self._recovery_poll_needed |= bool(duplicates)
            except Exception as exc:
                self._recovery_poll_needed = True
                log_runtime_event("recording.recovery_lane_failed", error=type(exc).__name__)
            finally:
                self._backup_recovery_started = None
                if force or self._disposed:
                    self._recovering = False
                else:
                    self._post_completion("recovery", generation, recovered, None)

        try:
            self._recovery_thread = threading.Thread(target=work, name="vod-recovery", daemon=True)
            self._recovery_thread.start()
        except Exception as exc:
            self._recovery_thread = None
            self._recovering = False
            self._backup_recovery_started = None
            self._notify_failed(exc)

    def ensure_refresh(self) -> None:
        """Start a primary metadata refresh, never owning the recovery lane."""
        self.poll_completed()
        if self._disposed:
            return
        # Do not drop an explicit backup refresh request just because the
        # primary index lane is occupied.
        if self._recover_failed_on_refresh and self._recovery_store is not None:
            self._recovery_poll_needed = True
        if self._refreshing:
            return
        self._refreshing = True
        self._index_refresh_started = time.monotonic()
        self._refresh_generation += 1
        generation = self._refresh_generation
        self.ensure_failed_recovery()

        def work():
            try:
                vods = tuple(self._refresh_index())
                error = None
                backup = self._recovered_index
                duplicates = {}
                if self._recovery_store is not None:
                    # Never read primary files on the independent recovery lane.
                    copies = (*backup, *(v for v in vods if getattr(v, "recovered_partial", False)))
                    duplicates = self._recovery_store.confirmed_recovery_duplicates(copies, lane="index")
                    duplicates.update(self._recovery_store.confirmed_duplicates(vods, copies))
                payload = (vods, backup, duplicates)
            except Exception as exc:
                payload, error = None, exc
            self._post_completion("index", generation, payload, error)

        try:
            self._thread = threading.Thread(target=work, name="vod-metadata-index", daemon=True)
            self._thread.start()
        except Exception as exc:
            self._thread = None
            self._refreshing = False
            self._index_refresh_started = None
            self._notify_failed(exc)

    def _post_completion(self, lane, generation, result, error):
        if self._disposed:
            return
        item = (generation, result, error)
        with self._delivery_lock:
            self._completed[lane] = item
        try:
            accepted = self._marshal(lambda: self._apply_completion(lane, item))
        except Exception:
            accepted = False
        if not accepted:
            # Keep the previous explicit-rejection behavior. The GUI tick can
            # still take the completed result; no worker-thread UI mutation.
            with self._delivery_lock:
                if self._completed.get(lane) is item:
                    if lane == "index":
                        self._refreshing = False
                    else:
                        self._recovering = False

    def poll_completed(self):
        """GUI-thread fallback for accepted-but-lost completion callbacks."""
        if self._disposed:
            return
        with self._delivery_lock:
            ready = tuple(self._completed.items())
        for lane, item in ready:
            self._apply_completion(lane, item)

    def _apply_completion(self, lane, item):
        with self._delivery_lock:
            if self._completed.get(lane) is not item:
                return
            del self._completed[lane]
        generation, result, error = item
        expected = self._refresh_generation if lane == "index" else self._recovery_generation
        if self._disposed or generation != expected:
            return
        # Keep the guard through subscriber callbacks; repaint may request
        # another refresh and must not recursively launch it.
        if lane == "index":
            self._refreshing = True
        else:
            self._recovering = True
        try:
            before = self.index
            if error is not None:
                self._notify_failed(error)
                if lane == "index":
                    # Stale proof cannot hide a backup when the primary
                    # index could not be refreshed.
                    self._confirmed_duplicates = {}
                else:
                    return
            elif lane == "index":
                vods, proof_backup, duplicates = result
                self._index = vods
                if proof_backup is self._recovered_index:
                    self._confirmed_duplicates = duplicates
                    self._reconcile_requested = False
                else:
                    self._confirmed_duplicates = {}
                    self._reconcile_requested = True
            elif result is not None:
                updated, duplicates = result
                changed = (updated != self._recovered_index or duplicates != self._backup_duplicates
                           or bool(self._confirmed_duplicates))
                # Every successful backup enumeration owns a new snapshot
                # identity, even when metadata values have not changed.
                self._recovered_index = updated
                self._backup_duplicates = duplicates
                self._confirmed_duplicates = {}
                if changed:
                    self._reconcile_requested = True
            elif lane == "recovery":
                # An unreadable recovery volume cannot supply fresh proof.
                self._backup_duplicates = {}
                self._confirmed_duplicates = {}
            state = self._active_state
            if (state is not None and state.status == FINALIZE_FAILED
                    and self._active_feed is not None
                    and self._active_feed.state_for(state.path) is None):
                self._active_state = None
            elif state is not None and state.status == FINALIZED and any(
                    self._path_key(vod.path) == state.path for vod in self._index):
                self._active_state = None
            if self.index == before:
                return
            self._notify_index_changed()
        finally:
            if lane == "index":
                self._refreshing = False
                self._index_refresh_started = None
            else:
                self._recovering = False

    def _notify_index_changed(self):
        subscribers = tuple(self._subscribers)
        callback_error = None
        for invalidate, _, _ in subscribers:
            try:
                invalidate()
            except Exception as exc:
                callback_error = callback_error or exc
        for _, repaint, _ in subscribers:
            try:
                repaint()
            except Exception as exc:
                callback_error = callback_error or exc
        if callback_error is not None:
            self._notify_failed(callback_error)

    def shutdown(self, deadline) -> tuple[str, ...]:
        """Dispose callbacks and allow recovery even if primary index is stuck."""
        if not self._disposed:
            self._disposed = True
            self._refresh_generation += 1
            self._recovery_generation += 1
            if self._feed_token is not None and self._active_feed is not None:
                self._active_feed.unsubscribe(self._feed_token)
                self._feed_token = None
            self._subscribers.clear()
            self._failure_listeners.clear()
            with self._delivery_lock:
                self._completed.clear()

        def alive(thread):
            return thread is not None and callable(getattr(thread, "is_alive", None)) and thread.is_alive()

        pending = []
        # Start the independent fallback before waiting on a stuck backup.
        if not deadline.expired():
            self._ensure_primary_recovery(force=True)
        recovery = self._recovery_thread
        if alive(recovery):
            recovery.join(timeout=deadline.remaining_seconds())
        if alive(recovery):
            pending.append("vod-failed-recovery")
        else:
            self._recovery_thread = None
            self._recovering = False
            if (self._recover_failed_on_refresh and not self._shutdown_recovery_attempted
                    and self._active_feed is not None and self._active_feed.failed_states()
                    and not deadline.expired()):
                self._shutdown_recovery_attempted = True
                self._start_recovery(force=True)
                recovery = self._recovery_thread
                if alive(recovery):
                    recovery.join(timeout=deadline.remaining_seconds())
                if alive(recovery):
                    pending.append("vod-failed-recovery")
                else:
                    self._recovery_thread = None

        primary = self._primary_recovery_thread
        if alive(primary):
            primary.join(timeout=deadline.remaining_seconds())
        if alive(primary):
            pending.append("vod-primary-recovery")
        else:
            self._primary_recovery_thread = None

        thread = self._thread
        if alive(thread):
            thread.join(timeout=deadline.remaining_seconds())
        if alive(thread):
            pending.append("vod-metadata-index")
        else:
            self._thread = None
        self._refreshing = False
        return tuple(pending)

    def _marshal(self, callback: Callable[[], None]) -> bool:
        schedule = self._schedule
        if callable(schedule):
            result = schedule(callback)
            return result is not False
        else:
            callback()
            return True

    def _notify_failed(self, error: BaseException) -> None:
        for listener in tuple(self._failure_listeners):
            try:
                listener(error)
            except Exception:
                # Failure reporting is a Qt/UI boundary too. One disposed or
                # broken listener must not escape the invoker slot or prevent
                # the remaining tabs from receiving future refreshes.
                pass

    def _on_active_state(self, state: ActiveRecordingState) -> None:
        """Merge live metadata without asking storage to rescan the JSONL."""
        if self._disposed:
            return
        before = self.index
        previous = self._active_state
        self._active_state = None if state.status == DISCARDED else state
        # Status-only transitions also affect the LIVE indicator and whether
        # chooser ordering is frozen, even if the last metadata is unchanged.
        status_changed = previous is None or previous.status != state.status
        if self.index != before or status_changed:
            callback_error = None
            for _invalidate, repaint, live_repaint in tuple(self._subscribers):
                try:
                    (live_repaint or repaint)()
                except Exception as exc:  # noqa: BLE001 -- Qt boundary
                    callback_error = callback_error or exc
            if callback_error is not None:
                self._notify_failed(callback_error)
        if state.status in {FINALIZED, DISCARDED, FINALIZE_FAILED}:
            if self._recover_failed_on_refresh:
                self._recovery_poll_needed = self._recovery_store is not None
                self._next_recovery_poll = 0.0
                self.ensure_failed_recovery()
            self.ensure_refresh()
