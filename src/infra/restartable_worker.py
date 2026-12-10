"""A single-owner, restartable process for an existing local background task.

Only the application-created child and its private inherited pipe are used.
No replacement is started before the previous process is confirmed exited.
"""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
import multiprocessing
import os
import pickle
from queue import Empty, Full, Queue
import threading
import time


_MAX_REQUEST = 4096
_MAX_REPLY = 16 * 1024 * 1024


class WorkerProcessError(RuntimeError):
    """The isolated background operation failed."""


class WorkerDeadlineExceeded(WorkerProcessError, TimeoutError):
    """The child did not respond within the request's deadline."""


def _child_main(connection, factory, max_request):
    backend = None
    try:
        while True:
            packet = pickle.loads(connection.recv_bytes(maxlength=max_request))
            if packet is None:
                break
            request_id, args = packet
            try:
                if backend is None:
                    backend = factory()
                result = backend(*args)
                response = pickle.dumps((request_id, "ok", result), protocol=5)
                if len(response) > _MAX_REPLY:
                    raise ValueError("Worker result exceeds the IPC limit.")
            except Exception as exc:
                response = pickle.dumps((request_id, "error",
                    f"{type(exc).__name__}: {str(exc)[:1000]}"), protocol=5)
            connection.send_bytes(response)
    except (EOFError, OSError):
        pass
    finally:
        try:
            if backend is not None:
                close = getattr(backend, "close", None)
                if close is not None:
                    close()
        finally:
            connection.close()


def _owned_job():
    if os.name != "nt":
        return None
    import win32job
    job = win32job.CreateJobObject(None, "")
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        return job
    except BaseException:
        job.Close()
        raise


def _receive(connection, replies):
    # A partial or delayed pipe frame must not disable the supervisor's timer.
    # Only this daemon reader can wait on recv; the supervisor can retire the
    # process independently. Each generation owns a different reply queue.
    try:
        while True:
            message = pickle.loads(connection.recv_bytes(maxlength=_MAX_REPLY))
            replies.put_nowait(("reply", message))
    except Exception as exc:
        try:
            replies.put_nowait(("broken", type(exc).__name__))
        except Full:
            pass


@dataclass
class _Child:
    process: object
    connection: object
    job: object
    replies: Queue
    reader: threading.Thread | None = None
    retiring: bool = False
    sender: threading.Thread | None = None


