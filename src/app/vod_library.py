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
    ) -> None:
        self._settings = settings or ConfigRecordingSettings()
        if load_cached is None:
            load_cached = lambda: _load_cached_vods(self._settings)
        self._recover_failed_on_refresh = refresh_index is None
        self._last_recovery_attempts = {}
        self._next_recovery_poll = 0.0
        self._shutdown_recovery_attempted = False
        self._recovery_store = recovery_store
        self._recovery_poll_needed = recovery_store is not None
        if refresh_index is None:
            refresh_index = lambda: _refresh_vod_metadata_index(self._settings)
        self._index = tuple(load_cached())
        self._active_feed = active_recording_feed
        self._active_state: ActiveRecordingState | None = None
        self._feed_token: int | None = None
        self._refresh_index = refresh_index
        self._schedule = schedule
        self._refreshing = False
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
        if not states:
            return self._index
        result = []
        for metadata in self._index:
            current = states.pop(Path(metadata.path).resolve(), None)
            result.append(current.metadata if current is not None else metadata)
        return (*[entry.metadata for entry in states.values()], *result)

    @property
    def active_state(self) -> ActiveRecordingState | None:
        return self._active_state

    def state_for(self, path) -> ActiveRecordingState | None:
        key = Path(path).resolve()
        if self._active_feed is not None:
            failed = self._active_feed.state_for(key)
            if failed is not None and failed.status == FINALIZE_FAILED:
                return failed
        state = self._active_state
        if state is not None and state.path == key and state.status != FINALIZE_FAILED:
            return state
        return None

    def is_active_path(self, path) -> bool:
        """Whether storage mutations must be blocked for this in-memory path."""
        state = self.state_for(path)
        return bool(state is not None and state.status in {RECORDING, FINALIZE_FAILED})

    def is_live_path(self, path) -> bool:
        state = self._active_state
        return bool(
            state is not None
            and state.status == RECORDING
            and state.path == Path(path).resolve()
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
                    self._active_feed.recover_failed(failed.path, saver=self._recovery_store.save_failed)
            except Exception as exc:
                log_runtime_event("recording.recovery_failed", error=type(exc).__name__)
            else:
                self._last_recovery_attempts.pop(failed.path, None)

    def ensure_failed_recovery(self) -> None:
        # The regular runtime tick calls this even with both library tabs hidden.
        if self._disposed or not self._recover_failed_on_refresh:
            return
        failed = self._active_feed is not None and bool(self._active_feed.failed_states())
        if not failed and not self._recovery_poll_needed:
            self._next_recovery_poll = 0.0
            return
        now = time.monotonic()
        if self._refreshing or now < self._next_recovery_poll:
            return
        self._next_recovery_poll = now + 30.0
        self.ensure_refresh()

    def ensure_refresh(self) -> None:
        """Start a metadata refresh unless one is already in flight.

        Called from both tabs' list repaints, so it is entered far more often
        than it does anything. The in-flight guard is what makes that cheap --
        and, because the repaint that follows a completed refresh calls straight
        back in here, it is also what stops the cycle from recursing.
        """
        if self._disposed or self._refreshing:
            return
        self._refreshing = True
        self._refresh_generation += 1
        generation = self._refresh_generation

        def work() -> None:
            self._recover_failed_records()
            recovered_vods = ()
            if self._recovery_store is not None:
                from infra.crash_journal import log_runtime_event
                try:
                    self._recovery_store.recover_pending()
                    self._recovery_poll_needed = self._recovery_store.pending_exists()
                except PermissionError:
                    # A second read-only window may browse published recovery
                    # files but cannot promote or delete any pending journal.
                    self._recovery_poll_needed = False
                except Exception as exc:
                    self._recovery_poll_needed = True
                    log_runtime_event("recording.recovery_scan_failed", error=type(exc).__name__)
                try:
                    recovered_vods = tuple(vod_storage.list_vods(self._recovery_store.root))
                except Exception as exc:
                    log_runtime_event("recording.recovery_list_failed", error=type(exc).__name__)
            try:
                vods = self._refresh_index()
                error = None
            except Exception as exc:  # noqa: BLE001 -- reported to the tab
                # A failed primary index must not hide a durable recovery.
                vods = self._index if recovered_vods else []
                error = exc
            if recovered_vods:
                entries = {entry.path.resolve(): entry for entry in vods}
                entries.update((entry.path.resolve(), entry) for entry in recovered_vods)
                vods = sorted(entries.values(), key=lambda entry: entry.created_at, reverse=True)
                error = None

            def apply_result() -> None:
                if self._disposed or generation != self._refresh_generation:
                    return
                callback_error = None
                try:
                    if error is not None:
                        self._notify_failed(error)
                        return
                    before = self.index
                    self._index = tuple(vods)
                    state = self._active_state
                    if (state is not None and state.status == FINALIZE_FAILED
                            and self._active_feed is not None
                            and self._active_feed.state_for(state.path) is None):
                        self._active_state = None
                        state = None
                    if state is not None and state.status == FINALIZED:
                        if any(
                            Path(vod.path).resolve() == state.path
                            for vod in self._index
                        ):
                            self._active_state = None
                    if self.index == before:
                        return
                    subscribers = tuple(self._subscribers)
                    # Keep the two-phase contract even if one tab has already
                    # failed or been disposed: every cache is invalidated
                    # before any surviving view is repainted.
                    for invalidate, _, _ in subscribers:
                        try:
                            invalidate()
                        except Exception as exc:  # noqa: BLE001 -- Qt boundary
                            callback_error = callback_error or exc
                    for _, repaint, _ in subscribers:
                        try:
                            repaint()
                        except Exception as exc:  # noqa: BLE001 -- Qt boundary
                            callback_error = callback_error or exc
                    if callback_error is not None:
                        self._notify_failed(callback_error)
                finally:
                    # A subscriber exception must not permanently latch the
                    # in-flight guard and disable every future library refresh.
                    self._refreshing = False

            if self._disposed:
                self._refreshing = False
                return
            try:
                scheduled = self._marshal(apply_result)
            except Exception:
                scheduled = False
            if not scheduled:
                # The UI invoker can disappear between the worker finishing
                # and its result being posted. There is no safe thread-hop for
                # listeners then, but the guard must still be released so a
                # live/replaced invoker can retry later.
                self._refreshing = False

        try:
            thread = threading.Thread(
                target=work, name="vod-metadata-index", daemon=True
            )
            self._thread = thread
            thread.start()
        except Exception as exc:
            self._thread = None
            self._refreshing = False
            self._notify_failed(exc)

    def shutdown(self, deadline) -> tuple[str, ...]:
        """Dispose callbacks and wait for the single metadata worker."""

        if self._disposed:
            thread = self._thread
        else:
            self._disposed = True
            self._refresh_generation += 1
            if self._feed_token is not None and self._active_feed is not None:
                self._active_feed.unsubscribe(self._feed_token)
                self._feed_token = None
            self._subscribers.clear()
            self._failure_listeners.clear()
            thread = self._thread
        is_alive = getattr(thread, "is_alive", None)
        if thread is not None and callable(is_alive) and is_alive():
            join = getattr(thread, "join", None)
            if callable(join):
                join(timeout=deadline.remaining_seconds())
        self._refreshing = False
        if thread is not None and callable(is_alive) and is_alive():
            return ("vod-metadata-index",)
        self._thread = None
        # A recorder can fail during close, after the UI dispatcher has been
        # disabled. Give that sole in-memory revision a final bounded attempt.
        if (self._recover_failed_on_refresh and not self._shutdown_recovery_attempted
                and self._active_feed is not None and self._active_feed.failed_states()
                and not deadline.expired()):
            self._shutdown_recovery_attempted = True
            recovery = threading.Thread(target=lambda: self._recover_failed_records(force=True),
                                        name="vod-shutdown-recovery", daemon=True)
            self._thread = recovery
            try:
                recovery.start()
            except Exception:
                self._thread = None
                return ()
            recovery.join(timeout=deadline.remaining_seconds())
            if recovery.is_alive():
                return ("vod-failed-recovery",)
            self._thread = None
        return ()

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
            self.ensure_refresh()
