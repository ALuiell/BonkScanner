from __future__ import annotations

from itertools import islice
from copy import copy
from dataclasses import dataclass
from core.cooperative import checked_iter

import html
from functools import lru_cache

from core.item_metadata import (
    COLOR_MAP,
    ITEM_RARITY_BY_NAME,
    ITEM_RARITY_COLOR_MAP,
    normalize_item_name_for_display,
    normalize_item_name_for_rarity,
)


MAX_TRUSTED_ITEM_STACK_COUNT = 1_000_000

#: How many distinct item lists `item_counts` remembers. Sized for scrubbing:
#: a Compare Runs frame walks two recordings' full prefixes, so the working set
#: is roughly the snapshot count of both runs. Bounded for the same reason the
#: item-name caches are -- these lists come from game memory.
_ITEM_COUNTS_CACHE_SIZE = 2048

# Stage- and run-boundary tuning, moved here from gui_styles.py. This module is
# the only consumer of six of the seven, and core/tracker/items.py already
# sourced the seventh from here rather than from gui_styles -- its comment named
# run_summary the owner, so this makes that literal. A separate core/thresholds.py
# was considered and rejected: it would exist for a single importer and would
# invite becoming the junk drawer the allowlist tests exist to prevent.
PLAYER_STATS_RUN_TIMER_RESET_TOLERANCE_SECONDS = 3.0
PLAYER_STATS_STAGE_TRANSITION_BOUNDARY_SECONDS = 5.0
PLAYER_STATS_STAGE4_RESET_WINDOW_SECONDS = 90.0
PLAYER_STATS_STAGE4_TIMER_JUMP_SECONDS = 300.0
PLAYER_STATS_STAGE4_GHOST_TIMER_SECONDS = 500.0
PLAYER_STATS_STAGE4_GHOST_ENTRY_MAX_SECONDS = 900.0
PLAYER_STATS_ITEM_DROP_CONFIRMATION_SNAPSHOTS = 2


def default_stage_summary_rows() -> list[dict[str, str]]:
    return [
        {
            "label": f"Stage {index}",
            "kills": "--",
            "time": "--",
            "items": "--",
        }
        for index in range(1, 5)
    ]


