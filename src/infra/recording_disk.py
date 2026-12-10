"""Bounded ownership of a primary recording file, isolated from the GUI.

The child has only the selected directory and its own current recording.
No general command execution, no caller-selected output path, and no replay of
an unacknowledged append. A timed-out child must be retired before reuse.
"""
from __future__ import annotations

from concurrent.futures import TimeoutError
from functools import partial
from pathlib import Path
import os
import re
import time

from infra.restartable_worker import RestartableProcessWorker


class _PrimaryFile:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = None
        self.stream = None

    def __call__(self, operation, *args):
        if operation == "open":
            stem, header = args
            if self.stream is not None or not re.fullmatch(r"[0-9_-]{19}", stem):
                raise ValueError("Invalid recording start.")
            from infra.data_storage import _storage_path
            directory = _storage_path(self.directory)
            directory.mkdir(parents=True, exist_ok=True)
            # Exclusive creation; never truncate a pre-existing recording.
            for suffix in range(1000):
                name = stem + (f"-{suffix}" if suffix else "") + ".jsonl"
                path = directory / name
                try:
                    self.stream = path.open("x", encoding="utf-8", newline="\n")
                except FileExistsError:
                    continue
                self.path = path
                break
            else:
                raise OSError("No unique recording name available.")
            self._write(header, True)
            return str(self.path.absolute())
        if self.stream is None:
            raise OSError("The original primary recording is no longer owned.")
        if operation == "append":
            self._write(*args)
            return True
        if operation == "finish":
            summary, discard = args
            self._write(summary, True)
            os.fsync(self.stream.fileno())
            self.close()
            if discard:
                self.path.unlink()
            return True
        raise ValueError("Unknown recording file operation.")

    def _write(self, text, flush):
        self.stream.write(text + "\n")
        if flush:
            self.stream.flush()

    def close(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            stream.close()


class PrimaryRecordingWriter:
    """Parent-side owner; only used from the recorder's serialized disk lane."""
    def __init__(self, directory, *, timeout=12.0, factory=None):
        self.directory = Path(directory).absolute()
        self.timeout = timeout
        self.factory = factory or partial(_PrimaryFile, self.directory)
        self._worker = None
        self._closing = None

    def _release_previous(self):
        if self._closing is not None:
            if not self._closing.done():
                raise OSError("Previous primary recording writer is still retiring.")
            try:
                self._closing.result()
            except Exception as exc:
                raise OSError("Previous primary recording owner could not be retired.") from exc
            self._worker = self._closing = None

    def open(self, stem, header):
        self._release_previous()
        if self._worker is not None:
            raise OSError("Primary recording writer is already active.")
        from infra.data_storage import require_recording_primary_owner
        require_recording_primary_owner(self.directory)
        self._worker = RestartableProcessWorker(
            self.factory, timeout_seconds=self.timeout,
            name="vod-primary", max_request_bytes=16 * 1024 * 1024)
        return Path(self._call("open", stem, header))

    def _call(self, operation, *args, deadline=None):
        if self._worker is None or self._closing is not None:
            raise OSError("Primary recording writer is not active.")
        budget = self.timeout + 2.0
        if deadline is not None:
            budget = min(budget, deadline - time.monotonic())
        try:
            if budget <= 0:
                raise TimeoutError("Recording finalization deadline expired.")
            job = self._worker.submit(operation, *args)
            return job.result(timeout=budget)
        except Exception as exc:
            # Do not retry an operation whose write/flush outcome is unknown.
            # Revoke this session before the caller can open another file.
            self._closing = self._worker.begin_close()
            raise OSError(f"Primary recording {operation} failed: {exc}") from exc

    def append(self, text, flush, *, deadline=None):
        self._call("append", text, flush, deadline=deadline)

    def finish(self, summary, discard, *, deadline=None):
        self._call("finish", summary, discard, deadline=deadline)

    def close(self):
        if self._worker is None:
            return
        if self._closing is None:
            self._closing = self._worker.begin_close()
        # An unconfirmed retirement remains owned. Never create a second
        # child merely because a wait budget expired.
        try:
            self._closing.result(timeout=2.0)
        except TimeoutError as exc:
            raise OSError("Primary recording owner retirement is unconfirmed.") from exc
        self._release_previous()
