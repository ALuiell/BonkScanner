"""Step 25: the scan worker and run control, driven as objects.

Twenty-four tests **moved** here from `test_gui_run_control.py`, not copied --
the migration rule `test_componentization_inventory`'s header states is that a
call site is migrated by the step that converts its subject, and step 25 is
what converted these. Each one built `object.__new__(MegabonkApp)` and called
an unbound mixin method with a hand-stubbed `self`; each now calls a real
constructor through `tests/support/scanner.py`.

The two `on_closing` tests stayed behind on purpose. Their subject is
`MegabonkApp.on_closing`, which is the application's shutdown *order* over nine
owners and not a component method, so an app double is still the honest fixture
for them.

What the move buys, concretely: an `object.__new__` double absorbs a new
dependency silently, as an `AttributeError` at the first read on whichever
branch happens to run. These fixtures fail at construction instead. Three of
the tests below (`focus_wait_*`, `confirmed_target_*`, `reconnect_*`) cross the
scanner/run-control boundary and use `build_pair`, because a port wired to the
wrong object still passes a one-sided test -- which is the specific way this
step could ship broken.
"""

from __future__ import annotations

import ctypes
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import src  # noqa: F401  -- path bootstrap, as in the rest of the suite

import gui_run_control
import gui_scanner
from app import config
from core.game_state import MapGenerationState, RuntimeGameMode, RuntimeGameState
from infra.keyboard_run_control import KeyboardRunControlProvider
from tests.support.scanner import (
    AliveThread,
    DeadThread,
    FakeLabel,
    FakeLogBox,
    FakeThread,
    build_pair,
    build_run_control,
    build_scanner,
)
from tests.test_gui_run_control import (
    FakeForegroundGui,
    FakeForegroundProcess,
    FakeKernel32,
    FakeKeyboardModule,
    FakeUser32,
    FakeWindll,
    patch_everywhere,
)

PROCESS_NAME = "Megabonk.exe"


def _record_loaded_rerolls(scanner, *, seconds_per_cycle=0.5, cycles=10):
    scanner._reroll_peak.map_ready(0.0)
    for index in range(1, cycles + 1):
        scanner._reroll_peak.restarted()
        scanner._reroll_peak.map_ready(index * seconds_per_cycle)


class RunControlTests(unittest.TestCase):
    def test_apply_run_control_mode_enables_keyboard_provider(self) -> None:
        run_control = build_run_control(provider=object())

        run_control.apply_run_control_mode()

        self.assertIsInstance(run_control.run_control_provider, KeyboardRunControlProvider)

    def test_non_elevated_scanner_alone_does_not_warn(self) -> None:
        run_control = build_run_control()
        with patch.object(gui_run_control, "inspect_privileges") as inspect:
            run_control.check_admin_rights()
        inspect.assert_not_called()
        self.assertEqual(run_control.calls["log"], [])

    def test_game_window_focus_requires_foreground_pid_match(self) -> None:
        run_control = build_run_control()
        run_control.get_game_process_id = lambda: 1234
        fake_gui = SimpleNamespace(GetForegroundWindow=lambda: 111)
        fake_process = SimpleNamespace(GetWindowThreadProcessId=lambda _window: (10, 5678))

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                self.assertFalse(run_control.is_game_window_active(PROCESS_NAME))

    def test_minimized_game_cannot_receive_shortcuts_while_windows_retains_its_foreground_handle(self):
        control = build_run_control()
        control.attached_game_process_id = lambda: 1234
        control.find_game_window_by_pid = Mock(return_value=111)
        gui = SimpleNamespace(GetForegroundWindow=lambda: 111, IsIconic=Mock(return_value=True))
        process = SimpleNamespace(GetWindowThreadProcessId=lambda _window: (10, 1234))
        with patch_everywhere("win32gui", gui), patch_everywhere("win32process", process):
            self.assertIsNone(control._focused_settings_game())
            self.assertFalse(control.is_game_window_active(PROCESS_NAME))
            gui.IsIconic.return_value = False
            self.assertEqual(control._focused_settings_game(), 1234)

    def test_game_window_focus_returns_false_without_game_pid(self) -> None:
        run_control = build_run_control()
        run_control.get_game_process_id = lambda: None
        fake_gui = SimpleNamespace(GetForegroundWindow=lambda: 111)
        fake_process = SimpleNamespace(GetWindowThreadProcessId=lambda _window: (10, 1234))

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                self.assertFalse(run_control.is_game_window_active(PROCESS_NAME))

    def test_game_window_focus_can_match_foreground_window_without_scanner_pid(self) -> None:
        run_control = build_run_control()
        run_control._process_id_matches_name = lambda process_id, process_name: (
            process_id == 1234 and process_name == PROCESS_NAME
        )
        run_control.find_game_window_by_pid = lambda process_id, process_name=None: (
            111 if process_id == 1234 and process_name == PROCESS_NAME else None
        )
        fake_gui = SimpleNamespace(GetForegroundWindow=lambda: 111)
        fake_process = SimpleNamespace(GetWindowThreadProcessId=lambda _window: (10, 1234))

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                self.assertTrue(run_control.is_game_window_active(PROCESS_NAME))

    def test_game_window_focus_recovers_after_game_restarts_with_a_new_pid(self) -> None:
        client = SimpleNamespace(memory=SimpleNamespace(_pm=SimpleNamespace(process_id=1234)))
        run_control = build_run_control(client=lambda: client)
        run_control._process_id_matches_name = lambda process_id, process_name: (
            process_id == 5678 and process_name == PROCESS_NAME
        )
        run_control.find_game_window_by_pid = lambda process_id, process_name=None: (
            222 if process_id == 5678 and process_name == PROCESS_NAME else None
        )
        fake_gui = SimpleNamespace(GetForegroundWindow=lambda: 222)
        fake_process = SimpleNamespace(GetWindowThreadProcessId=lambda _window: (10, 5678))

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                self.assertTrue(run_control.is_game_window_active(PROCESS_NAME))

    def test_focus_and_overlay_share_valid_window_and_rediscover_replaced_handle(self) -> None:
        client = SimpleNamespace(memory=SimpleNamespace(_pm=SimpleNamespace(process_id=1234)))
        run_control = build_run_control(client=lambda: client)
        run_control._process_id_matches_name = lambda _pid, _name: False
        owner_pid = {111: 1234, 999: 5678}
        rects = {111: (0, 0, 1280, 720), 999: (0, 0, 800, 600)}
        foreground = 111

        def enumerate_windows(callback, extra):
            for window in owner_pid:
                callback(window, extra)

        fake_gui = SimpleNamespace(
            GetForegroundWindow=lambda: foreground,
            EnumWindows=MagicMock(side_effect=enumerate_windows),
            IsWindowVisible=lambda window: window in rects,
            GetWindowRect=rects.__getitem__,
        )
        fake_process = SimpleNamespace(
            GetWindowThreadProcessId=lambda window: (10, owner_pid[window])
        )

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                for _ in range(5):
                    self.assertTrue(run_control.is_game_window_active(PROCESS_NAME))
                    self.assertEqual(run_control.find_game_window(PROCESS_NAME), 111)

                foreground = 999
                self.assertFalse(run_control.is_game_window_active(PROCESS_NAME))
                fake_gui.EnumWindows.assert_called_once()

                # Windows reused the old handle and the game has only a splash window.
                owner_pid[111] = 5678
                owner_pid[222] = 1234
                rects[222] = (0, 0, 200, 120)
                self.assertEqual(run_control.find_game_window(PROCESS_NAME), 222)

                owner_pid[333] = 1234
                rects[333] = (0, 0, 1280, 720)
                foreground = 333
                self.assertTrue(run_control.is_game_window_active(PROCESS_NAME))
                self.assertEqual(run_control.find_game_window(PROCESS_NAME), 333)
                self.assertEqual(fake_gui.EnumWindows.call_count, 3)

    def test_bring_game_window_to_front_uses_alt_attach_fallback_after_direct_failure(self) -> None:
        fake_gui = FakeForegroundGui()
        fake_process = FakeForegroundProcess()
        fake_user32 = FakeUser32()
        fake_windll = FakeWindll(fake_user32, FakeKernel32())
        run_control = build_run_control()
        run_control.find_game_window = lambda _process_name: 111

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                with patch.object(ctypes, "windll", fake_windll):
                    self.assertTrue(run_control.bring_game_window_to_front(PROCESS_NAME))

        self.assertEqual(fake_gui.show_window_calls, [(111, 5)])
        self.assertEqual(fake_gui.set_foreground_calls, [111, 111])
        self.assertEqual(fake_gui.bring_window_to_top_calls, [111])
        self.assertEqual(
            fake_user32.attach_calls,
            [(10, 20, True), (10, 30, True), (10, 20, False), (10, 30, False)],
        )
        self.assertEqual(fake_user32.keybd_event_calls, [(0x12, 0, 0, 0), (0x12, 0, 0x0002, 0)])
        self.assertEqual(run_control.calls["log"], [])

    def test_alt_attach_fallback_detaches_threads_when_foreground_fails(self) -> None:
        fake_gui = FakeForegroundGui(fail_always=True)
        fake_process = FakeForegroundProcess()
        fake_user32 = FakeUser32()
        fake_windll = FakeWindll(fake_user32, FakeKernel32())
        run_control = build_run_control()

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                with patch.object(ctypes, "windll", fake_windll):
                    with self.assertRaisesRegex(RuntimeError, "foreground denied"):
                        run_control.try_attach_foreground_window(111)

        self.assertEqual(
            fake_user32.attach_calls,
            [(10, 20, True), (10, 30, True), (10, 20, False), (10, 30, False)],
        )

    def test_find_game_window_falls_back_to_name_lookup_without_scanner_pid(self) -> None:
        run_control = build_run_control()
        run_control.find_game_window_by_name = lambda process_name: (
            222 if process_name == PROCESS_NAME else None
        )

        self.assertEqual(run_control.find_game_window(PROCESS_NAME), 222)

    def test_find_game_window_by_name_prefers_largest_matching_main_window(self) -> None:
        run_control = build_run_control()
        run_control._process_id_matches_name = lambda process_id, process_name: (
            process_name == "megabonk.exe" and process_id in {2001, 2002}
        )

        windows = [11, 22, 33]
        rects = {11: (0, 0, 200, 120), 22: (0, 0, 1280, 720), 33: (0, 0, 900, 600)}
        titles = {11: "Megabonk Helper", 22: "Megabonk", 33: "Settings"}
        process_by_window = {11: (10, 2001), 22: (10, 2001), 33: (10, 2002)}
        fake_gui = SimpleNamespace(
            EnumWindows=lambda callback, extra: [callback(window, extra) for window in windows],
            IsWindowVisible=lambda _window: True,
            GetWindowRect=lambda window: rects[window],
            GetWindowText=lambda window: titles[window],
            GetParent=lambda _window: 0,
            GetWindow=lambda _window, _flag: 0,
            GetWindowLong=lambda _window, _index: 0,
        )
        fake_process = SimpleNamespace(
            GetWindowThreadProcessId=lambda window: process_by_window[window]
        )

        with patch_everywhere("win32gui", fake_gui):
            with patch_everywhere("win32process", fake_process):
                self.assertEqual(run_control.find_game_window_by_name(PROCESS_NAME), 22)


