"""In-memory publication of the recording currently being captured.

The feed deliberately knows nothing about Qt or JSONL.  Capture publishes the
same immutable snapshot objects that were appended to the live buffer, and UI
consumers decide when (and on which scheduler) to prepare a new revision.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import os
import threading
from typing import Any, Callable, Sequence
from app.snapshot_history import SnapshotHistory

from infra.vod_storage import LoadedVod, VodMetadata, VodSnapshot
from core.powerup_history import PowerupHistory


RECORDING = "recording"
FINALIZED = "finalized"
DISCARDED = "discarded"
FINALIZE_FAILED = "finalize_failed"


@dataclass(frozen=True)
class ActiveRecordingState:
    path: Path
    metadata: VodMetadata
    snapshots: Sequence[VodSnapshot]
    revision: int
    status: str
    detail: str | None = None
    powerup_history: PowerupHistory | None = None

    @property
    def loaded_vod(self) -> LoadedVod:
        return LoadedVod(metadata=self.metadata, snapshots=self.snapshots,
                         powerup_history=self.powerup_history)


class ActiveRecordingFeed:
    """Thread-safe, scheduler-neutral latest state for the active recording."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._states: dict[Path, ActiveRecordingState] = {}
        self._active_path: Path | None = None
        self._revision = 0
        self._next_token = 0
        self._subscribers: dict[
            int, tuple[Callable[[ActiveRecordingState], None], Callable[[Callable[[], None]], Any], bool]
        ] = {}
        self._powerup_deliveries: dict[int, list[ActiveRecordingState]] = {}
        self._recovering: set[tuple[Path, str]] = set()

    @staticmethod
    def _key(path: Path | str) -> Path:
        # Published recorder paths are already canonical. Looking up the
        # failed path must not depend on filesystem resolution on that volume.
        return Path(os.path.abspath(path))

    @property
    def active_state(self) -> ActiveRecordingState | None:
        with self._lock:
            if self._active_path is None:
                return None
            return self._states.get(self._active_path)

    def state_for(self, path: Path | str) -> ActiveRecordingState | None:
        with self._lock:
            return self._states.get(self._key(path))

    def failed_states(self) -> tuple[ActiveRecordingState, ...]:
        with self._lock:
            return tuple(state for state in self._states.values() if state.status == FINALIZE_FAILED)

    def recover_failed(self, path: Path | str, *, saver=None, lane="default") -> Path:
        """Export a verified recovery copy before releasing the failed revision."""
        from infra.vod_storage import save_recovery_copy

        key = self._key(path)
        with self._lock:
            state = self._states.get(key)
            if state is None or state.status != FINALIZE_FAILED:
                raise ValueError("No failed recording at this path.")
            claim = (key, lane)
            if claim in self._recovering:
                raise RuntimeError("Recovery already in progress on this destination.")
            self._recovering.add(claim)
        try:
            recovered = (saver or save_recovery_copy)(state.loaded_vod)
            with self._lock:
                if self._states.get(key) is state:
                    del self._states[key]
            return recovered
        finally:
            with self._lock:
                self._recovering.discard(claim)

    def acknowledge_checkpoint(self, saved: ActiveRecordingState) -> bool:
        """Release only the exact failed immutable revision exported at shutdown."""
        with self._lock:
            current = self._states.get(saved.path)
            if (current is None or current.status != FINALIZE_FAILED
                    or current.metadata != saved.metadata
                    or current.snapshots is not saved.snapshots
                    or current.powerup_history is not saved.powerup_history):
                return False
            del self._states[saved.path]
            return True

    def protected_paths(self) -> frozenset[Path]:
        with self._lock:
            return frozenset(path for path, state in self._states.items()
                             if state.status in {RECORDING, FINALIZE_FAILED})

    def subscribe(
        self,
        callback: Callable[[ActiveRecordingState], None],
        schedule: Callable[[Callable[[], None]], Any],
        *,
        coalesce_powerups: bool = False,
    ) -> int:
        with self._lock:
            self._next_token += 1
            token = self._next_token
            self._subscribers[token] = (callback, schedule, coalesce_powerups)
            state = self.active_state
        if state is not None:
            self._deliver(callback, schedule, state)
        return token

    def unsubscribe(self, token: int) -> None:
        with self._lock:
            self._subscribers.pop(int(token), None)
            self._powerup_deliveries.pop(int(token), None)

    def start(self, metadata: VodMetadata) -> ActiveRecordingState:
        key = self._key(metadata.path)
        with self._lock:
            existing = self._states.get(key)
            if existing is not None and existing.status == FINALIZE_FAILED:
                raise RuntimeError("Recover the failed recording before reusing its path.")
            # A completed run may still be open in a tab, but the tab owns its
            # prepared immutable package.  Do not retain every completed run's
            # full snapshot tuple for the lifetime of the application.  A
            # failed finalization is the exception: memory is the reliable
            # copy and must remain available for recovery/viewing.
            self._states = {
                path: state
                for path, state in self._states.items()
                if state.status == FINALIZE_FAILED
            }
            self._revision += 1
            state = ActiveRecordingState(
                path=key,
                metadata=replace(metadata, path=key),
                snapshots=SnapshotHistory(),
                revision=self._revision,
                status=RECORDING,
                powerup_history=PowerupHistory(),
            )
            self._states[key] = state
            self._active_path = key
        self._publish(state)
        return state

    def append(
        self, metadata: VodMetadata, snapshot: VodSnapshot
    ) -> ActiveRecordingState:
        key = self._key(metadata.path)
        with self._lock:
            current = self._states.get(key)
            if current is None or current.status != RECORDING:
                raise RuntimeError(f"No active recording for {key}")
            self._revision += 1
            state = ActiveRecordingState(
                path=key,
                metadata=replace(metadata, path=key),
                snapshots=current.snapshots.append(snapshot),
                revision=self._revision,
                status=RECORDING,
                powerup_history=current.powerup_history,
            )
            self._states[key] = state
            self._active_path = key
        self._publish(state)
        return state

    def finalize(self, metadata: VodMetadata) -> ActiveRecordingState:
        return self._finish(metadata, FINALIZED)

    def update_powerups(self, history: PowerupHistory) -> ActiveRecordingState | None:
        with self._lock:
            current = self.active_state
            if current is None or current.status != RECORDING or current.powerup_history is history:
                return current
            self._revision += 1
            state = replace(current, powerup_history=history, revision=self._revision)
            self._states[current.path] = state
        self._publish(state, powerup_only=True)
        return state

    def discard(self, reason: str) -> ActiveRecordingState | None:
        with self._lock:
            current = self.active_state
            if current is None:
                return None
            self._revision += 1
            state = replace(
                current,
                revision=self._revision,
                status=DISCARDED,
                detail=str(reason),
            )
            self._states[current.path] = state
            self._active_path = None
        self._publish(state)
        return state

    def fail_finalize(self, error: BaseException | str) -> ActiveRecordingState | None:
        with self._lock:
            current = self.active_state
            if current is None:
                return None
            self._revision += 1
            state = replace(
                current,
                revision=self._revision,
                status=FINALIZE_FAILED,
                detail=str(error),
            )
            self._states[current.path] = state
            self._active_path = None
        self._publish(state)
        return state

    def _finish(self, metadata: VodMetadata, status: str) -> ActiveRecordingState:
        key = self._key(metadata.path)
        with self._lock:
            current = self._states.get(key)
            if current is None:
                raise RuntimeError(f"No active recording for {key}")
            self._revision += 1
            state = replace(
                current,
                metadata=replace(metadata, path=key),
                revision=self._revision,
                status=status,
                detail=None,
            )
            self._states[key] = state
            if self._active_path == key:
                self._active_path = None
        self._publish(state)
        return state

    def _publish(self, state: ActiveRecordingState, *, powerup_only: bool = False) -> None:
        with self._lock:
            subscribers = tuple(self._subscribers.items())
        for token, (callback, schedule, coalesce) in subscribers:
            if powerup_only and coalesce:
                self._queue_powerup_state(token, callback, schedule, state)
            else:
                # Snapshot and terminal revisions include the effect history;
                # invalidate any obsolete effect-only delivery ahead of them.
                with self._lock:
                    self._powerup_deliveries.pop(token, None)
                self._deliver(callback, schedule, state)

    def _queue_powerup_state(self, token, callback, schedule, state):
        with self._lock:
            pending = self._powerup_deliveries.get(token)
            if pending is not None:
                pending[0] = state
                return
            pending = self._powerup_deliveries[token] = [state]

        def deliver():
            with self._lock:
                if self._powerup_deliveries.get(token) is not pending:
                    return
                del self._powerup_deliveries[token]
                latest = pending[0]
            callback(latest)

        try:
            if schedule(deliver) is not False:
                return
        except Exception:
            pass
        with self._lock:
            if self._powerup_deliveries.get(token) is pending:
                del self._powerup_deliveries[token]

    @staticmethod
    def _deliver(callback, schedule, state) -> None:
        try:
            schedule(lambda state=state, callback=callback: callback(state))
        except Exception:
            # A closing window is not allowed to break capture.
            pass