def format_elapsed_time(seconds: float | int) -> str:
    minutes, seconds = divmod(max(int(seconds), 0), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_count(value: int | float) -> str:
    return f"{max(0, int(value)):,}"


def split_item_stack_suffix(item_text: str) -> tuple[str, str]:
    if not item_text:
        return "", ""
    name, separator, suffix = item_text.rpartition(" x")
    if separator and suffix.isdigit():
        return name, f"{separator}{suffix}"
    return item_text, ""


def item_counts(items) -> dict[str, int]:
    """Stacked item names to counts, memoised over the item list.

    A stage summary re-counts every snapshot's inventory from the start of the
    run on every timeline frame, and a snapshot's item list never changes --
    `VodSnapshot` is frozen and holds a tuple -- so the same ~33 strings were
    being re-parsed hundreds of times per frame.

    **The result is always a fresh dict.** `create_stage_item_gain_tracker`
    stores it as `confirmed_counts` and then mutates it in place, so handing
    out the cached mapping would let one caller corrupt every later reader's
    answer. That is the whole risk of memoising this function, and the copy is
    what retires it.
    """
    key = tuple(items or ())
    try:
        return dict(_cached_item_counts(key))
    except TypeError:
        # Unhashable entries: the cache cannot hold them, but the old
        # behaviour -- `str(item)` on whatever arrived -- still must work.
        return _compute_item_counts(key)


@lru_cache(maxsize=_ITEM_COUNTS_CACHE_SIZE)
def _cached_item_counts(items: tuple) -> dict[str, int]:
    return _compute_item_counts(items)


def _compute_item_counts(items) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items or ():
        name, suffix = split_item_stack_suffix(str(item))
        name = normalize_item_name_for_display(name)
        count = 1
        if suffix.startswith(" x") and suffix[2:].isdigit():
            count = int(suffix[2:])
        if count > MAX_TRUSTED_ITEM_STACK_COUNT:
            continue
        counts[name] = counts.get(name, 0) + max(1, count)
    return counts


def empty_item_rarity_totals() -> dict[str, int]:
    return {
        "LEGENDARY": 0,
        "RARE": 0,
        "UNCOMMON": 0,
        "COMMON": 0,
    }


def create_stage_item_gain_tracker(items) -> dict[str, dict[str, int]]:
    return {
        "confirmed_counts": item_counts(items),
        "pending_drop_streaks": {},
    }


def update_stage_item_gain_tracker(tracker: dict[str, dict[str, int]], items) -> dict[str, int]:
    confirmed_counts = tracker.setdefault("confirmed_counts", {})
    pending_drop_streaks = tracker.setdefault("pending_drop_streaks", {})
    current_counts = item_counts(items)
    rarity_gains = empty_item_rarity_totals()

    for name in set(confirmed_counts) | set(current_counts) | set(pending_drop_streaks):
        current_count = current_counts.get(name, 0)
        confirmed_count = confirmed_counts.get(name, 0)
        if current_count >= confirmed_count:
            pending_drop_streaks.pop(name, None)
            gain = current_count - confirmed_count
            if gain > 0:
                rarity_name = normalize_item_name_for_rarity(name)
                rarity = ITEM_RARITY_BY_NAME.get(rarity_name)
                if rarity in rarity_gains:
                    rarity_gains[rarity] += gain
            if current_count > 0:
                confirmed_counts[name] = current_count
            else:
                confirmed_counts.pop(name, None)
            continue

        streak = int(pending_drop_streaks.get(name, 0)) + 1
        if streak >= PLAYER_STATS_ITEM_DROP_CONFIRMATION_SNAPSHOTS:
            pending_drop_streaks.pop(name, None)
            if current_count > 0:
                confirmed_counts[name] = current_count
            else:
                confirmed_counts.pop(name, None)
            continue
        pending_drop_streaks[name] = streak

    return rarity_gains


def format_stage_item_rarity_summary(rarity_totals: dict[str, int]) -> str:
    parts: list[str] = []
    for rarity in ("LEGENDARY", "RARE", "UNCOMMON", "COMMON"):
        total = int(rarity_totals.get(rarity, 0))
        if total <= 0:
            continue
        color = ITEM_RARITY_COLOR_MAP.get(rarity, COLOR_MAP["DEFAULT"])
        parts.append(
            f'<span style="color:{color}; font-weight:700;">&#9679;</span> '
            f'<span style="color:#E5E7EB;">{html.escape(str(total))}</span>'
        )
    return " ".join(parts) if parts else '<span style="color:#98A7BA;">--</span>'


def stage_number_sequence(snapshots, *, checkpoint=None) -> tuple[int, ...]:
    """The human stage number in force at each snapshot, 1-4.

    The raw ``stage_index`` is **not** this number. It stays at 2 through the
    whole boss room, so a run that reached Stage 4 reads as three stages if you
    group on it directly -- which is exactly what the Recordings scrubber did
    before this existed, drawing three bands under a Stage Summary that showed
    four rows.

    Extracted from ``build_stage_summary``'s own walk and consumed by it, so
    there is one answer to "which stage is this snapshot in" rather than two
    that agree until they do not.
    """
    if not isinstance(snapshots, tuple):
        snapshots = tuple(checked_iter(snapshots or (), checkpoint))
    if not snapshots:
        return ()
    current_stage_index = resolve_initial_stage_index(snapshots[0])
    numbers = [current_stage_index]
    previous_snapshot = snapshots[0]
    for snapshot in checked_iter(islice(snapshots, 1, None), checkpoint):
        next_stage_index = resolve_next_stage_index(
            current_stage_index,
            previous_snapshot,
            snapshot,
        )
        current_stage_index = min(max(next_stage_index, current_stage_index), 4)
        numbers.append(current_stage_index)
        previous_snapshot = snapshot
    return tuple(numbers)


@dataclass(frozen=True)
class _StageBucket:
    first: object
    last: object
    first_kills: int | None
    last_kills: int | None

    def add(self, snapshot):
        kills = getattr(snapshot, "mob_kills", None)
        return _StageBucket(self.first, snapshot,
                            self.first_kills if self.first_kills is not None else kills,
                            kills if kills is not None else self.last_kills)


class StageSummaryAccumulator:
    """Prefix reducer: keep only the endpoints and confirmed item deltas."""

    def __init__(self):
        self.buckets = {}
        self.gains = {i: empty_item_rarity_totals() for i in range(1, 5)}
        self.baselines = {1: 0}
        self.last_known_kills = None
        self.initial_stage = self.current_stage = None
        self.include_initial = False
        self.item_tracker = None
        self.previous = None

    def fork(self):
        other = copy(self)
        other.buckets = self.buckets.copy()
        other.gains = {i: values.copy() for i, values in self.gains.items()}
        other.baselines = self.baselines.copy()
        other.item_tracker = None if self.item_tracker is None else {
            k: values.copy() for k, values in self.item_tracker.items()
        }
        return other

    def _add_to_bucket(self, stage, snapshot):
        bucket = self.buckets.get(stage)
        kills = getattr(snapshot, "mob_kills", None)
        self.buckets[stage] = (bucket.add(snapshot) if bucket is not None
                               else _StageBucket(snapshot, snapshot, kills, kills))

    def add(self, snapshot, stage_number=None):
        if self.previous is None:
            if stage_number is None:
                stage_number = resolve_initial_stage_index(snapshot)
            self.initial_stage = self.current_stage = stage_number
            self.include_initial = raw_stage_index_to_stage_number(
                getattr(snapshot, "stage_index", None)) == 1
        elif stage_number is None:
            stage_number = min(max(resolve_next_stage_index(
                self.current_stage, self.previous, snapshot), self.current_stage), 4)

        kills = getattr(snapshot, "mob_kills", None)
        available = bool(getattr(snapshot, "items_available", True))
        items = getattr(snapshot, "items", ())
        if self.item_tracker is None and available:
            self.item_tracker = create_stage_item_gain_tracker(() if self.include_initial else items)
            if self.include_initial:
                for rarity, count in update_stage_item_gain_tracker(self.item_tracker, items).items():
                    self.gains[self.current_stage][rarity] += count
        if self.previous is not None:
            previous_stage = self.current_stage
            self.current_stage = stage_number
            closes_previous = (stage_number > previous_stage and (
                is_stage_transition_boundary_snapshot(snapshot)
                or is_explicit_raw_stage_transition(self.previous, snapshot)))
            if closes_previous:
                self._add_to_bucket(previous_stage, snapshot)
            if stage_number > previous_stage:
                baseline = kills if kills is not None else self.last_known_kills
                if baseline is not None:
                    self.baselines[stage_number] = max(0, int(baseline))
            if self.item_tracker is not None and available:
                credited = previous_stage if closes_previous else stage_number
                for rarity, count in update_stage_item_gain_tracker(self.item_tracker, items).items():
                    self.gains[credited][rarity] += count
        self._add_to_bucket(self.current_stage, snapshot)
        if kills is not None:
            self.last_known_kills = max(0, int(kills))
        self.previous = snapshot
        return self.current_stage

    def rows(self):
        rows = default_stage_summary_rows()
        for stage, bucket in self.buckets.items():
            start = getattr(bucket.first, "game_time_seconds", None)
            if stage == 1 and start is not None:
                start = 0.0
            elif stage == self.initial_stage:
                inferred = infer_late_attach_stage_start_run_time(bucket.first, stage)
                if inferred is not None:
                    start = inferred
            end = getattr(bucket.last, "game_time_seconds", None)
            duration = format_elapsed_time(max(0.0, end - start)) if start is not None and end is not None else "--"
            first_kills = self.baselines.get(stage, bucket.first_kills)
            kills_text = (format_count(int(bucket.last_kills) - int(first_kills))
                          if bucket.last_kills is not None else "--")
            rows[stage - 1] = {
                "label": f"Stage {stage}", "kills": kills_text, "time": duration,
                "items": format_stage_item_rarity_summary(self.gains[stage]),
                "item_rarities": self.gains[stage].copy(),
            }
        reconcile_stage_summary_kills(rows, (self.previous,) if self.previous is not None else ())
        return rows


def build_stage_summary(snapshots, *, stage_numbers: tuple[int, ...] | None = None, checkpoint=None) -> list[dict[str, str]]:
    """Summarize a recording using the same reducer as live append updates."""
    reducer = StageSummaryAccumulator()
    for position, snapshot in enumerate(checked_iter(snapshots or (), checkpoint)):
        reducer.add(snapshot, None if stage_numbers is None else stage_numbers[position])
    return reducer.rows()


def reconcile_stage_summary_kills(rows: list[dict[str, str]], snapshots) -> None:
    final_snapshot = snapshots[-1] if snapshots else None
    final_total = getattr(final_snapshot, "mob_kills", None) if final_snapshot is not None else None
    if final_total is None:
        return
    parsed_counts: list[int | None] = []
    for row in rows:
        kills_text = str(row.get("kills", "--"))
        if kills_text == "--":
            parsed_counts.append(None)
            continue
        try:
            parsed_counts.append(int(kills_text.replace(",", "")))
        except ValueError:
            parsed_counts.append(None)
    known_total = sum(count for count in parsed_counts if count is not None)
    delta = int(final_total) - known_total
    if delta == 0:
        return
    first_known_index = None
    for index, count in enumerate(parsed_counts):
        if count is not None:
            first_known_index = index
            break
    if first_known_index is not None and first_known_index > 0:
        return
    last_index = None
    for index, count in enumerate(parsed_counts):
        if count is not None:
            last_index = index
    if last_index is None:
        return
    updated_total = max(0, int(parsed_counts[last_index] or 0) + delta)
    rows[last_index]["kills"] = format_count(updated_total)


def reports_final_boss_stage(snapshot) -> bool:
    """Whether the game itself says this is the boss room.

    ``MapController.isFinalBossStage`` flips atomically on entry.  Everything
    else in this module infers stage 4 from side effects -- the interactable
    wipe, the stage-timer collapse -- because the boss room reuses the stage
    pointer and leaves the raw stage index at 2.  Those inferences stay, as a
    fallback for when the flag cannot be read, but they are no longer the only
    thing standing between the tracker and a wrong Stage Summary.

    Positive-only, deliberately: ``False`` means either "not the boss room" or
    "the read failed", and those must not be told apart here.  Callers use it to
    promote, never to demote.
    """
    return bool(getattr(snapshot, "is_final_boss_stage", False))


def resolve_next_stage_index(current_stage_index: int, previous_snapshot, snapshot) -> int:
    previous_tracked_stage_index = current_stage_index
    previous_raw_stage_number = raw_stage_index_to_stage_number(
        getattr(previous_snapshot, "stage_index", None)
    )
    raw_stage_number = raw_stage_index_to_stage_number(getattr(snapshot, "stage_index", None))
    if previous_raw_stage_number == 2 and raw_stage_number == 3:
        return 3
    if current_stage_index < 4 and raw_stage_number is not None:
        current_stage_index = raw_stage_number

    previous_stage_ptr = int(getattr(previous_snapshot, "stage_ptr", 0) or 0)
    current_stage_ptr = int(getattr(snapshot, "stage_ptr", 0) or 0)
    previous_seed = getattr(previous_snapshot, "map_seed", None)
    current_seed = getattr(snapshot, "map_seed", None)
    if (
        current_stage_index < 3
        and raw_stage_number is None
        and (
            (
                previous_stage_ptr
                and current_stage_ptr
                and current_stage_ptr != previous_stage_ptr
            )
            or (
                previous_stage_ptr == 0
                and current_stage_ptr == 0
                and previous_seed is not None
                and current_seed is not None
                and current_seed != previous_seed
            )
        )
    ):
        return current_stage_index + 1

    if (
        previous_tracked_stage_index == 3
        and current_stage_index == 3
        and (
            reports_final_boss_stage(snapshot)
            or looks_like_stage_four_from_map_activity(snapshot)
            or looks_like_stage_four_transition(previous_snapshot, snapshot)
        )
    ):
        return 4
    return current_stage_index


def resolve_initial_stage_index(snapshot) -> int:
    raw_stage_number = raw_stage_index_to_stage_number(getattr(snapshot, "stage_index", None))
    # Attaching mid-boss-room has no previous sample to diff against, so the
    # flag matters most here: it is the only signal that needs just one read.
    if raw_stage_number == 3 and (
        reports_final_boss_stage(snapshot)
        or looks_like_stage_four_from_map_activity(snapshot)
    ):
        return 4
    if raw_stage_number is not None:
        return raw_stage_number
    return 1


def raw_stage_index_to_stage_number(raw_stage_index) -> int | None:
    try:
        raw_value = int(raw_stage_index)
    except (TypeError, ValueError):
        return None
    if 0 <= raw_value <= 2:
        return raw_value + 1
    return None


def looks_like_stage_four_from_map_activity(snapshot) -> bool:
    raw_stage_number = raw_stage_index_to_stage_number(getattr(snapshot, "stage_index", None))
    if raw_stage_number != 3:
        return False
    chest_total = _coerce_non_negative_int(getattr(snapshot, "chests_total", None))
    if chest_total is not None and chest_total < 46:
        return True
    pots_total = _coerce_non_negative_int(getattr(snapshot, "pots_total", None))
    return pots_total is not None and pots_total < 55


def _coerce_non_negative_int(value) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def is_stage_transition_boundary_snapshot(snapshot) -> bool:
    stage_time = getattr(snapshot, "stage_time_seconds", None)
    if stage_time is None:
        return False
    return 0.0 <= float(stage_time) <= PLAYER_STATS_STAGE_TRANSITION_BOUNDARY_SECONDS


def is_explicit_raw_stage_transition(previous_snapshot, snapshot) -> bool:
    """Return whether the game explicitly advanced its zero-based map index."""
    previous_stage = raw_stage_index_to_stage_number(
        getattr(previous_snapshot, "stage_index", None)
    )
    current_stage = raw_stage_index_to_stage_number(getattr(snapshot, "stage_index", None))
    return (
        previous_stage is not None
        and current_stage is not None
        and current_stage > previous_stage
    )


def infer_late_attach_stage_start_run_time(snapshot, stage_index: int) -> float | None:
    """Infer an observed Stage 2/3 start without backfilling heuristic Stage 4."""
    stage_duration = {2: 540.0, 3: 480.0}.get(stage_index)
    if stage_duration is None:
        return None
    if raw_stage_index_to_stage_number(getattr(snapshot, "stage_index", None)) != stage_index:
        return None

    stage_elapsed = getattr(snapshot, "stage_timer_seconds", None)
    if stage_elapsed is None:
        stage_elapsed = getattr(snapshot, "stage_time_seconds", None)
    run_time = getattr(snapshot, "game_time_seconds", None)
    try:
        stage_elapsed = float(stage_elapsed)
        run_time = float(run_time)
    except (TypeError, ValueError):
        return None

    # The raw index remains 2 during Stage 4.  Values at or beyond the known
    # Stage 3 duration may already be boss/ghost overtime and are not safe to
    # backfill.  In that case Stage Summary keeps counting from first sight.
    if not 0.0 <= stage_elapsed < stage_duration:
        return None
    return max(0.0, run_time - stage_elapsed)


def looks_like_stage_four_transition(previous_snapshot, snapshot) -> bool:
    previous_stage_ptr = int(getattr(previous_snapshot, "stage_ptr", 0) or 0)
    current_stage_ptr = int(getattr(snapshot, "stage_ptr", 0) or 0)
    previous_seed = getattr(previous_snapshot, "map_seed", None)
    current_seed = getattr(snapshot, "map_seed", None)
    previous_stage_time = getattr(previous_snapshot, "stage_time_seconds", None)
    current_stage_time = getattr(snapshot, "stage_time_seconds", None)
    previous_run_time = getattr(previous_snapshot, "game_time_seconds", None)
    current_run_time = getattr(snapshot, "game_time_seconds", None)
    if (
        not previous_stage_ptr
        or not current_stage_ptr
        or previous_stage_ptr != current_stage_ptr
        or previous_seed != current_seed
        or previous_stage_time is None
        or current_stage_time is None
        or previous_run_time is None
        or current_run_time is None
    ):
        return False
    # The run clock is not monotonic across the boss-room boundary: a live trace
    # caught it rewinding a fraction (286.086 -> 286.000) and then freezing for
    # ~7 s of boss intro, exactly over the one sample where the stage timer
    # collapses.  A strict ``<=`` disqualified that sample, and once the reset
    # has landed ``previous_stage_time`` is already ~0, so the window below can
    # never reopen -- this predicate got exactly one chance and the freeze took
    # it.  Tolerating a sub-threshold dip keeps a genuine new run (a drop of
    # hundreds of seconds) rejected.
    if current_run_time + PLAYER_STATS_RUN_TIMER_RESET_TOLERANCE_SECONDS < previous_run_time:
        return False
    if (
        current_stage_time <= PLAYER_STATS_STAGE4_RESET_WINDOW_SECONDS
        and previous_stage_time > PLAYER_STATS_STAGE_TRANSITION_BOUNDARY_SECONDS
        and current_stage_time + PLAYER_STATS_RUN_TIMER_RESET_TOLERANCE_SECONDS < previous_stage_time
    ):
        return True
    if (
        PLAYER_STATS_STAGE4_GHOST_TIMER_SECONDS <= current_stage_time <= PLAYER_STATS_STAGE4_GHOST_ENTRY_MAX_SECONDS
        and previous_stage_time - current_stage_time >= PLAYER_STATS_STAGE4_TIMER_JUMP_SECONDS
    ):
        return True
    return (
        current_stage_time >= PLAYER_STATS_STAGE4_GHOST_TIMER_SECONDS
        and current_stage_time - previous_stage_time >= PLAYER_STATS_STAGE4_TIMER_JUMP_SECONDS
    )