class HotkeyRegistrationTests(unittest.TestCase):
    def test_registration_errors_identify_fields_and_guard_failure(self):
        class Manager:
            def __init__(self, *_args, **_kwargs):
                self.errors = [("bad shortcut", ValueError("invalid")), ("w", ValueError("unavailable"))]

            def start(self, _bindings):
                pass

        control = build_run_control()
        with patch.object(gui_run_control, "keyboard", FakeKeyboardModule()), \
                patch.object(gui_run_control, "ModifierAwareHotkeyManager", Manager), \
                patch.object(config, "HOTKEY", "bad shortcut"), \
                patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            control.setup_hotkeys()
        self.assertFalse(control.player_movement_guard_available)
        messages = str(control.calls["log"])
        self.assertIn("Scan shortcut", messages)
        self.assertIn("Player movement guard shortcut", messages)

    def test_optional_shortcut_subsets_keep_other_actions_and_movement(self):
        fields = ("HOTKEY", "PLAYER_STATS_RECORD_HOTKEY", "IN_GAME_OVERLAY_EDIT_HOTKEY",
                  "TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY", "TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY",
                  "TOGGLE_PARTICLES_OPACITY_HOTKEY")
        keys = ("f6", "f8", "f9", "f11", "f10", "f7")
        for mask in range(64):
            with self.subTest(mask=mask):
                fake = FakeKeyboardModule()
                overlay = Mock()
                control = build_run_control(toggle_overlay_edit=overlay)
                control.is_game_window_active = lambda _name: True
                control._game_setting_hotkeys_enabled = lambda: True
                control._start_game_setting_toggle = Mock()
                values = {field: key if mask & (1 << i) else "" for i, (field, key) in enumerate(zip(fields, keys))}
                values["STOP_SCANNING_ON_PLAYER_MOVEMENT"] = True
                with patch.object(gui_run_control, "keyboard", fake), patch.multiple(config, **values):
                    control.setup_hotkeys()
                    self.assertTrue(control.player_movement_guard_available)
                    self.assertEqual(control.game_setting_hotkeys(), tuple(values[field] for field in fields[3:]))
                    hook = fake.hook_calls[0]
                    for key in keys + ("w",):
                        for event in ("down", "up"):
                            hook(SimpleNamespace(scan_code=fake.key_to_scan_codes(key)[0], event_type=event))
                    self.assertEqual(control.calls["toggle_scan"], bool(mask & 1))
                    self.assertEqual(overlay.call_count, bool(mask & 4))
                    self.assertEqual(control._start_game_setting_toggle.call_count, (mask >> 3).bit_count())
                    self.assertTrue(control.calls["player_movement"])
                    control.stop_hotkeys()

    def test_setup_hotkeys_registers_supported_hotkeys(self) -> None:
        fake_keyboard = FakeKeyboardModule()
        run_control = build_run_control()

        with patch_everywhere("keyboard", fake_keyboard):
            with patch.object(config, "HOTKEY", "f6"):
                with patch.object(config, "PLAYER_STATS_RECORD_HOTKEY", "f8"):
                    run_control.setup_hotkeys()

        self.assertEqual(fake_keyboard.unhook_all_calls, 0)
        self.assertEqual(len(fake_keyboard.hook_calls), 1)
        self.assertEqual(fake_keyboard.add_hotkey_calls, [])
        self.assertIsNotNone(run_control._hotkey_manager)
        self.assertEqual(run_control.calls["log"], [])

    def test_the_overlay_edit_binding_is_the_only_conditional_one(self) -> None:
        """Sceglierne uno: F9 registers only when the port is wired.

        This is the `hasattr(self, "hotkey_toggle_in_game_overlay_edit")`
        branch, and it is asserted separately from "hotkeys are registered"
        because it is the only one of the three bindings that has ever been
        conditional. Step 24 made the old guard permanently true by leaving a
        delegator on `MegabonkApp`; a component without the attribute would
        have made it quietly false, and the only symptom would have been F9
        doing nothing in a running app with a green suite.
        """
        registered: list[list[str]] = []

        class Manager:
            def __init__(self, _module, **_kwargs) -> None:
                pass

            def start(self, bindings) -> None:
                registered.append([binding.hotkey for binding in bindings])

            def stop(self) -> None:
                pass

        with patch_everywhere("keyboard", FakeKeyboardModule()), \
                patch.object(gui_run_control, "ModifierAwareHotkeyManager", Manager), \
                patch.object(config, "HOTKEY", "f6"), \
                patch.object(config, "PLAYER_STATS_RECORD_HOTKEY", "f8"), \
                patch.object(config, "IN_GAME_OVERLAY_EDIT_HOTKEY", "f9"), \
                patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", False):
            build_run_control(toggle_overlay_edit=None).setup_hotkeys()
            build_run_control(toggle_overlay_edit=lambda: None).setup_hotkeys()

        self.assertEqual(registered, [["f6", "f8"], ["f6", "f8", "f9"]])

    def test_the_overlay_edit_hotkey_reaches_the_wired_port(self) -> None:
        toggles: list[str] = []
        run_control = build_run_control(toggle_overlay_edit=lambda: toggles.append("edit"))

        run_control.hotkey_toggle_in_game_overlay_edit()

        self.assertEqual(toggles, ["edit"])
        self.assertEqual(run_control.calls["scheduled"][-1][0], 0)

    def test_player_movement_bindings_follow_the_settings_checkbox(self) -> None:
        registered: list[list[tuple[str, bool]]] = []

        class Manager:
            def __init__(self, _module, **_kwargs) -> None:
                pass

            def start(self, bindings) -> None:
                registered.append([
                    (binding.hotkey, binding.require_game_window)
                    for binding in bindings
                ])

            def stop(self) -> None:
                pass

        with patch_everywhere("keyboard", FakeKeyboardModule()), \
                patch.object(gui_run_control, "ModifierAwareHotkeyManager", Manager), \
                patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            build_run_control().setup_hotkeys()

        movement_bindings = registered[0][-5:]
        self.assertEqual(
            movement_bindings,
            [(key, True) for key in ("w", "a", "s", "d", "space")],
        )

        registered.clear()
        with patch_everywhere("keyboard", FakeKeyboardModule()), \
                patch.object(gui_run_control, "ModifierAwareHotkeyManager", Manager), \
                patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", False):
            build_run_control().setup_hotkeys()

        self.assertNotIn("w", [hotkey for hotkey, _required in registered[0]])

    def test_hotkey_with_held_game_key_requires_matching_foreground_pid(self) -> None:
        fake_keyboard = FakeKeyboardModule()
        run_control = build_run_control()
        run_control.get_game_process_id = lambda: 1234
        fake_gui = SimpleNamespace(GetForegroundWindow=lambda: 111)
        fake_process = SimpleNamespace(GetWindowThreadProcessId=lambda _window: (10, 5678))

        with patch_everywhere("keyboard", fake_keyboard):
            with patch_everywhere("win32gui", fake_gui):
                with patch_everywhere("win32process", fake_process):
                    with patch.object(config, "HOTKEY_GAME_KEY_WHITELIST", ("w",)):
                        with patch.object(config, "HOTKEY", "f6"):
                            run_control.setup_hotkeys()

                            hook = fake_keyboard.hook_calls[0]
                            hook(SimpleNamespace(
                                scan_code=fake_keyboard.key_to_scan_codes("w")[0],
                                event_type="down",
                            ))
                            hook(SimpleNamespace(
                                scan_code=fake_keyboard.key_to_scan_codes("f6")[0],
                                event_type="down",
                            ))

        self.assertEqual(run_control.calls["toggle_scan"], 0)

    def test_stop_hotkeys_swallows_a_failing_manager_and_clears_it(self) -> None:
        class Manager:
            def stop(self) -> None:
                raise RuntimeError("hook already gone")

        run_control = build_run_control()
        run_control._hotkey_manager = Manager()

        run_control.stop_hotkeys()

        self.assertIsNone(run_control._hotkey_manager)


