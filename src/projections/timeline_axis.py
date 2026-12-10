"""Shared, Qt-free axis projection for recording timelines."""
from __future__ import annotations

import bisect
from dataclasses import dataclass
from collections.abc import Sequence
from operator import index as as_index
from math import isfinite

from projections import formatting
from core.cooperative import checked_iter


AXIS_TIME = "time"
AXIS_PROGRESS = "progress"
AXIS_MODES = (AXIS_TIME, AXIS_PROGRESS)


def _safe_time(snapshot, fallback: float) -> float:
    value = formatting._snapshot_compare_time(snapshot)
    try:
        value = float(value)
    except (TypeError, ValueError):
        return fallback
    return value if isfinite(value) else fallback


def snapshot_times(snapshots, *, checkpoint=None) -> tuple[float, ...]:
    """Monotonic compare-times, with index progress as a stable fallback."""
    values: list[float] = []
    previous = 0.0
    for index, snapshot in enumerate(checked_iter(snapshots or (), checkpoint)):
        value = max(previous, _safe_time(snapshot, float(index)))
        values.append(value)
        previous = value
    return tuple(values)


@dataclass(frozen=True, eq=False)
class AxisPositions(Sequence):
    """Lazy normalized coordinates, so duration changes do not walk history."""
    times: Sequence[float]
    duration: float
    mode: str = AXIS_TIME

    def __len__(self):
        return len(self.times)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return tuple(self[i] for i in range(*key.indices(len(self))))
        i = as_index(key)
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError(key)
        if self.mode == AXIS_PROGRESS:
            return i / max(len(self) - 1, 1)
        return max(0.0, min(1.0, self.times[i] / self.duration))

    def __iter__(self):
        if self.mode == AXIS_PROGRESS:
            denominator = max(len(self) - 1, 1)
            yield from (i / denominator for i in range(len(self)))
        else:
            yield from (max(0.0, min(1.0, value / self.duration)) for value in self.times)

    def __eq__(self, other):
        if self is other:
            return True
        if isinstance(other, AxisPositions):
            if self.times is other.times:
                return self.duration == other.duration and self.mode == other.mode
            if len(self) != len(other):
                return False
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))


@dataclass(frozen=True)
class TimelineAxisProjection:
    """Prepared positions and nearest-snapshot lookup for one timeline lane."""

    times: Sequence[float]
    positions: Sequence[float]
    duration: float
    mode: str

    def nearest_index(self, position: float) -> int | None:
        if not self.positions:
            return None
        target = max(0.0, min(1.0, float(position)))
        at = bisect.bisect_left(self.positions, target)
        candidates: set[int] = set()
        for neighbour in (at - 1, at):
            if not 0 <= neighbour < len(self.positions):
                continue
            value = self.positions[neighbour]
            # Positions preserve original snapshot order, so the left edge of
            # a duplicate run is also its lowest original index. Do not expand
            # the whole run here: nearest lookup is on the pointer-rate path.
            candidates.add(bisect.bisect_left(self.positions, value))
        if not candidates:
            return 0
        return min(candidates, key=lambda index: (abs(self.positions[index] - target), index))

    def with_duration(self, duration: float):
        duration = max(float(duration), self.times[-1] if self.times else 0.0, 1.0)
        if duration == self.duration:
            return self
        return TimelineAxisProjection(self.times, AxisPositions(self.times, duration, self.mode),
                                      duration, self.mode)

    def nearest_time(self, target_time: float) -> int | None:
        return self.nearest_index(float(target_time) / max(self.duration, 1.0))


@dataclass(frozen=True)
class SnapshotTimeIndex:
    """Prepared absolute-time lookup with stable earliest-index tie breaking."""

    times: Sequence[float]
    indices: Sequence[int]

    @classmethod
    def build(cls, snapshots) -> "SnapshotTimeIndex":
        times = snapshot_times(snapshots)
        return cls(times, tuple(range(len(times))))

    def nearest(self, target_time: float) -> int:
        if not self.times:
            return 0
        target = float(target_time)
        position = bisect.bisect_left(self.times, target)
        best: tuple[float, int] | None = None
        for neighbour in (position - 1, position):
            if not 0 <= neighbour < len(self.times):
                continue
            value = self.times[neighbour]
            low = bisect.bisect_left(self.times, value)
            # Build preserves original index order, so the leftmost member
            # is the earliest index in the equal-time group.
            candidate = (abs(value - target), self.indices[low])
            if best is None or candidate < best:
                best = candidate
        return 0 if best is None else best[1]


def build_axis_projection(
    snapshots,
    *,
    mode: str = AXIS_TIME,
    common_duration: float | None = None,
    checkpoint=None,
) -> TimelineAxisProjection:
    if not isinstance(snapshots, tuple):
        snapshots = tuple(checked_iter(snapshots or (), checkpoint))
    mode = mode if mode in AXIS_MODES else AXIS_TIME
    times = snapshot_times(snapshots, checkpoint=checkpoint)
    own_duration = times[-1] if times else 0.0
    duration = max(float(common_duration or 0.0), own_duration, 1.0)
    if mode == AXIS_PROGRESS:
        denominator = max(len(snapshots) - 1, 1)
        positions = tuple(index / denominator for index in range(len(snapshots)))
    else:
        positions = tuple(max(0.0, min(1.0, value / duration)) for value in checked_iter(times, checkpoint))
    return TimelineAxisProjection(times, positions, duration, mode)


def axis_positions(
    snapshots,
    *,
    mode: str,
    common_duration: float | None = None,
) -> tuple[float, ...]:
    """Compatibility wrapper for the former Compare Runs helper."""
    return build_axis_projection(
        snapshots,
        mode=mode,
        common_duration=common_duration,
    ).positions
