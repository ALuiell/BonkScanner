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


def test_toggle_conflicts_include_modified_and_sequence_triggers():
    import keyboard

    codes = {"f6": 64, "f7": 65, "f8": 66, "f9": 67,
             "f10": 68, "f11": 87, "r": 19, "shift": 42, "ctrl": 29}

    def parse(value):
        return tuple(tuple((codes[key.strip()],) for key in step.split("+"))
                     for step in value.split(","))

    for changes in (
        {"toggle_skip_chest_animation_hotkey_entry": FakeEntry("shift+f6")},
        {"toggle_skip_chest_animation_hotkey_entry": FakeEntry("shift+f10")},
        {"hotkey_entry": FakeEntry("f6,f11")},
    ):
        with (patch.object(keyboard, "parse_hotkey", side_effect=parse),
              patch.object(config, "HOTKEY_GAME_KEY_WHITELIST", ["left shift"]),
              patch.object(keyboard, "key_to_scan_codes", return_value=(42,)),
              patch.object(config, "NATIVE_HOOK_ENABLED", False),
              patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False),
              patch("ui.dialogs.QMessageBox.warning") as warning,
              patch.object(config, "save_settings_with_game_reset") as save):
            assert SettingsDialog.save(dialog(**changes)) is False
            warning.assert_called_once()
            save.assert_not_called()


def test_guide_cached_pages_refresh_configured_keys():
    from PySide6.QtWidgets import QApplication, QLabel, QWidget
    from ui.guides.guides import QuickGuide

    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    with (patch.object(config, "HOTKEY", "f6"),
          patch.object(config, "TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY", "f11")):
        guide = QuickGuide(owner, app=SimpleNamespace(), overlay_widgets=None, topic="game_hotkeys")
        try:
            guide.select("background")
            config.HOTKEY = "ctrl+f12"
            config.TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY = "shift+f7"
            guide.select("game_hotkeys")
            labels = guide._pages["game_hotkeys"].findChildren(QLabel)
            assert "SHIFT+F7" in [label.text() for label in labels]
            guide.select("background")
            labels = guide._pages["background"].findChildren(QLabel)
            assert "CTRL+F12" in [label.text() for label in labels]
        finally:
            guide.close()
            owner.close()
            app.processEvents()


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


def test_expired_restart_preference_does_not_advertise_background_restart_for_free_hotkeys():
    view = dialog(native_hook_enabled_var=FakeCheckbox(True))
    with (
        patch.object(config, "NATIVE_HOOK_ENABLED", True),
        patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False),
        patch("ui.dialogs.l10n.tr", side_effect=lambda source: source),
        patch("ui.dialogs.ask_app_confirmation", return_value=False) as confirm,
        patch.object(config, "save_settings_with_game_reset") as save,
    ):
        assert SettingsDialog.save(view) is False
        note = confirm.call_args.kwargs["note"]
        assert "Hotkeys" in note
        assert "Auto-Reroll" not in note
        save.assert_not_called()