class ScanLifecycleTests(unittest.TestCase):
    """`toggle_main_loop`, the pause hotkey, and what each writes.

    Every test that starts the monitor stubs `refresh_stats_ui`, exactly as the
    app doubles these replaced did. It is not decoration: the real one builds a
    `QLabel` per active template, and a test that builds real Qt widgets after
    an earlier test has created a `QApplication` takes the interpreter down
    mid-run with 0xC0000409 -- no traceback, and every later test silently
    unreported. Step 23 measured that; this file rediscovered it.
    """

    @staticmethod
    def _quiet(scanner):
        repaints: list[int] = []
        scanner.refresh_stats_ui = lambda: repaints.append(1)
        return repaints

    def test_toggle_main_loop_clears_stale_scan_event_before_starting_worker(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        self._quiet(scanner)
        scanner.stop_event.set()
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}):
            with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False):
                with patch.object(config, "EVALUATION_MODE", "templates"):
                    with patch.object(threading, "Thread", FakeThread):
                        scanner.toggle_main_loop()

        self.assertFalse(scanner.scan_event.is_set())
        self.assertFalse(scanner.stop_event.is_set())
        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.is_ready_to_start)
        self.assertTrue(scanner.scanner_thread.started)

    def test_starting_a_scan_rechecks_the_game_reset_threshold(self) -> None:
        """Import-time is too early: the game rewrites its config when it exits,
        so a hold that matched at launch can be too short by the time a scan
        starts -- and a too-short hold never restarts the run at all."""
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        self._quiet(scanner)

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}):
            with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False):
                with patch.object(config, "EVALUATION_MODE", "templates"):
                    with patch.object(threading, "Thread", FakeThread):
                        with patch.object(
                            config, "refresh_reset_hold_duration", return_value=0.25
                        ) as refresh:
                            with patch.object(config, "RESET_HOLD_DURATION", 1.05):
                                scanner.toggle_main_loop()

        refresh.assert_called_once()
        messages = [str(message) for message, _tag in scanner.calls["log"]]
        self.assertTrue(
            any("0.25" in m and "1.05" in m for m in messages),
            f"expected a raised-hold notice naming both values, got {messages}",
        )

    def test_starting_a_scan_stays_quiet_when_the_threshold_still_matches(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        self._quiet(scanner)

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}):
            with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False):
                with patch.object(config, "EVALUATION_MODE", "templates"):
                    with patch.object(threading, "Thread", FakeThread):
                        with patch.object(
                            config, "refresh_reset_hold_duration", return_value=None
                        ) as refresh:
                            scanner.toggle_main_loop()

        refresh.assert_called_once()
        messages = [str(message) for message, _tag in scanner.calls["log"]]
        self.assertFalse(
            any("Reset key hold increased" in m for m in messages),
            f"a scan start must not log a correction that did not happen: {messages}",
        )

    def test_the_scan_worker_is_a_daemon_running_the_background_loop(self) -> None:
        """Daemon is the fallback; application shutdown also joins the worker."""
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        self._quiet(scanner)

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}):
            with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False):
                with patch.object(config, "EVALUATION_MODE", "templates"):
                    with patch.object(threading, "Thread", FakeThread):
                        scanner.toggle_main_loop()

        self.assertIs(scanner.scanner_thread.daemon, True)
        self.assertEqual(scanner.scanner_thread.target, scanner.background_loop)

    def test_start_click_returns_in_starting_state_before_setup_runs(self) -> None:
        callbacks = []
        status = FakeLabel()
        toggle = FakeLabel()
        scanner = build_scanner(
            selected_template_names=lambda: ["LIGHT"],
            schedule=lambda delay_ms, callback: callbacks.append((delay_ms, callback)),
            status_label=lambda: status,
            toggle_btn=lambda: toggle,
        )

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}), \
                patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False), \
                patch.object(config, "EVALUATION_MODE", "templates"), \
                patch.object(threading, "Thread", FakeThread):
            scanner.toggle_main_loop()

            self.assertTrue(scanner._start_pending)
            self.assertEqual(status.text(), "STARTING")
            self.assertFalse(toggle.enabled)
            self.assertIsNone(scanner.scanner_thread)
            self.assertEqual(len(callbacks), 1)

            # A second click during the transition cannot queue a second worker.
            scanner.toggle_main_loop()
            self.assertEqual(len(callbacks), 1)

            delay_ms, callback = callbacks.pop()
            self.assertEqual(delay_ms, 0)
            callback()

        self.assertFalse(scanner._start_pending)
        self.assertTrue(scanner.scanner_thread.started)
        self.assertTrue(toggle.enabled)
        self.assertEqual(toggle.text(), "Stop Scanner")

    def test_worker_start_failure_restores_idle_state(self) -> None:
        class FailingThread(FakeThread):
            def start(self) -> None:
                raise RuntimeError("thread unavailable")

        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        self._quiet(scanner)

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}), \
                patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False), \
                patch.object(config, "EVALUATION_MODE", "templates"), \
                patch.object(threading, "Thread", FailingThread):
            scanner.toggle_main_loop()

        self.assertIsNone(scanner.scanner_thread)
        self.assertFalse(scanner._start_pending)
        self.assertTrue(scanner.stop_event.is_set())
        self.assertTrue(
            any(
                "Could not start scanner worker" in str(message)
                for message, _tag in scanner.calls["log"]
            )
        )

    def test_start_preparation_failure_is_contained_before_worker_creation(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        scanner.refresh_stats_ui = lambda: (_ for _ in ()).throw(
            RuntimeError("session stats unavailable")
        )

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}), \
                patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False), \
                patch.object(config, "EVALUATION_MODE", "templates"), \
                patch.object(threading, "Thread", FakeThread):
            scanner.toggle_main_loop()

        self.assertIsNone(scanner.scanner_thread)
        self.assertFalse(scanner._start_pending)
        self.assertFalse(scanner.is_running)
        self.assertTrue(
            any(
                "Could not prepare scanner start" in str(message)
                for message, _tag in scanner.calls["log"]
            )
        )

    def test_interactive_stop_never_joins_on_the_gui_thread(self) -> None:
        class Worker:
            def is_alive(self) -> bool:
                return True

            def join(self, *_args, **_kwargs) -> None:
                raise AssertionError("interactive stop must not join")

        status = FakeLabel()
        toggle = FakeLabel()
        scanner = build_scanner(
            status_label=lambda: status,
            toggle_btn=lambda: toggle,
        )
        worker = Worker()
        scanner.scanner_thread = worker
        scanner.is_running = True
        scanner.scan_event.set()
        scanner._total_rerolls_dirty = True

        with patch.object(config, "save_config") as save_config:
            scanner.toggle_main_loop()

        self.assertIs(scanner.scanner_thread, worker)
        self.assertTrue(scanner._stop_pending)
        self.assertTrue(scanner.stop_event.is_set())
        self.assertTrue(scanner.scan_event.is_set())
        self.assertEqual(status.text(), "STOPPING")
        self.assertFalse(toggle.enabled)
        save_config.assert_not_called()

    def test_click_on_a_stale_stop_state_cleans_up_instead_of_restarting(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        stale_worker = DeadThread()
        scanner.scanner_thread = stale_worker

        with patch.object(threading, "Thread") as thread_factory:
            scanner.toggle_main_loop()

        self.assertIsNone(scanner.scanner_thread)
        self.assertFalse(scanner._start_pending)
        thread_factory.assert_not_called()

    def test_toggle_main_loop_logs_scores_tiers_with_colors(self) -> None:
        scanner = build_scanner()
        self._quiet(scanner)
        updated_scores = dict(config.SCORES_SYSTEM)
        updated_scores["active_tiers"] = ["Light", "Perfect", "Perfect+"]

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}):
            with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False):
                with patch.object(config, "EVALUATION_MODE", "scores"):
                    with patch.object(config, "SCORES_SYSTEM", updated_scores):
                        with patch.object(threading, "Thread", FakeThread):
                            scanner.toggle_main_loop()

        self.assertIn(
            (
                ["[*] Active Tiers: ", "Light", ", ", "Perfect", ", ", "Perfect+"],
                [None, "WHITE", None, "YELLOW", None, "LIGHTRED_EX"],
            ),
            scanner.calls["log"],
        )
        self.assertEqual(
            scanner.template_stats,
            {
                "Light": {"rerolls_since_last": 0, "history": []},
                "Perfect": {"rerolls_since_last": 0, "history": []},
                "Perfect+": {"rerolls_since_last": 0, "history": []},
            },
        )
        self.assertTrue(scanner.scanner_thread.started)

    def test_toggle_main_loop_refuses_to_start_without_a_template(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: [])

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}):
            with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False):
                with patch.object(config, "EVALUATION_MODE", "templates"):
                    with patch.object(threading, "Thread", FakeThread):
                        scanner.toggle_main_loop()

        self.assertIsNone(scanner.scanner_thread)
        messages = [message for message, _tag in scanner.calls["log"]]
        self.assertTrue(any("must select at least one template" in str(m) for m in messages))

    def test_toggle_main_loop_refuses_to_start_without_a_score_tier(self) -> None:
        scanner = build_scanner()
        updated_scores = dict(config.SCORES_SYSTEM)
        updated_scores["active_tiers"] = []

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}):
            with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False):
                with patch.object(config, "EVALUATION_MODE", "scores"):
                    with patch.object(config, "SCORES_SYSTEM", updated_scores):
                        with patch.object(threading, "Thread", FakeThread):
                            scanner.toggle_main_loop()

        self.assertIsNone(scanner.scanner_thread)
        messages = [message for message, _tag in scanner.calls["log"]]
        self.assertTrue(any("No active tiers" in str(message) for message in messages))

    def test_enabled_guard_fails_closed_when_keyboard_hook_is_unavailable(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        scanner._run_control.player_movement_guard_available = False

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            scanner.toggle_main_loop()

        self.assertIsNone(scanner.scanner_thread)
        self.assertIn(
            (
                "[SAFETY] Player-movement guard is unavailable. Auto-reroll was not started.",
                "error",
            ),
            scanner.calls["log"],
        )

    def test_disabled_guard_does_not_require_keyboard_hook(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        self._quiet(scanner)
        scanner._run_control.player_movement_guard_available = False

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}), \
                patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", False), \
                patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False), \
                patch.object(config, "EVALUATION_MODE", "templates"), \
                patch.object(threading, "Thread", FakeThread):
            scanner.toggle_main_loop()

        self.assertTrue(scanner.scanner_thread.started)

    def test_toggle_main_loop_shows_obs_reminder_once_per_session(self) -> None:
        shown: list[str] = []

        class Dialog:
            def exec(self):
                shown.append("exec")
                return 1

        scanner = build_scanner(
            selected_template_names=lambda: ["LIGHT"],
            obs_reminder_dialog=lambda: (shown.append("built"), Dialog())[1],
        )
        self._quiet(scanner)

        def start_once():
            with patch.dict(
                config.user_config,
                {"SKIP_REROLL_WARNING": True, "SHOW_OBS_REMINDER_ON_START_SCANNER": True},
            ):
                with patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", True):
                    with patch.object(config, "EVALUATION_MODE", "templates"):
                        with patch.object(threading, "Thread", FakeThread):
                            scanner.toggle_main_loop()

        start_once()
        self.assertEqual(shown, ["built", "exec"])
        self.assertTrue(scanner.obs_recording_reminder_shown)
        self.assertTrue(scanner.scanner_thread.started)

        scanner.scanner_thread = None
        start_once()
        self.assertEqual(shown, ["built", "exec"])
        self.assertTrue(scanner.scanner_thread.started)

    def test_toggle_main_loop_aborts_when_the_reroll_warning_is_declined(self) -> None:
        delete_later = MagicMock()
        scanner = build_scanner(
            reroll_warning_dialog=lambda: SimpleNamespace(
                exec=lambda: 0,
                result=False,
                dont_show_again=False,
                deleteLater=delete_later,
            ),
        )

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": False}):
            with patch.object(threading, "Thread", FakeThread):
                scanner.toggle_main_loop()

        self.assertIsNone(scanner.scanner_thread)
        delete_later.assert_called_once_with()

    def test_hotkey_starts_scanning_inside_running_monitor(self) -> None:
        scanner = build_scanner()
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = True
        scanner.is_running = False

        scanner.toggle_scan_event()

        self.assertTrue(scanner.is_running)
        self.assertTrue(scanner.scan_event.is_set())
        self.assertIn(
            ("[*] Scan started. Looking for selected target...", None), scanner.calls["log"]
        )

    def test_found_target_hotkey_only_resets_the_confirmed_map_once(self) -> None:
        scenarios = (
            "double", "disabled", "single", "held", "slow",
            "focus", "changed", "movement", "stop", "timeout",
        )
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                self._exercise_found_target_hotkey(scenario)

    def _exercise_found_target_hotkey(self, scenario: str) -> None:
        restart = MagicMock()
        timers = []

        def schedule(delay, callback):
            if delay:
                timers.append(callback)
            else:
                callback()

        scanner, run_control = build_pair(provider=SimpleNamespace(restart_run=restart), schedule=schedule)
        keyboard = FakeKeyboardModule()
        scanner.scanner_thread = AliveThread()
        scanner.is_running = scanner.is_ready_to_start = True
        scanner.scan_event.set()
        state = MapGenerationState(map_seed=123, current_map_ptr=1, current_stage_ptr=2)
        new_state = MapGenerationState(map_seed=456, current_map_ptr=3, current_stage_ptr=4)
        stats = {"Moais": 4}
        second_stats = {"Moais": 5}
        checked_stats = []
        next_map = TimeoutError("unchanged") if scenario == "timeout" else second_stats
        ready = MagicMock(side_effect=[stats, next_map])
        scanner.client = SimpleNamespace(
            memory=SimpleNamespace(_pm=SimpleNamespace(process_id=101)),
            last_ready_state=state,
            wait_for_map_ready=ready,
            get_map_generation_state=lambda *, strict: new_state if scenario == "changed" else state,
            get_runtime_activity_state=lambda: RuntimeGameState(mode=RuntimeGameMode.PAUSED_IN_GAME),
        )
        run_control.is_game_window_active = lambda _name: True
        run_control.wait_for_game_window_focus = lambda _name: True
        foreground_pid = 101

        def read_foreground_pid(_name):
            if scenario == "stop" and sent_gesture:
                scanner.stop_event.set()
            return foreground_pid

        run_control.foreground_game_process_id = read_foreground_pid
        def confirm_target(_name):
            if len(checked_stats) == 2:
                scanner.stop_event.set()
            return True

        run_control.handle_confirmed_target_window = confirm_target
        sent_gesture = False
        iterations = 0
        original_wait = scanner.scan_event.wait

        def evaluate(current, _templates, *, context):
            checked_stats.append(current)
            return {"name": "Perfect", "color": "GREEN"}

        def emit_scan_key(event_type):
            keyboard.hook_calls[0](
                SimpleNamespace(scan_code=keyboard.key_to_scan_codes("f6")[0], event_type=event_type)
            )

        def wait(timeout):
            nonlocal sent_gesture, foreground_pid, iterations
            iterations += 1
            if iterations > 3:
                self.fail(f"Scanner did not finish the scenario: {scanner.calls['log']}")
            if scanner.pause_reason == "target_found" and not sent_gesture:
                sent_gesture = True
                emit_scan_key("down")
                self.assertEqual(scanner.is_running, scenario == "disabled")
                if scenario != "held":
                    emit_scan_key("up")
                if scenario != "single":
                    clock[0] += 0.6 if scenario == "slow" else 0.2
                    emit_scan_key("down")
                    emit_scan_key("up")
                for callback in timers:
                    callback()
                if scenario == "focus":
                    foreground_pid = None
                if scenario == "movement":
                    run_control.is_player_movement_pressed = lambda: True
            if scanner.pause_reason == "manual":
                scanner.stop_event.set()
                scanner.scan_event.set()
            return original_wait(timeout)

        scanner.scan_event.wait = wait
        clock = [1.0]
        with patch.dict(config.user_config, {"FORCE_RESET_ON_DOUBLE_TAP": scenario != "disabled"}), \
                patch.object(config, "HOTKEY", "f6"), \
                patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True), \
                patch.object(config, "TOTAL_REROLLS", 0), \
                patch.object(time, "monotonic", lambda: clock[0]), \
                patch.object(gui_run_control, "keyboard", keyboard), \
                patch.object(gui_scanner, "adapt_map_stats", lambda raw: raw), \
                patch.object(gui_scanner, "evaluate_candidate", evaluate):
            run_control.setup_hotkeys()
            self.addCleanup(run_control.stop_hotkeys)
            scanner._run_background_loop()

        if scenario in ("double", "timeout"):
            restart.assert_called_once_with()
            self.assertTrue(ready.call_args.kwargs["require_change"])
            self.assertEqual(ready.call_args.kwargs["previous_state"], state)
            self.assertEqual(ready.call_args.kwargs["previous_stats"], stats)
            self.assertEqual(checked_stats, [stats, second_stats] if scenario == "double" else [stats])
        else:
            restart.assert_not_called()
            self.assertFalse(ready.call_args.kwargs["require_change"])
            resumed = scenario in ("single", "held", "slow")
            self.assertEqual(ready.call_count, 2 if resumed else 1)

    def test_hotkey_refuses_late_forest_and_desert_stages(self) -> None:
        for stage_index in (2, 3, 4):
            with self.subTest(stage_index=stage_index):
                scanner = build_scanner(
                    current_runtime_snapshot=lambda: SimpleNamespace(
                        lifecycle="active",
                        status="live",
                        current_stage_index=stage_index,
                        powerup_map_context=SimpleNamespace(is_graveyard=False),
                    ),
                )
                scanner.scanner_thread = AliveThread()
                scanner.is_ready_to_start = True

                scanner.toggle_scan_event()

                self.assertFalse(scanner.is_running)
                self.assertFalse(scanner.scan_event.is_set())
                self.assertIn(
                    (
                        "[SAFETY] Careful, champion — this Forest/Desert run is already past T1. "
                        "Auto-reroll stayed off; mind that scan hotkey!",
                        "warning",
                    ),
                    scanner.calls["log"],
                )

    def test_hotkey_still_starts_on_forest_or_desert_t1(self) -> None:
        scanner = build_scanner(
            current_runtime_snapshot=lambda: SimpleNamespace(
                lifecycle="active",
                status="live",
                current_stage_index=1,
                powerup_map_context=SimpleNamespace(is_graveyard=False),
            ),
        )
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = True

        scanner.toggle_scan_event()

        self.assertTrue(scanner.is_running)
        self.assertTrue(scanner.scan_event.is_set())

    def test_hotkey_does_not_apply_late_stage_guard_to_graveyard(self) -> None:
        scanner = build_scanner(
            current_runtime_snapshot=lambda: SimpleNamespace(
                lifecycle="active",
                status="live",
                # The map classification, not an ordinal assumption, excludes it.
                current_stage_index=3,
                powerup_map_context=SimpleNamespace(is_graveyard=True),
            ),
        )
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = True

        scanner.toggle_scan_event()

        self.assertTrue(scanner.is_running)
        self.assertTrue(scanner.scan_event.is_set())

    def test_hotkey_blocks_late_stage_while_map_context_catches_up(self) -> None:
        scanner = build_scanner(
            current_runtime_snapshot=lambda: SimpleNamespace(
                lifecycle="active",
                status="live",
                current_stage_index=3,
                powerup_map_context=None,
            ),
        )
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = True

        scanner.toggle_scan_event()

        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.scan_event.is_set())

    def test_hotkey_immediately_pauses_when_a_movement_key_is_already_held(self) -> None:
        scanner = build_scanner()
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = True
        scanner._run_control.is_player_movement_pressed = lambda: True

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            scanner.toggle_scan_event()

        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.scan_event.is_set())
        self.assertEqual(scanner.pause_reason, "player_movement")

    def test_hotkey_pause_does_not_run_the_late_stage_guard(self) -> None:
        scanner = build_scanner(
            current_runtime_snapshot=lambda: self.fail(
                "pausing must not probe the late-stage start guard"
            ),
        )
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_ready_to_start = True
        scanner.is_running = True

        scanner.toggle_scan_event()

        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.scan_event.is_set())

    def test_hotkey_pauses_scanning_without_stopping_monitor(self) -> None:
        scanner = build_scanner()
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_ready_to_start = True
        scanner.is_running = True
        _record_loaded_rerolls(scanner, cycles=9)

        scanner.toggle_scan_event()

        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.scan_event.is_set())
        scanner._reroll_peak.restarted()
        scanner._reroll_peak.map_ready(5.0)
        self.assertIsNone(scanner._reroll_peak.maximum)
        self.assertIn(
            ("[*] Scan paused. Press the scan hotkey again to resume.", None),
            scanner.calls["log"],
        )

    def test_player_movement_pauses_as_soon_as_the_scan_is_active(self) -> None:
        scanner = build_scanner()
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_ready_to_start = True
        scanner.is_running = True
        _record_loaded_rerolls(scanner, cycles=9)

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            scanner.handle_player_movement()

        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.scan_event.is_set())
        scanner._reroll_peak.restarted()
        scanner._reroll_peak.map_ready(5.0)
        self.assertIsNone(scanner._reroll_peak.maximum)
        self.assertEqual(scanner.pause_reason, "player_movement")
        self.assertIn(
            (
                "[SAFETY] Player movement detected. Auto-reroll paused.",
                "warning",
            ),
            scanner.calls["log"],
        )

    def test_disabled_player_movement_checkbox_leaves_scan_running(self) -> None:
        scanner = build_scanner()
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_ready_to_start = True
        scanner.is_running = True

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", False):
            scanner.handle_player_movement()

        self.assertTrue(scanner.is_running)
        self.assertTrue(scanner.scan_event.is_set())
        self.assertIsNone(scanner.pause_reason)

    def test_player_movement_callback_reaches_scanner_without_ui_delay(self) -> None:
        scanner, run_control = build_pair()
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_ready_to_start = True
        scanner.is_running = True

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            run_control.hotkey_player_movement()

        self.assertFalse(scanner.scan_event.is_set())
        self.assertEqual(scanner.pause_reason, "player_movement")

    def test_player_movement_pause_blocks_the_pending_restart(self) -> None:
        restart_calls: list[str] = []
        scanner, _run_control = build_pair(
            provider=SimpleNamespace(
                restart_run=lambda: restart_calls.append("restart"),
            ),
        )
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_ready_to_start = True
        scanner.is_running = True

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            scanner.handle_player_movement()
            result = scanner.reroll_map()

        self.assertFalse(result)
        self.assertEqual(restart_calls, [])

    def test_the_scan_hotkey_reaches_the_scanner_through_run_control(self) -> None:
        """The boundary itself: the hotkey is run control's, the state is not.

        `toggle_scan_event` moved to `Scanner` in step 25c, so this asserts the
        wiring rather than either half -- a `toggle_scan` port left pointing at
        a stub would pass every single-object test above.
        """
        scanner, run_control = build_pair()
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = True

        run_control.hotkey_toggle_scanning()

        self.assertTrue(scanner.is_running)
        self.assertTrue(scanner.scan_event.is_set())

    def test_configured_scan_hotkey_reaches_the_late_stage_guard(self) -> None:
        scanner, run_control = build_pair(
            current_runtime_snapshot=lambda: SimpleNamespace(
                lifecycle="active",
                status="live",
                current_stage_index=2,
                powerup_map_context=SimpleNamespace(is_graveyard=False),
            ),
        )
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = True

        run_control.hotkey_toggle_scanning()

        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.scan_event.is_set())
        self.assertTrue(
            any(
                "mind that scan hotkey" in str(message)
                for message, _tag in scanner.calls["log"]
            )
        )

    def test_the_scan_hotkey_refuses_before_the_monitor_is_started(self) -> None:
        scanner = build_scanner()
        scanner.scanner_thread = DeadThread()

        scanner.toggle_scan_event()

        self.assertFalse(scanner.is_running)
        messages = [str(message) for message, _tag in scanner.calls["log"]]
        self.assertTrue(any("Press Start first" in m for m in messages))

    def test_the_scan_hotkey_refuses_while_the_scanner_is_still_connecting(self) -> None:
        scanner = build_scanner()
        scanner.scanner_thread = AliveThread()
        scanner.is_ready_to_start = False

        scanner.toggle_scan_event()

        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.scan_event.is_set())
        messages = [str(message) for message, _tag in scanner.calls["log"]]
        self.assertTrue(any("still connecting" in m for m in messages))


