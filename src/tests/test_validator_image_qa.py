from types import SimpleNamespace
import io
import queue
import sys
from types import ModuleType

import pytest

import src  # Registers the application's source directory on sys.path.
from infra import validator_image_qa as qa


def test_gating_requires_exact_switch_frozen_windows_and_explicit_opt_in():
    env = {"BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST": "1"}
    assert qa.allowed([qa.OPTION], env, True, "nt")
    assert qa.allowed([qa.CHILD], env, True, "nt")
    assert not qa.allowed([qa.OPTION, "--target", "123"], env, True, "nt")
    assert not qa.allowed([qa.CHILD, qa.OPTION], env, True, "nt")
    assert not qa.allowed([qa.OPTION], {}, True, "nt")
    assert not qa.allowed([qa.OPTION], env, False, "nt")
    assert not qa.allowed([qa.OPTION], env, True, "posix")


def test_operation_join_requires_all_four_fully_bounded_events():
    selected = qa.DLLS[:2]
    ops = [dict(dll=name, load=[1_000_000_000, 1_020_000_000],
                unload=[2_000_000_000, 2_020_000_000]) for name in selected]
    images = [SimpleNamespace(kind=kind, name=name, occurred=when, uncertainty=.001)
              for name in selected for kind, when in (("load", 1.01), ("unload", 2.01))]
    assert qa._matches(images, ops, selected)
    assert not qa._matches(images[:-1], ops, selected)
    assert not qa._matches(images + [images[0]], ops, selected)
    images[0].uncertainty = .011
    assert not qa._matches(images, ops, selected)
    assert not qa._matches(images, [dict(ops[0], dll="other.dll"), ops[1]], selected)
    assert not qa._matches(images, ops, (selected[0], selected[0]))


def test_candidate_selection_rechecks_availability_and_rejects_insufficient():
    availability = dict.fromkeys(qa.DLLS, "available")
    availability[qa.DLLS[1]] = "loaded"
    assert qa._select(availability)[:2] == (qa.DLLS[0], qa.DLLS[2])
    availability[qa.DLLS[2]] = "loaded"  # First load acquired a dependency.
    assert qa._select(availability, [qa.DLLS[0]])[0] == qa.DLLS[3]
    with pytest.raises(RuntimeError, match="fewer than two"):
        qa._select(dict.fromkeys(qa.DLLS, "loaded"))
    with pytest.raises(ValueError, match="invalid"):
        qa._select({qa.DLLS[0]: "available"})


def test_child_accepts_only_distinct_available_whitelist_indices():
    availability = dict.fromkeys(qa.DLLS, "available")
    identity = SimpleNamespace(pid=12, created="34")
    output = io.BytesIO()
    loaded = []
    def load(name):
        loaded.append(name)
        return {"dll": name}
    warm = lambda _identity: {}
    with pytest.raises(ValueError, match="duplicate"):
        qa._child_loop(io.BytesIO(b"011"), output, identity, availability, load, lambda: availability, warm)
    assert loaded == [qa.DLLS[0]]
    with pytest.raises(ValueError, match="invalid"):
        qa._child_loop(io.BytesIO(b"0z"), io.BytesIO(), identity, availability, load, lambda: availability, warm)


def test_child_load_failure_is_reported_without_escaping(monkeypatch):
    incoming, outgoing = io.BytesIO(b"01"), io.BytesIO()
    streams = {-10: incoming, -11: outgoing}
    identity = SimpleNamespace(pid=12, created="34")
    current = SimpleNamespace(identity=identity, close=lambda: None)
    package = ModuleType("bonkscanner_validator")
    package.__path__ = []
    recovery = ModuleType("bonkscanner_validator.audit_recovery")
    recovery._NativeStream = lambda which: streams[which]
    launcher = ModuleType("bonkscanner_validator.launcher")
    launcher.Process = SimpleNamespace(open=lambda _pid: current)
    for name, value in (("bonkscanner_validator", package),
                        ("bonkscanner_validator.audit_recovery", recovery),
                        ("bonkscanner_validator.launcher", launcher)):
        monkeypatch.setitem(sys.modules, name, value)
    monkeypatch.setattr(qa, "_availability", lambda: dict.fromkeys(qa.DLLS, "available"))
    monkeypatch.setattr(qa, "_self_query", lambda _identity: {})
    def fail(_name):
        raise RuntimeError("load failure")
    monkeypatch.setattr(qa, "_load_once", fail)
    assert qa._child() == 4
    assert b'RuntimeError: load failure' in outgoing.getvalue()


