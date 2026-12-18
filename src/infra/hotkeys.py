from __future__ import annotations

import itertools
import logging
import ctypes
import os
from types import SimpleNamespace
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from infra.windows_keyboard import install_windows_keyboard_runtime
from core.shortcut_state import capture_active, capture_revision

_MOUSE_KEYS = {"mouse4": -5, "mouse5": -6, "mouse_middle": -4}


def parse_steps(keyboard, shortcut):
    """Map keyboard and optional mouse triggers to the same step format."""
    value = shortcut.lower().strip()
    if not any(name in value for name in _MOUSE_KEYS):
        steps = keyboard.parse_hotkey(value)
    else:
        steps = []
        for part in value.split(","):
            modifiers, _, key = part.strip().rpartition("+")
            if key in _MOUSE_KEYS:
                prefix = keyboard.parse_hotkey(modifiers)[0] if modifiers else ()
                steps.append((*prefix, (_MOUSE_KEYS[key],)))
            else:
                steps.append(keyboard.parse_hotkey(part.strip())[0])
    if not steps or any(not step or any(not codes for codes in step) for step in steps):
        raise ValueError("Incomplete shortcut")
    return tuple(steps)


@dataclass(frozen=True)
class HotkeyBinding:
    hotkey: str
    callback: Callable[[], None]
    require_game_window: bool = False
    fallback_trigger_on_release: bool = False


@dataclass(frozen=True)
class _HotkeyVariant:
    required_scan_codes: frozenset[int]
    trigger_scan_code: int


@dataclass(frozen=True)
class _ParsedBinding:
    callback: Callable[[], None]
    variants: tuple[_HotkeyVariant, ...]
    require_game_window: bool


@dataclass
class _Sequence:
    steps: tuple[_ParsedBinding, ...]
    on_release: bool
    position: int = 0
    deadline: float = 0
    release_code: int | None = None
    needs_focus: bool = False