class FocusWaitTests(unittest.TestCase):
    """`wait_for_game_window_focus` is the only place run control reads scan state."""

    def test_keyboard_mode_still_waits_when_game_window_is_not_active(self) -> None:
        scanner, run_control = build_pair()
        scanner.scan_event.set()
        active_results = [False, False, True]
        run_control.is_game_window_active = lambda _process_name: active_results.pop(0)
        sleeps: list[float] = []

        with patch.object(time, "sleep", sleeps.append):
            self.assertTrue(run_control.wait_for_game_window_focus(PROCESS_NAME))

        self.assertEqual(sleeps, [0.3])
        messages = [str(message) for message, _tag in run_control.calls["log"]]
        self.assertIn("[WAIT] Game window is not active. Auto-reroll paused...", messages)
        self.assertIn("[+] Game window active again. Auto-reroll resumed.", messages)

    def test_the_focus_wait_gives_up_when_the_scan_is_paused(self) -> None:
        scanner, run_control = build_pair()
        scanner.scan_event.clear()
        run_control.is_game_window_active = lambda _process_name: False

        with patch.object(time, "sleep", lambda _seconds: self.fail("must not poll")):
            self.assertFalse(run_control.wait_for_game_window_focus(PROCESS_NAME))

        messages = [str(message) for message, _tag in run_control.calls["log"]]
        self.assertNotIn("[+] Game window active again. Auto-reroll resumed.", messages)

    def test_the_focus_wait_gives_up_when_the_run_is_stopped(self) -> None:
        scanner, run_control = build_pair()
        scanner.scan_event.set()
        scanner.stop_event.set()
        run_control.is_game_window_active = lambda _process_name: False

        with patch.object(time, "sleep", lambda _seconds: self.fail("must not poll")):
            self.assertFalse(run_control.wait_for_game_window_focus(PROCESS_NAME))

    def test_confirmed_target_in_keyboard_mode_keeps_focus_check_and_esc(self) -> None:
        fake_keyboard = FakeKeyboardModule()
        focus_checks: list[str] = []
        scanner, run_control = build_pair(
            provider=KeyboardRunControlProvider(
                fake_keyboard,
                reset_hotkey="r",
                reset_hold_duration=0.1,
            ),
        )
        del scanner  # the subject is run control; the pair is here for the port
        run_control.wait_for_game_window_focus = (
            lambda process_name: focus_checks.append(process_name) or True
        )
        run_control.is_game_window_active = lambda _process_name: True
        run_control.bring_game_window_to_front = lambda _process_name: self.fail(
            "keyboard mode should not bring window forward"
        )

        with patch_everywhere("keyboard", fake_keyboard):
            self.assertTrue(run_control.handle_confirmed_target_window(PROCESS_NAME))

        self.assertEqual(focus_checks, [PROCESS_NAME])
        self.assertEqual(fake_keyboard.press_and_release_calls, ["esc"])

    def test_background_hook_pauses_match_without_focus_or_keyboard_input(self) -> None:
        from infra.hook_run_control import HookRunControlProvider

        loader = SimpleNamespace(request_pause=Mock())
        run_control = build_run_control(provider=HookRunControlProvider(loader))
        run_control._has_native_restart_access = lambda: True
        run_control.is_game_window_active = lambda _name: False
        run_control.bring_game_window_to_front = Mock(side_effect=AssertionError("unexpected focus request"))
        keyboard = FakeKeyboardModule()
        with patch_everywhere("keyboard", keyboard):
            self.assertTrue(run_control.restart_focus_ready(PROCESS_NAME))
            self.assertTrue(run_control.wait_for_restart_focus(PROCESS_NAME))
            self.assertTrue(run_control.handle_confirmed_target_window(PROCESS_NAME))

        loader.request_pause.assert_called_once_with()
        self.assertEqual(keyboard.press_and_release_calls, [])

    def test_game_integration_connects_on_launch_and_reconnects_without_a_restart_request(self):
        control = build_run_control()
        loader = control._native_hook_loader = Mock()
        control.find_game_process_id = Mock(side_effect=[None, 1234, 1234, 5678])
        control._process_id_matches_name = Mock(side_effect=[True, False])
        loader.inject_once.side_effect = [
            gui_run_control.HookProcessNotReadyError("loading"),
            SimpleNamespace(pid=1234), SimpleNamespace(pid=5678),
        ]
        with (
            patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", True),
            patch.object(config, "profile_read_only_reason", return_value=""),
            patch.object(gui_run_control, "os", SimpleNamespace(name="nt")),
        ):
            for expected in (None, None, 1234, 1234, 5678):
                control._connect_after = 0
                control.check_game_integration()
                control._connection_worker.join(2)
                self.assertFalse(control._connection_worker.is_alive())
                self.assertEqual(control._connected_game_pid, expected)
        self.assertEqual([args.kwargs["expected_pid"] for args in loader.inject_once.call_args_list],
                         [1234, 1234, 5678])
        loader.request_restart_run.assert_not_called()

    def test_slow_game_start_keeps_retrying_with_backoff(self):
        control = build_run_control()
        loader = control._native_hook_loader = Mock()
        control.find_game_process_id = Mock(return_value=5678)
        control._game_setting_hotkeys_enabled = Mock(return_value=True)
        loader.inject_once.side_effect = [gui_run_control.HookProcessNotReadyError("loading")] * 11 + [
            SimpleNamespace(pid=5678)
        ]
        with patch.object(gui_run_control.time, "monotonic") as clock:
            for index in range(12):
                clock.return_value = 31 * index
                control._connect_game_integration(loader)
                control._connect_game_integration(loader)
                self.assertEqual(loader.inject_once.call_count, index + 1)
        self.assertEqual(control._connected_game_pid, 5678)

    def test_queued_connection_respects_disable_access_shutdown_and_missing_component(self):
        control = build_run_control()
        loader = control._native_hook_loader = Mock()
        control.find_game_process_id = Mock(return_value=1234)
        control._show_integration_error = notify = Mock()
        with (
            patch.multiple(config, NATIVE_HOOK_ENABLED=True, NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED=False),
            patch.object(config, "profile_read_only_reason", return_value=""),
            patch.object(gui_run_control, "os", SimpleNamespace(name="nt")),
        ):
            control._connect_game_integration(loader)
            config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED = True
            control._connect_game_integration(Mock())
            control._native_hook_stopped = True
            control._connect_game_integration(loader)
            loader.inject_once.assert_not_called()
            control._native_hook_stopped = False
            loader.inject_once.side_effect = gui_run_control.HookDllAccessError("missing")
            control._connect_game_integration(loader)
            control.check_game_integration()
            loader.inject_once.assert_called_once_with(expected_pid=1234)
            notify.assert_called_once_with(False, "missing")
            self.assertTrue(control.is_keyboard_run_control_active())

    def test_free_game_hotkeys_survive_premium_changes_without_unlocking_restart(self):
        keyboard = FakeKeyboardModule()
        control = build_run_control()
        control.is_game_window_active = lambda _name: False
        foreground = Mock(return_value=None)
        control.foreground_game_process_id = foreground
        access = Mock(return_value=False)
        control._has_native_restart_access = access
        loader = Mock()
        control._native_hook_loader = loader
        actions = {
            "f11": loader.toggle_skip_chest_animation,
            "f10": loader.toggle_auto_select_upgrades,
            "f7": loader.toggle_particles_opacity,
        }
        with (
            patch.object(gui_run_control, "keyboard", keyboard),
            patch.object(gui_run_control, "os", SimpleNamespace(name="nt")),
            patch.multiple(config, NATIVE_HOOK_ENABLED=False,
                           NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED=True,
                           TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY="f11",
                           TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY="f10",
                           TOGGLE_PARTICLES_OPACITY_HOTKEY="f7"),
            patch.object(config, "profile_read_only_reason", return_value=""),
        ):
            control.apply_run_control_mode()
            control.setup_hotkeys()
            self.addCleanup(control.stop_hotkeys)
            access.assert_not_called()
            self.assertTrue(control.is_keyboard_run_control_active())
            self.assertFalse(control.restart_focus_ready(PROCESS_NAME))
            callback, = keyboard.hook_calls

            def fire(key):
                completed = threading.Event()
                actions[key].side_effect = completed.set
                for event in ("down", "up"):
                    callback(SimpleNamespace(scan_code=keyboard.key_to_scan_codes(key)[0], event_type=event))
                self.assertTrue(completed.wait(2))
                actions[key].assert_called_once_with()

            with patch.object(gui_run_control.threading, "Thread") as worker:
                for key in actions:
                    for event in ("down", "up"):
                        callback(SimpleNamespace(scan_code=keyboard.key_to_scan_codes(key)[0], event_type=event))
                worker.assert_not_called()
            foreground.return_value = 1234
            fire("f11")
            # A saved Premium preference alone cannot enable native restart.
            config.NATIVE_HOOK_ENABLED = True
            control.apply_run_control_mode()
            self.assertTrue(control.is_keyboard_run_control_active())
            access.return_value = True
            control.on_supporter_access_changed()
            self.assertTrue(control.restart_focus_ready(PROCESS_NAME))
            access.return_value = False
            with control.locked_run_control_provider() as provider:
                self.assertIsInstance(provider, KeyboardRunControlProvider)
            self.assertFalse(control.restart_focus_ready(PROCESS_NAME))
            fire("f10")
            access.return_value = True
            control.on_supporter_access_changed()
            access.return_value = False
            control.on_supporter_access_changed()
            self.assertTrue(control.is_keyboard_run_control_active())
            fire("f7")
            self.assertEqual(len(keyboard.hook_calls), 1)
            loader.uninitialize.assert_not_called()
            loader.request_restart_run.assert_not_called()
            config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED = False
            control.apply_run_control_mode()
            loader.uninitialize.assert_called_once_with()
            messages = [message for message, tag in control.calls["log"]]
            self.assertEqual(messages.count("[+] Game Integration connected."), 1)
            self.assertEqual(messages.count("[*] Game Integration disconnected."), 1)

    def test_setting_shortcut_rechecks_focus_and_process_before_dispatch(self):
        control = build_run_control()
        control._game_setting_hotkeys_enabled = Mock(return_value=True)
        control._native_hook_loader = loader = Mock()
        action = "toggle_skip_chest_animation"
        for current in (None, 5678, OSError("unavailable")):
            control.foreground_game_process_id = Mock(side_effect=[1234, current])
            with patch.object(gui_run_control.threading, "Thread") as worker:
                control._start_game_setting_toggle(action, "Skip", 0)
                control._toggle_game_setting(*worker.call_args.kwargs["args"])
            self.assertFalse(control._pending_toggles)
        loader.toggle_skip_chest_animation.assert_not_called()
        control.attached_game_process_id = lambda: 4321
        control.foreground_game_process_id = lambda _name: 1234
        with patch.object(gui_run_control.threading, "Thread") as worker:
            control._start_game_setting_toggle(action, "Skip", 0)
            worker.assert_not_called()

    def test_component_access_error_warns_once_and_does_not_retry_on_access_refresh(self):
        for error, stale in ((gui_run_control.HookDllAccessError("missing"), False),
                             (gui_run_control.HookStaleDllError("old version"), True)):
            control = build_run_control()
            control._show_integration_error = notify = Mock()
            control._has_native_restart_access = lambda: True
            with (
                patch.object(gui_run_control, "os", SimpleNamespace(name="nt")),
                patch.object(gui_run_control, "NativeHookLoader", side_effect=error) as factory,
                patch.multiple(config, NATIVE_HOOK_ENABLED=True, NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED=True),
                patch.object(config, "profile_read_only_reason", return_value=""),
            ):
                control.apply_run_control_mode()
                control.on_supporter_access_changed()
                control._start_game_setting_toggle("toggle_skip_chest_animation", "Skip", 0)
                self.assertTrue(control.is_keyboard_run_control_active())
                self.assertFalse(control._game_setting_hotkeys_enabled())
                self.assertTrue(config.NATIVE_HOOK_ENABLED)
                self.assertTrue(config.NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED)
                factory.assert_called_once()
                notify.assert_called_once_with(stale, str(error))

    def test_file_loss_while_using_hotkey_stops_both_features(self):
        control = build_run_control()
        control._native_hook_loader = loader = Mock()
        control._show_integration_error = notify = Mock()
        control.foreground_game_process_id = lambda _name: 1234
        control._has_native_restart_access = lambda: True
        loader.toggle_particles_opacity.side_effect = gui_run_control.HookDllAccessError("missing")
        with (
            patch.object(gui_run_control, "os", SimpleNamespace(name="nt")),
            patch.multiple(config, NATIVE_HOOK_ENABLED=True, NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED=True),
            patch.object(config, "profile_read_only_reason", return_value=""),
        ):
            control.apply_run_control_mode()
            self.assertTrue(control.is_hook_run_control_active())
            control._toggle_game_setting("toggle_particles_opacity", "Opacity", 0, 1234)
            control._toggle_game_setting("toggle_particles_opacity", "Opacity", 0, 1234)
            loader.toggle_particles_opacity.assert_called_once_with()
            loader.uninitialize.assert_called_once_with()
            notify.assert_called_once_with(False, "missing")
            self.assertTrue(control.is_keyboard_run_control_active())

    def test_read_only_profile_cannot_use_free_game_hotkeys(self):
        control = build_run_control()
        with (
            patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", True),
            patch.object(config, "profile_read_only_reason", return_value="profile in use"),
            patch.object(gui_run_control, "NativeHookLoader") as loader,
        ):
            self.assertFalse(control._game_setting_hotkeys_enabled())
            control.apply_run_control_mode()
            loader.assert_not_called()

    def test_expired_native_access_restores_keyboard_provider(self) -> None:
        from infra.hook_run_control import HookRunControlProvider

        loader = SimpleNamespace(uninitialize=Mock())
        run_control = build_run_control(provider=HookRunControlProvider(loader))
        run_control._native_hook_loader = loader
        run_control._has_native_restart_access = lambda: False

        with run_control.locked_run_control_provider() as provider:
            self.assertIsInstance(provider, KeyboardRunControlProvider)

        loader.uninitialize.assert_called_once_with()

    def test_expired_background_access_falls_back_even_when_disconnect_fails(self):
        for failure in (None, OSError("disconnect failed")):
            with self.subTest(failure=failure):
                loader = Mock()
                loader.uninitialize.side_effect = failure
                provider = gui_run_control.HookRunControlProvider(loader)
                scanner, control = build_pair(provider=provider)
                control._native_hook_loader = loader
                control._has_native_restart_access = lambda: False
                control.is_game_window_active = lambda _name: False
                scanner.scan_event.set()
                keyboard = FakeKeyboardModule()
                with patch.object(gui_run_control, "keyboard", keyboard), \
                        patch.object(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False):
                    self.assertFalse(scanner.reroll_map())
                self.assertTrue(control.is_keyboard_run_control_active())
                loader.request_restart_run.assert_not_called()
                self.assertEqual(keyboard.press_and_release_calls, [])
                if failure:
                    self.assertTrue(control._native_hook_disconnect_pending)
                    self.assertTrue(any("disconnect failed" in str(msg) for msg, _ in control.calls["log"]))

    def test_confirmed_target_presses_nothing_without_the_keyboard_module(self) -> None:
        run_control = build_run_control()

        with patch.object(gui_run_control, "keyboard", None):
            self.assertTrue(run_control.handle_confirmed_target_window(PROCESS_NAME))

        self.assertEqual(run_control.calls["log"], [])


