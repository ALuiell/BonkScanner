from types import SimpleNamespace
from unittest.mock import patch

from app import config
from ui.dialogs import SettingsDialog
from tests.test_gui_run_control import FakeCheckbox, FakeEntry


def dialog(**changes):
    values = dict(hotkey_entry=FakeEntry('f6'), reset_hotkey_entry=FakeEntry('r'),
                  record_hotkey_entry=FakeEntry('f8'), overlay_edit_hotkey_entry=FakeEntry('f9'),
                  native_hook_enabled_var=FakeCheckbox(False),
                  native_hook_hotkeys_enabled_var=FakeCheckbox(True),
                  toggle_skip_chest_animation_hotkey_entry=FakeEntry('f6'),
                  toggle_auto_select_upgrades_hotkey_entry=FakeEntry('f10'),
                  toggle_particles_opacity_hotkey_entry=FakeEntry('f7'),
                  master=SimpleNamespace(has_premium_feature=lambda feature: feature == 'native_hook'))
    values.update(changes)
    return SimpleNamespace(**values)


def test_conflicting_toggle_rejected_before_save():
    with patch.object(config, 'NATIVE_HOOK_ENABLED', False), patch.object(config, 'NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED', False), patch('ui.dialogs.QMessageBox.warning') as warning, patch.object(config, 'save_settings_with_game_reset') as save:
        assert SettingsDialog.save(dialog()) is False
        warning.assert_called_once()
        save.assert_not_called()


def test_premium_required_before_save():
    d = dialog(master=SimpleNamespace(has_premium_feature=lambda feature: False))
    with patch('ui.dialogs.QMessageBox.warning') as warning, patch.object(config, 'save_settings_with_game_reset') as save:
        assert SettingsDialog.save(d) is False
        warning.assert_called_once()
        save.assert_not_called()

def test_controls_are_on_dedicated_pages():
    from unittest.mock import MagicMock
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    with patch.object(config, 'get_game_reset_time', return_value=None):
        view = SettingsDialog(None, master=MagicMock())
    assert view.hotkeys_settings_page.isAncestorOf(view.hotkey_entry)
    assert view.hotkeys_settings_page.isAncestorOf(view.native_hook_hotkeys_enabled_var)
    assert view.hotkeys_settings_page.isAncestorOf(view.toggle_particles_opacity_hotkey_entry)
    assert view.restart_settings_page.isAncestorOf(view.native_hook_enabled_var)
    assert not view.general_settings_page.isAncestorOf(view.hotkey_entry)
    view.close()

def test_declining_first_enable_leaves_settings_unsaved():
    d = dialog(toggle_skip_chest_animation_hotkey_entry=FakeEntry('f11'))
    with patch.object(config, 'NATIVE_HOOK_ENABLED', False), patch.object(config, 'NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED', False), patch('ui.dialogs.ask_app_confirmation', return_value=False) as confirm, patch.object(config, 'save_settings_with_game_reset') as save:
        assert SettingsDialog.save(d) is False
        confirm.assert_called_once()
        save.assert_not_called()