def test_unknown_open_rows_are_retained_but_unknown_images_or_loss_fail():
    rows = [{"kind": "open", "reason": "run_boundary_unknown"}]
    assert qa._unknown_rows_safe(rows, 1, 100, qa.DLLS)
    assert not qa._unknown_rows_safe(rows, 2, 100, qa.DLLS)
    image = {"kind": "image", "name": "win32event.pyd", "occurredNs": 90, "uncertaintyNs": 5}
    assert qa._unknown_rows_safe(rows + [image], 2, 100, qa.DLLS)
    assert not qa._unknown_rows_safe(rows + [image | {"name": "AVRT.dll"}], 2, 100, qa.DLLS)
    assert not qa._unknown_rows_safe(rows + [image | {"uncertaintyNs": 10}], 2, 100, qa.DLLS)
    assert not qa._unknown_rows_safe([{"kind": "other"}], 1, 100, qa.DLLS)


@pytest.mark.parametrize("data, message", [
    (b"{" + b"x" * 4096, "oversized"),
    (b'{"pid":1}', "partial"),
    (b"not-json\n", "JSONDecodeError"),
    (b"[]\n", "not an object"),
    (b"", "unexpected EOF"),
])
def test_bad_child_output_fails_with_bounded_reads(data, message):
    class BoundedStream(io.BytesIO):
        def readline(self, limit=-1):
            assert limit == 4097
            return super().readline(limit)

    replies, state = queue.Queue(maxsize=4), {}
    qa._read_lines(BoundedStream(data), replies, state)
    assert message in state["error"]
    with pytest.raises(RuntimeError, match=message):
        qa._next(replies)


def test_extra_child_reply_is_rejected():
    replies, state = queue.Queue(maxsize=5), {}
    qa._read_lines(io.BytesIO(b'{}\n{}\n{}\n{}\n{}\n'), replies, state)
    assert "unexpected extra" in state["error"]
    assert replies.qsize() == 5


def test_warmup_requires_positive_readiness_and_exact_identity():
    identity = SimpleNamespace(pid=12, created="34")
    warm = {"pid": 12, "created": "34", "startQpcNs": 100, "endQpcNs": 110}
    replies = queue.Queue()
    replies.put({"warm": warm})
    process = SimpleNamespace(stdin=io.BytesIO())
    class Hub:
        ready_at = None
        def start(self): self.started = True
        def poll_standby(self, _through): self.ready_at = 2.0
        def readiness_receipt(self): return {"session": "owned"}
    hub = Hub()
    result = qa._warm_trace(hub, process, replies, identity)
    assert process.stdin.getvalue() == b"0"
    assert result["query"] == warm and result["readyAtQpc"] == 2.0
    replies.put({"warm": {**warm, "created": "35"}})
    with pytest.raises(ValueError, match="identity"):
        qa._warm_trace(Hub(), process, replies, identity)


def test_warmup_fails_when_provider_never_becomes_ready():
    replies = queue.Queue()
    replies.put({"warm": {"pid": 12, "created": "34", "startQpcNs": 100, "endQpcNs": 110}})
    hub = SimpleNamespace(start=lambda: None, poll_standby=lambda _through: None, ready_at=None)
    ticks = iter((0, 0, 6))
    with pytest.raises(TimeoutError, match="provider"):
        qa._warm_trace(hub, SimpleNamespace(stdin=io.BytesIO()), replies,
                       SimpleNamespace(pid=12, created="34"), clock=lambda: next(ticks), sleep=lambda _: None)


@pytest.mark.parametrize("same_identity, expected, terminations", [
    (True, (True, True), 1),
    (False, (False, False), 0),
])
def test_cleanup_only_terminates_reverified_exact_child(monkeypatch, same_identity, expected, terminations):
    identity = SimpleNamespace(pid=42, created="123", executable="same.exe")
    other = SimpleNamespace(pid=42, created="456", executable="same.exe")
    candidate = SimpleNamespace(identity=identity if same_identity else other, alive=True, handle=object(),
                                close=lambda: None)
    target = SimpleNamespace(identity=identity, alive=True, handle=object())
    called = []
    api = SimpleNamespace(OpenProcess=lambda *_args: object(),
                          TerminateProcess=lambda handle, code: called.append((handle, code)))
    results = iter((258, 0))
    event = SimpleNamespace(WAIT_OBJECT_0=0, WaitForSingleObject=lambda *_args: next(results))
    package = ModuleType("bonkscanner_validator")
    package.__path__ = []
    launcher = ModuleType("bonkscanner_validator.launcher")
    launcher.Process = SimpleNamespace(from_handle=lambda _handle: candidate)
    for name, value in (("win32api", api), ("win32event", event),
                        ("bonkscanner_validator", package), ("bonkscanner_validator.launcher", launcher)):
        monkeypatch.setitem(sys.modules, name, value)
    assert qa._finish_target(target) == expected
    assert len(called) == terminations
