"""Opt-in, offline positive control for the frozen ETW image collector.

This is a collector control, not a game run or a server-delivery test. It can
only observe a child of this executable and only asks it to load two Windows
system DLLs. The parent emits one JSON receipt on its inherited stdout handle.
"""
from __future__ import annotations

from dataclasses import asdict
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

OPTION = "--validator-image-qa"
CHILD = "--validator-image-qa-child"
DLLS = ("avrt.dll", "winmm.dll", "version.dll", "msimg32.dll", "hid.dll",
        "powrprof.dll", "netapi32.dll", "dxva2.dll")
TIMEOUT = 20.0  # Fresh onefile extraction can take several seconds.


def allowed(argv, environ, frozen, platform):
    return (platform == "nt" and frozen is True
            and environ.get("BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST") == "1"
            and argv in ([OPTION], [CHILD]))


def _write(stream, obj):
    stream.write(json.dumps(obj, separators=(",", ":")).encode("ascii") + b"\n")
    stream.flush()


def _load_once(name):
    if name not in DLLS:
        raise ValueError("unsupported DLL")
    kernel = C.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = (W.LPCWSTR,)
    kernel.GetModuleHandleW.restype = W.HMODULE
    kernel.LoadLibraryExW.argtypes = (W.LPCWSTR, W.HANDLE, W.DWORD)
    kernel.LoadLibraryExW.restype = W.HMODULE
    kernel.FreeLibrary.argtypes = (W.HMODULE,)
    kernel.FreeLibrary.restype = W.BOOL
    if kernel.GetModuleHandleW(name):
        raise RuntimeError("system DLL already loaded")
    start = time.perf_counter_ns()
    handle = kernel.LoadLibraryExW(name, None, 0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    load_end = time.perf_counter_ns()
    if not handle:
        raise C.WinError(C.get_last_error())
    unload_start = time.perf_counter_ns()
    ok = kernel.FreeLibrary(handle)
    end = time.perf_counter_ns()
    if not ok:
        raise C.WinError(C.get_last_error())
    return {"dll": name, "load": [start, load_end], "unload": [unload_start, end]}


def _availability():
    kernel = C.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = (W.LPCWSTR,)
    kernel.GetModuleHandleW.restype = W.HMODULE
    kernel.GetSystemDirectoryW.argtypes = (W.LPWSTR, W.UINT)
    kernel.GetSystemDirectoryW.restype = W.UINT
    buffer = C.create_unicode_buffer(32768)
    length = kernel.GetSystemDirectoryW(buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise OSError("system directory unavailable")
    return {name: ("loaded" if kernel.GetModuleHandleW(name) else
                   "available" if (Path(buffer.value) / name).is_file() else "missing")
            for name in DLLS}


def _select(availability, used=()):
    if (not isinstance(availability, dict) or set(availability) != set(DLLS)
            or any(value not in ("available", "loaded", "missing") for value in availability.values())):
        raise ValueError("invalid child DLL availability")
    selected = tuple(name for name in DLLS if availability[name] == "available" and name not in used)
    needed = 2 - len(used)
    if len(selected) < needed:
        raise RuntimeError("fewer than two unloaded system DLL candidates")
    return selected


def _self_query(identity):
    from bonkscanner_validator.launcher import Process

    start = time.perf_counter_ns()
    opened = Process.open(identity.pid)  # QUERY_LIMITED_INFORMATION + SYNCHRONIZE
    try:
        if opened.identity != identity or not opened.alive:
            raise RuntimeError("warm-up target identity changed")
    finally:
        opened.close()
    return {"pid": identity.pid, "created": identity.created,
            "startQpcNs": start, "endQpcNs": time.perf_counter_ns()}


def _child_loop(incoming, outgoing, identity, availability, loader, check_availability, warm):
    _write(outgoing, {"pid": identity.pid, "created": identity.created, "availability": availability})
    if incoming.read(1) != b"0":
        raise ValueError("invalid warm-up command")
    _write(outgoing, {"warm": warm(identity)})
    used = set()
    for _ in range(2):
        command = incoming.read(1)
        if len(command) != 1 or command[0] < ord("1") or command[0] >= ord("1") + len(DLLS):
            raise ValueError("invalid fixed DLL command")
        name = DLLS[command[0] - ord("1")]
        if name in used or availability[name] != "available":
            raise ValueError("duplicate or unavailable DLL command")
        used.add(name)
        operation = loader(name)
        availability = check_availability()
        _write(outgoing, {**operation, "availability": availability})
    return 0 if incoming.read(1) == b"X" else 4


def _child():
    from bonkscanner_validator.audit_recovery import _NativeStream
    from bonkscanner_validator.launcher import Process

    incoming, outgoing = _NativeStream(-10), _NativeStream(-11)
    current = Process.open(os.getpid())
    try:
        return _child_loop(incoming, outgoing, current.identity, _availability(), _load_once, _availability, _self_query)
    except Exception as exc:
        try:
            _write(outgoing, {"error": f"{type(exc).__name__}: {exc}"[:512]})
        except Exception:
            pass
        return 4
    finally:
        current.close()


def _read_lines(stream, replies, state):
    try:
        for _ in range(4):  # identity, warm-up and exactly two operation replies
            line = stream.readline(4097)
            if not line:
                raise ValueError("unexpected EOF from child")
            if len(line) > 4096:
                raise ValueError("oversized child response")
            if not line.endswith(b"\n"):
                raise ValueError("partial child response")
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError("child response is not an object")
            replies.put_nowait(value)
        if stream.readline(4097):
            raise ValueError("unexpected extra child response")
    except Exception as exc:
        state["error"] = f"{type(exc).__name__}: {exc}"
        try:
            replies.put_nowait({"error": state["error"]})
        except queue.Full:
            pass


def _next(replies):
    try:
        value = replies.get(timeout=TIMEOUT)
    except queue.Empty as exc:
        raise TimeoutError("child response timed out") from exc
    if not isinstance(value, dict) or "error" in value:
        raise RuntimeError(f"invalid child response: {value!r}")
    return value


def _finish_target(target):
    """Wait for the pinned runtime, and terminate only a reverified handle."""
    import win32api
    import win32event
    from bonkscanner_validator.launcher import Process

    if win32event.WaitForSingleObject(target.handle, 5000) == win32event.WAIT_OBJECT_0:
        return True, False
    # The retained original handle fences PID reuse. Reopen with terminate
    # rights, then independently compare identity before touching the process.
    handle = win32api.OpenProcess(0x100001 | 0x1000, False, target.identity.pid)
    try:
        candidate = Process.from_handle(handle)
    except BaseException:
        handle.Close()
        raise
    try:
        if candidate.identity != target.identity or not target.alive or not candidate.alive:
            return not target.alive, False
        win32api.TerminateProcess(candidate.handle, 4)
        return win32event.WaitForSingleObject(target.handle, 5000) == win32event.WAIT_OBJECT_0, True
    finally:
        candidate.close()


def _matches(images, operations, selected):
    """Require one event wholly inside each measured operation bracket."""
    if len(selected) != 2 or len(set(selected)) != 2 or any(name not in DLLS for name in selected):
        return False
    if len(operations) != 2:
        return False
    for name, op in zip(selected, operations):
        if op.get("dll") != name:
            return False
        for kind in ("load", "unload"):
            span = op.get(kind)
            if (not isinstance(span, list) or len(span) != 2
                    or any(type(t) is not int for t in span) or not 0 < span[0] <= span[1]):
                return False
            matches = [row for row in images if row.kind == kind and row.name.casefold() == name
                       and math.isfinite(row.occurred) and math.isfinite(row.uncertainty)
                       and row.uncertainty >= 0
                       and span[0] <= round((row.occurred - row.uncertainty) * 1e9)
                       and round((row.occurred + row.uncertainty) * 1e9) <= span[1]]
            if len(matches) != 1:
                return False
    return True


def _unknown_rows_safe(rows, total, started_ns, selected):
    """Distinguish the child's warm-up images from the measured run."""
    if total != len(rows):
        return False
    for row in rows:
        if row.get("kind") == "open":
            continue
        occurred, uncertainty = row.get("occurredNs"), row.get("uncertaintyNs")
        name = row.get("name")
        if (row.get("kind") != "image" or not isinstance(name, str) or not name
                or name.casefold() in selected or type(occurred) is not int or type(uncertainty) is not int
                or occurred <= 0 or uncertainty < 0 or occurred + uncertainty >= started_ns):
            return False
    return True


def _warm_trace(hub, process, replies, identity, *, clock=time.monotonic, sleep=time.sleep):
    """Wait for a real provider observation before creating the run view."""
    hub.start()
    process.stdin.write(b"0")
    process.stdin.flush()
    response = _next(replies)
    warm = response.get("warm")
    if (set(response) != {"warm"} or not isinstance(warm, dict)
            or set(warm) != {"pid", "created", "startQpcNs", "endQpcNs"}
            or warm["pid"] != identity.pid or warm["created"] != identity.created
            or type(warm["startQpcNs"]) is not int or type(warm["endQpcNs"]) is not int
            or not 0 < warm["startQpcNs"] <= warm["endQpcNs"]):
        raise ValueError("invalid warm-up identity or timing")
    deadline = clock() + 5.0
    while clock() < deadline:
        hub.poll_standby(None)
        if hub.ready_at is not None:
            return {"query": warm, "readyAtQpc": hub.ready_at, "native": hub.readiness_receipt()}
        sleep(.05)
    raise TimeoutError("open provider did not become ready")


def _run():
    from bonkscanner_validator import continuous_etw, direct_open
    from bonkscanner_validator.launcher import Process, verify_peer

    receipt = {"scope": "frozen native ETW owned-child image control", "status": "FAIL",
               "executableSha256": hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),
               "operations": [], "images": []}
    process = launch = target = hub = view = reader_thread = None
    reader_state = {}
    try:
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        process = subprocess.Popen([sys.executable, CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=env,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        launch = Process.open(process.pid)
        replies = queue.Queue(maxsize=5)
        reader_thread = threading.Thread(target=_read_lines, args=(process.stdout, replies, reader_state), daemon=True)
        reader_thread.start()
        hello = _next(replies)
        if set(hello) != {"pid", "created", "availability"} or type(hello["pid"]) is not int:
            raise ValueError("invalid child identity")
        target = verify_peer(hello["pid"], created=hello["created"], launched=launch)
        identity = target.identity
        receipt["target"] = {"pid": identity.pid, "createdFiletime": identity.created}
        receipt["availability"] = hello["availability"]
        selected = []
        availability = hello["availability"]
        _select(availability)
        receipt["selected"] = selected
        hub = continuous_etw.ContinuousEtw(target=(identity.pid, int(identity.created)),
                 trace_factory=direct_open.DirectOpenTrace, target_alive=lambda: target.alive)
        receipt["warmup"] = _warm_trace(hub, process, replies, identity)
        view = hub.make_view()
        view.start()
        now = time.perf_counter()
        receipt["runOriginQpcNs"] = round(now * 1e9)
        hub.begin_run(view, "owned-image-qa", now)

        def poll_for(seconds):
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                now = time.perf_counter()
                hub.sample("owned-image-qa", now, now, bound=True)
                hub.poll()
                time.sleep(.05)

        poll_for(1.5)
        for _ in range(2):
            name = _select(availability, selected)[0]
            selected.append(name)
            if not target.alive:
                raise RuntimeError("child exited before operation")
            process.stdin.write(bytes([ord("1") + DLLS.index(name)]))
            process.stdin.flush()
            operation = _next(replies)
            receipt["operations"].append(operation)
            if operation.get("dll") != name:
                raise ValueError("child operation does not match selected DLL")
            availability = operation.get("availability")
            if len(selected) < 2:
                _select(availability, selected)
            poll_for(1.5)
        now = time.perf_counter()
        hub.sample("owned-image-qa", now, now, bound=True)
        hub.end_run("owned-image-qa", now)
        # Drain while the pinned child is still alive.
        hub.stop()
        receipt["native"] = hub.trace_receipt()
        images, drops, errors, supported = view.drain_images()
        receipt.update(images=[asdict(item) for item in images], imageDrops=drops,
                       imageErrors=errors, imageSupported=supported,
                       targetAliveAfterDrain=target.alive, imageAttributionUnknown=view.unknown_images,
                       viewIssues=sorted(view.issues), unknownRows=list(hub.unknown_rows))
        native = receipt["native"]
        counters = native["direct_open_counters"]
        clean = (native["drained"] and native["process_trace_status"] == 0
                 and native["loss"] == (0, 0, 0) and not drops and not errors and supported
                 and not any(counters.get(k, 0) for k in ("schemaErrors", "callbackErrors", "queueDrops", "drainErrors"))
                 and _unknown_rows_safe(receipt["unknownRows"], native["archived_unknown"],
                                        receipt["runOriginQpcNs"], selected)
                 and not native["archive_overflow"]
                 and receipt["targetAliveAfterDrain"] and not view.unknown_images
                 # This control does not claim the run-terminal watermark.
                 and not (view.issues - {"etw_terminal_unconfirmed"}))
        if clean and _matches(images, receipt["operations"], selected):
            receipt["status"] = "PASS"
        process.stdin.write(b"X")
        process.stdin.flush()
    except Exception as exc:
        receipt["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if hub is not None:
            try:
                hub.stop()
                receipt.setdefault("native", hub.trace_receipt())
            except Exception as exc:
                receipt["status"] = "FAIL"
                receipt["cleanupError"] = type(exc).__name__
        if process is not None:
            if process.stdin:
                try:
                    process.stdin.close()
                except OSError as exc:
                    receipt["status"] = "FAIL"
                    receipt["pipeCleanupError"] = type(exc).__name__
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                receipt["status"] = "FAIL"
                receipt["childForcedStop"] = True
                try:
                    process.kill()  # Popen owns this exact launcher handle.
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    receipt["cleanupError"] = f"launcher_cleanup: {type(exc).__name__}"
            receipt["childExit"] = process.returncode
            if process.returncode != 0:
                receipt["status"] = "FAIL"
        if target is not None:
            try:
                exited, forced = _finish_target(target)
                receipt.update(targetExited=exited, targetForcedStop=forced)
                if not exited or forced:
                    receipt["status"] = "FAIL"
            except Exception as exc:
                receipt["status"] = "FAIL"
                receipt["targetCleanupError"] = f"{type(exc).__name__}: {exc}"
        elif process is not None:
            # No safely identified runtime is available to signal or verify.
            receipt["status"] = "FAIL"
            receipt["targetExited"] = None
        if reader_thread is not None:
            reader_thread.join(timeout=2)
            if reader_thread.is_alive():
                receipt["status"] = "FAIL"
                receipt["protocolError"] = "child output did not close"
            elif reader_state.get("error"):
                receipt["status"] = "FAIL"
                receipt["protocolError"] = reader_state["error"]
        if process is not None and process.stdout and not (reader_thread and reader_thread.is_alive()):
            process.stdout.close()
        if target is not None:
            target.close()
        if launch is not None:
            launch.close()
    return receipt


def main(argv):
    if not allowed(argv, os.environ, getattr(sys, "frozen", False), os.name):
        return 4
    try:
        if argv == [CHILD]:
            return _child()
        from bonkscanner_validator.audit_recovery import _NativeStream
        try:
            receipt = _run()
        except Exception as exc:
            receipt = {"status": "FAIL", "error": f"{type(exc).__name__}: {exc}"[:512]}
        _write(_NativeStream(-11), receipt)
        return 0 if receipt["status"] == "PASS" else 1
    except Exception as exc:
        # A windowed onefile process must not show an unhandled-error dialog.
        try:
            from bonkscanner_validator.audit_recovery import _NativeStream
            _write(_NativeStream(-11), {"error": f"{type(exc).__name__}: {exc}"[:512]})
        except Exception:
            pass
        return 4
