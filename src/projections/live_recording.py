"""Append-only numerical timeline projections; the disk-loading path stays exact."""
from __future__ import annotations

from collections.abc import Sequence
from copy import copy
from dataclasses import replace

from core.append_history import SnapshotHistory
from core.cooperative import checked_iter
from core.run_summary import StageSummaryAccumulator, item_counts
from core.stage_rules import difficulty_cap, stage_duration_seconds, XP_GAIN_CAP
from core.powerup_history import POWERUPS_SERIES
from projections import scrubber as s
from projections.timeline_axis import AXIS_TIME, SnapshotTimeIndex, TimelineAxisProjection, AxisPositions, _safe_time


class _Caps:
    """Streaming form of the batch cap-spike rule, retaining one lookahead."""

    def __init__(self):
        self.committed = SnapshotHistory()
        self.pending = None
        self.raw = None

    def append(self, index, value):
        if value is None:
            return
        old = self.raw
        if old is not None and old.end == index - 1 and old.value == value:
            self.raw = replace(old, end=index)
            if self.pending is None:
                last = self.committed[-1]
                self.committed = self.committed.replace_last(replace(last, end=index))
            else:
                self.pending = self.raw
            return
        step = s.CapStep(index, index, value)
        self.raw = step
        pending = self.pending
        if pending is None:
            self.pending = step
            return
        if self.committed:
            last = self.committed[-1]
            if (pending.end - pending.start + 1 <= s.CAP_SPIKE_MAX_SPAN
                    and last.value == step.value and last.value != pending.value):
                self.committed = self.committed.replace_last(replace(last, end=index))
                self.pending = None
                return
        self.committed = self.committed.append(pending)
        self.pending = step

    def steps(self):
        return self.committed.append(self.pending) if self.pending is not None else self.committed


class LiveRecordingProjection:
    """A private prefix checkpoint, forked before adding only new snapshots."""

    def __init__(self, keys):
        self.keys = keys
        self.source = SnapshotHistory()
        self.times = SnapshotHistory()
        self.values = {key: SnapshotHistory() for key in keys}
        self.maxima = dict.fromkeys(keys)
        self.finite_maxima = dict.fromkeys(keys, 0.0)
        self.summary = StageSummaryAccumulator()
        self.stages = ()
        self.band_start_elapsed = 0
        self.markers = SnapshotHistory()
        self.item_counts = {}
        self.banishes = set()
        self.difficulty = _Caps()

    def fork(self):
        other = copy(self)
        other.values = self.values.copy()
        other.maxima = self.maxima.copy()
        other.finite_maxima = self.finite_maxima.copy()
        other.summary = self.summary.fork()
        other.item_counts = self.item_counts.copy()
        other.banishes = self.banishes.copy()
        other.difficulty = copy(self.difficulty)
        return other

    @staticmethod
    def keys_for(series_keys):
        return tuple(key for key in dict.fromkeys(series_keys) if key != POWERUPS_SERIES) or tuple(
            key for slot in s.DEFAULT_SLOTS for key in slot)

    @classmethod
    def prepare(cls, snapshots, series_keys, *, previous=None, checkpoint=None):
        keys = cls.keys_for(series_keys)
        if previous is not None and previous.keys == keys and snapshots.extends(previous.source):
            state = previous.fork()
        else:
            state = cls(keys)
        offset = len(state.source)
        # The persistent sequence's suffix access does not traverse the prefix.
        for i in checked_iter(range(offset, len(snapshots)), checkpoint):
            state._append(i, snapshots[i])
        state.source = snapshots
        return state

    def _append(self, i, snapshot):
        from math import isfinite
        elapsed = int(getattr(snapshot, "elapsed_seconds", 0) or 0)
        stage = self.summary.add(snapshot)
        if not self.stages or self.stages[-1].stage_index != stage - 1:
            self.band_start_elapsed = elapsed
            self.stages += (s.StageBand(i, i, stage - 1, f"Stage {stage}", 0),)
        else:
            self.stages = self.stages[:-1] + (replace(
                self.stages[-1], end=i, elapsed_seconds=max(0, elapsed - self.band_start_elapsed)),)
        self.times = self.times.append(max(self.times[-1] if self.times else 0.0,
                                          _safe_time(snapshot, float(i))))
        for key in self.keys:
            value = s._raw_values((snapshot,), key)[0]
            self.values[key] = self.values[key].append(value)
            if value is not None:
                old = self.maxima[key]
                self.maxima[key] = value if old is None else max(old, value)
                if isfinite(value):
                    self.finite_maxima[key] = max(self.finite_maxima[key], value)
        counts = item_counts(getattr(snapshot, "items", ()))
        if i:
            for name, count in counts.items():
                gained = count - self.item_counts.get(name, 0)
                rarity = s._rarity_of(name)
                if gained > 0 and rarity in s.MARKED_RARITIES:
                    self.markers = self.markers.append(s.Marker(i, rarity.lower(),
                        s.RARITY_MARKER_COLORS[rarity], f"{name} +{gained}", name, gained))
        self.item_counts = counts
        banishes = {str(name) for name in (getattr(snapshot, "banishes", ()) or ())}
        if i:
            for name in sorted(banishes - self.banishes):
                self.markers = self.markers.append(s.Marker(i, "banish",
                    s.BANISH_MARKER_COLOR, f"Banish: {name}", name))
        self.banishes |= banishes
        raw_stage = getattr(snapshot, "stage_index", None)
        timer = float(getattr(snapshot, "stage_time_seconds", 0.0) or 0.0)
        self.difficulty.append(i, difficulty_cap(raw_stage, timer, is_graveyard=False,
            cap_stage_duration=stage_duration_seconds(raw_stage, is_graveyard=False)))

    def model(self):
        n = len(self.source)
        if not n:
            return s.ScrubberModel(count=0)
        maxima = {key: (value if value is not None else 0.0) for key, value in self.maxima.items()}
        groups = {}
        for key in self.keys:
            group = s.AXIS_GROUPS.get(key)
            if group is not None:
                groups[group] = max(groups.get(group, 0.0), maxima[key])
        series = {}
        for key in self.keys:
            group = s.AXIS_GROUPS.get(key)
            scale = groups[group] if group is not None else maxima[key]
            series[key] = s.Series(key, s.series_label(key), s.series_color(key),
                self.values[key], scale, self.maxima[key] is not None and scale > 0.0,
                finite_max=self.finite_maxima[key])
        caps = {"XP Gain": (s.CapStep(0, n - 1, XP_GAIN_CAP),)}
        difficulty = self.difficulty.steps()
        if difficulty:
            caps["Difficulty"] = difficulty
        return s.ScrubberModel(n, self.stages, self.markers, series, caps)

    def axis(self):
        duration = max(self.times[-1] if self.times else 0.0, 1.0)
        return TimelineAxisProjection(self.times, AxisPositions(self.times, duration, AXIS_TIME),
                                      duration, AXIS_TIME)

    def time_index(self):
        return SnapshotTimeIndex(self.times, range(len(self.times)))
