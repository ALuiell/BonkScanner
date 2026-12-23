"""Consume real Receiver v5 results over refresh and offline history restart."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest
from app.validator_reports import ValidatorReport,_read_history,_serialize_reports
from ui.validator_reports import report_details
from test_validator_reports import report_server,report_response,fetch_over_loopback

FIXTURES=json.loads((Path(__file__).parent/'fixtures/validator_presentation45.json').read_text(encoding='utf-8'))


def counts_visible(details,case):
    for key,row in case['expected'].items():
        assert f"Operations ({key.title()}): total {row['total']}, permitted {row['permitted']}, denied {row['denied']}, unexplained {row['unexplained']}" in details
    assert 'Discord' not in details and 'fixture.exe' not in details
    assert 'Catalogue revision: '+case['summary']['rules']['catalogueRevision'] in details


@pytest.mark.parametrize('case',FIXTURES,ids=lambda value:value['name'])
def test_actual_receiver_counts_initial_refresh_and_offline_reload(qtbot,report_server,case):
    base,routes,requests=report_server;sid=case['summary']['sessionId']
    path=f'/v3/sessions/{sid}/result-v1';url=f'{base}/reports/{sid}'
    payload={key:deepcopy(case[key]) for key in ('summary','result')}
    routes[path]=lambda handler:report_response(handler,200,payload)
    initial=fetch_over_loopback(qtbot,url);assert initial is not None
    first=ValidatorReport(url,case['summary']['createdAt'],**initial)
    counts_visible(report_details(first),case)
    refreshed=fetch_over_loopback(qtbot,url);assert refreshed==initial
    report=ValidatorReport(url,first.started,**refreshed)
    rows=json.loads(json.dumps(_serialize_reports([report])))
    with patch('app.validator_reports._HttpReportLookup',side_effect=AssertionError('offline reads do not fetch')):
        saved=_read_history(rows)[url]
        assert saved.result==case['result'] and saved.assessment==first.assessment
        assert saved.check_measurements==first.check_measurements
        details=report_details(saved);counts_visible(details,case)
    assert requests==[(path,'application/json')]*2
    if case['name']=='rounded':
        assert 'time 100.00%, gaps 1, longest gap 1 ms, lost events 2, lost buffers 1, dropped records 3' in details
        assert saved.result['observation']['channels']['etw']['level']=='limited'
    if case['name']=='unknown':
        assert 'time Unknown' in details and 'longest gap Unknown ms' in details
    assert 'Check measurements (Handle census): checks 1, failed 0, unresolved 0' in details


def test_history_restart_without_receiver_keeps_verdict_counts_metrics_and_legacy_unknowns(tmp_path):
    rows=[]
    from app.validator_reports import _report_result
    for case in FIXTURES:
        sid=case['summary']['sessionId'];url=f'https://offline.invalid/reports/{sid}'
        parsed=_report_result(case['summary'],sid,case['result']);assert parsed is not None
        rows.extend(_serialize_reports([ValidatorReport(url,case['summary']['createdAt'],**parsed)]))
    legacy=deepcopy(rows[0]);legacy.pop('check_measurements');legacy.pop('catalogue_revision')
    # A supported old history item lacks the new diagnostic fields.
    legacy['url']=legacy['url'].replace('offline.invalid','legacy.invalid');rows.append(legacy)
    path=tmp_path/'history.json';path.write_text(json.dumps(rows),encoding='utf-8')
    code='''
import json,sys
from unittest.mock import patch
from app.validator_reports import _read_history
from ui.validator_reports import report_details
with patch('socket.socket',side_effect=AssertionError('offline restart')):
 rows=_read_history(json.load(open(sys.argv[1],encoding='utf-8')))
 print(json.dumps([dict(result=row.result,assessment=row.assessment,metrics=row.check_measurements,details=report_details(row)) for row in rows.values()]))
'''
    run=subprocess.run([sys.executable,'-B','-c',code,str(path)],env=os.environ.copy(),capture_output=True,text=True,timeout=30)
    assert run.returncode==0,run.stderr
    restored=json.loads(run.stdout)
    for case,row in zip(FIXTURES,restored):
        assert row['result']==case['result'];counts_visible(row['details'],case)
    assert restored[-1]['metrics'] is None
    assert 'Catalogue revision: Unknown' in restored[-1]['details']
    assert 'checks Unknown, failed Unknown, unresolved Unknown' in restored[-1]['details']


def test_measurements_never_persist_private_or_untyped_fields():
    from app.validator_reports import _report_result
    case=deepcopy(FIXTURES[0]);summary=case['summary']
    summary['coverage']['processAccess'].update(checks=True,privateProcess='private.exe')
    parsed=_report_result(summary,summary['sessionId'],case['result']);assert parsed is not None
    assert parsed['check_measurements']['processAccess']['checks'] is None
    assert 'private.exe' not in json.dumps(parsed['check_measurements'])
