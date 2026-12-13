from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import src
from PySide6.QtWidgets import QApplication, QWidget

from app import config
from app.game_settings_overlay import SavedGameSettings, SavedGameSettingsReader
from core.localization import SUPPORTED_LANGUAGES
from core.overlay_localization import overlay_text
import gui_run_control
from gui_in_game_overlay_window import DraggableOverlayWidget, InGameOverlayWindow
from infra.localization_catalogs import create_translator
from projections.in_game_html import build_game_settings_overlay_html
from tests.support.scanner import build_run_control
from tests.test_gui_run_control import (
    FakeInGameOverlayWindow, FakeKeyboardModule, build_in_game_overlay_test_component,
)


def save(path, skip=1, auto=0, opacity=0.5):
    path.write_text(json.dumps({
        "cfGameSettings": {"skip_chest_animation": skip, "auto_select_upgrades": auto},
        "cfVisualsSettings": {"particle_opacity": opacity},
    }), encoding="utf-8")


def test_saved_settings_cache_recovers_from_partial_save_and_removal(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "get_game_config_path", lambda: str(path))
    reader = SavedGameSettingsReader()
    assert reader.read() == SavedGameSettings()
    save(path)
    with patch.object(config, "load_game_config", wraps=config.load_game_config) as load:
        assert reader.read() == SavedGameSettings(True, False, 0.5)
        assert reader.read() == SavedGameSettings(True, False, 0.5)
        load.assert_called_once_with()
    path.write_text('{"cfGameSettings":', encoding="utf-8")
    assert reader.read() == SavedGameSettings()
    save(path, 0, 1, 0)
    assert reader.read() == SavedGameSettings(False, True, 0)
    path.unlink()
    assert reader.read() == SavedGameSettings()


def test_invalid_fields_are_independently_unknown():
    assert SavedGameSettings.from_config({
        "cfGameSettings": {"skip_chest_animation": "0", "auto_select_upgrades": True},
        "cfVisualsSettings": {"particle_opacity": 1.01},
    }) == SavedGameSettings(None, True, None)
    assert SavedGameSettings.from_config({
        "cfGameSettings": [], "cfVisualsSettings": {"particle_opacity": False},
    }) == SavedGameSettings()
    assert SavedGameSettings.from_config({"cfVisualsSettings": {"particle_opacity": 1}}) == (
        SavedGameSettings(None, None, 1)
    )
    html = build_game_settings_overlay_html(None, None, None)
    assert html.count("—") == 3
    assert "Saved" not in html and "OFF" not in html


@pytest.mark.parametrize("language", SUPPORTED_LANGUAGES)
def test_render_translations_and_safe_key_labels(language):
    translator = create_translator(language=language)
    html = build_game_settings_overlay_html(
        False, True, 0.25, hotkeys=("ctrl+f3", "<q>", "f7"), translator=translator,
    )
    for source in ("Skip Chest", "Auto Level", "Effect Details", "ON", "OFF"):
        assert overlay_text(translator, source) in html
    assert "CTRL+F3" in html and "&lt;Q&gt;" in html and "F7" in html
    assert html.count("<tr>") == 3 and "%" not in html


@pytest.mark.parametrize("opacity, state", [(0, "OFF"), (0.01, "ON"), (0.5, "ON"), (1, "ON"), (None, "—")])
def test_particle_opacity_uses_the_same_binary_indicator_as_the_other_rows(opacity, state):
    html = build_game_settings_overlay_html(True, False, opacity)
    rows = html.split("<tr>")[1:]
    assert len(rows) == 3
    for row, label in zip(rows, ("Skip Chest", "Auto Level", "Effect Details")):
        assert label in row
    assert f">{state}</td>" in rows[2]
    assert html.count("#19ed62") == 1 + (state == "ON")
    assert html.count("#ff3838") == 1 + (state == "OFF")


