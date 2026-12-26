from types import SimpleNamespace

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

import gui_app
from app.shutdown import ShutdownReport
from gui_app import MegabonkApp


class _ShutdownWindowOwner:
    """Inject the collaborators while exercising the application's Qt shutdown."""

    on_closing = MegabonkApp.on_closing
    _handle_window_close = MegabonkApp._handle_window_close
    destroy = MegabonkApp.destroy
    _WINDOW_PLACEMENT_KEY = MegabonkApp._WINDOW_PLACEMENT_KEY

    def __init__(self, validator):
        self.window = QWidget()
        self._window_shown = False
        self._close_in_progress = False
        self._is_shutting_down = False
        self._close_protocol_handler = self.on_closing
        self._appearance_runtime = None
        self.coordinator = SimpleNamespace(validator=validator)

    @property
    def qt_app(self):
        return QApplication.instance()


@pytest.fixture
def no_config_writer(monkeypatch):
    monkeypatch.setattr(gui_app, "begin_config_save_shutdown", lambda: None)
    monkeypatch.setattr(gui_app, "config_save_shutdown_complete", lambda: True)
    monkeypatch.setattr(gui_app, "config_save_shutdown_result", lambda: None)


def test_hidden_window_keeps_qt_running_until_the_jobs_finish(no_config_writer, monkeypatch):
    qt = QApplication.instance() or QApplication([])
    events, jobs, closing = [], SimpleNamespace(done=False), QCloseEvent()
    monkeypatch.setattr(gui_app.config, "user_config", {})
    monkeypatch.setattr(gui_app.config, "profile_read_only_reason", lambda: "")
    monkeypatch.setattr(gui_app, "request_config_save", lambda keys, value: events.append(("save", value)))
    app = _ShutdownWindowOwner(None)
    app.runtime = SimpleNamespace(
        begin_shutdown_io=lambda deadline: events.append("begin"),
        poll_shutdown_io=lambda deadline: jobs.done,
        shutdown=lambda deadline: events.append("shutdown") or ShutdownReport())
    app._capture_window_placement = lambda: {"visible": app.window.isVisible()}
    app._validator_tab = SimpleNamespace(stop_polling=lambda: None, tell_before_exit=lambda: events.append("last word"))
    app.window.show()
    app._window_shown = True

    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(qt.quit)
    watchdog.start(1000)
    QTimer.singleShot(0, lambda: app._handle_window_close(closing))
    QTimer.singleShot(40, lambda: events.append(("heartbeat", app.window.isVisible())))
    QTimer.singleShot(120, lambda: setattr(jobs, "done", True))
    qt.exec()

    assert watchdog.isActive()  # the application ended the loop itself
    watchdog.stop()
    assert not closing.isAccepted()
    assert events == [("save", {"visible": True}), "begin", ("heartbeat", False), "shutdown", "last word"]
    assert app._shutdown_report.completed


def test_actual_async_close_waits_for_the_worker_and_the_last_answer(no_config_writer):
    # Real client, sender, AppRuntime, QCloseEvent and Qt event loop; only the
    # elevated worker and the HTTP server are substituted.
    import json
    import os
    import threading
    import time
    from app.runtime import AppRuntime
    from bonkscanner_validator.client import ValidatorClient
    from bonkscanner_validator.launcher import Process
    from bonkscanner_validator.run_sender import RunSender
    from test_app_runtime import _Coordinator, _ports

    qt = QApplication.instance() or QApplication([])
    release, observed = threading.Event(), threading.Event()

    def summary(end):
        return {"complete": True, "run": {"start": "observed", "end": end, "durationMs": 1000}, "processes": {},
                "files": {}, "modules": {"complete": False, "microsoftSystem": 0, "items": {}}}

    class Link:
        def __init__(self):
            self.process, self.alive, self.stopping = Process.open(os.getpid()), True, False
            self.messages = [{"kind": "run", "runId": "run", "game": {"pid": 1}},
                             {"kind": "summary", "runId": "run", "closing": False, "summary": summary("unconfirmed")}]
        def start(self, cancelled):
            return True
        def ask(self, *, stop=False):
            if stop:
                self.stopping = True
                self.messages.append({"kind": "summary", "runId": "run", "closing": True, "summary": summary("confirmed")})
            if self.stopping and not release.is_set():
                return None, False, False
            if self.messages:
                return self.messages.pop(0), True, False
            return None, False, self.stopping
        def close(self, timeout):
            self.alive = False
            self.process.close()
            return True

    requests = []

    def request(path, body, token):
        body = json.loads(body)
        requests.append(body)
        if path == "/v4/runs":
            return 201, {"runId": "run", "maxPacketBytes": 100_000}
        observed.set()
        return 200, {"runId": "run", "seq": body["seq"], "closed": body["closing"],
                     "result": "favorable" if body["closing"] else None}

    client = ValidatorClient(link=Link, sender=lambda base, **options: RunSender(base, request=request, **options))
    assert client.enable("http://127.0.0.1:1", allow_loopback=True)
    app = _ShutdownWindowOwner(client)
    coordinator = _Coordinator([])
    coordinator.validator = client
    app.coordinator = coordinator
    runtime = AppRuntime(coordinator, _ports([], []))
    app.runtime = runtime
    runtime.vod_capture.begin_stop_for_shutdown = lambda: None
    heartbeat = []
    app.window.show()
    try:
        assert observed.wait(2)
        event = QCloseEvent()
        app._handle_window_close(event)
        assert not event.isAccepted()
        QTimer.singleShot(5100, lambda: heartbeat.append(True))
        QTest.qWait(5300)  # longer than the limit for a Scanner without Validator
        assert heartbeat and not app._is_shutting_down
        release.set()
        end = time.monotonic() + 5
        while not app._is_shutting_down and time.monotonic() < end:
            QTest.qWait(20)
        assert app._shutdown_report.completed
        assert [row.get("closing") for row in requests] == [None, False, True]
        assert client.snapshot()["delivery"]["runs"]["run"]["result"] == "favorable"
    finally:
        release.set()
        client.close(timeout=3)
        app.window.close()
