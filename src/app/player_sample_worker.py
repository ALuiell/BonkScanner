"""Process-isolated full samples; the existing read implementation is unchanged."""
from __future__ import annotations

from functools import partial

from infra.restartable_worker import RestartableProcessWorker


class _SampleBackend:
    """Own the existing sample clients exclusively inside one child."""

    def __init__(self, context):
        from infra.data_storage import install_read_only_worker_context
        install_read_only_worker_context(context)
        from app import config
        from app.player_stats_memory import PlayerStatsMemory
        from app.snapshot_store import LiveSnapshotStore

        self._config = config
        self._stats = self._game_data = self._disabled_items = None
        self._refresh_disabled = True
        self._include_optional = self._recovery_grace = False
        self._process_name = None
        store = LiveSnapshotStore()
        self._memory = PlayerStatsMemory(
            read_stats_client=lambda: self._stats,
            write_stats_client=lambda value: setattr(self, "_stats", value),
            read_game_data_client=lambda: self._game_data,
            write_game_data_client=lambda value: setattr(self, "_game_data", value),
            snapshot_store=lambda: store,
            recording_active=lambda: self._include_optional,
            live_stats_tab_active=lambda: False,
            twitch_bot_active=lambda: False,
            overlay_refresh_wanted=lambda: False,
            read_disabled_items_cache=lambda: self._disabled_items,
            write_disabled_items_cache=lambda value: setattr(self, "_disabled_items", value),
            read_disabled_items_refresh_pending=lambda: self._refresh_disabled,
            write_disabled_items_refresh_pending=lambda value: setattr(self, "_refresh_disabled", value),
            map_transition_recovery_grace=lambda: self._recovery_grace,
        )

    def __call__(self, include_optional, active_run, recovery_grace, process_name, weapon_demand):
        from infra.memory.reader import MemoryReadError
        if self._process_name is not None and process_name != self._process_name:
            self.close()
            self._disabled_items = None
            self._refresh_disabled = True
        self._process_name = self._config.PROCESS_NAME = process_name
        self._config.IN_GAME_OVERLAY = {
            "enabled": weapon_demand,
            "widgets": {"weapon_tracker": {"enabled": weapon_demand, "selected_stats": ("requested",)}},
        }
        self._include_optional = include_optional
        self._recovery_grace = recovery_grace
        try:
            sample = self._memory.read_full_sample()
        except Exception as exc:
            self._memory.record_memory_failure(exc)
            raise
        self._memory.record_memory_success()
        try:
            activity = self._memory.read_map_activity_values() or {}
            if not activity and active_run:
                raise MemoryReadError("Map activity unavailable during an active run.")
        except Exception as exc:
            self._memory.record_game_data_source_failure("map_activity", exc)
            activity = {}
        else:
            self._memory.record_game_data_source_success("map_activity")
        return sample, activity

    def close(self):
        self._memory.close_player_stats_client()
        self._memory.close_player_stats_game_data_client()


class PlayerSampleWorker:
    def __init__(self, *, map_transition_recovery_grace=lambda: False):
        from infra.data_storage import storage_context
        self._recovery_grace = map_transition_recovery_grace
        self._worker = RestartableProcessWorker(
            partial(_SampleBackend, storage_context()),
            timeout_seconds=20.0,
            name="player-sample",
        )

    def submit(self, include_optional, active_run):
        from app import config
        from app.in_game_overlay_demand import in_game_overlay_weapon_tracker_active
        return self._worker.submit(
            bool(include_optional), bool(active_run), bool(self._recovery_grace()),
            config.PROCESS_NAME, bool(in_game_overlay_weapon_tracker_active()),
        )

    def begin_close(self):
        return self._worker.begin_close()
