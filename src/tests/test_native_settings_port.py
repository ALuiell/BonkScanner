from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app import config
from ui.dialogs import SettingsDialog
from ui.shared import PremiumFeatureBadge
from tests.test_gui_run_control import FakeCheckbox, FakeEntry


def dialog(**changes):
    values = dict(hotkey_entry=FakeEntry('f6'), reset_hotkey_entry=FakeEntry('r'),
                  record_hotkey_entry=FakeEntry('f8'), overlay_edit_hotkey_entry=FakeEntry('f9'),
                  native_hook_enabled_var=FakeCheckbox(False),
                  native_hook_hotkeys_enabled_var=FakeCheckbox(True),
                  toggle_skip_chest_animation_hotkey_entry=FakeEntry('f11'),
                  toggle_auto_select_upgrades_hotkey_entry=FakeEntry('f10'),
                  toggle_particles_opacity_hotkey_entry=FakeEntry('f7'),
                  master=SimpleNamespace(has_premium_feature=lambda feature: False))
    values.update(changes)
    return SimpleNamespace(**values)


def test_conflicting_toggle_rejected_before_save():
    d = dialog(toggle_skip_chest_animation_hotkey_entry=FakeEntry("f6"))
    with (
        patch.object(config, "NATIVE_HOOK_ENABLED", False),
        patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False),
        patch("ui.dialogs.QMessageBox.warning") as warning,
        patch("ui.dialogs.ask_app_confirmation") as confirm,
        patch.object(config, "save_settings_with_game_reset") as save,
    ):
        assert SettingsDialog.save(d) is False
        warning.assert_called_once()
        confirm.assert_not_called()
        save.assert_not_called()


def test_only_background_restart_requires_premium_before_save():
    d = dialog(native_hook_enabled_var=FakeCheckbox(True))
    with (
        patch.object(config, "NATIVE_HOOK_ENABLED", False),
        patch("ui.dialogs.QMessageBox.warning") as warning,
        patch("ui.dialogs.ask_app_confirmation") as confirm,
        patch.object(config, "save_settings_with_game_reset") as save,
    ):
        assert SettingsDialog.save(d) is False
        warning.assert_called_once()
        confirm.assert_not_called()
        save.assert_not_called()


def test_free_user_can_enable_and_rebind_game_hotkeys():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    owner = MagicMock()
    owner.has_premium_feature.return_value = False
    with (
        patch.dict(vars(config), user_config=dict(config.user_config),
                   NATIVE_HOOK_ENABLED=False, NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED=False,
                   HOTKEY="f6", RESET_HOTKEY="r", PLAYER_STATS_RECORD_HOTKEY="f8",
                   IN_GAME_OVERLAY_EDIT_HOTKEY="f9", TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY="f11",
                   TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY="f10", TOGGLE_PARTICLES_OPACITY_HOTKEY="f7"),
        patch.object(config, "get_game_reset_time", return_value=None),
        patch.object(config, "read_game_quick_reset_time", return_value=config.GameConfigReadResult(True, value=0.01)),
        patch("ui.dialogs.QMessageBox.warning") as warning,
        patch("ui.dialogs.ask_app_confirmation", return_value=True) as confirm,
        patch.object(config, "save_settings_with_game_reset", return_value=config.SettingsSaveResult(True)) as save,
    ):
        view = SettingsDialog(None, master=owner)
        try:
            view.native_hook_hotkeys_enabled_var.setChecked(True)
            assert view.save(close_dialog=False)
            assert config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED
            assert not config.NATIVE_HOOK_ENABLED
            view.toggle_skip_chest_animation_hotkey_entry.setText("f12")
            assert view.save(close_dialog=False)
            assert save.call_args.args[0]["TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY"] == "f12"
            assert config.TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY == "f12"
            assert owner.setup_hotkeys.call_count == 2
            confirm.assert_called_once()
            warning.assert_not_called()
        finally:
            view.close()


def test_controls_are_on_dedicated_pages():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    with patch.object(config, 'get_game_reset_time', return_value=None):
        view = SettingsDialog(None, master=MagicMock())
    assert view.hotkeys_settings_page.isAncestorOf(view.hotkey_entry)
    assert view.hotkeys_settings_page.isAncestorOf(view.native_hook_hotkeys_enabled_var)
    assert view.hotkeys_settings_page.isAncestorOf(view.toggle_particles_opacity_hotkey_entry)
    assert view.restart_settings_page.isAncestorOf(view.native_hook_enabled_var)
    assert not view.hotkeys_settings_page.findChildren(PremiumFeatureBadge)
    assert view.restart_settings_page.findChildren(PremiumFeatureBadge)
    assert "Premium" not in view.native_hook_hotkeys_enabled_var.text()
    assert not view.general_settings_page.isAncestorOf(view.hotkey_entry)
    view.close()


def test_declining_first_enable_leaves_settings_unsaved():
    with (
        patch.object(config, "NATIVE_HOOK_ENABLED", False),
        patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False),
        patch("ui.dialogs.ask_app_confirmation", return_value=False) as confirm,
        patch.object(config, "save_settings_with_game_reset") as save,
    ):
        assert SettingsDialog.save(dialog()) is False
        confirm.assert_called_once()
        save.assert_not_called()


def test_confirmation_lists_only_the_selected_features():
    for restart, keys in ((True, False), (False, True), (True, True)):
        view = dialog(
            native_hook_enabled_var=FakeCheckbox(restart),
            native_hook_hotkeys_enabled_var=FakeCheckbox(keys),
            master=SimpleNamespace(has_premium_feature=lambda _feature: True),
        )
        with (
            patch.object(config, "NATIVE_HOOK_ENABLED", False),
            patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False),
            patch("ui.dialogs.l10n.tr", side_effect=lambda source: source),
            patch("ui.dialogs.ask_app_confirmation", return_value=False) as confirm,
            patch.object(config, "save_settings_with_game_reset") as save,
        ):
            assert SettingsDialog.save(view) is False
            args = confirm.call_args.kwargs
            assert args["title"] == "Enable Game Integration?"
            assert ("Auto-Reroll" in args["note"]) == restart
            assert ("Hotkeys" in args["note"]) == keys
            assert "does not modify game files" in args["message"]
            save.assert_not_called()


def test_component_warning_shows_plain_details_and_distinguishes_update_failure():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
    from gui_app import MegabonkApp

    app = QApplication.instance() or QApplication([])
    texts = []
    for stale in (True, False):
        owner = SimpleNamespace(window=QWidget())
        try:
            MegabonkApp.show_game_integration_error(owner, stale, "file <missing>")
            app.processEvents()
            box, = owner.window.findChildren(QMessageBox)
            assert box.textFormat() == Qt.PlainText
            assert box.detailedText() == "file <missing>"
            assert box.testAttribute(Qt.WA_ShowWithoutActivating)
            assert box.informativeText()
            texts.append(box.text())
            box.accept()
        finally:
            owner.window.close()
            owner.window.deleteLater()
            app.processEvents()
    assert texts[0] != texts[1]
