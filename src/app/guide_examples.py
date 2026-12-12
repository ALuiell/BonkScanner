"""Decode the bundled example recording used by the Quick Guide."""
import gzip
import json
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from core.powerup_history import PowerupHistory, PowerupObservation
from core.stats.types import ChargeShrineSnapshot
from infra.vod_storage import LoadedVod, VodMetadata, VodSnapshot, _record_to_charge_shrines, snapshot_decoder
from projections.powerup_history import PowerupProjection
from projections import scrubber
from projections.timeline_axis import build_axis_projection


GUIDE_SERIES = ("Difficulty", scrubber.KILLS_SERIES, "XP Gain")


@dataclass(frozen=True)
class RunExample:
    character: str
    kill_count: int
    snapshots: tuple[VodSnapshot, ...]
    live_snapshot: VodSnapshot
    vod: LoadedVod
    live_shrines: ChargeShrineSnapshot | None = None
    damage_example: VodSnapshot | None = None

    @cached_property
    def powerup_projection(self) -> PowerupProjection:
        """Share the bundled run's read-only index across guide windows."""
        return PowerupProjection(self.vod.powerup_history)

    @cached_property
    def timeline(self):
        return (
            scrubber.build_model(self.snapshots, series_keys=GUIDE_SERIES),
            build_axis_projection(self.snapshots),
        )


def read_run_example(asset_path: str | Path) -> RunExample:
    # Decode each tagged row as the JSON reader finishes it. This releases
    # the raw dictionaries early and gives the UI thread opportunities to
    # run during what would otherwise be one long native JSON parse.
    pool = {}
    decode = snapshot_decoder(pool)
    live_snapshot = None

    def decode_row(row):
        nonlocal live_snapshot
        if row.get("type") == "powerup_sample":
            run_id = row.get("run_id")
            if isinstance(run_id, str):
                row["run_id"] = pool.setdefault(run_id, run_id)
            return PowerupObservation.from_record(row)
        if row.get("type") == "snapshot":
            snapshot = decode(row)
            # Keep the last first-map sample with actual loot counters.
            if (snapshot.stage_index == 0 and not row.get("loot_reconstruction")
                    and snapshot.loot_actual and snapshot.loot_expected):
                live_snapshot = snapshot
            return snapshot
        return row

    with gzip.open(asset_path, "rt", encoding="utf-8") as source:
        sample = json.load(source, object_hook=decode_row)
    snapshots = tuple(sample["snapshots"])
    if live_snapshot is None:
        raise ValueError("Guide example is missing first-map loot counters")
    character, kill_count = sample["character"], sample["kill_count"]
    metadata = VodMetadata(
        Path("guide-example.jsonl"), f"{character} · {kill_count:,}", "", 10,
        snapshots[-1].elapsed_seconds, len(snapshots), character_name=character,
    )
    observations = tuple(sample.get("powerup_samples", ()))
    history = PowerupHistory(observations, finalized=True) if observations else None
    damage_record = sample.get("damage_example")
    return RunExample(
        character, kill_count, snapshots, live_snapshot,
        LoadedVod(metadata, snapshots, powerup_history=history),
        live_shrines=_record_to_charge_shrines(sample.get("live_shrines")),
        damage_example=decode(damage_record) if damage_record else None,
    )
