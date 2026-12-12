from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import src  # noqa: F401
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QScrollArea, QWidget

import gui_app
from app import config
from gui_app import MegabonkApp


class _SettingsOwner:
    open_settings_dialog = MegabonkApp.open_settings_dialog
    _settings_dialog_destroyed = MegabonkApp._settings_dialog_destroyed
    open_help_dialog = MegabonkApp.open_help_dialog
    _log_dialog_failure = MegabonkApp._log_dialog_failure

    def __init__(self) -> None:
        self.window = QWidget()
        self._settings_dialog = None
        self.logs: list[tuple[str, str | None]] = []

    def log(self, message: str, tag: str | None = None) -> None:
        self.logs.append((message, tag))


class _SettingsDialogProbe(QDialog):
    instances: list["_SettingsDialogProbe"] = []

    def __init__(self, parent, *, master) -> None:
        super().__init__(parent)
        self.master = master
        self.open_calls = 0
        self.raise_calls = 0
        self.activate_calls = 0
        self.reload_calls = 0
        self.page_calls = []
        self.instances.append(self)

    def exec(self) -> int:
        raise AssertionError("Settings must not use a nested QDialog.exec() loop")

    def open(self) -> None:
        self.open_calls += 1
        super().open()

    def raise_(self) -> None:
        self.raise_calls += 1
        super().raise_()

    def activateWindow(self) -> None:
        self.activate_calls += 1
        super().activateWindow()

    def reload_from_config(self) -> None:
        self.reload_calls += 1

    def show_page(self, page: str) -> None:
        self.page_calls.append(page)


