"""Coordinate focused Qt shortcut capture with background input listeners."""
import threading
import time

_lock = threading.Lock()
_depth = 0
_started = 0.0
_ended = 0.0
_revision = 0


def begin_capture():
    global _depth, _revision, _started
    with _lock:
        if not _depth:
            _started = time.time()
        _depth += 1
        _revision += 1


def end_capture():
    global _depth, _ended
    with _lock:
        _depth = max(0, _depth - 1)
        _ended = time.time()


def capture_active(event_time=None):
    with _lock:
        return _depth > 0 or (event_time is not None and _started <= event_time <= _ended <= time.time())


def capture_revision():
    with _lock:
        return _revision


MOUSE_KEYS = frozenset(("mouse_middle", "mouse4", "mouse5"))
