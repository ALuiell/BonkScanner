from __future__ import annotations

import time
import ctypes

from core.shortcut_state import MOUSE_KEYS

from infra.keyboard_runtime import keyboard_operation, keyboard_send_scope

from core.run_control import (
    DynamicFloat,
    DynamicString,
    RunControlError,
    RunControlProvider,
    SleepFunction,
)

__all__ = [
    "DynamicFloat",
    "DynamicString",
    "KeyboardRunControlProvider",
    "RunControlError",
    "RunControlProvider",
    "SleepFunction",
]


class KeyboardRunControlProvider:
    def __init__(
        self,
        keyboard_module: object | None,
        *,
        reset_hotkey: DynamicString,
        reset_hold_duration: DynamicFloat,
        sleep: SleepFunction = time.sleep,
    ) -> None:
        self.keyboard = keyboard_module
        self.reset_hotkey = reset_hotkey
        self.reset_hold_duration = reset_hold_duration
        self._sleep = sleep

    def restart_run(self) -> None:
        if self.keyboard is None:
            raise RunControlError("Keyboard restart control is unavailable; install the 'keyboard' dependency.")

        key = self.reset_hotkey() if callable(self.reset_hotkey) else self.reset_hotkey
        if not isinstance(key, str) or not key.strip():
            raise RunControlError("Assign a Reset shortcut in Settings to use keyboard restart.")
        # Validate the entire sequence before sending its first step.
        steps = []
        parse = getattr(self.keyboard, "parse_hotkey", None)
        for part in (key.split(",") if len(key) > 1 else [key]):
            chord = part.strip().lower()
            modifiers, _, trigger = chord.rpartition("+")
            mouse = trigger if trigger in MOUSE_KEYS else None
            keys = modifiers if mouse else chord
            if not chord:
                raise RunControlError("Incomplete Reset shortcut.")
            if keys and callable(parse):
                try:
                    parse(keys)
                except (ValueError, KeyError, TypeError, IndexError) as exc:
                    raise RunControlError(f"Invalid Reset shortcut. Check Settings. {exc}") from exc
            steps.append((keys, mouse))
        with keyboard_send_scope(self.keyboard):
            for index, (keys, mouse) in enumerate(steps):
                try:
                    if keys:
                        keyboard_operation(self.keyboard, "press", keys)
                    if mouse:
                        self._mouse_edge(mouse, True)
                    if index == len(steps) - 1:
                        self._sleep(self._reset_hold_duration())
                except BaseException as error:
                    try:
                        self._release(keys, mouse)
                    except Exception as release_error:
                        error.add_note(f"Reset release also failed: {release_error}")
                    raise
                else:
                    self._release(keys, mouse)

    def _release(self, keys, mouse):
        try:
            if mouse:
                self._mouse_edge(mouse, False)
        finally:
            if keys:
                keyboard_operation(self.keyboard, "release", keys)

    @staticmethod
    def _mouse_edge(button, down):
        # The caller has already checked the foreground MegaBonk window.
        if button == "mouse_middle":
            flag, data = (0x20 if down else 0x40), 0
        else:
            flag, data = (0x80 if down else 0x100), (1 if button == "mouse4" else 2)
        ctypes.windll.user32.mouse_event(flag, 0, 0, data, 0)

    def _reset_hold_duration(self) -> float:
        return float(
            self.reset_hold_duration() if callable(self.reset_hold_duration) else self.reset_hold_duration
        )