class SettingsDialogLifecycleTests(unittest.TestCase):
    _keepalive: list[_SettingsOwner] = []

    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        _SettingsDialogProbe.instances.clear()
        original_user_config = dict(config.user_config)
        original_values = {
            name: getattr(config, name)
            for name in (
                "HOTKEY",
                "RESET_HOTKEY",
                "PLAYER_STATS_RECORD_HOTKEY",
                "IN_GAME_OVERLAY_EDIT_HOTKEY",
                "AUTO_START_RECORDING",
                "SHOW_OBS_REMINDER_ON_START_SCANNER",
                "STOP_SCANNING_ON_PLAYER_MOVEMENT",
                "RESET_HOLD_DURATION",
                "PLAYER_STATS_RECORD_INTERVAL_SECONDS",
            )
        }
        self.addCleanup(config.user_config.update, original_user_config)
        self.addCleanup(config.user_config.clear)
        for name, value in original_values.items():
            self.addCleanup(setattr, config, name, value)
        self.owner = _SettingsOwner()

    def tearDown(self) -> None:
        dialog = self.owner._settings_dialog
        if dialog is not None:
            dialog.close()
        self.owner.window.close()
        # Match production ownership: the application and its one reusable
        # settings dialog live until process shutdown. A global DeferredDelete
        # flush here would also execute unrelated Qt deletions from other tests.
        self._keepalive.append(self.owner)

    def test_one_dialog_is_reused_until_qt_destroys_it(self) -> None:
        with patch.object(gui_app, "SettingsDialog", _SettingsDialogProbe):
            self.owner.open_settings_dialog()
            dialog = self.owner._settings_dialog

            self.assertIsInstance(dialog, _SettingsDialogProbe)
            self.assertIs(dialog.master, self.owner)
            self.assertEqual(dialog.open_calls, 1)

            self.owner.open_settings_dialog()
            self.assertEqual(len(_SettingsDialogProbe.instances), 1)
            self.assertEqual(dialog.raise_calls, 1)
            self.assertEqual(dialog.activate_calls, 1)

            dialog.reject()
            self.assertIs(self.owner._settings_dialog, dialog)

            self.owner.open_settings_dialog()
            self.assertIs(self.owner._settings_dialog, dialog)
            self.assertEqual(len(_SettingsDialogProbe.instances), 1)
            self.assertEqual(dialog.reload_calls, 1)
            self.assertEqual(dialog.open_calls, 2)

    def test_failed_reuse_is_replaced_without_old_destroyed_clearing_new(self) -> None:
        with patch.object(gui_app, "SettingsDialog", _SettingsDialogProbe):
            self.owner.open_settings_dialog()
            first = self.owner._settings_dialog
            first.reject()
            first.reload_from_config = MagicMock(
                side_effect=RuntimeError("native handle was deleted")
            )
            first.deleteLater = MagicMock()

            self.owner.open_settings_dialog()
            replacement = self.owner._settings_dialog
            self.owner._settings_dialog_destroyed(first)

        self.assertIsNot(replacement, first)
        self.assertIs(self.owner._settings_dialog, replacement)
        first.deleteLater.assert_called_once_with()
        self.assertTrue(any("native handle was deleted" in text for text, _ in self.owner.logs))

    def test_page_request_reaches_new_and_visible_settings_dialog(self) -> None:
        with patch.object(gui_app, "SettingsDialog", _SettingsDialogProbe):
            self.owner.open_settings_dialog(page="support")
            dialog = self.owner._settings_dialog
            self.assertEqual(dialog.page_calls, ["support"])

            self.owner.open_settings_dialog(page="support")
            self.assertEqual(dialog.page_calls, ["support", "support"])
            self.assertEqual(dialog.raise_calls, 1)

    def test_appearance_cancel_reloads_saved_selection(self) -> None:
        from ui.themes import THEME_CONFIG_KEY

        config.user_config[THEME_CONFIG_KEY] = "halloween"
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog
        self.assertEqual(dialog.theme_selector.currentData(), "halloween")
        dialog.theme_selector.setCurrentIndex(dialog.theme_selector.findData("original"))
        self.assertTrue(dialog._general_settings_dirty)
        dialog.reject()
        self.assertEqual(config.user_config[THEME_CONFIG_KEY], "halloween")
        dialog.reload_from_config()
        self.assertEqual(dialog.theme_selector.currentData(), "halloween")

    def test_appearance_save_commits_before_live_application(self) -> None:
        from ui.themes import THEME_CONFIG_KEY

        config.user_config[THEME_CONFIG_KEY] = "halloween"
        self.owner.apply_visual_theme = MagicMock(
            side_effect=lambda: self.assertEqual(config.user_config[THEME_CONFIG_KEY], "original")
        )
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog
        dialog.theme_selector.setCurrentIndex(dialog.theme_selector.findData("original"))
        with patch.object(config, "save_settings_with_game_reset",
                          return_value=config.SettingsSaveResult(True)) as save:
            self.assertTrue(dialog.save(close_dialog=False))
        self.assertEqual(save.call_args.args[0][THEME_CONFIG_KEY], "original")
        self.owner.apply_visual_theme.assert_called_once_with()
        dialog.reload_from_config()
        self.assertEqual(dialog.theme_selector.currentData(), "original")

    def test_failed_appearance_save_keeps_edits_and_current_theme(self) -> None:
        from ui.themes import THEME_CONFIG_KEY

        config.user_config[THEME_CONFIG_KEY] = "halloween"
        self.owner.apply_visual_theme = MagicMock()
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog
        dialog.theme_selector.setCurrentIndex(dialog.theme_selector.findData("original"))
        with patch.object(config, "save_settings_with_game_reset",
                          return_value=config.SettingsSaveResult(False, reason="disk full")), \
                patch.object(type(dialog), "_show_game_reset_notice"):
            self.assertFalse(dialog.save(close_dialog=False))
        self.assertEqual(config.user_config[THEME_CONFIG_KEY], "halloween")
        self.assertEqual(dialog.theme_selector.currentData(), "original")
        self.owner.apply_visual_theme.assert_not_called()

    def test_help_is_modeless_and_reuses_the_open_language_tab(self) -> None:
        window = self.owner.window
        with patch.object(gui_app.HelpDialog, "exec") as nested_loop:
            self.owner.open_help_dialog()
            nested_loop.assert_not_called()
        dialog, = window.findChildren(gui_app.HelpDialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.windowModality(), Qt.NonModal)
        self.assertIsNot(QApplication.activeModalWidget(), dialog)
        tabs = dialog._help_tabs
        language = (tabs.currentIndex() + 1) % tabs.count()
        tabs.setCurrentIndex(language)
        self.owner.open_help_dialog()
        self.assertEqual(window.findChildren(gui_app.HelpDialog), [dialog])
        self.assertEqual(tabs.currentIndex(), language)
        self.assertEqual(self.owner.logs, [])
        dialog.close()
        QApplication.sendPostedEvents(dialog, QEvent.DeferredDelete)
        self.assertEqual(window.findChildren(gui_app.HelpDialog), [])

    def test_help_can_reopen_before_previous_delete_is_delivered(self) -> None:
        window = self.owner.window
        with patch.object(gui_app.HelpDialog, "exec") as nested_loop:
            self.owner.open_help_dialog()
            first, = window.findChildren(gui_app.HelpDialog)
            first.accept()
            self.owner.open_help_dialog()
            nested_loop.assert_not_called()
        QApplication.sendPostedEvents(first, QEvent.DeferredDelete)
        current, = window.findChildren(gui_app.HelpDialog)
        self.assertTrue(current.isVisible())
        current.reject()
        QApplication.sendPostedEvents(current, QEvent.DeferredDelete)
        self.assertEqual(window.findChildren(gui_app.HelpDialog), [])

    def test_real_widgets_survive_repeated_save_and_cancel_cycles(self) -> None:
        game_value = config.reset_hold_duration_to_game_value(
            config.RESET_HOLD_DURATION,
            safety_margin=config.RESET_HOLD_SAFETY_MARGIN,
        )
        # This is a widget-lifecycle test, so keep it independent of the real
        # Megabonk config on the machine running the suite. A mismatched or
        # missing game file opens the intentional modal result notice and makes
        # this offscreen loop wait for user input; the real persistence path has
        # dedicated transaction tests.
        with patch.object(
            config,
            "read_game_quick_reset_time",
            return_value=config.GameConfigReadResult(True, value=game_value),
        ), patch.object(
            config,
            "save_settings_with_game_reset",
            return_value=config.SettingsSaveResult(True),
        ):
            for cycle in range(100):
                self.owner.open_settings_dialog()
                dialog = self.owner._settings_dialog
                self.assertIsNotNone(dialog)

                if cycle % 2:
                    dialog.auto_start_recording_var.setChecked(False)
                    dialog.save()
                else:
                    dialog.hotkey_entry.setText("discard me")
                    dialog.reject()

                QApplication.processEvents()
                self.assertIs(self.owner._settings_dialog, dialog, cycle)

                self.owner.open_settings_dialog()
                self.assertIs(self.owner._settings_dialog, dialog, cycle)
                self.assertEqual(dialog.hotkey_entry.text(), str(config.HOTKEY))
                dialog.reject()

    def test_save_button_persists_edits_and_closes_on_each_page(self) -> None:
        for index, page in enumerate(("general", "restart", "support", "data")):
            with self.subTest(page=page):
                self.owner.open_settings_dialog(page=page)
                dialog = self.owner._settings_dialog
                new_hotkey = f"f{index + 10}"
                dialog.hotkey_entry.setText(new_hotkey)
                dialog.hotkey_entry.textEdited.emit(new_hotkey)
                QApplication.processEvents()

                with patch.object(
                    config,
                    "save_settings_with_game_reset",
                    return_value=config.SettingsSaveResult(True),
                ) as persist:
                    QTest.mouseClick(dialog.save_btn, Qt.LeftButton)

                persist.assert_called_once()
                self.assertEqual(persist.call_args.args[0]["HOTKEY"], new_hotkey)
                self.assertEqual(config.HOTKEY, new_hotkey)
                self.assertEqual(dialog.result(), QDialog.Accepted)
                self.assertFalse(dialog.isVisible())

    def test_failed_save_button_keeps_dialog_and_edits_open(self) -> None:
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog
        initial_hotkey = config.HOTKEY
        dialog.hotkey_entry.setText("f7")
        dialog.hotkey_entry.textEdited.emit("f7")
        QApplication.processEvents()

        with patch.object(
            config,
            "save_settings_with_game_reset",
            return_value=config.SettingsSaveResult(False, reason="disk unavailable"),
        ) as persist, patch.object(type(dialog), "_show_game_reset_notice") as notice:
            QTest.mouseClick(dialog.save_btn, Qt.LeftButton)

        persist.assert_called_once()
        notice.assert_called_once()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.hotkey_entry.text(), "f7")
        self.assertEqual(config.HOTKEY, initial_hotkey)
        self.assertNotEqual(dialog.result(), QDialog.Accepted)

    def test_snapshot_interval_control_accepts_then_clamps_subminimum_input(self) -> None:
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog

        self.assertIsNotNone(dialog)
        dialog.record_interval_entry.setFocus()
        dialog.record_interval_entry.lineEdit().selectAll()
        QTest.keyClicks(dialog.record_interval_entry, "5")

        # Keeping the editor's technical range at 10 rejects the single-digit
        # intermediate text and can merge it with the old value (for example,
        # 5 + 0 -> 50). Let the user finish typing, then apply the real minimum.
        self.assertEqual(dialog.record_interval_entry.lineEdit().text(), "5 s")
        self.assertEqual(dialog.record_interval_entry.value(), 5)
        dialog.record_interval_entry.editingFinished.emit()

        self.assertEqual(
            dialog.record_interval_entry.value(),
            config.MIN_RECORDING_SNAPSHOT_INTERVAL_SECONDS,
        )

    def test_support_routes_are_available_on_all_settings_pages(self) -> None:
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog
        self.assertIsNotNone(dialog)
        dialog.show()
        QApplication.processEvents()

        self.assertEqual(
            [
                dialog.settings_tabs.tabText(index)
                for index in range(dialog.settings_tabs.count())
            ],
            ["General", "Hotkeys", "Restart", "Data", "Support"],
        )
        self.assertIsNone(
            dialog.general_settings_page.findChild(QWidget, "SupporterAccessCard")
        )
        self.assertIsNotNone(
            dialog.supporter_access_page.findChild(QWidget, "SupporterAccessCard")
        )
        for button in (dialog.patreon_btn, dialog.crypto_btn, dialog.github_btn, dialog.discord_btn):
            self.assertTrue(dialog.general_settings_page.isAncestorOf(button))
            self.assertTrue(button.isVisible())
        for page in (dialog.general_settings_page, dialog.hotkeys_settings_page, dialog.restart_settings_page, dialog.data_storage_page):
            dialog.settings_tabs.setCurrentWidget(page)
            QApplication.processEvents()
            with patch.object(dialog, "_open_external_page") as open_page:
                for name, label in (("PatreonButton", "Patreon"), ("CryptoButton", "Crypto"),
                                    ("GithubButton", "GitHub"), ("DiscordButton", "Discord")):
                    button = page.findChild(QPushButton, name)
                    self.assertIsNotNone(button)
                    self.assertEqual(button.text(), label)
                    self.assertTrue(button.isVisible())
                    if button.isEnabled():
                        button.click()
                        open_page.assert_called_once()
                        open_page.reset_mock()
        for name in ("PatreonButton", "CryptoButton", "GithubButton", "DiscordButton"):
            self.assertIsNone(dialog.supporter_access_page.findChild(QPushButton, name))
        self.assertTrue(dialog.supporter_access_page.isAncestorOf(dialog.supporter_access_page.patreon_btn))
        self.assertFalse(dialog.general_settings_page.isAncestorOf(dialog.supporter_access_page.patreon_btn))

        self.assertEqual(
            dialog.supporter_access_page.patreon_btn.objectName(),
            "SupportPatreonPrimary",
        )
        self.assertEqual(
            dialog.supporter_access_page.github_btn.objectName(),
            "SupportSecondaryLink",
        )

        dialog.settings_tabs.setCurrentWidget(dialog.supporter_access_page)
        QApplication.processEvents()
        self.assertEqual(dialog.save_btn.text(), "Done")
        self.assertFalse(dialog.cancel_btn.isVisible())

        dialog.settings_tabs.setCurrentWidget(dialog.general_settings_page)
        QApplication.processEvents()
        self.assertEqual(dialog.save_btn.text(), "Save")
        self.assertTrue(dialog.cancel_btn.isVisible())

    def test_data_migration_dirty_settings_prompt_uses_app_dialog(self) -> None:
        self.owner.open_settings_dialog(page="data")
        dialog = self.owner._settings_dialog
        self.assertIsNotNone(dialog)
        dialog._general_settings_dirty = True

        with patch(
            "ui.dialogs.ask_app_confirmation", return_value=False
        ) as confirmation, patch.object(dialog, "save") as save:
            result = dialog._request_data_migration()

        confirmation.assert_called_once()
        save.assert_not_called()
        self.assertFalse(result.success)
        self.assertEqual(result.status, "cancelled")

    def test_settings_construction_never_shows_a_temporary_window(self) -> None:
        class WindowShowObserver(QObject):
            def __init__(self):
                super().__init__()
                self.shown_windows = []

            def eventFilter(self, watched, event):
                if (
                    event.type() == QEvent.Show
                    and isinstance(watched, QWidget)
                    and watched.isWindow()
                ):
                    self.shown_windows.append(type(watched).__name__)
                return False

        for problem in ("", "Invalid reset timing"):
            with self.subTest(problem=problem):
                observer = WindowShowObserver()
                watched_widgets = []
                original_set_status = gui_app.SettingsDialog._set_reset_status

                def observe_status(dialog, *args, **kwargs):
                    for widget in (dialog.reset_timing_hint, dialog.reset_timing_status_label):
                        if widget not in watched_widgets:
                            widget.installEventFilter(observer)
                            watched_widgets.append(widget)
                    original_set_status(dialog, *args, **kwargs)

                try:
                    with patch.object(
                        gui_app.SettingsDialog,
                        "_reset_input_problem",
                        lambda _dialog, **_kwargs: (problem, False),
                    ), patch.object(
                        gui_app.SettingsDialog, "_set_reset_status", observe_status,
                    ):
                        dialog = gui_app.SettingsDialog(self.owner.window, master=self.owner)
                        self.owner._settings_dialog = dialog
                        self.assertEqual(observer.shown_windows, [])
                        self.assertFalse(dialog.isVisible())
                        dialog.installEventFilter(observer)
                        watched_widgets.append(dialog)
                        dialog.show_page("restart")
                        dialog.open()
                        QApplication.processEvents()
                        self.assertEqual(observer.shown_windows, ["SettingsDialog"])
                        self.assertEqual(dialog.reset_timing_hint.isVisible(), not bool(problem))
                        self.assertEqual(dialog.reset_timing_status_label.isVisible(), bool(problem))
                finally:
                    for widget in watched_widgets:
                        widget.removeEventFilter(observer)
                    if self.owner._settings_dialog is not None:
                        self.owner._settings_dialog.reject()

    def test_settings_keep_support_page_size_and_status_only_on_restart(self):
        self.owner.open_settings_dialog(page="support")
        dialog = self.owner._settings_dialog
        dialog.show()
        QApplication.processEvents()
        support_size = dialog.size()
        for page in ("general", "restart", "data", "support", "restart"):
            dialog.show_page(page)
            QApplication.processEvents()
            self.assertEqual(dialog.size(), support_size)
            self.assertEqual(dialog.reset_timing_status_label.isVisible(),
                             page == "restart" and bool(dialog.reset_timing_status_label.text()))
        self.assertFalse(dialog.reset_hold_safety_margin_entry.isVisible())
        dialog.advanced_reset_timing.set_expanded(True)
        QApplication.processEvents()
        self.assertTrue(dialog.reset_hold_safety_margin_entry.isVisible())
        QApplication.processEvents()
        self.assertEqual(dialog.size(), support_size)

    def test_settings_navigation_replaces_title_and_frees_general_page_height(self) -> None:
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog
        dialog.setStyleSheet(
            (Path(__file__).resolve().parents[1] / "media" / "bonkscanner_theme.qss").read_text(
                encoding="utf-8"
            )
        )
        dialog.resize(560, 720)
        dialog.show()
        QApplication.processEvents()

        self.assertIsNone(dialog.findChild(QLabel, "dialogTitle"))
        self.assertFalse(dialog.settings_header_tabs.isHidden())
        self.assertTrue(dialog.settings_tabs.tabBar().isHidden())
        self.assertEqual(
            [
                dialog.settings_header_tabs.tabText(index)
                for index in range(dialog.settings_header_tabs.count())
            ],
            ["General", "Hotkeys", "Restart", "Data", "Support"],
        )
        dialog.settings_header_tabs.setCurrentIndex(0)
        QApplication.processEvents()
        self.assertIs(
            dialog.settings_tabs.currentWidget(),
            dialog.general_settings_page,
        )
        self.assertTrue(dialog.restart_settings_page.isAncestorOf(dialog.reset_hold_duration_entry))
        self.assertTrue(dialog.restart_settings_page.isAncestorOf(dialog.reset_hold_safety_margin_entry))
        self.assertTrue(dialog.restart_settings_page.isAncestorOf(dialog.stop_scanning_on_player_movement_var))
        self.assertFalse(dialog.general_settings_page.isAncestorOf(dialog.reset_hold_duration_entry))
        self.assertTrue(dialog.restart_settings_page.isAncestorOf(dialog.reset_timing_status_label))
        self.assertEqual(dialog.save_btn.text(), "Save")
        self.assertTrue(dialog.save_btn.isDefault())
        self.assertTrue(dialog.cancel_btn.isVisible())
        dialog.settings_header_tabs.setCurrentIndex(3)
        QApplication.processEvents()
        self.assertIs(
            dialog.settings_tabs.currentWidget(),
            dialog.data_storage_page,
        )
        dialog.settings_header_tabs.setCurrentIndex(4)
        QApplication.processEvents()
        self.assertIs(
            dialog.settings_tabs.currentWidget(),
            dialog.supporter_access_page,
        )
        dialog.settings_header_tabs.setCurrentIndex(0)
        QApplication.processEvents()
        self.assertIs(
            dialog.settings_tabs.currentWidget(),
            dialog.general_settings_page,
        )
        settings_scroll = dialog.findChild(QScrollArea, "SettingsScroll")
        # Each page scrolls independently while the Save footer stays reachable.
        self.assertFalse(settings_scroll.horizontalScrollBar().isVisible())
        self.assertTrue(dialog.save_btn.isVisible())
        self.assertTrue(dialog.cancel_btn.isVisible())

    def test_migration_restart_saves_edits_before_closing(self) -> None:
        self.owner.open_settings_dialog(page="data")
        dialog = self.owner._settings_dialog
        dialog._general_settings_dirty = True
        with patch.object(dialog, "save", return_value=False), patch(
            "ui.dialogs.QTimer.singleShot"
        ) as schedule:
            dialog._restart_for_data_migration()
            schedule.assert_not_called()
            self.assertFalse(getattr(self.owner, "_restart_requested", False))
        with patch.object(dialog, "save", return_value=True) as save, patch(
            "ui.dialogs.QTimer.singleShot"
        ) as schedule:
            dialog._restart_for_data_migration()
            save.assert_called_once_with(close_dialog=False)
            self.assertTrue(self.owner._restart_requested)
            self.assertEqual(dialog.result(), QDialog.Accepted)
            self.assertEqual(schedule.call_args.args, (0, self.owner.window.close))

    def test_support_does_not_silently_discard_general_edits(self) -> None:
        self.owner.open_settings_dialog()
        dialog = self.owner._settings_dialog
        dialog.show()
        QApplication.processEvents()

        dialog.hotkey_entry.textEdited.emit("f7")
        dialog.settings_tabs.setCurrentWidget(dialog.supporter_access_page)
        QApplication.processEvents()

        self.assertEqual(dialog.save_btn.text(), "Save changes")
        self.assertTrue(dialog.cancel_btn.isVisible())

        dialog.reload_from_config()
        self.assertEqual(dialog.save_btn.text(), "Done")
        self.assertFalse(dialog.cancel_btn.isVisible())


if __name__ == "__main__":
    unittest.main()
