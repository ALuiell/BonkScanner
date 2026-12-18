"""Exercise real parsing and dispatch without installing an OS keyboard hook."""
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import keyboard
import pytest
import src

from app import config
from app.shortcut_validation import shortcuts_conflict, valid_shortcut
from core.run_control import RunControlError
from core.shortcut_state import begin_capture, end_capture
from infra.hotkeys import HotkeyBinding, ModifierAwareHotkeyManager
from infra.keyboard_run_control import KeyboardRunControlProvider


def test_mixed_sequence_capture_focus_and_malformed_siblings():
    fake = SimpleNamespace(parse_hotkey=keyboard.parse_hotkey,
                           key_to_scan_codes=keyboard.key_to_scan_codes,
                           hook=lambda callback: lambda: None)
    active = False
    manager = ModifierAwareHotkeyManager(fake, allowed_game_keys=["w", "bad_key_999"],
                                         is_game_window_active=lambda: active)
    calls = []
    with patch.object(manager, "_poll_mouse"):
        manager.start([
            HotkeyBinding("ctrl+mouse4, f6", lambda: calls.append("sequence"), True),
            HotkeyBinding("ctrl+", lambda: calls.append("bad")),
            HotkeyBinding("f8", lambda: calls.append("record")),
        ])

    def edge(key, kind="down", **extra):
        code = key if isinstance(key, int) else keyboard.key_to_scan_codes(key)[0]
        manager._on_keyboard_event(SimpleNamespace(scan_code=code, event_type=kind, **extra))

    def sequence():
        edge("ctrl")
        edge(-5)
        edge(-5, "up")
        edge("ctrl", "up")
        edge("f6")
        edge("f6", "up")

    try:
        assert len(manager.errors) == 1
        sequence()
        assert not calls
        active = True
        begin_capture()
        try:
            captured_at = time.time()
            sequence()
            edge("f8")
        finally:
            end_capture()
        edge("f8", time=captured_at)
        assert not calls
        edge("w")
        sequence()
        edge("w", "up")
        edge("f8")
        assert calls == ["sequence", "record"]
    finally:
        manager.stop()


@pytest.mark.parametrize("name", ["mouse4", "mouse5", "mouse_middle"])
def test_reset_sequence_releases_each_step_without_desktop_input(name):
    actions = []
    fake = SimpleNamespace(parse_hotkey=keyboard.parse_hotkey,
                           press=lambda key: actions.append(("down", key)),
                           release=lambda key: actions.append(("up", key)))
    provider = KeyboardRunControlProvider(fake, reset_hotkey=f"f5, ctrl+{name}",
                                          reset_hold_duration=.1, sleep=actions.append)
    with patch.object(provider, "_mouse_edge", side_effect=lambda key, down: actions.append((key, down))):
        provider.restart_run()
    assert actions == [("down", "f5"), ("up", "f5"), ("down", "ctrl"),
                       (name, True), .1, (name, False), ("up", "ctrl")]
    provider.reset_hotkey = ""
    with pytest.raises(RunControlError):
        provider.restart_run()


def test_blank_and_alias_conflicts():
    assert valid_shortcut("ctrl+mouse4, f8")
    assert not shortcuts_conflict("", "")
    assert shortcuts_conflict("ctrl+mouse4, f8", "F8")
    assert shortcuts_conflict("ctrl+mouse4", "control+mouse4")
    assert not shortcuts_conflict("ctrl+mouse4", "mouse5")


def test_dialog_clear_save_reload_and_confirm_transfer():
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.dialogs import SettingsDialog
    from ui.shortcut_settings import SHORTCUT_KEYS
    app = QApplication.instance() or QApplication([])
    owner = Mock()
    owner.has_premium_feature.return_value = False
    defaults = dict(zip((key for _, key in SHORTCUT_KEYS), ("f6", "r", "f8", "f9", "f11", "f10", "f7")))
    with (patch.multiple(config, **defaults), patch.dict(config.user_config),
          patch.object(config, "NATIVE_HOOK_ENABLED", False),
          patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", True),
          patch.object(config, "get_game_reset_time", return_value=None),
          patch.object(config, "save_settings_with_game_reset",
                       return_value=config.SettingsSaveResult(True)) as save,
          patch("ui.shortcut_settings.QMessageBox.question", return_value=QMessageBox.Yes),
          patch("ui.dialogs.QMessageBox.warning") as warning):
        view = SettingsDialog(None, master=owner)
        try:
            assert view.record_hotkey_entry._apply("f6")
            assert view.hotkey_entry.text() == ""
            for field in (view.overlay_edit_hotkey_entry, view.toggle_skip_chest_animation_hotkey_entry,
                          view.toggle_auto_select_upgrades_hotkey_entry, view.toggle_particles_opacity_hotkey_entry):
                field.clear_button.click()
            assert view.save(close_dialog=False)
            warning.assert_not_called()
            saved = save.call_args.args[0]
            assert saved["HOTKEY"] == saved["IN_GAME_OVERLAY_EDIT_HOTKEY"] == ""
            assert saved["PLAYER_STATS_RECORD_HOTKEY"] == "f6"
            view.reload_from_config()
            assert view.overlay_edit_hotkey_entry.text() == ""
            assert view.toggle_particles_opacity_hotkey_entry.text() == ""
        finally:
            view.close()
            app.processEvents()
