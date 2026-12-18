"""Game window, process and hotkey ownership -- the run-control component.

Step 25 took `RunControlMixin` off `MegabonkApp`. What is left here is one
object that owns two things and borrows the rest through named ports: the
`RunControlProvider` that restarts a run, and the hotkey manager that binds the
three global hotkeys.

The one port worth reading twice is `abort_requested`. Cancellation is the
scanner's: `stop_event` and `scan_event` are its fields, and
`wait_for_game_window_focus` was the only place run control touched either. It
spelled the scanner's `_scan_abort_requested()` out by hand
(`stop_event.is_set() or not scan_event.is_set()`) in two of its own lines,
which is what made the two mixins look like one lifecycle split across two
files. They are not: `stop_event` had exactly one writer and `scan_event`'s
second writer was the pause hotkey, which is a scan-lifecycle operation and
went to the scanner with the rest. The focus wait asks a question; it does not
own the answer.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from concurrent.futures import Future
from ctypes import wintypes
from contextlib import contextmanager
from typing import Any, Callable

from app import config
from core.run_control import RunControlError
from infra import paths
from infra.hook_loader import (
    HookDllAccessError, HookLoadError, HookProcessNotFoundError, HookProcessNotReadyError,
    HookStaleDllError, NativeHookLoader,
)
from infra.hook_run_control import HookRunControlProvider
from infra.hotkeys import HotkeyBinding, ModifierAwareHotkeyManager
from infra.keyboard_run_control import KeyboardRunControlProvider
from infra import process
from infra.input_permissions import inspect_privileges, privilege_relation
from infra.key_state import WindowsKeyState
from infra.keyboard_runtime import keyboard_operation

try:
    import win32gui
    import win32process
except ImportError:
    win32gui = None
    win32process = None

try:
    import keyboard
except ImportError:
    keyboard = None


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


PLAYER_MOVEMENT_KEYS = ("w", "a", "s", "d", "space")
GAME_SETTING_HOTKEYS = (
    ("TOGGLE_SKIP_CHEST_ANIMATION_HOTKEY", "f11", "toggle_skip_chest_animation", "Skip Chest Animation"),
    ("TOGGLE_AUTO_SELECT_UPGRADES_HOTKEY", "f10", "toggle_auto_select_upgrades", "Auto Level-Up"),
    ("TOGGLE_PARTICLES_OPACITY_HOTKEY", "f7", "toggle_particles_opacity", "Particles Opacity"),
)


class RunControl:
    """Owns `run_control_provider` and `_hotkey_manager`; borrows the rest."""

    def __init__(
        self,
        *,
        log: Callable[..., None],
        schedule: Callable[[int, Callable[[], None]], None],
        client: Callable[[], Any],
        abort_requested: Callable[[], bool],
        toggle_scan: Callable[[float | None], None],
        player_movement: Callable[[], None],
        toggle_recording: Callable[[], None],
        toggle_overlay_edit: Callable[[], None] | None,
        has_native_restart_access: Callable[[], bool] = lambda: False,
        show_integration_error: Callable[[bool, str], None] | None = None,
    ) -> None:
        # Seven ports, and the three that are *not* here are the measurement.
        # Run control reached for `update_status_ui`, `is_ready_to_start` and
        # `scanner_thread` in exactly one method -- `toggle_scan_event` -- which
        # is scan lifecycle and went to the scanner. Once it did, run control
        # needed nothing else of the scanner's: it asks whether the scan was
        # cancelled and it asks for the client's PID. That is the whole of the
        # "mutual" coupling the two files appeared to have.
        self._log = log
        self._schedule = schedule
        self._client = client
        self._abort_requested = abort_requested
        self._toggle_scan = toggle_scan
        self._player_movement = player_movement
        self._toggle_recording = toggle_recording
        # Explicitly optional, and the reason is a live failure mode rather
        # than taste. The binding used to be added under
        # `hasattr(self, "hotkey_toggle_in_game_overlay_edit")`, which step 24
        # made permanently true by leaving a delegator on `MegabonkApp`. A
        # component with no such attribute would have made that `hasattr` go
        # quietly false: the app still starts, the suite still passes, and F9
        # simply stops working. It is the only one of the three bindings that
        # is conditional at all, so it is `None` or a callable here and the
        # trace counts the bindings.
        self._toggle_overlay_edit = toggle_overlay_edit
        self._has_native_restart_access = has_native_restart_access
        self._provider_lock = threading.RLock()
        self._native_hook_loader: NativeHookLoader | None = None
        self._native_hook_error: str | None = None
        self._show_integration_error = show_integration_error
        self._connected_game_pid: int | None = None
        self._connection_worker: threading.Thread | None = None
        self._connect_after = 0.0
        self._connect_delay = 1.0
        self._connection_target: int | None = None
        self._native_hook_stopped = False
        self._native_hook_disconnect_pending = False
        self._toggle_lock = threading.Lock()
        self._pending_toggles: set[str] = set()
        self._hotkey_generation = 0

        self.run_control_provider = None
        self._hotkey_manager = None
        self._game_setting_keys: tuple[str, ...] = ()
        self._restart_permission: tuple[int | None, str] = (None, "unknown")
        self._game_window_cache: tuple[int, str, int] | None = None
        self.player_movement_guard_available = not bool(
            getattr(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True)
        )

    def initialize_run_control(self):
        self.apply_run_control_mode()

    def on_supporter_access_changed(self, _state=None) -> None:
        self.apply_run_control_mode()

    def _game_setting_hotkeys_enabled(self) -> bool:
        return (
            os.name == "nt"
            and not self._native_hook_stopped
            and self._native_hook_error is None
            and bool(getattr(config, "NATIVE_HOOK_GAME_SETTING_HOTKEYS_ENABLED", False))
            and not config.profile_read_only_reason()
        )

    def game_setting_hotkeys(self) -> tuple[str, ...]:
        """Expose the shortcut hints without starting Game Integration."""
        if self._hotkey_manager is None or not self._game_setting_hotkeys_enabled():
            return ()
        return self._game_setting_keys

    def apply_run_control_mode(self, *, detach_hooks: bool = True) -> None:
        with self._provider_lock:
            if self._native_hook_stopped:
                return
            if self._native_hook_error is not None:
                self.enable_keyboard_run_control()
                return
            # Sharing the loader with free shortcuts does not grant background restart.
            use_native_restart = (
                os.name == "nt"
                and config.NATIVE_HOOK_ENABLED
                and self._has_native_restart_access()
            )
            use_native_hotkeys = self._game_setting_hotkeys_enabled()
            if use_native_restart or use_native_hotkeys:
                loader = self._ensure_native_hook_loader()
                if use_native_restart and loader is not None:
                    provider = self.run_control_provider
                    if not isinstance(provider, HookRunControlProvider) or provider.loader is not loader:
                        self.run_control_provider = HookRunControlProvider(
                            loader, expected_pid=self.attached_game_process_id
                        )
                        self._log("[*] Background restart selected.")
                    return
            elif detach_hooks or (self._native_hook_loader is not None and not self._has_native_restart_access()):
                try:
                    self._disconnect_native_hook()
                except (HookLoadError, OSError) as exc:
                    self._log(f"[WAIT] Could not disconnect Game Integration: {exc}", tag="warning")
            if isinstance(self.run_control_provider, HookRunControlProvider):
                self._log("[*] Background restart disabled. Keyboard restart selected.")
            self.enable_keyboard_run_control()

    def check_game_integration(self) -> None:
        """Called by the existing one-second timer, including before Start."""
        loader = self._native_hook_loader
        if loader is None or self._native_hook_stopped or self._native_hook_error is not None:
            return
        if self._connection_worker is not None and self._connection_worker.is_alive():
            return
        if self._connected_game_pid and self._process_id_matches_name(self._connected_game_pid, "Megabonk.exe"):
            return
        self._connection_worker = threading.Thread(
            target=self._connect_game_integration, args=(loader,), name="GameIntegration-connect", daemon=True,
        )
        self._connection_worker.start()

    def _connect_game_integration(self, loader: NativeHookLoader) -> None:
        pid = self.find_game_process_id("Megabonk.exe")
        with self._provider_lock:
            if (self._native_hook_loader is not loader or self._native_hook_disconnect_pending
                    or self._native_hook_stopped or self._native_hook_error is not None):
                return
            if not (self._game_setting_hotkeys_enabled() or self.is_hook_run_control_active()):
                return
            if self._connected_game_pid and self._connected_game_pid != pid:
                self._connected_game_pid = None
                self._log("[*] Game Integration disconnected.")
            if self._connection_target != pid:
                self._connection_target = pid
                self._connect_after = 0.0
                self._connect_delay = 1.0
            if not pid or pid == self._connected_game_pid or time.monotonic() < self._connect_after:
                return
            if self.attached_game_process_id() not in (None, pid):
                return
            try:
                result = loader.inject_once(expected_pid=pid)
            except HookProcessNotFoundError:
                return
            except HookProcessNotReadyError as exc:
                # Unity may spend much longer than ten seconds loading a scene.
                if self._connect_delay == 1.0:
                    self._log(f"[WAIT] Game Integration is waiting for MegaBonk. {exc}", tag="warning")
                self._connect_after = time.monotonic() + self._connect_delay
                self._connect_delay = min(30.0, self._connect_delay * 2)
            except (HookDllAccessError, OSError) as exc:
                self._disable_unavailable_integration(exc)
            except HookLoadError as exc:
                self._connect_after = float("inf")
                self._log(f"[WAIT] Game Integration could not connect. {exc}", tag="warning")
            else:
                if not self._native_hook_stopped:
                    self.report_game_integration_ready(result.pid)

    def report_game_integration_ready(self, pid: int | None) -> None:
        # Only a completed operation confirms a connection. A prepared
        # component on disk or an enabled preference does not.
        if pid and pid != self._connected_game_pid and self._native_hook_error is None:
            self._connected_game_pid = pid
            self._log("[+] Game Integration connected.", tag="success")

    def _disable_unavailable_integration(self, exc: Exception) -> None:
        # Keep the saved preferences. Do not retry a blocked component on
        # every key press, access refresh or search cycle in this session.
        with self._provider_lock:
            if self._native_hook_error is not None:
                return
            detail = str(exc)
            self._native_hook_error = detail
            self.enable_keyboard_run_control()
            self._log(f"[WAIT] Game Integration unavailable. Keyboard restart selected. {detail}", tag="warning")
            try:
                self._disconnect_native_hook()
            except (HookLoadError, OSError) as cleanup:
                self._log(f"[WAIT] Game Integration disconnect failed: {cleanup}", tag="warning")
            notify = self._show_integration_error
            if notify is not None:
                stale = isinstance(exc, HookStaleDllError)
                self._schedule(0, lambda: notify(stale, detail))

    def handle_integration_failure(self, exc: RunControlError) -> None:
        if isinstance(exc.__cause__, (HookDllAccessError, OSError)):
            self._disable_unavailable_integration(exc.__cause__)

    def _ensure_native_hook_loader(self) -> NativeHookLoader | None:
        if self._native_hook_error is not None:
            return None
        try:
            if self._native_hook_disconnect_pending:
                self._disconnect_native_hook()
            if self._native_hook_loader is not None:
                return self._native_hook_loader
            # Only the bundled helper for the supported game is eligible.
            loader = NativeHookLoader("Megabonk.exe", base_path=paths.source_path())
            if not loader.dll_path.is_file():
                raise HookDllAccessError(f"Game Integration is missing from {loader.dll_path}.")
        except (HookLoadError, OSError) as exc:
            self._disable_unavailable_integration(exc)
            return None
        self._native_hook_loader = loader
        self._connection_target = None
        # Shutdown may have started during construction. The loader has
        # not touched the game yet, so it is safe to discard it here.
        if self._native_hook_stopped:
            self._native_hook_loader = None
            return None
        return loader

    def _disconnect_native_hook(self) -> None:
        loader = self._native_hook_loader
        if loader is None:
            return
        # uninitialize closes the loader to new requests even on failure.
        # Retain it only for cleanup until detach or process exit is confirmed.
        self._native_hook_disconnect_pending = True
        try:
            loader.uninitialize()
        except HookProcessNotFoundError:
            pass
        self._native_hook_loader = None
        self._native_hook_disconnect_pending = False
        if self._connected_game_pid is not None:
            self._connected_game_pid = None
            self._log("[*] Game Integration disconnected.")

    def stop_native_hook(self) -> None:
        self._native_hook_stopped = True
        with self._provider_lock:
            self._disconnect_native_hook()

    def begin_native_hook_shutdown(self) -> Future[None] | None:
        # Close admission before waiting for either an in-flight command or
        # the game itself. AppRuntime bounds both waits with the same deadline.
        self._native_hook_stopped = True
        if self._native_hook_loader is None:
            return None

        result = Future()

        def disconnect() -> None:
            try:
                self.stop_native_hook()
            except Exception as exc:
                result.set_exception(exc)
            else:
                result.set_result(None)

        threading.Thread(target=disconnect, name="BonkHook-shutdown", daemon=True).start()
        return result

    @contextmanager
    def locked_run_control_provider(self):
        with self._provider_lock:
            provider = self.run_control_provider
            if isinstance(provider, HookRunControlProvider):
                if self._native_hook_stopped:
                    yield None
                    return
                if not self._has_native_restart_access():
                    # Cached entitlement can expire without a state callback.
                    self.apply_run_control_mode()
                    provider = self.run_control_provider
            yield provider

    def enable_keyboard_run_control(self):
        if isinstance(self.run_control_provider, KeyboardRunControlProvider):
            return
        self.run_control_provider = KeyboardRunControlProvider(
            keyboard,
            reset_hotkey=lambda: config.RESET_HOTKEY,
            reset_hold_duration=lambda: config.RESET_HOLD_DURATION,
        )

    def check_admin_rights(self):
        """Startup alone proves nothing; permissions are checked when Start connects."""

    def reset_restart_permission_check(self) -> None:
        self._restart_permission = (None, "unknown")

    def check_restart_permissions(self, target_pid: int | None = None) -> bool:
        """Check once per monitor connection, never per F6 or per restart."""
        if os.name != "nt":
            return True
        if target_pid is None:
            target_pid = self.get_game_process_id()
        if target_pid is None:
            return True  # Defer until the game exists, not a successful check.
        if self._restart_permission[0] == target_pid:
            return self._restart_permission[1] != "mismatch"
        relation = privilege_relation(inspect_privileges(os.getpid()), inspect_privileges(target_pid))
        self._restart_permission = (target_pid, relation)
        if relation == "mismatch":
            self._log(
                "[SAFETY] Auto-reroll was not started: Megabonk is running with higher "
                "privileges than BonkScanner. Restart BonkScanner as administrator, "
                "or restart the game without administrator privileges.", tag="warning")
            return False
        # Unknown preserves the previous behavior without blaming permissions.
        return True

    def _key_state_foreground_accessible(self, pid: int) -> bool:
        if pid == os.getpid():
            return True
        # Reuse the connection's check. Other foreground apps remain unknown;
        # key repair does not poll their tokens or infer access from zeroes.
        return (self._restart_permission == (pid, "no_mismatch")
                and self.attached_game_process_id() == pid)

    def setup_hotkeys(self):
        self._game_setting_keys = ()
        self._hotkey_generation += 1
        generation = self._hotkey_generation
        guard_enabled = bool(
            getattr(config, "STOP_SCANNING_ON_PLAYER_MOVEMENT", True)
        )
        if not keyboard:
            self.player_movement_guard_available = not guard_enabled
            return
        try:
            previous_manager = getattr(self, "_hotkey_manager", None)
            if previous_manager is not None:
                previous_manager.stop()
                self._hotkey_manager = None
            state_options = {}
            if os.name == "nt" and hasattr(keyboard, "_listener"):
                state_options["state_reader"] = WindowsKeyState(
                    keyboard, self._key_state_foreground_accessible)
            manager = ModifierAwareHotkeyManager(
                keyboard,
                allowed_game_keys=getattr(config, "HOTKEY_GAME_KEY_WHITELIST", ()),
                is_game_window_active=lambda: self.is_game_window_active(config.PROCESS_NAME),
                **state_options,
            )
            bindings = [
                HotkeyBinding(
                    getattr(config, "HOTKEY", ""),
                    self.hotkey_toggle_scanning,
                    # The keyboard package can repeat a sequence's last key-down.
                    fallback_trigger_on_release=config.user_config.get("FORCE_RESET_ON_DOUBLE_TAP") is True,
                ),
                HotkeyBinding(getattr(config, "PLAYER_STATS_RECORD_HOTKEY", ""), self.hotkey_toggle_player_stats_recording),
            ]
            if self._toggle_overlay_edit is not None:
                bindings.append(HotkeyBinding(
                    getattr(config, "IN_GAME_OVERLAY_EDIT_HOTKEY", "f9"),
                    self.hotkey_toggle_in_game_overlay_edit
                ))
            game_keys = []
            if self._game_setting_hotkeys_enabled():
                for setting, default, action, label in GAME_SETTING_HOTKEYS:
                    key = getattr(config, setting, default)
                    game_keys.append(key.strip() if isinstance(key, str) else "")
                    bindings.append(HotkeyBinding(
                        key,
                        lambda action=action, label=label: self._start_game_setting_toggle(action, label, generation),
                    ))
            if guard_enabled:
                bindings.extend(
                    HotkeyBinding(
                        key,
                        self.hotkey_player_movement,
                        require_game_window=True,
                    )
                    for key in PLAYER_MOVEMENT_KEYS
                )
            manager.start(tuple(bindings))
            self._hotkey_manager = manager
            errors = getattr(manager, "errors", ())
            failed = {key for key, _ in errors}
            self._game_setting_keys = tuple(key if key and key not in failed else "" for key in game_keys)
            fields = [
                ("Scan", getattr(config, "HOTKEY", "")),
                ("Record", getattr(config, "PLAYER_STATS_RECORD_HOTKEY", "")),
            ]
            if self._toggle_overlay_edit is not None:
                fields.append(("Overlay layout", getattr(config, "IN_GAME_OVERLAY_EDIT_HOTKEY", "f9")))
            fields.extend((label, key) for (_, _, _, label), key in zip(GAME_SETTING_HOTKEYS, game_keys))
            for hotkey, error in errors:
                names = [name for name, value in fields if str(value) == str(hotkey)]
                if guard_enabled and hotkey in PLAYER_MOVEMENT_KEYS:
                    names.append("Player movement guard")
                label = ", ".join(names) or "Unknown"
                self._log(f"[WAIT] Could not register {label} shortcut {hotkey!r}: {error}", tag="warning")
            self.player_movement_guard_available = not guard_enabled or not any(
                hotkey in PLAYER_MOVEMENT_KEYS for hotkey, _ in errors
            )
            if any(self._game_setting_keys):
                self._log("[*] Game setting hotkeys enabled for the active MegaBonk window.")
        except Exception as exc:
            self.player_movement_guard_available = not guard_enabled
            self._log(f"[WAIT] Could not register hotkeys: {exc}", tag="warning")

    # The other half of `setup_hotkeys`. It stood inline at the end of
    # `ScannerMixin.on_closing`, which made `_hotkey_manager` a name written by
    # two mixins -- one of the two `PRE_EXISTING_COLLISIONS` entries, and one
    # the scanner had no reason to own beyond running the shutdown sequence.
    #
    # Paying it here rather than letting step 25b's move retire the register
    # entry is the whole point of the register: moving `on_closing` onto
    # `MegabonkApp` takes the second writer out of the *scan*, so the staleness
    # test would have deleted the entry while two writers were still writing the
    # same attribute on the same object. That is a debt recorded as paid because
    # a class left a list, which is what caught step 22b.
    def stop_hotkeys(self):
        self._hotkey_generation += 1
        manager = getattr(self, "_hotkey_manager", None)
        if manager is None:
            return
        try:
            manager.stop()
        except Exception:
            pass
        self._hotkey_manager = None

    def _focused_settings_game(self) -> int | None:
        # The general keyboard restart fallback can assume focus on platforms
        # without window APIs. Game setting shortcuts must always fail closed.
        try:
            pid = self.foreground_game_process_id("Megabonk.exe")
            attached = self.attached_game_process_id()
        except Exception:
            return None
        return pid if pid and attached in (None, pid) else None

    def _start_game_setting_toggle(self, action: str, label: str, generation: int) -> None:
        if generation != self._hotkey_generation or not self._game_setting_hotkeys_enabled():
            return
        pid = self._focused_settings_game()
        if pid is None:
            return
        with self._toggle_lock:
            if action in self._pending_toggles:
                return
            self._pending_toggles.add(action)
        worker = threading.Thread(
            target=self._toggle_game_setting,
            args=(action, label, generation, pid),
            name=f"BonkHook-{action}",
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError as exc:
            with self._toggle_lock:
                self._pending_toggles.discard(action)
            self._log(f"[WAIT] Could not start the {label} hotkey: {exc}", tag="warning")

    def _toggle_game_setting(self, action: str, label: str, generation: int, pid: int) -> None:
        try:
            with self._provider_lock:
                if generation != self._hotkey_generation or not self._game_setting_hotkeys_enabled():
                    return
                loader = self._ensure_native_hook_loader()
                if loader is None or self._focused_settings_game() != pid:
                    return
                try:
                    enabled = getattr(loader, action)()
                except (HookDllAccessError, OSError) as exc:
                    # Disable the session before another queued key can run.
                    self._disable_unavailable_integration(exc)
                    return
                self.report_game_integration_ready(pid)
            self._log(f"[+] {label}: {'ON' if enabled else 'OFF'}", tag="success")
        except HookLoadError as exc:
            self._log(f"[WAIT] Could not toggle {label}: {exc}", tag="warning")
        finally:
            with self._toggle_lock:
                self._pending_toggles.discard(action)

    def hotkey_toggle_scanning(self):
        pressed_at = time.monotonic()
        if (
            config.user_config.get("FORCE_RESET_ON_DOUBLE_TAP") is not True
            or not self.is_game_window_active(config.PROCESS_NAME.strip())
        ):
            pressed_at = None
        self._schedule(0, lambda: self._toggle_scan(pressed_at))

    def hotkey_player_movement(self):
        # This callback runs on the keyboard hook thread. The scanner's handler
        # only mutates thread-safe events under its restart lock; GUI work is
        # scheduled separately by that handler.
        self._player_movement()

    def is_player_movement_pressed(self) -> bool:
        manager = self._hotkey_manager
        if manager is None:
            return False
        try:
            return bool(manager.any_key_pressed(PLAYER_MOVEMENT_KEYS))
        except Exception:
            return False

    def hotkey_toggle_player_stats_recording(self):
        self._schedule(0, self._toggle_recording)

    def hotkey_toggle_in_game_overlay_edit(self):
        if self._toggle_overlay_edit is not None:
            # The keyboard package invokes bindings on its hook thread. The
            # overlay edit handler creates/shows Qt widgets, so it must cross
            # the same GUI-thread scheduler as the scan and recording hotkeys.
            self._schedule(0, self._toggle_overlay_edit)

    # `toggle_scan_event` was here. It is `Scanner.toggle_scan_event` now: it
    # writes `is_running` and `scan_event` and reads `scanner_thread` and
    # `is_ready_to_start`, i.e. four pieces of scan lifecycle and nothing that
    # belongs to run control. It is also the second of `scan_event`'s two
    # writers, so moving it is what leaves the scanner as the only one.
    # `is_running` was the last `PRE_EXISTING_COLLISIONS` entry and this is how
    # it was paid.

    def get_game_process_id(self) -> int | None:
        process_id = self.attached_game_process_id()
        if (
            process_id is not None
            and self._process_id_matches_name(process_id, config.PROCESS_NAME)
        ):
            return process_id
        return self.find_game_process_id(config.PROCESS_NAME)

    def attached_game_process_id(self) -> int | None:
        client = self._client()
        if client is None:
            return None
        memory = getattr(client, "memory", None)
        pymem_client = getattr(memory, "_pm", None)
        process_id = getattr(pymem_client, "process_id", None)
        try:
            return int(process_id) if process_id else None
        except (TypeError, ValueError):
            return None

    def is_keyboard_run_control_active(self) -> bool:
        return isinstance(self.run_control_provider, KeyboardRunControlProvider)

    def foreground_game_process_id(self, process_name: str) -> int | None:
        if win32gui is None or win32process is None:
            return None
        foreground_window = win32gui.GetForegroundWindow()
        if not foreground_window:
            return None
        try:
            # During minimization Windows can still return the old foreground
            # handle even though the game has already left the screen.
            if hasattr(win32gui, "IsIconic") and win32gui.IsIconic(foreground_window):
                return None
            _, foreground_process_id = win32process.GetWindowThreadProcessId(foreground_window)
        except Exception:
            return None
        try:
            foreground_process_id = int(foreground_process_id)
        except (TypeError, ValueError):
            return None
        if foreground_process_id <= 0:
            return None

        if (
            foreground_process_id != self.attached_game_process_id()
            and not self._process_id_matches_name(foreground_process_id, process_name)
        ):
            return None
        if self.find_game_window_by_pid(foreground_process_id, process_name=process_name) is None:
            return None
        return foreground_process_id

    def is_game_window_active(self, process_name: str) -> bool:
        if win32gui is None or win32process is None:
            return True
        return self.foreground_game_process_id(process_name) is not None

    def is_hook_run_control_active(self) -> bool:
        return (
            not self._native_hook_stopped
            and isinstance(self.run_control_provider, HookRunControlProvider)
            and self._has_native_restart_access()
        )

    def restart_focus_ready(self, process_name: str) -> bool:
        return self.is_hook_run_control_active() or self.is_game_window_active(process_name)

    def wait_for_restart_focus(self, process_name: str) -> bool:
        if self.is_hook_run_control_active():
            return not self._abort_requested()
        return self.wait_for_game_window_focus(process_name)

    def wait_for_game_window_focus(self, process_name: str) -> bool:
        if self.is_game_window_active(process_name):
            return True
        self._log("[WAIT] Game window is not active. Auto-reroll paused...", tag="warning")
        while not self._abort_requested() and not self.restart_focus_ready(process_name):
            time.sleep(0.3)
        if self._abort_requested():
            return False
        if not self.is_hook_run_control_active():
            self._log("[+] Game window active again. Auto-reroll resumed.", tag="success")
        return True

    def bring_game_window_to_front(self, process_name: str) -> bool:
        if win32gui is None or win32process is None:
            self._log("[WAIT] Cannot bring game window to front: pywin32 is unavailable.", tag="warning")
            return False
        window = self.find_game_window(process_name)
        if not window:
            self._log("[WAIT] Cannot bring game window to front: game window was not found.", tag="warning")
            return False
        try:
            self.show_game_window(window)
            win32gui.SetForegroundWindow(window)
            return True
        except Exception as direct_exc:
            try:
                self.try_attach_foreground_window(window)
                return True
            except Exception as fallback_exc:
                self._log(
                    f"[WAIT] Cannot bring game window to front: {direct_exc}; ALT attach fallback failed: {fallback_exc}",
                    tag="warning",
                )
                return False

    @staticmethod
    def show_game_window(window: int) -> None:
        if hasattr(win32gui, "IsIconic") and win32gui.IsIconic(window):
            win32gui.ShowWindow(window, 9)
        elif hasattr(win32gui, "ShowWindow"):
            win32gui.ShowWindow(window, 5)

    def try_attach_foreground_window(self, window: int) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        current_thread = int(kernel32.GetCurrentThreadId())
        target_thread, _ = win32process.GetWindowThreadProcessId(window)
        foreground_window = win32gui.GetForegroundWindow()
        foreground_thread = None
        if foreground_window:
            foreground_thread, _ = win32process.GetWindowThreadProcessId(foreground_window)

        attached_threads = []
        seen_threads = set()
        for thread_id in (target_thread, foreground_thread):
            thread_id = int(thread_id) if thread_id else 0
            if not thread_id or thread_id == current_thread or thread_id in seen_threads:
                continue
            seen_threads.add(thread_id)
            if user32.AttachThreadInput(current_thread, thread_id, True):
                attached_threads.append(thread_id)

        try:
            self.send_alt_keypress(user32)
            if hasattr(win32gui, "BringWindowToTop"):
                win32gui.BringWindowToTop(window)
            win32gui.SetForegroundWindow(window)
        finally:
            for thread_id in attached_threads:
                user32.AttachThreadInput(current_thread, thread_id, False)

    @staticmethod
    def send_alt_keypress(user32) -> None:
        vk_menu = 0x12
        keyeventf_keyup = 0x0002
        user32.keybd_event(vk_menu, 0, 0, 0)
        user32.keybd_event(vk_menu, 0, keyeventf_keyup, 0)




    @staticmethod
    def _process_image_name(process_id: int) -> str | None:
        if os.name != "nt":
            return None
        try:
            process_id = int(process_id)
        except (TypeError, ValueError):
            return None
        if process_id <= 0:
            return None

        kernel32 = getattr(ctypes, "windll", None)
        kernel32 = getattr(kernel32, "kernel32", None)
        if kernel32 is None:
            return None

        open_process = getattr(kernel32, "OpenProcess", None)
        query_full_process_image_name = getattr(kernel32, "QueryFullProcessImageNameW", None)
        close_handle = getattr(kernel32, "CloseHandle", None)
        if open_process is None or query_full_process_image_name is None or close_handle is None:
            return None

        process_handle = open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
        if not process_handle:
            return None

        try:
            buffer_size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(buffer_size.value)
            if not query_full_process_image_name(process_handle, 0, buffer, ctypes.byref(buffer_size)):
                return None
            return os.path.basename(buffer.value).strip().lower() or None
        except Exception:
            return None
        finally:
            try:
                close_handle(process_handle)
            except Exception:
                pass

    def _process_id_matches_name(self, process_id: int, process_name: str) -> bool:
        normalized_process_name = process.normalize_process_name(process_name)
        if not normalized_process_name:
            return False
        image_name = self._process_image_name(process_id)
        return bool(image_name and image_name == normalized_process_name)




    def find_game_process_id(self, process_name: str) -> int | None:
        window = self.find_game_window(process_name)
        if not window:
            return None
        return process.window_process_id(window)

    def find_game_window(self, process_name: str) -> int | None:
        attached_process_id = self.attached_game_process_id()
        if attached_process_id is not None:
            found_window = self.find_game_window_by_pid(attached_process_id, process_name=process_name)
            if found_window is not None:
                return found_window
        return self.find_game_window_by_name(process_name)

    def find_game_window_by_name(self, process_name: str) -> int | None:
        if win32gui is None or win32process is None:
            return None
        normalized_process_name = process.normalize_process_name(process_name)
        if not normalized_process_name:
            return None

        strict_candidates: list[tuple[tuple[int, int, int], int]] = []
        relaxed_candidates: list[tuple[tuple[int, int, int], int]] = []

        def enum_callback(window, _extra):
            if not process.is_visible_window(window):
                return
            window_process_id = process.window_process_id(window)
            if window_process_id is None or not self._process_id_matches_name(window_process_id, normalized_process_name):
                return
            score = process.window_selection_score(window, process_name=normalized_process_name)
            if score is None:
                return
            relaxed_candidates.append((score, window))
            if process.is_strict_window_candidate(window):
                strict_candidates.append((score, window))

        try:
            win32gui.EnumWindows(enum_callback, None)
        except Exception as exc:
            self._log(f"[WAIT] Could not check the game window yet. Details: {exc}", tag="warning")
        candidates = strict_candidates or relaxed_candidates
        if not candidates:
            return None
        return max(candidates, key=lambda entry: entry[0])[1]

    def find_game_window_by_pid(self, process_id: int, *, process_name: str | None = None) -> int | None:
        if win32gui is None or win32process is None:
            return None
        normalized_name = process.normalize_process_name(process_name or "")
        cached = self._game_window_cache
        if cached is not None and cached[:2] == (process_id, normalized_name):
            window = cached[2]
            if (
                process.window_process_id(window) == process_id
                and process.is_visible_window(window)
                and process.is_strict_window_candidate(window)
            ):
                return window

        strict_candidates: list[tuple[tuple[int, int, int], int]] = []
        relaxed_candidates: list[tuple[tuple[int, int, int], int]] = []

        def enum_callback(window, _extra):
            if not process.is_visible_window(window):
                return
            window_process_id = process.window_process_id(window)
            if window_process_id != process_id:
                return
            score = process.window_selection_score(window, process_name=normalized_name)
            if score is None:
                return
            relaxed_candidates.append((score, window))
            if process.is_strict_window_candidate(window):
                strict_candidates.append((score, window))

        try:
            win32gui.EnumWindows(enum_callback, None)
        except Exception as exc:
            self._log(f"[WAIT] Could not check the game window yet. Details: {exc}", tag="warning")
        if strict_candidates:
            window = max(strict_candidates, key=lambda entry: entry[0])[1]
            self._game_window_cache = (process_id, normalized_name, window)
            return window
        # A temporary or owned window can precede the main game window.
        if relaxed_candidates:
            return max(relaxed_candidates, key=lambda entry: entry[0])[1]
        return None

    def handle_confirmed_target_window(self, process_name: str) -> bool:
        with self.locked_run_control_provider() as provider:
            if isinstance(provider, HookRunControlProvider):
                try:
                    provider.pause_game()
                except RunControlError as exc:
                    self.handle_integration_failure(exc)
                    self._log(f"[WAIT] Target map found, but the game could not be paused: {exc}", tag="warning")
                else:
                    self.report_game_integration_ready(self.attached_game_process_id())
                    self._log("[+] Target map paused through Game Integration.", tag="success")
                # The match still ends the search if the main thread could not pause.
                return True
        if keyboard:
            if (
                not self.wait_for_game_window_focus(process_name)
                or not self.is_game_window_active(process_name)
            ):
                return False
            keyboard_operation(keyboard, "press_and_release", "esc")

        return True


def build_run_control(app: Any) -> RunControl:
    """Wire run control to its measured owners without giving it the app.

    Every port is a late-bound lambda, so this can be called before the scanner
    exists -- which it is, because the scanner takes the object this returns.
    The two components are mutually referential by nature (one asks whether the
    scan was cancelled, the other asks where the game window is); a lambda is
    what keeps that from becoming a construction order puzzle, and it is the
    same rule steps 20-24's composition roots follow.
    """
    return RunControl(
        log=lambda message, tag=None: app.log(message, tag=tag),
        schedule=lambda delay_ms, callback: app.after(delay_ms, callback),
        client=lambda: app.client,
        abort_requested=lambda: app._scanner._scan_abort_requested(),
        toggle_scan=lambda pressed_at: app._scanner.toggle_scan_event(pressed_at),
        player_movement=lambda: app._scanner.handle_player_movement(),
        toggle_recording=lambda: app.runtime.vod_capture.toggle_recording(),
        # Present, so F9 is registered. `hotkey_toggle_in_game_overlay_edit` is
        # `MegabonkApp`'s step-24 delegator into the in-game overlay component;
        # naming it here is what makes the binding's condition a wiring
        # decision at the composition root instead of a `hasattr` that nothing
        # would report on if it went false.
        toggle_overlay_edit=lambda: app.hotkey_toggle_in_game_overlay_edit(),
        show_integration_error=lambda stale, detail: app.show_game_integration_error(stale, detail),
        has_native_restart_access=lambda: (
            not config.profile_read_only_reason() and app.has_premium_feature("native_hook")
        ),
    )