class ModifierAwareHotkeyManager:
    """Global hotkeys that tolerate configured game keys while the game is active."""

    def __init__(
        self,
        keyboard_module: object,
        *,
        allowed_game_keys: Iterable[str],
        is_game_window_active: Callable[[], bool],
        state_reader: Callable[[Iterable[int]], dict[int, bool | None]] | None = None,
    ) -> None:
        self.keyboard = keyboard_module
        self._state_reader = state_reader
        self._key_revision: dict[int, object] = {}
        self._release_seen: dict[int, float] = {}
        self._repaired_before: dict[int, float] = {}
        self._reconcile_stop = threading.Event()
        self._reconcile_thread: threading.Thread | None = None
        self.is_game_window_active = is_game_window_active
        self.allowed_game_scan_codes = self._scan_codes_for_names(allowed_game_keys)
        self._bindings: tuple[_ParsedBinding, ...] = ()
        self._pressed_scan_codes: set[int] = set()
        self._hook_remover: Callable[[], None] | None = None
        self._sequences: list[_Sequence] = []
        self._capture_revision = capture_revision()
        self._lock = threading.RLock()
        self._keyboard_runtime = None
        self.errors: list[tuple[str, Exception]] = []
        self._mouse_stop = threading.Event()
        self._mouse_thread: threading.Thread | None = None
        self._generation = 0

    def start(self, bindings: Iterable[HotkeyBinding]) -> None:
        self.stop()
        self.errors = []
        self._keyboard_runtime = install_windows_keyboard_runtime(self.keyboard)
        parsed_bindings: list[_ParsedBinding] = []
        sequences = []
        mouse_codes = set()
        for binding in bindings:
            if not isinstance(binding.hotkey, str) or not binding.hotkey.strip():
                continue
            try:
                steps = parse_steps(self.keyboard, binding.hotkey)
                parsed = tuple(self._parse_single_step_binding(
                    step, binding.callback, require_game_window=binding.require_game_window
                ) for step in steps)
                if len(parsed) > 1:
                    sequences.append(_Sequence(parsed, binding.fallback_trigger_on_release))
                else:
                    parsed_bindings.append(parsed[0])
                mouse_codes.update(code for step in steps for code in step[-1]
                                   if code in _MOUSE_KEYS.values())
            except Exception as exc:
                self.errors.append((binding.hotkey, exc))

        with self._lock:
            self._bindings = tuple(parsed_bindings)
            self._sequences = sequences
            self._pressed_scan_codes.clear()

        try:
            if parsed_bindings or sequences:
                generation = self._generation
                def dispatch(event):
                    if self._generation == generation:
                        self._on_keyboard_event(event)
                self._hook_remover = self.keyboard.hook(dispatch)
            if os.name == "nt" and mouse_codes:
                self._mouse_stop = threading.Event()
                self._mouse_thread = threading.Thread(
                    target=self._poll_mouse, args=(self._mouse_stop, mouse_codes),
                    name="BonkScannerMouseShortcuts", daemon=True)
                try:
                    self._mouse_thread.start()
                except RuntimeError as exc:
                    self._mouse_thread = None
                    self.errors.extend((key, exc) for key, code in _MOUSE_KEYS.items()
                                       if code in mouse_codes)
            if (parsed_bindings or sequences) and (
                    self._state_reader is not None or self._keyboard_runtime is not None):
                self._reconcile_stop = threading.Event()
                self._reconcile_thread = threading.Thread(
                    target=self._reconcile_loop, args=(self._reconcile_stop,),
                    name="BonkScannerKeyReleaseRepair", daemon=True,
                )
                self._reconcile_thread.start()
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        self._generation += 1
        self._mouse_stop.set()
        mouse_thread, self._mouse_thread = self._mouse_thread, None
        self._reconcile_stop.set()
        repair_thread, self._reconcile_thread = self._reconcile_thread, None
        removers: list[Callable[[], None]] = []
        with self._lock:
            if self._hook_remover is not None:
                removers.append(self._hook_remover)
                self._hook_remover = None
            self._sequences.clear()
            self._bindings = ()
            self._pressed_scan_codes.clear()
            self._key_revision.clear()
            self._release_seen.clear()
            self._repaired_before.clear()

        first_error: Exception | None = None
        for remover in removers:
            try:
                remover()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        if (repair_thread is not None and repair_thread.ident is not None
                and repair_thread is not threading.current_thread()):
            repair_thread.join(timeout=0.5)
        if mouse_thread is not None and mouse_thread.ident is not None and mouse_thread is not threading.current_thread():
            mouse_thread.join(timeout=0.5)
        if first_error is not None:
            raise first_error

    def _poll_mouse(self, stop: threading.Event, codes: set[int]) -> None:
        previous: set[int] = set()
        revision = None
        while not stop.wait(0.01):
            current = capture_revision()
            silent = current != revision or capture_active()
            revision = current
            for code in codes:
                vk = -code
                down = bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
                if down != (code in previous):
                    if down:
                        previous.add(code)
                    else:
                        previous.discard(code)
                    # A held button during startup or capture needs a new edge.
                    if not silent and revision == capture_revision():
                        self._on_keyboard_event(SimpleNamespace(
                            scan_code=code, event_type='down' if down else 'up', time=time.time()))

    def reset_pressed_keys(self) -> None:
        with self._lock:
            self._pressed_scan_codes.clear()
            self._key_revision.clear()
            self._release_seen.clear()
            self._repaired_before.clear()

    def _reconcile_loop(self, stop: threading.Event) -> None:
        while not stop.wait(0.25):
            if self._keyboard_runtime is not None:
                self._keyboard_runtime.recover()
            self.reconcile_pressed_keys()

    def reconcile_pressed_keys(self) -> int:
        """Clear only twice-confirmed releases; never invoke a binding callback."""
        if self._state_reader is None:
            return 0
        with self._lock:
            baseline = {code: revision for code, revision in self._key_revision.items() if code not in _MOUSE_KEYS.values()}
        if not baseline:
            return 0
        sampled_at = time.time()
        try:
            states = self._state_reader(baseline)
        except Exception:
            states = {}  # Unknown breaks a sequence of release confirmations.
        now = time.monotonic()
        repaired = 0
        with self._lock:
            for code, revision in baseline.items():
                # A new DOWN (including repeat), UP, reset or rebind invalidates
                # an older sample. These are key revisions, not scan commands.
                if self._key_revision.get(code) is not revision:
                    continue
                if states.get(code) is not False:
                    self._release_seen.pop(code, None)
                    continue
                since = self._release_seen.setdefault(code, now)
                if now - since < 0.2:
                    continue
                self._pressed_scan_codes.discard(code)
                self._key_revision.pop(code, None)
                self._release_seen.pop(code, None)
                self._repaired_before[code] = sampled_at
                repaired += 1
        return repaired

    def any_key_pressed(self, key_names: Iterable[str]) -> bool:
        scan_codes = self._scan_codes_for_names(key_names)
        with self._lock:
            return bool(self._pressed_scan_codes.intersection(scan_codes))

    def _scan_codes_for_names(self, key_names: Iterable[str]) -> frozenset[int]:
        scan_codes: set[int] = set()
        for key_name in key_names:
            normalized_name = str(key_name).strip()
            if normalized_name:
                try:
                    scan_codes.update(self.keyboard.key_to_scan_codes(normalized_name))
                except (KeyError, ValueError, TypeError):
                    continue
        return frozenset(scan_codes)

    @staticmethod
    def _parse_single_step_binding(
        step: tuple[tuple[int, ...], ...],
        callback: Callable[[], None],
        *,
        require_game_window: bool = False,
    ) -> _ParsedBinding:
        if not step:
            raise ValueError("Hotkey must contain at least one key.")

        variants = {
            _HotkeyVariant(frozenset(combination), combination[-1])
            for combination in itertools.product(*step)
        }
        return _ParsedBinding(
            callback=callback,
            variants=tuple(variants),
            require_game_window=bool(require_game_window),
        )

    def _advance_sequences(self, code, pressed, released):
        """Consume physical edges once, including mixed mouse/keyboard sequences."""
        now = time.monotonic()
        for sequence in self._sequences:
            if released:
                if code == sequence.release_code:
                    sequence.release_code = None
                    yield sequence.steps[-1].callback, sequence.needs_focus
                continue
            if now > sequence.deadline:
                sequence.position = 0
            step = sequence.steps[sequence.position]
            match = next((v for v in step.variants if v.trigger_scan_code == code
                          and v.required_scan_codes <= pressed
                          and pressed - v.required_scan_codes <= self.allowed_game_scan_codes), None)
            if match is None:
                # A modifier may be the beginning of the expected combination.
                if not any(pressed - self.allowed_game_scan_codes <= v.required_scan_codes
                           for v in step.variants):
                    sequence.position = 0
                continue
            if not sequence.position:
                sequence.needs_focus = step.require_game_window
            sequence.needs_focus |= bool(pressed - match.required_scan_codes)
            sequence.position += 1
            sequence.deadline = now + 1.0
            if sequence.position == len(sequence.steps):
                sequence.position = 0
                if sequence.on_release:
                    sequence.release_code = code
                else:
                    yield step.callback, sequence.needs_focus

    def _on_keyboard_event(self, event: object) -> None:
        scan_code = int(event.scan_code)
        event_type = str(event.event_type)
        event_time = getattr(event, "time", None)
        candidates = []
        with self._lock:
            generation = self._generation
            revision = capture_revision()
            if revision != self._capture_revision:
                self._capture_revision = revision
                self.reset_pressed_keys()
                for sequence in self._sequences:
                    sequence.position = 0
                    sequence.release_code = None
            if capture_active(event_time):
                return
            cutoff = self._repaired_before.get(scan_code)
            latest_repair = max(self._repaired_before.values(), default=0.0)
            if (cutoff is not None and event_time is not None
                    and event_time < cutoff <= time.time()):
                return
            self._repaired_before.pop(scan_code, None)
            if event_type == "up":
                self._pressed_scan_codes.discard(scan_code)
                self._key_revision.pop(scan_code, None)
                self._release_seen.pop(scan_code, None)
                candidates.extend(self._advance_sequences(scan_code, self._pressed_scan_codes, True))
            elif event_type == "down":
                self._key_revision[scan_code] = object()
                self._release_seen.pop(scan_code, None)
                if scan_code in self._pressed_scan_codes:
                    return
                self._pressed_scan_codes.add(scan_code)
                pressed = frozenset(self._pressed_scan_codes)
                stale = event_time is not None and event_time < latest_repair <= time.time()
                if not stale:
                    candidates.extend(self._advance_sequences(scan_code, pressed, False))
                for binding in self._bindings:
                    if stale and not binding.require_game_window:
                        continue
                    for variant in binding.variants:
                        if variant.trigger_scan_code != scan_code or not variant.required_scan_codes <= pressed:
                            continue
                        extra = pressed - variant.required_scan_codes
                        if binding.require_game_window or extra <= self.allowed_game_scan_codes:
                            candidates.append((binding.callback, binding.require_game_window or bool(extra)))
                            break

        game_window_active = None
        for callback, requires_game_window in candidates:
            try:
                if requires_game_window:
                    if game_window_active is None:
                        game_window_active = self.is_game_window_active()
                    if not game_window_active:
                        continue
                if generation == self._generation and revision == capture_revision() and not capture_active():
                    callback()
            except Exception:
                logging.exception("Hotkey callback failed")
