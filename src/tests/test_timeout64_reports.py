"""Report lookup retains an absolute four-second deadline and private slow logging."""
import logging
import time
from types import SimpleNamespace
import pytest
from PySide6.QtNetwork import QNetworkAccessManager
from app import validator_reports as reports
from test_validator_reports import report_server, report_response, v19_payload, SESSION


@pytest.mark.parametrize('elapsed', [.999, 1., 1.001, 2.1, 3.999, 4., 4.001])
def test_absolute_report_deadline_and_slow_diagnostics(monkeypatch, caplog, elapsed):
    assert reports.REPORT_LOOKUP_TIMEOUT == 4
    future = reports._LookupFuture()
    timer = SimpleNamespace(stop=lambda: None, deleteLater=lambda: None)
    lookup = object.__new__(reports._HttpReportLookup)
    lookup.job, lookup._timer, lookup._started, lookup._deadline = future, timer, 100., 104.
    monkeypatch.setattr(reports, 'time', SimpleNamespace(monotonic=lambda: 100 + elapsed))
    with caplog.at_level(logging.INFO, logger=reports.__name__):
        lookup._complete({'synthetic': True}, received_at=100 + elapsed)
    assert future.result() == ({'synthetic': True} if elapsed < 4 else None)
    assert ('validator_report_http_slow' in caplog.text) == (elapsed > 1)
    assert 'synthetic' not in caplog.text


@pytest.mark.parametrize('delay', [2.1, 4.1])
def test_real_qt_report_response_after_old_two_second_limit(qtbot, report_server, delay):
    base, routes, requests = report_server
    summary, projection = v19_payload()
    def delayed(handler):
        time.sleep(delay)
        report_response(handler, 200, {'summary': summary, 'result': projection})
    routes[f'/v3/sessions/{SESSION}/result-v1'] = delayed
    network = QNetworkAccessManager()
    lookup = reports._HttpReportLookup(network, f'{base}/reports/{SESSION}',
        time.monotonic() + reports.REPORT_LOOKUP_TIMEOUT)
    qtbot.waitUntil(lookup.job.done, timeout=5000)
    if delay < 4:
        assert lookup.job.result()['result'] == projection
    else:
        assert lookup.job.result() is None
        assert lookup._reply is None
    assert len(requests) == 1