class BackgroundLoopTests(unittest.TestCase):
    def _run_peak_search(self, *, target_map=11, interruption=None):
        clock = [100.0]  # Time spent armed must not affect cycle RPM.
        focus = [True]
        requests = []
        ready_checks = []

        def restart():
            requests.append(clock[0])
            clock[0] += 0.1

        scanner, run_control = build_pair(
            provider=SimpleNamespace(restart_run=restart),
        )

        class Client:
            map_index = 0

            def wait_for_map_ready(self, **kwargs):
                self.map_index += 1
                ready_checks.append(kwargs["require_change"])
                if self.map_index == 6 and interruption in ("timeout", "interrupted"):
                    clock[0] += 100.0
                    if interruption == "timeout":
                        raise TimeoutError("map readiness delayed")
                    raise InterruptedError("focus lost during loading")
                clock[0] += 0.35
                return {"Moais": self.map_index}

            def get_map_generation_state(self):
                return object()

            def close(self):
                pass

        scanner.client = Client()
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        scanner.active_templates = ["Perfect"]
        scanner.template_stats = {"Perfect": {"rerolls_since_last": 0, "history": []}}
        run_control.is_game_window_active = lambda _process_name: focus[0]

        def wait_for_focus(_process_name):
            if not focus[0]:
                clock[0] += 100.0
                focus[0] = True
            return True

        run_control.wait_for_game_window_focus = wait_for_focus
        run_control.handle_confirmed_target_window = (
            lambda _process_name: scanner.stop_event.set() or True
        )

        def evaluate(stats, _active, context=None):
            clock[0] += 0.05
            if stats["Moais"] == 5 and interruption == "focus":
                focus[0] = False
            if stats["Moais"] == target_map:
                return {"name": "Perfect", "color": "GREEN"}
            return None

        with patch.object(time, "monotonic", lambda: clock[0]), \
                patch.object(config, "SHOW_TARGET_GAPS", False), \
                patch.object(config, "save_config"), \
                patch.object(config, "TOTAL_REROLLS", 0), \
                patch.object(gui_scanner, "adapt_map_stats", lambda raw: raw), \
                patch.object(gui_scanner, "evaluate_candidate", evaluate):
            scanner.background_loop()
        return scanner, requests, ready_checks

    def test_short_search_peak_includes_analysis_reset_and_loading(self) -> None:
        scanner, requests, ready_checks = self._run_peak_search()
        self.assertEqual(len(requests), 10)
        self.assertEqual(scanner.session_rerolls, 10)
        self.assertEqual(ready_checks, [False] + [True] * 10)
        self.assertAlmostEqual(scanner._reroll_peak.maximum, 120.0)
        self.assertEqual(scanner.template_stats["Perfect"]["history"], [10])
        self.assertFalse(scanner.scan_event.is_set())

    def test_search_before_ten_loaded_cycles_has_no_peak(self) -> None:
        scanner, requests, _ready_checks = self._run_peak_search(target_map=10)
        self.assertEqual(len(requests), 9)
        self.assertIsNone(scanner._reroll_peak.maximum)

    def test_loading_interruptions_require_ten_new_cycles(self) -> None:
        for interruption in ("timeout", "interrupted"):
            for target_map, expected in ((16, None), (17, 120.0)):
                with self.subTest(interruption=interruption, target_map=target_map):
                    scanner, _requests, _ready_checks = self._run_peak_search(
                        target_map=target_map, interruption=interruption,
                    )
                    if expected is None:
                        self.assertIsNone(scanner._reroll_peak.maximum)
                    else:
                        self.assertAlmostEqual(scanner._reroll_peak.maximum, expected)

    def test_focus_wait_after_analysis_breaks_the_measurement_sequence(self) -> None:
        for target_map, expected in ((15, None), (16, 120.0)):
            with self.subTest(target_map=target_map):
                scanner, _requests, _ready_checks = self._run_peak_search(
                    target_map=target_map, interruption="focus",
                )
                if expected is None:
                    self.assertIsNone(scanner._reroll_peak.maximum)
                else:
                    self.assertAlmostEqual(scanner._reroll_peak.maximum, expected)

    def test_background_loop_cleanup_clears_scan_event_after_stop_wake(self) -> None:
        scanner = build_scanner()
        scanner.stop_event.set()
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        scanner.client = object()

        scanner.background_loop()

        self.assertFalse(scanner.scan_event.is_set())
        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.is_ready_to_start)

    def test_background_loop_finalizer_clears_the_finished_worker(self) -> None:
        scanner = build_scanner()
        worker = threading.current_thread()
        scanner.scanner_thread = worker
        scanner._stop_pending = True
        scanner.stop_event.set()

        scanner.background_loop()

        self.assertIsNone(scanner.scanner_thread)

    def test_session_stats_failure_does_not_abort_scanner_start(self) -> None:
        scanner = build_scanner(selected_template_names=lambda: ["LIGHT"])
        _record_loaded_rerolls(scanner)
        scanner._stats_view = SimpleNamespace(
            set_counters=MagicMock(side_effect=RuntimeError("deleted stats label"))
        )

        with patch.dict(config.user_config, {"SKIP_REROLL_WARNING": True}), \
                patch.object(config, "SHOW_OBS_REMINDER_ON_START_SCANNER", False), \
                patch.object(config, "EVALUATION_MODE", "templates"), \
                patch.object(threading, "Thread", FakeThread), \
                patch.object(gui_scanner, "log_runtime_event") as runtime_log:
            scanner.toggle_main_loop()

        self.assertTrue(scanner.scanner_thread.started)
        self.assertIsNone(scanner._reroll_peak.maximum)
        self.assertTrue(
            any(
                "Session Stats refresh skipped" in str(message)
                for message, _tag in scanner.calls["log"]
            )
        )
        self.assertGreaterEqual(runtime_log.call_count, 1)
        self.assertFalse(scanner._stop_pending)

    def test_client_construction_failure_cannot_strand_a_dead_worker(self) -> None:
        scanner = build_scanner()
        worker = threading.current_thread()
        scanner.scanner_thread = worker

        with patch.object(
            gui_scanner,
            "GameDataClient",
            side_effect=RuntimeError("memory backend failed"),
        ):
            scanner.background_loop()

        self.assertIsNone(scanner.scanner_thread)
        self.assertFalse(scanner.is_running)
        self.assertFalse(scanner.is_ready_to_start)
        self.assertTrue(
            any(
                "Scanner worker stopped unexpectedly" in str(message)
                for message, _tag in scanner.calls["log"]
            )
        )

    def test_background_loop_reuses_stable_snapshot_for_candidate(self) -> None:
        class FakeClient:
            def __init__(self) -> None:
                self.get_map_stats_calls = 0

            def wait_for_map_ready(self, **_kwargs: object) -> dict[str, int]:
                return {"Moais": 4, "Microwaves": 1}

            def get_map_generation_state(self) -> object:
                return object()

            def get_map_stats(self) -> dict[str, int]:
                self.get_map_stats_calls += 1
                return {"Moais": 999}

            def close(self) -> None:
                pass

        client = FakeClient()
        scanner, run_control = build_pair()
        scanner.client = client
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        run_control.is_game_window_active = lambda _process_name: True
        run_control.wait_for_game_window_focus = lambda _process_name: True
        run_control.handle_confirmed_target_window = (
            lambda _process_name: scanner.stop_event.set() or True
        )

        with patch_everywhere("adapt_map_stats", lambda raw_stats: raw_stats), patch.object(
            gui_scanner,
            "evaluate_candidate",
            lambda stats, _active, context=None: (
                {"name": "Perfect", "color": "GREEN"} if stats["Moais"] == 4 else None
            ),
        ):
            scanner.background_loop()

        # Held locally: the loop's exit block calls `close_client`, which sets
        # `client` to None. The pre-step version of this test stubbed that
        # method out on the app double.
        self.assertEqual(client.get_map_stats_calls, 0)

    def test_background_loop_logs_target_gaps_only_when_enabled(self) -> None:
        class FakeClient:
            def wait_for_map_ready(self, **_kwargs):
                return {"Moais": 1, "Microwaves": 1}

            def get_map_generation_state(self):
                return object()

            def close(self):
                pass

        def run_once(enabled: bool) -> list[str]:
            holder = {}
            scanner, run_control = build_pair(
                provider=SimpleNamespace(
                    restart_run=lambda: holder["scanner"].stop_event.set(),
                )
            )
            holder["scanner"] = scanner
            scanner.client = FakeClient()
            scanner.scan_event.set()
            scanner.is_running = True
            scanner.is_ready_to_start = True
            run_control.is_game_window_active = lambda _process_name: True
            run_control.wait_for_game_window_focus = lambda _process_name: True

            with patch.object(config, "SHOW_TARGET_GAPS", enabled), patch.object(
                gui_scanner, "adapt_map_stats", lambda raw: raw
            ), patch.object(
                gui_scanner,
                "evaluate_candidate",
                lambda _stats, _active, context=None: None,
            ), patch.object(
                gui_scanner,
                "format_candidate_gaps",
                lambda _stats, _active, context=None: "Target gaps: LIGHT: Score 3.0/14.0 (−11.0)",
            ):
                scanner.background_loop()

            return [str(message) for message, _tag in scanner.calls["log"]]

        enabled_messages = run_once(True)
        disabled_messages = run_once(False)

        self.assertTrue(any(message.startswith("Target gaps:") for message in enabled_messages))
        self.assertFalse(any(message.startswith("Target gaps:") for message in disabled_messages))

    def test_readiness_timeout_retries_current_map_before_any_restart(self) -> None:
        restart_calls: list[str] = []
        evaluations: list[dict[str, int]] = []
        scanner, run_control = build_pair(
            provider=SimpleNamespace(
                restart_run=lambda: restart_calls.append("restart"),
            ),
        )

        class FakeClient:
            def __init__(self) -> None:
                self.wait_calls = 0

            def wait_for_map_ready(self, **_kwargs):
                self.wait_calls += 1
                if self.wait_calls == 1:
                    raise TimeoutError("new map stats were temporarily unreadable")
                return {"Moais": 4}

            def get_map_generation_state(self):
                return object()

            def close(self):
                pass

        client = FakeClient()
        scanner.client = client
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        run_control.is_game_window_active = lambda _process_name: True
        run_control.wait_for_game_window_focus = lambda _process_name: True
        run_control.handle_confirmed_target_window = (
            lambda _process_name: scanner.stop_event.set() or True
        )

        def evaluate(stats, _active, context=None):
            del context
            evaluations.append(stats)
            return {"name": "Recovered target", "color": "GREEN"}

        with patch.object(gui_scanner, "adapt_map_stats", lambda raw: raw), patch.object(
            gui_scanner,
            "evaluate_candidate",
            evaluate,
        ):
            scanner.background_loop()

        self.assertEqual(client.wait_calls, 2)
        self.assertEqual(evaluations, [{"Moais": 4}])
        self.assertEqual(restart_calls, [])
        messages = [str(message) for message, _tag in scanner.calls["log"]]
        self.assertTrue(any("without restarting" in message for message in messages))

    def test_player_movement_interrupts_map_readiness_wait(self) -> None:
        observed: dict[str, bool] = {}
        restart_calls: list[str] = []
        scanner, run_control = build_pair(
            provider=SimpleNamespace(
                restart_run=lambda: restart_calls.append("restart"),
            ),
        )

        class FakeClient:
            def wait_for_map_ready(self, **kwargs):
                scanner.handle_player_movement()
                observed["paused"] = not scanner.is_running
                observed["aborted"] = kwargs["abort_condition"]()
                scanner.stop_event.set()
                scanner.scan_event.set()
                raise InterruptedError

            def close(self):
                pass

        scanner.client = FakeClient()
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        run_control.is_game_window_active = lambda _process_name: True
        run_control.wait_for_game_window_focus = lambda _process_name: True

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True):
            scanner.background_loop()

        self.assertEqual(observed, {"paused": True, "aborted": True})
        self.assertEqual(restart_calls, [])

    def test_player_movement_during_candidate_analysis_prevents_restart(self) -> None:
        observed: dict[str, bool] = {}
        restart_calls: list[str] = []
        scanner, run_control = build_pair(
            provider=SimpleNamespace(
                restart_run=lambda: restart_calls.append("restart"),
            ),
        )

        class FakeClient:
            def wait_for_map_ready(self, **_kwargs):
                return {"Moais": 1}

            def get_map_generation_state(self):
                return object()

            def close(self):
                pass

        def evaluate(_stats, _active, context=None):
            del context
            scanner.handle_player_movement()
            observed["paused"] = not scanner.is_running
            scanner.stop_event.set()
            scanner.scan_event.set()
            return None

        scanner.client = FakeClient()
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        run_control.is_game_window_active = lambda _process_name: True
        run_control.wait_for_game_window_focus = lambda _process_name: True

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True), \
                patch.object(gui_scanner, "adapt_map_stats", lambda raw: raw), \
                patch.object(gui_scanner, "evaluate_candidate", evaluate):
            scanner.background_loop()

        self.assertEqual(observed, {"paused": True})
        self.assertEqual(restart_calls, [])

    def test_player_movement_after_target_focus_wait_prevents_target_action(self) -> None:
        target_actions: list[str] = []
        scanner, run_control = build_pair()

        class FakeClient:
            def wait_for_map_ready(self, **_kwargs):
                return {"Moais": 1}

            def get_map_generation_state(self):
                return object()

            def close(self):
                pass

        focus_calls = 0

        def wait_for_focus(_process_name):
            nonlocal focus_calls
            focus_calls += 1
            if focus_calls == 2:
                scanner.handle_player_movement()
                scanner.stop_event.set()
                scanner.scan_event.set()
            return True

        scanner.client = FakeClient()
        scanner.scanner_thread = AliveThread()
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        run_control.is_game_window_active = lambda _process_name: True
        run_control.wait_for_game_window_focus = wait_for_focus
        run_control.handle_confirmed_target_window = (
            lambda _process_name: target_actions.append("target") or True
        )

        with patch.object(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True), \
                patch.object(gui_scanner, "adapt_map_stats", lambda raw: raw), \
                patch.object(
                    gui_scanner,
                    "evaluate_candidate",
                    lambda _stats, _active, context=None: {"name": "Perfect"},
                ):
            scanner.background_loop()

        self.assertEqual(focus_calls, 2)
        self.assertEqual(target_actions, [])

    def test_background_loop_reconnects_new_game_pid_and_keeps_scanning(self) -> None:
        class FakeClient:
            def __init__(self, process_id: int) -> None:
                self.memory = SimpleNamespace(_pm=SimpleNamespace(process_id=process_id))
                self.closed = False
                self.wait_calls = 0

            def close(self) -> None:
                self.closed = True

            def wait_for_map_ready(self, **_kwargs: object) -> dict[str, int]:
                self.wait_calls += 1
                return {"Moais": 4, "Microwaves": 1}

            def get_map_generation_state(self) -> object:
                return object()

        old_client = FakeClient(1234)
        new_client = FakeClient(5678)
        created_clients: list[str] = []

        scanner, run_control = build_pair()
        scanner.client = old_client
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        run_control.is_game_window_active = lambda _process_name: True
        run_control.wait_for_game_window_focus = lambda _process_name: True
        run_control.foreground_game_process_id = lambda _process_name: 5678
        run_control.handle_confirmed_target_window = (
            lambda _process_name: scanner.stop_event.set() or True
        )

        def create_client(*, process_name: str) -> FakeClient:
            created_clients.append(process_name)
            return new_client

        with patch.object(gui_scanner, "GameDataClient", create_client), patch.object(
            gui_scanner, "adapt_map_stats", lambda raw_stats: raw_stats
        ), patch.object(
            gui_scanner,
            "evaluate_candidate",
            lambda _stats, _active, context=None: {"name": "Perfect", "color": "GREEN"},
        ):
            scanner.background_loop()

        self.assertTrue(old_client.closed)
        self.assertEqual(created_clients, [PROCESS_NAME])
        self.assertEqual(new_client.wait_calls, 1)
        self.assertTrue(new_client.closed)

    def test_the_stale_client_disconnect_disarms_the_scanner(self) -> None:
        """The `is_ready_to_start` reset is invisible after the loop exits.

        The loop's normal-exit block clears the flag anyway, so a test that
        runs the loop to completion cannot tell whether the disconnect reset
        it. Calling the method directly is the only place the difference shows.
        """
        client = SimpleNamespace(
            memory=SimpleNamespace(_pm=SimpleNamespace(process_id=1234)),
            close=lambda: None,
        )
        scanner, run_control = build_pair()
        scanner.client = client
        scanner.is_ready_to_start = True
        run_control.foreground_game_process_id = lambda _process_name: 5678

        self.assertTrue(scanner._disconnect_stale_scanner_client(PROCESS_NAME))

        self.assertIsNone(scanner.client)
        self.assertFalse(scanner.is_ready_to_start)

    def test_the_stale_client_disconnect_is_skipped_when_the_pid_matches(self) -> None:
        client = SimpleNamespace(
            memory=SimpleNamespace(_pm=SimpleNamespace(process_id=1234)),
            close=lambda: self.fail("must not close a live client"),
        )
        scanner, run_control = build_pair()
        scanner.client = client
        scanner.is_ready_to_start = True
        run_control.foreground_game_process_id = lambda _process_name: 1234

        self.assertFalse(scanner._disconnect_stale_scanner_client(PROCESS_NAME))
        self.assertIs(scanner.client, client)
        self.assertTrue(scanner.is_ready_to_start)

    def test_restart_access_error_cancels_transition_before_keyboard_fallback(self):
        loader = Mock()
        loader.request_restart_run.side_effect = gui_run_control.HookDllAccessError("unavailable")
        provider = gui_run_control.HookRunControlProvider(loader)
        scanner, control = build_pair(provider=provider)
        scanner._coordinator.map_transition = transition = Mock()
        scanner.scan_event.set()
        scanner.is_running = True
        control._native_hook_loader = loader
        control._has_native_restart_access = lambda: True
        control._show_integration_error = notify = Mock()
        control.is_game_window_active = lambda _name: False
        with patch.object(gui_run_control, "keyboard", FakeKeyboardModule()):
            self.assertFalse(scanner.reroll_map())
            transition.cancel.assert_called_once_with()
            self.assertFalse(scanner.scan_event.is_set())
            self.assertTrue(control.is_keyboard_run_control_active())
            notify.assert_called_once_with(False, "unavailable")
            scanner.scan_event.set()
            with patch.object(control.run_control_provider, "restart_run") as keyboard:
                self.assertFalse(scanner.reroll_map())
                keyboard.assert_not_called()
            loader.request_restart_run.assert_called_once_with()

    def test_reroll_map_returns_false_when_scan_is_paused(self) -> None:
        scanner, run_control = build_pair(
            provider=SimpleNamespace(
                restart_run=lambda: self.fail("restart_run should not be called while paused"),
            ),
        )
        scanner.client = None

        self.assertFalse(scanner.reroll_map())

    def test_reroll_map_refuses_without_a_run_control_provider(self) -> None:
        scanner, run_control = build_pair(provider=None)
        scanner.scan_event.set()

        self.assertFalse(scanner.reroll_map())

        messages = [str(message) for message, _tag in scanner.calls["log"]]
        self.assertTrue(any("Run control provider is not available" in m for m in messages))

    def test_the_lost_connection_branch_clears_scan_event_and_the_client(self) -> None:
        """The three exceptional branches differ only *inside* the loop.

        `MemoryReadError` is the one that disarms: it clears `scan_event`,
        drops both flags and closes the client. Sampling after the loop returns
        cannot distinguish it from the other two, because the normal-exit block
        does all four of those things as well.
        """
        from infra.memory.reader import MemoryReadError

        sampled: dict[str, object] = {}
        closes: list[str] = []

        class FakeClient:
            def wait_for_map_ready(self, **_kwargs):
                raise MemoryReadError("module gone")

            def close(self):
                closes.append("closed")

        scanner, run_control = build_pair()
        scanner.client = FakeClient()
        scanner.scan_event.set()
        scanner.is_running = True
        scanner.is_ready_to_start = True
        run_control.is_game_window_active = lambda _process_name: True
        run_control.wait_for_game_window_focus = lambda _process_name: True

        def reconnect(*, process_name):
            sampled.update({
                "is_running": scanner.is_running,
                "is_ready_to_start": scanner.is_ready_to_start,
                "scan_event": scanner.scan_event.is_set(),
                "client_is_none": scanner.client is None,
            })
            scanner.stop_event.set()
            scanner.scan_event.set()
            return FakeClient()

        with patch.object(gui_scanner, "GameDataClient", reconnect), \
                patch.object(time, "sleep", lambda _seconds: None):
            scanner.background_loop()

        self.assertEqual(sampled, {
            "is_running": False,
            "is_ready_to_start": False,
            "scan_event": False,
            "client_is_none": True,
        })
        self.assertEqual(closes, ["closed", "closed"])


