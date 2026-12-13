"""Read the settings MegaBonk saves after menu changes and Scanner toggles."""

from __future__ import annotations

import os
from dataclasses import dataclass

from app import config


def _flag(value: object) -> bool | None:
    return bool(value) if isinstance(value, (bool, int, float)) and value in (0, 1) else None


@dataclass(frozen=True)
class SavedGameSettings:
    skip_chest: bool | None = None
    auto_level: bool | None = None
    particle_opacity: float | None = None

    @classmethod
    def from_config(cls, data: dict) -> SavedGameSettings:
        game = data.get("cfGameSettings")
        visuals = data.get("cfVisualsSettings")
        opacity = visuals.get("particle_opacity") if isinstance(visuals, dict) else None
        if type(opacity) not in (int, float) or not 0 <= opacity <= 1:
            opacity = None
        return cls(
            _flag(game.get("skip_chest_animation")) if isinstance(game, dict) else None,
            _flag(game.get("auto_select_upgrades")) if isinstance(game, dict) else None,
            opacity,
        )


class SavedGameSettingsReader:
    """One cache per overlay. Only a visible widget polls the local file."""

    def __init__(self) -> None:
        self._stamp = None
        self._settings = SavedGameSettings()

    def read(self) -> SavedGameSettings:
        path = config.get_game_config_path()
        try:
            stat = os.stat(path) if path else None
        except OSError:
            stat = None
        if stat is None:
            self._stamp = None
            return SavedGameSettings()
        stamp = (path, stat.st_mtime_ns, stat.st_size, stat.st_ino)
        if stamp != self._stamp:
            data = config.load_game_config()
            if data is None:
                # A save may be in progress. Retry even if its timestamp stays put.
                self._stamp = None
                return SavedGameSettings()
            self._settings = SavedGameSettings.from_config(data)
            self._stamp = stamp
        return self._settings
