from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QMessageBox
from ui.shortcut_settings import configure_shortcut_fields
from gui_in_game_overlay_settings import _accept_overlay_shortcut, _save_in_game_overlay_hotkey
from app import config

class Field:
    def __init__(self, value): self.value = value
    def text(self): return self.value
    def setText(self, value): self.value = value


def test_transfer_confirm_and_cancel():
    scan, reset = Field('f6'), Field('r')
    configure_shortcut_fields(None, [('Scan', scan), ('Reset', reset)])
    with patch('ui.shortcut_settings.valid_shortcut', return_value=True), patch('ui.shortcut_settings.shortcuts_conflict', side_effect=lambda a, b: a == b), patch('ui.shortcut_settings.QMessageBox.question', return_value=QMessageBox.No):
        assert reset.accept_change('f6') is False
        assert scan.text() == 'f6'
    with patch('ui.shortcut_settings.valid_shortcut', return_value=True), patch('ui.shortcut_settings.shortcuts_conflict', side_effect=lambda a, b: a == b), patch('ui.shortcut_settings.QMessageBox.question', return_value=QMessageBox.Yes):
        assert reset.accept_change('f6') is True
        assert scan.text() == ''


def test_overlay_transfer_saved_together_and_clear():
    owner = SimpleNamespace(igo_hotkey_entry=Field('f6'), rebind_hotkeys=Mock())
    values = {'HOTKEY': 'f6', 'IN_GAME_OVERLAY_EDIT_HOTKEY': 'f9'}
    with patch.object(config, 'HOTKEY', 'f6'), patch.object(config, 'IN_GAME_OVERLAY_EDIT_HOTKEY', 'f9'), patch.object(config, 'user_config', values), patch.object(config, 'update_config', side_effect=lambda mutate: (mutate(values), SimpleNamespace(success=True))[1]) as save, patch('gui_in_game_overlay_settings.confirm_transfer', return_value=['HOTKEY']), patch('gui_in_game_overlay_settings.refresh_in_game_overlay_hotkey_ui'):
        assert _accept_overlay_shortcut(owner, 'f6')
        assert values['HOTKEY'] == 'f6'
        _save_in_game_overlay_hotkey(owner)
        assert values['HOTKEY'] == '' and values['IN_GAME_OVERLAY_EDIT_HOTKEY'] == 'f6'
        save.assert_called_once()
        owner.igo_hotkey_entry.setText('')
        assert _accept_overlay_shortcut(owner, '')
        _save_in_game_overlay_hotkey(owner)
        assert values['IN_GAME_OVERLAY_EDIT_HOTKEY'] == ''