def test_reused_dialog_tracks_restart_access_and_preserves_free_bindings():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    owner = MagicMock()
    owner.has_premium_feature.return_value = False
    with (
        patch.object(config, "NATIVE_HOOK_ENABLED", False),
        patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", True),
        patch.object(config, "get_game_reset_time", return_value=None),
        patch.object(config, "save_settings_with_game_reset") as save,
    ):
        view = SettingsDialog(None, master=owner)
        try:
            view.show_page("restart")
            box = view.native_hook_enabled_var
            badge = view.restart_premium_badge
            lock = view.restart_lock_icon
            status = view.restart_lock_status
            assert not lock.pixmap().isNull() and status.text()
            assert not lock.isHidden() and not status.isHidden()
            assert not box.isEnabled()
            assert badge.property("premiumState") == "locked"
            badge.click()
            assert view.settings_tabs.currentWidget() is view.supporter_access_page
            owner.has_premium_feature.return_value = True
            view.show_page("restart")
            assert box.isEnabled()
            assert lock.isHidden() and status.isHidden()
            assert badge.property("premiumState") == "active"
            assert not view._general_settings_dirty

            config.NATIVE_HOOK_ENABLED = True
            view.reload_from_config()
            view.toggle_skip_chest_animation_hotkey_entry.setText("f12")
            owner.has_premium_feature.return_value = False
            view.reset_timing_timer.timeout.emit()
            assert badge.property("premiumState") == "locked"
            assert box.isChecked() and box.isEnabled()
            assert not lock.isHidden() and not status.isHidden()
            assert not view.restart_access_notice.isHidden()
            assert view.native_hook_hotkeys_enabled_var.isChecked()
            assert view.native_hook_hotkeys_enabled_var.isEnabled()
            assert view.toggle_skip_chest_animation_hotkey_entry.text() == "f12"
            assert not view._general_settings_dirty
            box.click()
            assert not box.isChecked() and not box.isEnabled()
            assert not lock.isHidden() and not status.isHidden()
            assert view.restart_access_notice.isHidden()
            assert config.NATIVE_HOOK_ENABLED
            owner.has_premium_feature.return_value = True
            view.reload_from_config()
            assert box.isEnabled() and box.isChecked()
            assert lock.isHidden() and status.isHidden()
            assert view.restart_access_notice.isHidden()
            assert badge.property("premiumState") == "active"
            save.assert_not_called()
        finally:
            view.close()
            view.deleteLater()
            app.processEvents()


def test_inline_guides_follow_their_checkboxes_and_open_while_restart_is_locked():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QPushButton
    from ui.shared import PremiumFeatureGroup, resource_path
    from ui.styles import build_qt_app_stylesheet

    app = QApplication.instance() or QApplication([])
    owner = MagicMock()
    owner.has_premium_feature.return_value = False
    with patch.object(config, "NATIVE_HOOK_ENABLED", False), patch.object(config, "get_game_reset_time", return_value=None):
        view = SettingsDialog(None, master=owner)
        try:
            view.setAttribute(Qt.WA_DontShowOnScreen)
            view.setStyleSheet(build_qt_app_stylesheet(resource_path("media/checkmark.svg").replace("\\", "/")))
            view.show()
            for page, checkbox, topic in (
                ("hotkeys", view.native_hook_hotkeys_enabled_var, "game_hotkeys"),
                ("restart", view.native_hook_enabled_var, "background"),
            ):
                view.show_page(page)
                app.processEvents()
                guide, = [button for button in view.findChildren(QPushButton)
                          if button.property("guideTopic") == topic]
                assert guide.isVisible() and guide.isEnabled()
                assert guide.toolTip() and guide.accessibleName()
                assert guide.width() == guide.height() == 24
                assert guide.parentWidget() is checkbox.parentWidget()
                assert abs(guide.geometry().center().y() - checkbox.geometry().center().y()) <= 1
                assert 0 < guide.x() - checkbox.geometry().right() <= 10
                owner.open_quick_guide.reset_mock()
                guide.click()
                owner.open_quick_guide.assert_called_once_with(topic, owner=view)

            group = view.restart_settings_page.findChild(PremiumFeatureGroup)
            assert group.title_badge is view.restart_premium_badge
            assert group.isAncestorOf(view.native_hook_enabled_var)
            assert group.y() > view.force_reset_on_double_tap_var.geometry().bottom()
            assert not view.native_hook_enabled_var.isEnabled()
            assert "Premium" not in view.native_hook_enabled_var.text()
            assert not view._general_settings_dirty
        finally:
            view.close()
            view.deleteLater()
            app.processEvents()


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
            # Unlike left Shift, Ctrl is not an extra movement key by default.
            view.toggle_skip_chest_animation_hotkey_entry.setText("ctrl+f6")
            assert view.save(close_dialog=False)
            assert save.call_args.args[0]["TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY"] == "ctrl+f6"
            assert config.TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY == "ctrl+f6"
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


