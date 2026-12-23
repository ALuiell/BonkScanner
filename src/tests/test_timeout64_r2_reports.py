"""A timely GET is published before optional sinks; normal opt-in trace captures it."""
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from app import validator_reports as reports
from infra import scenario_trace
from test_validator_reports import settings, BASE, SESSION, REPORT, FINISHED, CREATED, v19_payload


@pytest.mark.parametrize('kind', ['ready', '404'])
@pytest.mark.parametrize('at', [103.999, 104., 104.001])
@pytest.mark.parametrize('route', ['log', 'trace'])
@pytest.mark.parametrize('sink', ['normal', 'delay', 'failure'])
def test_finished_history_is_independent_of_sink_latency(settings, monkeypatch, kind, at, route, sink):
    now = [at]
    monkeypatch.setattr(reports, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    history = reports.ValidatorReports()
    assert history.restore_finish(BASE, SESSION, FINISHED, started=CREATED)
    report = history._reports[REPORT]
    lookup = object.__new__(reports._HttpReportLookup)
    lookup.job = reports._LookupFuture()
    lookup._started, lookup._deadline = 100., 104.
    lookup._session = SESSION
    lookup._timer = SimpleNamespace(stop=lambda: None, deleteLater=lambda: None)
    summary, projection = v19_payload()
    raw = json.dumps(dict(summary=summary, result=projection)).encode()
    lookup._reply = SimpleNamespace(deleteLater=lambda: None, bytesAvailable=lambda: len(raw),
        attribute=lambda key: 404 if kind == '404' else 200,
        error=lambda: QNetworkReply.ContentNotFoundError if kind == '404' else QNetworkReply.NoError,
        rawHeader=lambda key: b'application/json', readAll=lambda: raw)
    history._lookup = reports._PendingLookup(REPORT, lookup.job, report.started,
        report.status, report.finish_ack, 104., lookup)
    history._lookup_retries[REPORT] = (len(reports.REPORT_REFRESH_DELAYS) - 1, 0)
    called = []
    def diagnostic(*args, **kwargs):
        assert lookup.job.done(), 'publish before any optional diagnostic'
        called.append(True)
        if sink == 'delay': now[0] += .002
        if sink == 'failure': raise OSError('private sink error')
    monkeypatch.setattr(scenario_trace, 'trace', diagnostic if route == 'trace' else lambda *a, **k: None)
    monkeypatch.setattr(logging.getLogger(reports.__name__), 'info', diagnostic if route == 'log' else lambda *a, **k: None)
    lookup._finished()
    assert called == [True]
    assert lookup.job.completed_at == at
    assert lookup._reply is None
    now[0] = 104.1
    history._refresh_results(start=False, live_acks={REPORT}, resume_base=BASE)
    outcome = history._reports[REPORT]
    expected = ('report_ready' if kind == 'ready' else 'report_unavailable') if at < 104 else 'report_unconfirmed'
    assert outcome.status == expected
    assert outcome.result == (projection if at < 104 and kind == 'ready' else None)
    if outcome.result is not None:
        assert outcome.result['activity']['findings'] == ['file_mismatch']


@pytest.mark.parametrize('elapsed', [1., 1.2, 3.999, 4., 4.001])
def test_real_opt_in_capture_without_logging_override(tmp_path, elapsed):
    source = str(Path(__file__).resolve().parents[1])
    scenario = tmp_path / 'scenario.txt'
    scenario.write_text('synthetic-timeout64-r2', encoding='utf-8')
    trace_dir = tmp_path / 'trace'
    env = os.environ.copy()
    env.update(BONK_TRACE_DIR=str(trace_dir), BONK_TRACE_SCENARIO_FILE=str(scenario))
    code = '''import sys,logging,json
sys.path.insert(0,sys.argv[1])
from types import SimpleNamespace
from app import validator_reports as r
from infra import scenario_trace as t
assert not logging.getLogger(r.__name__).isEnabledFor(logging.INFO)
clock=100+float(sys.argv[2]);r.time=SimpleNamespace(monotonic=lambda:clock)
x=object.__new__(r._HttpReportLookup);x.job=r._LookupFuture()
x._timer=SimpleNamespace(stop=lambda:None,deleteLater=lambda:None)
x._started=100.;x._deadline=104.
x._complete({'private_payload':'NEVER_LOG_THIS_URL_OR_TOKEN'},received_at=clock)
assert x.job.done()
t._queue.join()
'''
    process = subprocess.run([sys.executable, '-I', '-B', '-c', code, source, str(elapsed)],
        env=env, capture_output=True, text=True, timeout=15)
    assert process.returncode == 0, process.stderr
    rows = [json.loads(line) for path in trace_dir.glob('*.jsonl') for line in path.read_text().splitlines()]
    events = [row for row in rows if row['event'] == 'validator_report_http_slow']
    assert len(events) == int(elapsed > 1)
    for row in events:
        assert set(row) == {'event', 'perf_counter_ns', 'pid', 'scenario_id', 'scenario_error',
            'trace_queue_drops_before', 'trace_write_errors_before', 'elapsed_ms', 'received', 'timely'}
        assert row['scenario_id'] == 'synthetic-timeout64-r2'
        assert row['elapsed_ms'] == round(elapsed * 1000, 2)
        assert row['received'] is True and row['timely'] == (elapsed < 4)
    assert 'NEVER_LOG_THIS_URL_OR_TOKEN' not in json.dumps(rows)