class SessionStatsTests(unittest.TestCase):
    def test_log_reroll_stats_tracks_session_and_persistent_totals(self) -> None:
        refreshed: list[int] = []
        scanner = build_scanner(
            refresh_session_stats_snapshot=lambda: refreshed.append(scanner.session_rerolls),
        )
        scanner.session_rerolls = 3
        scanner.template_stats = {"Perfect": {"rerolls_since_last": 2, "history": []}}

        with patch.object(config, "TOTAL_REROLLS", 10):
            with patch.object(config, "save_config") as save_config:
                scanner.log_reroll_stats()

                self.assertEqual(scanner.session_rerolls, 4)
                self.assertIsNone(scanner._reroll_peak.maximum)
                self.assertEqual(scanner.template_stats["Perfect"]["rerolls_since_last"], 3)
                self.assertEqual(config.TOTAL_REROLLS, 11)
                self.assertEqual(config.user_config["TOTAL_REROLLS"], 11)
                save_config.assert_not_called()
                self.assertTrue(scanner._total_rerolls_dirty)
                self.assertEqual(refreshed, [4])

                scanner._flush_total_rerolls(force=True)
                save_config.assert_called_once_with(config.user_config)

    def test_refresh_uses_one_detached_template_frame(self) -> None:
        scanner = build_scanner()
        scanner.session_rerolls = 8
        scanner.active_templates = ["Alpha"]
        scanner.template_stats = {
            "Alpha": {"rerolls_since_last": 3, "history": [2, 4]}
        }
        delivered = {}

        class View:
            def set_counters(self, **values):
                delivered["counters"] = values
                # Simulate the worker publishing a new profile after the UI
                # frame was captured but before the later setters run.
                scanner.active_templates = ["Beta"]
                scanner.template_stats = {
                    "Beta": {"rerolls_since_last": 0, "history": [99]}
                }

            def set_map_highlights(self, **values):
                delivered["active_templates"] = values["active_templates"]

            def set_peak_rpm(self, value):
                delivered["peak_rpm"] = value

            def set_average_rows(self, rows):
                delivered["averages"] = rows

        scanner._stats_view = View()
        with patch.object(config, "EVALUATION_MODE", "templates"), patch.object(
            config,
            "TEMPLATES",
            [{"name": "Alpha", "color": "BLUE"}],
        ):
            scanner.refresh_stats_ui()

        self.assertEqual(delivered["counters"]["seeds_found"], 2)
        self.assertIsNone(delivered["peak_rpm"])
        self.assertEqual(delivered["active_templates"], ["Alpha"])
        self.assertEqual(delivered["averages"][0][0], "Alpha")
        self.assertEqual(delivered["averages"][0][2:], (3.0, 2))

    def test_worker_stats_refresh_requests_are_coalesced(self) -> None:
        scheduled = []
        scanner = build_scanner(
            schedule=lambda delay_ms, callback: scheduled.append((delay_ms, callback))
        )

        scanner._request_stats_refresh()
        scanner._request_stats_refresh()

        self.assertEqual(len(scheduled), 1)
        self.assertTrue(scanner._stats_refresh_pending)
        scheduled[0][1]()
        self.assertFalse(scanner._stats_refresh_pending)

    # `build_session_stats_tab` is deliberately **not** called from this suite.
    # Step 23 measured what happens: a test that builds real Qt widgets after
    # some earlier test has created a `QApplication` takes the interpreter down
    # mid-run with 0xC0000409 and exit 127 -- no traceback, a truncated report,
    # and every test after it silently unreported. This exact test did it while
    # being written. The live construction is covered where real widgets are
    # safe: `tools/step23_startup_smoke.py` builds the real `MegabonkApp` and
    # asserts the tab list still reads
    # ['Logs', 'Session Stats', 'Live Stats', ...] in order. What is checkable
    # here without widgets is the ownership, below.

    def test_the_status_repaint_reports_every_scan_state(self) -> None:
        status = FakeLabel()
        toggle = FakeLabel()
        scanner = build_scanner(status_label=lambda: status, toggle_btn=lambda: toggle)

        scanner.update_status_ui()
        idle = (status.text(), toggle.text())

        scanner._start_pending = True
        scanner.update_status_ui()
        starting = (status.text(), toggle.enabled)
        scanner._start_pending = False

        scanner.scanner_thread = AliveThread()
        scanner.update_status_ui()
        waiting = status.text()
        scanner.is_ready_to_start = True
        scanner.update_status_ui()
        armed = status.text()
        scanner.is_running = True
        scanner.update_status_ui()
        running = status.text()

        scanner._stop_pending = True
        scanner.update_status_ui()
        stopping = (status.text(), toggle.enabled)

        self.assertEqual(idle[1], "Start Scanner")
        self.assertIn("IDLE", idle[0])
        self.assertEqual(starting, ("STARTING", False))
        self.assertIn("WAITING FOR GAME", waiting)
        self.assertIn("ARMED", armed)
        self.assertIn("RUNNING", running)
        self.assertEqual(stopping, ("STOPPING", False))
        self.assertEqual(toggle.text(), "Stop Scanner")

    def test_the_log_is_silent_without_an_invoker(self) -> None:
        """Step 19's failure shape, pinned rather than fixed.

        `log` does not raise when it cannot post -- it stops writing, and the
        only symptom is an empty Logs panel. The point of asserting it is that
        a port wired to the wrong owner produces exactly this and nothing else.
        """
        box = FakeLogBox()
        posted = build_scanner(log_box=lambda: box, can_log=lambda: True)
        posted.log("hello")
        self.assertIn("hello", box.text())

        silent_box = FakeLogBox()
        silent = build_scanner(log_box=lambda: silent_box, can_log=lambda: False)
        silent.log("hello")
        self.assertEqual(silent_box.text(), "")

    def test_the_session_clock_reschedules_itself_and_stops_at_shutdown(self) -> None:
        scheduled: list[int] = []
        scanner = build_scanner(
            schedule=lambda delay_ms, _callback: scheduled.append(int(delay_ms)),
        )
        scanner.update_timer()
        self.assertEqual(scheduled, [1000])

        shutting_down = build_scanner(
            schedule=lambda delay_ms, _callback: scheduled.append(int(delay_ms)),
            is_shutting_down=lambda: True,
        )
        shutting_down.update_timer()
        self.assertEqual(scheduled, [1000])

    def test_peak_is_rendered_after_the_scanner_worker_stops(self) -> None:
        shown = []
        scanner = build_scanner(schedule=lambda _delay_ms, _callback: None)
        _record_loaded_rerolls(scanner)
        scanner.request_stop()
        scanner._stats_view = SimpleNamespace(
            set_peak_rpm=shown.append,
            set_session_clock=lambda **_values: self.fail("stopped clock was updated"),
        )

        scanner.update_timer()

        self.assertEqual(shown, [120.0])

    def test_shutdown_releases_the_worker_and_forces_the_reroll_flush(self) -> None:
        scanner = build_scanner()
        scanner._total_rerolls_dirty = True

        with patch.object(config, "save_config") as save_config:
            scanner.shutdown()

        self.assertTrue(scanner.stop_event.is_set())
        self.assertTrue(scanner.scan_event.is_set())
        save_config.assert_called_once_with(config.user_config)

    def test_shutdown_times_out_when_a_restart_holds_the_lock(self) -> None:
        from app.shutdown import ShutdownDeadline

        scanner = build_scanner()
        ready, release = threading.Event(), threading.Event()

        def restart():
            with scanner._restart_lock:
                ready.set()
                release.wait(5)

        worker = threading.Thread(target=restart)
        worker.start()
        try:
            self.assertTrue(ready.wait(2))
            deadline = ShutdownDeadline.after(0.05)
            self.assertFalse(scanner.shutdown(deadline))
            self.assertLess(deadline.elapsed_ms(), 1000)
            self.assertTrue(scanner.stop_event.is_set())
            self.assertTrue(scanner.scan_event.is_set())
        finally:
            release.set()
            worker.join(2)

    def test_shutdown_joins_a_live_scanner_worker(self) -> None:
        scanner = build_scanner()

        class Worker:
            def __init__(self) -> None:
                self.alive = True
                self.joins = []

            def is_alive(self) -> bool:
                return self.alive

            def join(self, timeout=None) -> None:
                self.joins.append(timeout)
                self.alive = False

        worker = Worker()
        scanner.scanner_thread = worker

        scanner.shutdown()

        self.assertEqual(worker.joins, [12.0])
        self.assertFalse(worker.is_alive())

    def test_movement_callback_cannot_reclose_the_shutdown_gate(self) -> None:
        scanner = build_scanner()
        scanner.is_running = True
        scanner.scan_event.set()
        scanner.is_scanning = lambda: True

        with scanner._restart_lock:
            scanner._stop_pending = True
            scanner.stop_event.set()
            scanner.scan_event.set()

        scanner.handle_player_movement()

        self.assertTrue(scanner.stop_event.is_set())
        self.assertTrue(scanner.scan_event.is_set())
        self.assertTrue(scanner._stop_pending)


