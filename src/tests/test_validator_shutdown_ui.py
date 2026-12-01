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


def test_actual_async_close_waits_for_delayed_natural_finish_and_receipt(monkeypatch):
    # Real Controller, AppRuntime, QCloseEvent and Qt event loop; only the
    # elevated observer and HTTP receiver are substituted with local fixtures.
    import copy
    import threading
    import time
    from concurrent.futures import Future
    from app.runtime import AppRuntime
    from bonkscanner_validator.controller import ValidatorController
    from test_app_runtime import _Coordinator, _ports
    import gui_app

    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr(gui_app, "begin_config_save_shutdown", lambda: None)
    monkeypatch.setattr(gui_app, "config_save_shutdown_complete", lambda: True)
    monkeypatch.setattr(gui_app, "config_save_shutdown_result", lambda: None)
    release = threading.Event()
    enrolled = threading.Event()
    run_id = "delayed-natural"
    period_id = "period"
    evidence = {"periodId": period_id, "readThrough": "exhausted"}
    receipt = {"restoration": "verified"}

    class Worker:
        alive = True
        sent = False
        def start(self, cancel_event=None):
            return True
        def poll(self, timeout=.1):
            if not self.sent:
                self.sent = True
                return [{"kind": "run_start", "binding": {"localRunId": run_id},
                         "securityPeriodId": period_id}]
            time.sleep(.005)
            return []
        def stop(self, timeout=2):
            assert timeout >= 18
            assert release.wait(12)
            self.alive = False
            return [{"kind": "run_end", "localRunId": run_id, "reason": "run_ended",
                     "confirmedRunEndMs": 1000, "security4663Period": evidence},
                    {"kind": "security_period_receipt", "securityPeriodId": period_id,
                     "receipt": receipt}]

    class Transport:
        def __init__(self):
            self.lock = threading.RLock()
            self.calls = []
            self.runs = {}
            self.period = False
            self.closed = False
        def start_run(self, binding, **kw):
            with self.lock:
                self.runs[run_id] = {"status": "active", "finish_acknowledged": False}
                enrolled.set()
            return run_id
        def finish_run(self, rid, reason, payload=None, **kw):
            with self.lock:
                self.calls.append((rid, reason, kw))
                self.runs[rid]["status"] = "finish_pending"
                self.runs[rid]["finish_requested"] = True
            return True
        def finish_security_period(self, pid, data):
            with self.lock:
                self.calls.append((pid, data))
                self.period = True
            return True
        def tick(self):
            with self.lock:
                if self.period and self.runs[run_id]["status"] == "finish_pending":
                    self.runs[run_id].update(status="finished", finish_acknowledged=True)
        def drain_status(self):
            with self.lock:
                ack = self.runs.get(run_id, {}).get("finish_acknowledged", False)
                return not ack, int(ack)
        def snapshot(self, **kw):
            with self.lock:
                return {"configured": True, "runs": copy.deepcopy(self.runs),
                        "period_delivery_unconfirmed": not self.period}
        def close(self, timeout=0):
            self.closed = True

    transport = Transport()
    controller = ValidatorController(worker_factory=Worker,
                                     transport_factory=lambda *a, **kw: transport)
    assert controller.enable("http://127.0.0.1:1", allow_loopback=True,
        continuous_etw=True, audit_period=True, audit_period_expected_reads=True,
        audit_period_explorer_read_use=True, audit_period_defender_read_use=True,
        audit_period_wmi_read_use=True, audit_period_scanner_module_read_use=True,
        audit_period_catalogue_read_use=True, scanner_handle_snapshot=lambda: None)
    app = _ShutdownWindowOwner(controller)
    coordinator = _Coordinator([])
    coordinator.validator = controller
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
        assert enrolled.wait(2)
        event = QCloseEvent()
        app._handle_window_close(event)
        assert not event.isAccepted()
        QTimer.singleShot(5100, lambda: heartbeat.append(True))
        QTest.qWait(5300)
        assert heartbeat and not app._is_shutting_down
        assert not transport.closed and not saved
        assert controller._exit_deadline is not None
        assert controller._exit_deadline <= app._pending_shutdown_deadline.expires_at - 3
        release.set()
        end = time.monotonic() + 5
        while not app._is_shutting_down and time.monotonic() < end:
            QTest.qWait(20)
        assert app._shutdown_report.completed
        assert transport.calls == [
            (run_id, "run_ended", {"confirmed_run_end_ms": 1000,
                                  "security_period_evidence": evidence}),
            (period_id, receipt),
        ]
        assert transport.closed
        assert len(saved) == 1
        assert saved[0]["delivery"]["runs"][run_id]["finish_acknowledged"] is True
        assert saved[0]["report_delivery"] == "confirmed"
    finally:
        release.set()
        controller.close(timeout=3)
        app.window.close()