def test_widget_uses_saved_values_with_and_without_hotkeys(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "config.json"
    save(path)
    monkeypatch.setattr(config, "get_game_config_path", lambda: str(path))
    overlay = build_in_game_overlay_test_component(is_game_window_active=lambda _: True)
    control = build_run_control()
    loader = Mock()
    control._native_hook_loader = loader
    overlay._game_setting_hotkeys = control.game_setting_hotkeys
    parent = QWidget()
    parent.resize(800, 400)
    widget = DraggableOverlayWidget("game_settings", parent)
    widget.show()
    window = FakeInGameOverlayWindow(visible=True)
    window.widgets = {"game_settings": widget}
    overlay.in_game_overlay_window = window
    cfg = {"enabled": True, "widgets": {"game_settings": {"enabled": False, "x": 799, "y": 20}}}
    monkeypatch.setattr(config, "IN_GAME_OVERLAY", cfg)
    monkeypatch.setattr(config, "NATIVE_HOOK_ENABLED", False)
    monkeypatch.setattr(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False)
    monkeypatch.setattr(config, "profile_read_only_reason", lambda: "")
    keyboard = FakeKeyboardModule()
    monkeypatch.setattr(gui_run_control, "keyboard", keyboard)
    monkeypatch.setattr(gui_run_control, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(config, "TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY", "f11")
    monkeypatch.setattr(config, "TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY", "f10")
    monkeypatch.setattr(config, "TOGGLE_PARTICLES_OPACITY_HOTKEY", "f7")

    def render():
        overlay._overlay_fast_tick_once()
        return widget.label.text()

    with patch.object(config, "load_game_config") as read:
        overlay._overlay_fast_tick_once()
        read.assert_not_called()
    cfg["widgets"]["game_settings"]["enabled"] = True
    standalone = render()
    assert standalone.count("<tr>") == 3 and "F11" not in standalone
    assert config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED is False
    monkeypatch.setattr(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", True)
    try:
        control.setup_hotkeys()
        assert control.game_setting_hotkeys() == ("f11", "f10", "f7")
        assert render() == standalone
        cfg["widgets"]["game_settings"]["show_hotkeys"] = True
        integrated = render()
        assert all(key in integrated for key in ("F11", "F10", "F7"))
        # Right-edge clamping must not move the widget when the last OFF disappears.
        bounds = widget.geometry()
        save(path, 1, 1, 1)
        assert render().count("#19ed62") == 3
        assert widget.geometry() == bounds
        save(path)
        cfg["widgets"]["game_settings"]["show_hotkeys"] = False
        assert render() == standalone
        assert control.game_setting_hotkeys() == ("f11", "f10", "f7")
        cfg["widgets"]["game_settings"]["show_hotkeys"] = True
        save(path, 0, 1, 0)
        monkeypatch.setattr(config, "TOGGLE_PARTICLES_OPACITY_HOTKEY", "ctrl+f8")
        control.setup_hotkeys()
        changed = render()
        assert "CTRL+F8" in changed and "F7" not in changed
        assert changed.count("#ff3838") == 2 and integrated.count("#ff3838") == 1
        control._native_hook_error = "unavailable"
        fallback = render()
        assert "CTRL+F8" not in fallback and fallback.count("#ff3838") == 2
        control._native_hook_error = None
        with patch.object(keyboard, "hook", side_effect=OSError("registration failed")):
            control.setup_hotkeys()
        assert render() == fallback
        assert not loader.mock_calls
    finally:
        control.stop_hotkeys()


def test_widget_is_opt_in_and_position_and_scale_survive_normalization(monkeypatch):
    app = QApplication.instance() or QApplication([])
    assert not config.normalize_in_game_overlay_config({})["widgets"]["game_settings"]["enabled"]
    widget = dict(enabled=True, x=123, y=234, scale=1.5)
    cfg = config.normalize_in_game_overlay_config({"widgets": {"game_settings": widget}})
    assert cfg["widgets"]["game_settings"]["show_hotkeys"] is False
    monkeypatch.setattr(config, "IN_GAME_OVERLAY", cfg)
    window = InGameOverlayWindow(build_in_game_overlay_test_component())
    try:
        actual = window.widgets["game_settings"]
        assert not actual.isHidden()
        assert (actual.x(), actual.y()) == (123, 234)
        assert "24px" in actual.label.styleSheet()
    finally:
        window.deleteLater()
