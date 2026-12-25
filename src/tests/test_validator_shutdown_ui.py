from types import SimpleNamespace

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.shutdown import ShutdownReport
from gui_app import MegabonkApp


class _ShutdownWindowOwner:
    """Inject the collaborators while exercising the application's Qt shutdown."""

    on_closing = MegabonkApp.on_closing
    _handle_window_close = MegabonkApp._handle_window_close
    destroy = MegabonkApp.destroy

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


def test_window_close_keeps_qt_running_until_validator_finishes():
    qt = QApplication.instance() or QApplication([])
    events = []
    validator = SimpleNamespace(done=False)

    def close(*, timeout):
        events.append(('validator', timeout))
        return validator.done

    validator.close = close
    app = _ShutdownWindowOwner(validator)
    app.window.show()
    app._window_shown = True
    app._capture_window_placement = lambda: (
        events.append(('capture', app.window.isVisible())), {'rect': [1, 2, 3, 4]})[1]
    app._save_window_placement = lambda: events.append(
        ('save', app.window.isVisible(), app._pending_window_placement))
    app.runtime = SimpleNamespace(shutdown=lambda deadline, **options: (
        events.append(('shutdown', options)), ShutdownReport())[1])

    event = QCloseEvent()
    app._handle_window_close(event)
    assert not event.isAccepted()
    assert not app._is_shutting_down
    assert ('capture', True) in events
    assert not app.window.isVisible()
    assert not any(item[0] == 'save' for item in events)
    QTimer.singleShot(0, lambda: events.append(('heartbeat',)))
    QTest.qWait(50)
    assert ('heartbeat',) in events
    assert any(item[0] == 'validator' for item in events)
    assert not any(item[0] == 'shutdown' for item in events)

    validator.done = True
    QTest.qWait(60)
    assert ('shutdown', {'validator_timeout': 0.0}) in events
    assert ('save', False, {'rect': [1, 2, 3, 4]}) in events
    assert app._shutdown_report.completed
    assert all(item[1] == 0.0 for item in events if item[0] == 'validator')


def test_hidden_window_keeps_application_loop_alive_until_shutdown():
    qt = QApplication.instance() or QApplication([])
    validator = SimpleNamespace(done=False)
    validator.close = lambda *, timeout: validator.done
    app = _ShutdownWindowOwner(validator)
    app.runtime = SimpleNamespace(shutdown=lambda deadline, **options: ShutdownReport())
    app.window.show()

    heartbeat = []
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(qt.quit)
    watchdog.start(1000)
    QTimer.singleShot(0, lambda: app._handle_window_close(QCloseEvent()))
    QTimer.singleShot(40, lambda: heartbeat.append(True))
    QTimer.singleShot(120, lambda: setattr(validator, 'done', True))
    qt.exec()
    watchdog.stop()

    assert heartbeat == [True]
    assert validator.done
    assert app._shutdown_report.completed


def test_actual_async_close_waits_for_the_worker_and_the_last_answer(monkeypatch):
    # Real client, sender, AppRuntime, QCloseEvent and Qt event loop; only the
    # elevated worker and the HTTP server are substituted.
    import json
    import os
    import threading
    import time
    from concurrent.futures import Future
    from app.runtime import AppRuntime
    from bonkscanner_validator.client import ValidatorClient
    from bonkscanner_validator.launcher import Process
    from bonkscanner_validator.run_sender import RunSender
    from test_app_runtime import _Coordinator, _ports
    import gui_app

    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr(gui_app, "begin_config_save_shutdown", lambda: None)
    monkeypatch.setattr(gui_app, "config_save_shutdown_complete", lambda: True)
    monkeypatch.setattr(gui_app, "config_save_shutdown_result", lambda: None)
    release, observed = threading.Event(), threading.Event()

    def summary(end):
        return {"complete": True, "run": {"start": "observed", "end": end, "durationMs": 1000}, "processes": {},
                "files": {}, "modules": {"complete": False, "microsoftSystem": 0, "items": {}}}

    class Link:
        def __init__(self, *, scanner_version):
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
    saved = []

    def save_history():
        job = Future()
        job.set_result(True)
        return job
    runtime.validator_reports = SimpleNamespace(
        refresh=lambda snap, **kw: saved.append(snap), begin_final_save=save_history,
    )
    heartbeat = []
    app.window.show()
    try:
        assert observed.wait(2)
        event = QCloseEvent()
        app._handle_window_close(event)
        assert not event.isAccepted()
        QTimer.singleShot(5100, lambda: heartbeat.append(True))
        QTest.qWait(5300)  # longer than the limit for a Scanner without Validator
        assert heartbeat and not app._is_shutting_down and not saved
        release.set()
        end = time.monotonic() + 5
        while not app._is_shutting_down and time.monotonic() < end:
            QTest.qWait(20)
        assert app._shutdown_report.completed
        assert [row.get("closing") for row in requests] == [None, False, True]
        assert len(saved) == 1
        assert saved[0]["delivery"]["runs"]["run"]["result"] == "favorable"
        assert saved[0]["report_delivery"] == "confirmed"
    finally:
        release.set()
        client.close(timeout=3)
        app.window.close()