class RestartableProcessWorker:
    """One request at a time; deadline includes spawn and reply delivery."""

    def __init__(self, factory, *, timeout_seconds=20.0, name="background-worker",
                 max_request_bytes=_MAX_REQUEST):
        self._factory = factory
        self._timeout = float(timeout_seconds)
        if self._timeout <= 0:
            raise ValueError("A positive worker deadline is required.")
        self._name = name
        self._max_request = int(max_request_bytes)
        if not 0 < self._max_request <= _MAX_REPLY:
            raise ValueError("Invalid worker request size limit.")
        self._context = multiprocessing.get_context("spawn")
        self._requests = Queue(maxsize=1)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._closed = Future()
        self._pending = None
        self._child = None
        self._serial = 0
        self._thread = threading.Thread(target=self._supervise, name=name, daemon=True)
        self._thread.start()

    def submit(self, *args):
        with self._lock:
            if self._stop.is_set() or self._closed.done():
                raise WorkerProcessError("Worker is closed.")
            if self._pending is not None:
                raise WorkerProcessError("A worker request is already outstanding.")
            self._serial += 1
            packet = pickle.dumps((self._serial, args), protocol=5)
            if len(packet) > self._max_request:
                raise ValueError("Worker request exceeds the IPC limit.")
            job = Future()
            self._pending = job
            self._requests.put_nowait((self._serial, packet, job, time.monotonic() + self._timeout))
            return job

    def begin_close(self):
        with self._lock:
            self._stop.set()
        return self._closed

    def _spawn(self):
        parent, child = self._context.Pipe(duplex=True)
        job = None
        process = self._context.Process(target=_child_main, args=(child, self._factory, self._max_request),
                                        daemon=True, name=self._name)
        started = False
        try:
            job = _owned_job()
            process.start()
            started = True
            # No request is sent before the application-owned process is
            # attached to its kill-on-close job. Forced parent exit therefore
            # cannot leave a hung background task running indefinitely.
            self._child = _Child(process, parent, job, Queue(maxsize=2))
            if job is not None:
                import win32job
                win32job.AssignProcessToJobObject(job, process.sentinel)
            self._child.reader = threading.Thread(target=_receive,
                args=(parent, self._child.replies), name=self._name + "-pipe", daemon=True)
            self._child.reader.start()
            return self._child
        except BaseException:
            if started:
                self._retire()
            else:
                parent.close()
                if job is not None:
                    job.Close()
            raise
        finally:
            child.close()

    def _retire(self, *, graceful=False):
        child = self._child
        if child is None:
            return
        child.retiring = True
        process = child.process
        if graceful and process.is_alive() and not (child.sender and child.sender.is_alive()):
            try:
                child.connection.send_bytes(pickle.dumps(None, protocol=5))
            except (OSError, EOFError):
                pass
            process.join(timeout=.15)
        if process.is_alive():
            if child.job is not None:
                try:
                    child.job.Close()  # Windows kills this job's owned children.
                finally:
                    child.job = None
            if process.is_alive():
                try:
                    process.terminate()
                except OSError:
                    if process.is_alive():
                        raise
            process.join(timeout=1.0)
        else:
            process.join(timeout=0)
        if process.is_alive():
            # Keep custody and refuse all replacements until reaping succeeds.
            raise WorkerProcessError("Previous worker process did not exit.")
        if child.job is not None:
            child.job.Close()
            child.job = None
        if child.sender is not None:
            child.sender.join(timeout=.25)
            if child.sender.is_alive():
                raise WorkerProcessError("Previous worker IPC sender did not exit.")
        child.connection.close()
        if child.reader is not None:
            child.reader.join(timeout=.25)
            if child.reader.is_alive():
                raise WorkerProcessError("Previous worker IPC reader did not exit.")
        process.close()
        self._child = None

    def _run_request(self, request_id, packet, deadline):
        child = self._child
        if child is not None and (child.retiring or not child.process.is_alive()):
            self._retire()
            child = None
        if self._stop.is_set():
            raise WorkerProcessError("Worker is closing.")
        if time.monotonic() >= deadline:
            raise WorkerDeadlineExceeded("Worker request expired before starting.")
        if child is None:
            child = self._spawn()
        try:
            if self._stop.is_set():
                raise WorkerProcessError("Worker is closing.")
            if time.monotonic() >= deadline:
                raise WorkerDeadlineExceeded("Worker startup exceeded its deadline.")
            # Sending a large request to a child that is not reading can
            # block too. Keep the supervisor's deadline independent of IPC.
            send_errors = []
            def send():
                try:
                    child.connection.send_bytes(packet)
                except Exception as exc:
                    send_errors.append(exc)
            child.sender = threading.Thread(target=send, name=self._name + "-send", daemon=True)
            child.sender.start()
            while True:
                if send_errors:
                    raise WorkerProcessError("Background request IPC failed.") from send_errors[0]
                if self._stop.is_set():
                    raise WorkerProcessError("Worker is closing.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WorkerDeadlineExceeded("Background operation exceeded its deadline.")
                try:
                    kind, response = child.replies.get(timeout=min(.025, remaining))
                except Empty:
                    if not child.process.is_alive():
                        raise WorkerProcessError("Background process exited without a result.")
                    continue
                if kind != "reply":
                    raise WorkerProcessError("Background process IPC closed.")
                reply_id, status, value = response
                if reply_id != request_id or status not in ("ok", "error"):
                    raise WorkerProcessError("Unexpected background result.")
                child.sender.join(timeout=.25)
                if child.sender.is_alive():
                    raise WorkerProcessError("Background request did not finish sending.")
                child.sender = None
                break
        except BaseException:
            self._retire()
            raise
        if status == "error":
            raise WorkerProcessError(value)
        return value

    def _settle(self, future, *, value=None, error=None):
        with self._lock:
            if self._pending is future:
                self._pending = None
        if not future.done():
            if error is None:
                future.set_result(value)
            else:
                future.set_exception(error)

    def _supervise(self):
        error = None
        try:
            while not self._stop.is_set():
                try:
                    request_id, packet, future, deadline = self._requests.get(timeout=.025)
                except Empty:
                    continue
                if not future.set_running_or_notify_cancel():
                    self._settle(future)
                    continue
                try:
                    value = self._run_request(request_id, packet, deadline)
                except Exception as exc:
                    self._settle(future, error=exc)
                else:
                    self._settle(future, value=value)
        except BaseException as exc:
            error = exc
        finally:
            try:
                self._retire(graceful=True)
            except Exception as exc:
                error = error or exc
            with self._lock:
                self._stop.set()
                pending = self._pending
                self._pending = None
            if pending is not None and not pending.done():
                pending.set_exception(WorkerProcessError("Worker closed before completion."))
            if error is not None:
                self._closed.set_exception(error)
            else:
                self._closed.set_result(True)