def test_unavailable_notice_survives_dismissal_and_settings_reopen_without_changing_preferences():
    from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
    from gui_app import MegabonkApp

    app = QApplication.instance() or QApplication([])
    owner = MagicMock()
    owner.window = QWidget()
    with (
        patch.object(config, "get_game_reset_time", return_value=None),
        patch.object(config, "NATIVE_HOOK_ENABLED", True),
        patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", True),
        patch.object(config, "save_settings_with_game_reset") as save,
    ):
        view = SettingsDialog(owner.window, master=owner)
        try:
            owner._settings_dialog = view
            view.show_page("hotkeys")
            view.show()
            app.processEvents()
            assert all(label.isHidden() for label in view.integration_notices)
            MegabonkApp.show_game_integration_error(owner, False, "missing")
            app.processEvents()
            warning, = view.findChildren(QMessageBox)
            warning.accept()
            assert all(not label.isHidden() for label in view.integration_notices)
            assert view.native_hook_enabled_var.isChecked()
            assert view.native_hook_hotkeys_enabled_var.isChecked()
            assert not view._general_settings_dirty
            view.close()
            view = SettingsDialog(owner.window, master=owner)
            assert all(not label.isHidden() for label in view.integration_notices)
            assert view.restart_settings_page.isAncestorOf(view.integration_notices[0])
            assert view.hotkeys_settings_page.isAncestorOf(view.integration_notices[1])
            save.assert_not_called()
        finally:
            view.close()
            owner.window.close()
            owner.window.deleteLater()
            app.processEvents()


def test_manual_component_recovery_requires_confirmation_and_stays_disabled_after_success():
    from PySide6.QtWidgets import QApplication
    from infra.hook_loader import NativeHookLoader

    app = QApplication.instance() or QApplication([])
    owner = MagicMock()
    owner.game_integration_unavailable = True
    owner.game_integration_stale = False
    owner.game_integration_restored = False
    with (patch.object(config, 'get_game_reset_time', return_value=None),
          patch.object(config, 'profile_read_only_reason', return_value=''),
          patch('ui.dialogs.ask_app_confirmation', return_value=False) as confirm,
          patch.object(NativeHookLoader, 'restore_component', create=True) as restore,
          patch('ui.dialogs.QMessageBox.information') as info):
        view = SettingsDialog(None, master=owner)
        try:
            assert all(not b.isHidden() and b.isEnabled() for b in view.integration_recovery_buttons)
            view.integration_recovery_buttons[0].click()
            restore.assert_not_called()
            confirm.return_value = True
            view.integration_recovery_buttons[1].click()
            restore.assert_called_once()
            assert 'base_path' in restore.call_args.kwargs
            assert all(not b.isEnabled() for b in view.integration_recovery_buttons)
            info.assert_called_once()
            view._restore_game_integration()
            restore.assert_called_once()
            view.close()
            view = SettingsDialog(None, master=owner)
            assert all(not b.isEnabled() for b in view.integration_recovery_buttons)
        finally:
            view.close()
            view.deleteLater()
            app.processEvents()


def test_recovery_failure_read_only_and_stale_are_guarded():
    from PySide6.QtWidgets import QApplication
    from infra.hook_loader import NativeHookLoader

    app = QApplication.instance() or QApplication([])
    owner = MagicMock(game_integration_unavailable=True, game_integration_stale=False,
                      game_integration_restored=False)
    with (patch.object(config, 'get_game_reset_time', return_value=None),
          patch.object(config, 'profile_read_only_reason', return_value='') as readonly,
          patch('ui.dialogs.ask_app_confirmation', return_value=True) as confirm,
          patch.object(NativeHookLoader, 'restore_component', side_effect=OSError('denied'), create=True) as restore,
          patch('ui.dialogs.QMessageBox.warning') as warning):
        view = SettingsDialog(None, master=owner)
        try:
            view._restore_game_integration()
            warning.assert_called_once()
            assert all(b.isEnabled() for b in view.integration_recovery_buttons)
            readonly.return_value = 'read-only'
            view._restore_game_integration()
            assert restore.call_count == 1
            assert all(not b.isEnabled() for b in view.integration_recovery_buttons)
            readonly.return_value = ''
            owner.game_integration_stale = True
            view.show_integration_unavailable()
            assert all(b.isHidden() for b in view.integration_recovery_buttons)
            assert all(not label.isHidden() for label in view.integration_stale_notices)
            view._restore_game_integration()
            assert restore.call_count == 1
            assert confirm.call_count == 1
        finally:
            view.close()
            view.deleteLater()
            app.processEvents()
