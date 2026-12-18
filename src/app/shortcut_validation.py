"""Validate editable shortcuts and compare physical triggers, including aliases."""
from itertools import product

from app import config
from infra.hotkeys import parse_steps


def _steps(value):
    import keyboard

    if not isinstance(value, str) or not value.strip():
        return ()
    try:
        return parse_steps(keyboard, value)
    except (ValueError, TypeError, KeyError, IndexError):
        return ()


def valid_shortcut(text):
    return text == '' or bool(_steps(text))


def shortcuts_conflict(a, b):
    import keyboard

    first, second = _steps(a), _steps(b)
    if not first or not second:
        return False
    allowed = set()
    for name in config.HOTKEY_GAME_KEY_WHITELIST:
        try:
            allowed.update(keyboard.key_to_scan_codes(name))
        except (KeyError, TypeError, ValueError):
            continue

    def variants(step):
        return {frozenset(keys) - allowed for keys in product(*step[:-1])}

    def overlap(left, right):
        return (not set(left[-1]).isdisjoint(right[-1])
                and not variants(left).isdisjoint(variants(right)))

    # A single key would also trigger during any step of a sequence.
    if min(len(first), len(second)) == 1:
        return any(overlap(x, y) for x in first for y in second)
    return all(overlap(x, y) for x, y in zip(first, second))