class BoundaryStructureTests(unittest.TestCase):
    """One AST pass over both modules, rather than a test per forbidden name.

    Step 25's "done when" clause is that no line of either component reaches
    `window`, `tabview`, `log_box`, the VOD recorder or the Twitch thread
    through an ambient `self`. That is a property of the source, so it is
    checked once against the source -- and it keeps holding for names nobody
    thinks to write a test for, which a hand-listed set does not.
    """

    FORBIDDEN = {
        # `gui_layout`'s widgets -- step 26's, reached through ports.
        "window", "tabview", "log_box", "status_label", "toggle_btn",
        # other owners' runtimes, reached by `MegabonkApp.on_closing` instead.
        "player_stats_vod_recorder", "twitch_auth_thread", "coordinator",
        "close_overlay_server", "stop_in_game_overlay", "stop_twitch_bot",
        "destroy",
        # `_invoker` and `_is_shutting_down` are deliberately absent: both are
        # ports (`can_log`, `is_shutting_down`) stored under names that read
        # like the app attributes they replaced. What matters is that the value
        # is supplied at construction, not what the field is called.
    }

    def _self_reads(self, module):
        import ast
        import inspect

        tree = ast.parse(inspect.getsource(module))
        classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
        reads: dict[str, set[str]] = {}
        for class_def in classes:
            names = set()
            for node in ast.walk(class_def):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "self"
                    and isinstance(node.ctx, ast.Load)
                ):
                    names.add(node.attr)
            reads[class_def.name] = names
        return reads

    def test_neither_component_reaches_another_owner_through_self(self) -> None:
        for module in (gui_scanner, gui_run_control):
            for class_name, names in self._self_reads(module).items():
                trespass = sorted(names & self.FORBIDDEN)
                self.assertEqual(
                    trespass,
                    [],
                    f"{module.__name__}.{class_name} reads {trespass} off `self`; "
                    "those belong to gui_layout or to another component and must "
                    "arrive as named ports",
                )

    def test_the_two_mixins_are_gone(self) -> None:
        for module, gone in ((gui_scanner, "ScannerMixin"), (gui_run_control, "RunControlMixin")):
            self.assertFalse(
                hasattr(module, gone),
                f"{gone} is back; step 25 converted it into a component",
            )
        self.assertTrue(hasattr(gui_scanner, "Scanner"))
        self.assertTrue(hasattr(gui_run_control, "RunControl"))

    def test_the_abort_predicate_has_exactly_one_definition(self) -> None:
        """The hand-written copies of the cancellation condition are gone.

        `stop_event.is_set() or not scan_event.is_set()` was written out in
        four places before step 25 -- once as `_scan_abort_requested`, twice in
        `wait_for_game_window_focus` and once in the loop's `abort_condition`
        lambda. Four copies of one rule is how a fix lands in three of them.
        """
        import ast
        import inspect

        def code_only(module, class_name):
            """One class's source, with docstrings and comments removed.

            Scoped to the class rather than the module for two reasons. Both
            modules *describe* the predicate in prose, so a substring count
            over raw source finds the documentation as well as the code and
            reports three. And `build_run_control` legitimately names
            `toggle_scan_event` -- which contains `scan_event` as a substring
            -- because wiring the port is exactly the composition root's job.
            `ast.unparse` drops comments; the walk below drops docstrings.
            """
            tree = ast.parse(inspect.getsource(module))
            tree = next(
                node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == class_name
            )
            for node in ast.walk(tree):
                body = getattr(node, "body", None)
                if (
                    isinstance(body, list)
                    and body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    body.pop(0)
            return ast.unparse(tree)

        scanner_code = code_only(gui_scanner, "Scanner")
        run_control_code = code_only(gui_run_control, "RunControl")
        self.assertEqual(
            (scanner_code + run_control_code).count(
                "self.stop_event.is_set() or not self.scan_event.is_set()"
            ),
            1,
        )
        # And run control names neither event at all -- it asks the predicate.
        self.assertNotIn("scan_event", run_control_code)
        self.assertNotIn("stop_event", run_control_code)


if __name__ == "__main__":
    unittest.main()
