from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from types import SimpleNamespace
import threading
import time
from unittest.mock import Mock

import pytest

from app import config
from app.active_recording_feed import ActiveRecordingState, RECORDING
from app.validator_reports import (
    CURRENT_HISTORY_KEY, HISTORY_KEY, HISTORY_LIMIT, HISTORY_RESULTS_KEY, ValidatorReport, ValidatorReports, _HttpReportLookup,
    _report_result, _read_history, _serialize_reports,
)
from infra.vod_storage import VodMetadata, VodSnapshot
from PySide6.QtNetwork import QNetworkAccessManager

BASE = 'https://validator.example'
CREATED = '2026-11-11T15:00:00.000000Z'
FINISHED = '2026-11-11T18:43:00Z'
SESSION = '01234567-1234-4234-8234-012345678901'
NEXT_SESSION = '01234567-1234-4234-8234-012345678902'
REPORT = f'{BASE}/reports/{SESSION}'
PROCESS = (42, CREATED)
FILETIME = 116444736000000000 + int(datetime.fromisoformat(CREATED).timestamp()) * 10_000_000


@pytest.fixture
def settings(monkeypatch):
    data = {}
    monkeypatch.setattr(config, 'user_config', data)
    monkeypatch.setattr(config, 'profile_read_only_reason', lambda: '')

    def save(mutate):
        mutate(data)
        return config.ConfigSaveResult(True)

    monkeypatch.setattr(config, 'update_config', save)
    return data


def test_restore_finish_persists_before_retiring_queue(settings):
    settings[CURRENT_HISTORY_KEY] = _serialize_reports([
        ValidatorReport(REPORT, CREATED, 'finish_unconfirmed', recording_ids=('recording',))
    ])
    history = ValidatorReports()
    assert not history.restore_finish(BASE, NEXT_SESSION, FINISHED)
    assert not history.restore_finish(BASE, SESSION, 'invalid')
    assert history.restore_finish(BASE, SESSION, FINISHED)
    after_restart = ValidatorReports()
    restored = after_restart._reports[REPORT]
    assert restored.status == 'report_pending'
    assert restored.finish_ack.accepted_at == FINISHED
    assert restored.recording_ids == ('recording',)
    assert after_restart.restore_finish(BASE, SESSION, FINISHED)
    assert not after_restart.restore_finish(BASE, SESSION, CREATED)
    assert len(settings[CURRENT_HISTORY_KEY]) == 1


def test_restart_delivery_at_history_limit_keeps_newer_runs_and_ack(settings):
    settings[CURRENT_HISTORY_KEY] = _serialize_reports([
        ValidatorReport(f'{BASE}/reports/old-{index}', CREATED, 'finish_unconfirmed')
        for index in range(HISTORY_LIMIT)
    ])
    history = ValidatorReports()
    assert history.restore_finish(BASE, SESSION, FINISHED, started='2026-11-11T16:00:00Z')
    assert len(ValidatorReports()._reports) == HISTORY_LIMIT
    assert ValidatorReports()._reports[REPORT].finish_ack.accepted_at == FINISHED
    assert not history.restore_finish(BASE, NEXT_SESSION, FINISHED, started='2026-11-10T16:00:00Z')


def test_expiry_keeps_unconfirmed_history_and_never_replaces_an_ack(settings):
    history = ValidatorReports()
    assert history.restore_unconfirmed(BASE, SESSION, started=CREATED)
    assert ValidatorReports()._reports[REPORT].status == 'finish_unconfirmed'
    after_restart = ValidatorReports()
    assert after_restart.restore_finish(BASE, SESSION, FINISHED)
    assert after_restart.restore_unconfirmed(BASE, SESSION, started=CREATED)
    assert ValidatorReports()._reports[REPORT].finish_ack.accepted_at == FINISHED


def test_restore_finish_requires_successful_history_save(settings, monkeypatch):
    history = ValidatorReports()
    monkeypatch.setattr(history, '_write_reports', lambda reports: False)
    assert not history.restore_finish(BASE, SESSION, FINISHED, started=CREATED)
    assert not history.restore_finish(BASE, SESSION, FINISHED, started=CREATED)
    assert history.save_failed
    assert CURRENT_HISTORY_KEY not in settings


def run(session, samples=(), **fields):
    completed = fields.get('status') == 'finished'
    return {
        'session_id': session, 'status': 'active', 'started_at': '2026-11-11T18:42:00Z',
        'process': PROCESS, 'samples': samples, 'protocol_version': '3',
        'report_available': bool(session), 'finish_acknowledged': completed,
        'last_ack': FINISHED if completed else None,
        'confirmed_run_end_ms': 20_000 if completed and fields.get('finish_reason') == 'run_ended' else None,
        **fields,
    }


def snapshot(active, **runs):
    return {'enabled': True, 'active_run_id': active, 'delivery': {'runs': runs}}


def recording(recording_id, captured_at, timer):
    path = Path(f'{recording_id}.jsonl')
    metadata = VodMetadata(
        path, 'Dice 2026-11-11 18:42:00', '2026-11-11T18:42:00', 3, 0, 1,
        run_seed=123, character_name='Dice', recording_id=recording_id, mob_kills=19,
    )
    sample = VodSnapshot(0, captured_at, {}, game_time_seconds=timer, mob_kills=19,
                         stage_ptr=500, stage_index=0)
    return ActiveRecordingState(path, metadata, (sample,), 1, RECORDING)


def client(pid=42):
    return SimpleNamespace(memory=SimpleNamespace(process_identity=lambda: f'{pid}:{FILETIME}'))


def v19_payload(session=SESSION, *, outcome='findings', sufficient=True, state='completed', reason='run_ended'):
    summary = {
        'sessionId': session, 'sessionState': state, 'closedReason': reason,
        'createdAt': CREATED, 'finishedAt': FINISHED, 'updatedAt': FINISHED,
        'rules': {'assessmentVersion': '19'},
        'assessment': {'status': outcome, 'reasons': []},
        'sensorQuality': {name: {'level': 'full', 'reason': 'fixture'} for name in
                          ('etw', 'census', 'security4663', 'boundaries', 'files', 'environment')},
        'channelAssessments': {
            'processAccess': {'status': 'inconclusive', 'reasons': [], 'findings': []},
            'environment': {'status': 'no_findings', 'reasons': []},
            'fileIntegrity': {'status': 'finding', 'reasons': [], 'expected': 13,
                              'matched': 12, 'latest': [], 'retainedFindings': []},
        },
    }
    summary['sensorQuality']['etw'].update(observationPercent=100.0, longestGapMs=0, gapCount=0,
                                           eventsLost=0, buffersLost=0, recordsDropped=0)
    projection = {key: summary[key] for key in ('sessionId', 'sessionState', 'closedReason', 'finishedAt', 'updatedAt')}
    projection.update({
        'projectionVersion': '1', 'assessmentVersion': '19',
        'lifecycle': 'report_ready' if state == 'completed' and reason == 'run_ended' else 'interrupted',
        'observation': {'sufficient': sufficient, 'reasons': [] if sufficient else ['network_gap'],
                        'channels': deepcopy(summary['sensorQuality'])},
        'activity': {
            'status': 'findings', 'attribution': 'review',
            'channels': {'processAccess': 'review', 'environment': 'no_findings', 'fileIntegrity': 'finding'},
            'requestedRights': ['write_memory'], 'grantedRights': ['read_memory'], 'exercisedRights': ['write_memory'],
            'security': {'readThrough': 'exhausted', 'reads': 0, 'writes': 1, 'moduleReads': 0,
                         'carriedUnknown': 0, 'sharedPrevious': 0, 'detailOmitted': 0,
                         'issues': ['target_unverified'], 'claimsConsistent': True, 'verifiedExpected': [],
                         'residualScope': 'unknown', 'unresolvedCurrentReads': None, 'unresolvedCarriedReads': None},
            'findings': ['file_mismatch'],
        },
        'imageLoad': {'status': 'partial', 'negotiated': True, 'routeStatus': 'reported_partial',
                      'observedThroughMs': 14998, 'confirmedRunEndMs': 15000, 'terminalUncertaintyMs': 2,
                      'loaded': 0, 'unloaded': 0, 'retainedModuleGroups': 0, 'positiveEvidence': False,
                      'loss': {'modulesOmitted': 0, 'dropped': 1, 'decodeErrors': 0, 'unassigned': 0}},
        'eligibility': {'status': 'not_favorable', 'assessmentStatus': outcome, 'reasons': [], 'quality': None},
    })
    return summary, projection


@pytest.mark.parametrize('revision', ['r1', 'catalogue-20261220.2', 'x'*64, None])
def test_catalogue_revision_validated_report_survives_offline_history(revision):
    from ui.validator_reports import report_details
    summary, projection = v19_payload()
    if revision is not None:
        summary['rules']['catalogueRevision'] = revision
    parsed = _report_result(summary, SESSION, projection)
    assert parsed is not None and parsed['catalogue_revision'] == revision
    report = ValidatorReport(REPORT, CREATED, **parsed)
    saved = _serialize_reports([report])
    restored = _read_history(deepcopy(saved))[REPORT]
    assert restored.catalogue_revision == revision
    assert restored.result == projection and restored.status == 'report_saved'
    assert (revision or 'Unknown') in report_details(restored)
    assert 'Catalogue revision:' not in report_details(restored, detailed=False)
    # Schema and assessment identifiers never stand in for absent data IDs.
    summary['rules'].pop('catalogueRevision', None)
    summary['rules']['catalogueVersion'] = '9'
    assert _report_result(summary, SESSION, projection)['catalogue_revision'] is None


@pytest.mark.parametrize('revision', ['', 'x'*65, '<bad>', 9, 'r1\n'])
def test_catalogue_revision_rejects_malformed_live_id_and_bounds_history(revision):
    summary, projection = v19_payload()
    summary['rules']['catalogueRevision'] = revision
    assert _report_result(summary, SESSION, projection) is None
    report = ValidatorReport(REPORT, CREATED, **_report_result(v19_payload()[0], SESSION, projection))
    saved = _serialize_reports([report])
    saved[0]['catalogue_revision'] = revision
    assert _read_history(saved)[REPORT].catalogue_revision is None


def favorable_payload():
    summary, projection = v19_payload(outcome='no_findings')
    projection['activity'].update(status='no_findings', attribution='resolved', findings=[],
                                  channels=dict.fromkeys(projection['activity']['channels'], 'no_findings'),
                                  exercisedRights=[])
    projection['activity']['security'].update(writes=0, issues=[], residualScope='none',
                                              unresolvedCurrentReads=0, unresolvedCarriedReads=0)
    projection['eligibility'].update(status='favorable', quality='full')
    summary['channelAssessments']['processAccess']['status'] = 'no_findings'
    summary['channelAssessments']['fileIntegrity'].update(status='no_findings', matched=13)
    return summary, projection


def test_recording_link_survives_restart_and_same_seed_does_not_link_old_attempt(settings):
    history = ValidatorReports()
    before_restart = run('old', ((10, 500, 0, 100), (11, 500, 0, 101)))
    after_restart = run('new', ((11.3, 500, 0, .3), (12.3, 500, 0, 1.3)))
    history.refresh(snapshot('new', old=before_restart, new=after_restart), BASE)
    state = recording('new-recording', 11.8, .8)
    history.observe_recording(state, client(), client())
    history.refresh(snapshot('new', old=before_restart, new=after_restart), force=True)
    assert history.for_recording('new-recording').url.endswith('/new')
    assert history.for_recording('new-recording').name == 'Dice'
    assert next(report for report in history.recent() if report.url.endswith('/old')).recording_ids == ()
    assert 'process' not in repr(settings[CURRENT_HISTORY_KEY])
    assert 'samples' not in repr(settings[CURRENT_HISTORY_KEY])

    reloaded = ValidatorReports()
    assert reloaded.for_recording('new-recording').status == 'finish_unconfirmed'
    renamed = replace(state.metadata, name='My tournament run')
    assert any(report.name == 'My tournament run' and report.kills == 19 for report in reloaded.recent([renamed]))
    for count_label in ('1M', '1.15M'):
        finalized = replace(state.metadata, name=f'Dice {count_label} {state.metadata.created_label}',
                            mob_kills=1_150_000)
        assert any(report.name == 'Dice' and report.kills == 1_150_000
                   for report in reloaded.recent([finalized]))


def test_background_save_does_not_block_refresh_and_final_save_keeps_latest_status(settings, monkeypatch):
    save = config.update_config
    entered = threading.Event()
    release = threading.Event()
    writes = []

    def blocked_save(mutate):
        writes.append(threading.current_thread().name)
        if len(writes) == 1:
            entered.set()
            assert release.wait(2)
        return save(mutate)

    monkeypatch.setattr(config, 'update_config', blocked_save)
    history = ValidatorReports(save_in_background=True)
    history.refresh(snapshot('run', run=run('one')), BASE)
    try:
        assert entered.wait(1)
        history.refresh(snapshot(None, run=run('one', status='finished', finish_reason='run_ended')), BASE)
        assert history.live().status == 'report_pending'
        assert CURRENT_HISTORY_KEY not in settings
        assert writes == ['ValidatorHistorySave']
    finally:
        release.set()
    history.save(force=True)
    assert settings[CURRENT_HISTORY_KEY][0]['status'] == 'report_pending'
    assert len(writes) == 2


def test_recording_requires_same_process_and_bracketing_samples(settings):
    history = ValidatorReports()
    current = run('one', ((10, 500, 0, 2), (11, 500, 0, 3)))
    history.refresh(snapshot('current', current=current), BASE)
    history.observe_recording(recording('other-process', 10.5, 2.5), client(43), client(43))
    history.observe_recording(recording('earlier', 9.5, 2.5), client(), client())
    history.observe_recording(recording('restarted', 10.5, .2), client(), client())
    history.refresh(snapshot('current', current=current))
    assert history.live().recording_ids == ()
    assert len(history.recent()) == 1


def test_pending_enrollment_does_not_offer_previous_link_and_final_status_is_retained(settings):
    history = ValidatorReports()
    ended = run('ended', status='finished', finish_requested=True, finish_reason='run_ended', partial=True)
    history.refresh(snapshot(None, ended=ended), BASE)
    assert history.live().status == 'report_pending'
    history.refresh(snapshot('next', ended=ended, next=run(None, status='enrolling')), force=True)
    assert history.live().status == 'enrolling' and not history.live().url
    restored = ValidatorReports().recent()
    assert len(restored) == 1 and restored[0].status == 'report_pending' and not restored[0].partial


def test_short_attempt_keeps_current_link_and_prefers_prior_report_after_restart(settings):
    history = ValidatorReports()
    completed = run('completed', status='finished', finish_reason='run_ended', observed_ms=6000)
    quick = run('quick', observed_ms=0, started_at='2026-11-11T18:43:00Z')
    history.refresh(snapshot('quick', completed=completed, quick=quick), BASE, force=True)
    assert history.live().url.endswith('/quick')
    assert history.live().hidden_by_default
    assert next(report for report in ValidatorReports().recent() if report.url.endswith('/quick')).hidden_by_default

    pending = dict(quick, status='finish_pending', finish_requested=True, finish_reason='context_lost', observed_ms=14999)
    history.refresh(snapshot(None, completed=completed, quick=pending), force=True)
    assert history.live().url.endswith('/completed')
    assert history.recent()[0].hidden_by_default

    long = run('long', status='finished', finish_reason='context_lost', finish_requested=True,
               observed_ms=15000, started_at=pending['started_at'])
    ended = dict(pending, status='finished', finish_acknowledged=True, last_ack=FINISHED)
    history.refresh(snapshot(None, completed=completed, quick=ended, long=long), force=True)
    restored = ValidatorReports().recent()
    assert [report.url.rsplit('/', 1)[-1] for report in restored if not report.hidden_by_default] == ['long', 'completed']
    assert history.live().url.endswith('/long')


def test_short_restarts_do_not_displace_visible_history(settings):
    settings[HISTORY_KEY] = [{'url': f'{BASE}/v2/sessions/legacy', 'started': '2026-11-11T18:00:00Z',
                              'status': 'interrupted'}]
    history = ValidatorReports()
    assert history.recent()[0].hidden_by_default
    completed = run('completed', status='finished', finish_reason='run_ended', observed_ms=45000)
    restarts = {
        f'restart-{index}': run(f'restart-{index}', status='finished', finish_reason='context_lost',
                                observed_ms=3000, started_at='2026-11-11T18:43:00Z')
        for index in range(HISTORY_LIMIT)
    }
    history.refresh(snapshot(None, completed=completed, **restarts), BASE, force=True)
    assert len(history.recent()) == HISTORY_LIMIT
    assert history.live().url.endswith('/completed')
    assert [report.url.rsplit('/', 1)[-1] for report in ValidatorReports().recent()
            if not report.hidden_by_default] == ['completed']


def test_provisional_sessions_never_write_history_and_recording_links_wait_for_eligibility(settings):
    history = ValidatorReports()
    samples = ((10, 500, 0, 2), (11, 500, 0, 3))
    current = run('current', samples, observed_ms=14999, local_report_available=True, report_available=False)
    history.refresh(snapshot('first', first=current), BASE, force=True)
    history.observe_recording(recording('recording', 10.5, 2.5), client(), client())
    history.refresh(snapshot('first', first=current), force=True)
    assert history.live().status == 'active' and not history.live().url
    assert history.recent() == ()
    assert history.for_recording('recording') is None
    assert CURRENT_HISTORY_KEY not in settings

    qualified = dict(current, report_available=True, local_report_available=True, observed_ms=15000)
    history.refresh(snapshot('first', first=qualified), force=True)
    assert history.live().url.endswith('/current')
    assert history.for_recording('recording').url.endswith('/current')

    interrupted = dict(qualified, status='finished', finish_acknowledged=True, last_ack=FINISHED,
                       finish_reason='context_lost')
    short = run('short', status='finished', finish_reason='run_ended', observed_ms=5000,
                local_report_available=False, report_available=False)
    finding = run('finding', status='finished', finish_reason='context_lost', observed_ms=3000,
                  local_report_available=True)
    history.refresh(snapshot(None, first=interrupted, short=short, finding=finding), force=True)
    reloaded = ValidatorReports().recent()
    assert {report.url.rsplit('/', 1)[-1] for report in reloaded} == {'current', 'finding'}
    assert all(report.status == 'interrupted' and not report.hidden_by_default for report in reloaded)


def test_v3_status_is_live_before_ack_and_fast_restart_recordings_remain_independent(settings):
    history = ValidatorReports()
    enrolling = run(None, status='enrolling', protocol_version='3', report_available=False)
    history.refresh({**snapshot('first', first=enrolling), 'state': 'observing'}, BASE, force=True)
    assert history.live().status == 'active' and history.live().url == ''
    assert history.recent() == () and CURRENT_HISTORY_KEY not in settings
    first = run('first', ((10, 500, 0, 2), (11, 500, 0, 3)),
                protocol_version='3', report_available=False)
    second = run('second', ((12, 500, 0, .2), (13, 500, 0, 1.2)),
                 protocol_version='3', report_available=False)
    history.refresh(snapshot('first', first=first), BASE, force=True)
    assert history.live().status == 'active' and history.live().url == ''
    assert history.recent() == () and CURRENT_HISTORY_KEY not in settings
    history.observe_recording(recording('first-recording', 10.5, 2.5), client(), client())
    history.refresh(snapshot('second', first=first, second=second), force=True)
    history.observe_recording(recording('second-recording', 12.5, .7), client(), client())
    history.refresh(snapshot('second', first=first, second=second), force=True)
    assert history.for_recording('first-recording') is None
    assert history.for_recording('second-recording') is None
    # A legacy local availability flag cannot substitute for the v3 server ACK.
    first['local_report_available'] = True
    history.refresh(snapshot('second', first=first, second=second), force=True)
    assert history.recent() == () and CURRENT_HISTORY_KEY not in settings
    second['report_available'] = True
    history.refresh(snapshot('second', first=first, second=second), force=True)
    assert history.for_recording('second-recording').url == f'{BASE}/reports/second'
    assert history.for_recording('first-recording') is None
    first['report_available'] = True
    history.refresh(snapshot('second', first=first, second=second), force=True)
    restored = ValidatorReports()
    assert restored.for_recording('first-recording').url == f'{BASE}/reports/first'
    assert restored.for_recording('second-recording').url == f'{BASE}/reports/second'


def test_v3_completion_requires_acknowledged_run_end_including_zero(settings):
    history = ValidatorReports()
    no_confirmation = run('interrupted', protocol_version='3', report_available=True,
                          status='finished', finish_reason='run_ended', confirmed_run_end_ms=None)
    zero_confirmation = run('zero', protocol_version='3', report_available=True,
                            status='finished', finish_reason='run_ended', confirmed_run_end_ms=0)
    v2 = run('legacy', status='finished', finish_reason='run_ended', protocol_version='2')
    history.refresh(snapshot(None, interrupted=no_confirmation, zero=zero_confirmation, legacy=v2), BASE,
                    persist=False)
    history.save(force=True)
    reports = {report.url.rsplit('/', 1)[-1]: report for report in ValidatorReports().recent()}
    assert reports['interrupted'].status == 'interrupted'
    assert reports['zero'].status == 'report_pending'
    assert 'legacy' not in reports


def test_v3_finalizing_survives_reload_and_requires_a_matching_pinned_report(settings):
    release = threading.Event()
    summary, projection = v19_payload()

    def fetch(url):
        assert url == REPORT
        assert threading.current_thread() is not threading.main_thread()
        assert release.wait(2)
        return _report_result(summary, SESSION, projection)

    current = run(SESSION, ((10, 500, 0, 2), (11, 500, 0, 3)), protocol_version='3', report_available=True,
                  partial=True, observed_ms=20000)
    history = ValidatorReports(fetch_report=fetch)
    history.refresh(snapshot('first', first=current), BASE, force=True)
    assert history.live().status == 'active' and not history.live().partial
    history.observe_recording(recording('capture', 10.5, 2.5), client(), client())
    pending = dict(current, status='retrying', finish_requested=True, finish_reason='run_ended')
    history.refresh(snapshot(None, first=pending), force=True)
    assert history.live().status == 'finish_pending' and history._lookup is None
    ack = dict(pending, status='finished', confirmed_run_end_ms=20000,
               finish_acknowledged=True, last_ack=FINISHED)
    try:
        history.refresh(snapshot(None, first=ack), force=True)
        job = history._lookup[1]
        assert not job.done()
        assert history.live().status == 'report_pending'
        assert ValidatorReports().for_recording('capture').status == 'report_pending'
    finally:
        release.set()
    job.result(timeout=2)
    history.refresh(snapshot(None, first=ack), force=True)
    result = history.live()
    assert result.status == 'report_ready' and result.assessment == 'findings' and result.observation_sufficient
    assert result.activity == (('processAccess', 'review'), ('environment', 'no_findings'), ('fileIntegrity', 'finding'))
    assert result.result == projection
    assert ValidatorReports().for_recording('capture') == replace(result, status='report_saved')

    legacy_summary = dict(summary, rules={'assessmentVersion': '18'})
    assert _report_result(legacy_summary, SESSION, projection) is None
    assert _report_result(legacy_summary, SESSION, None) is None


@pytest.mark.parametrize(('section', 'field', 'value'), [
    ('result', 'sessionId', '00000000-0000-0000-0000-000000000000'),
    ('summary', 'sessionId', '00000000-0000-0000-0000-000000000000'),
    ('result', 'assessmentVersion', '18'),
    ('summary', 'rules', {'assessmentVersion': '18'}),
    ('result', 'projectionVersion', '2'),
    ('result', 'lifecycle', 'collecting'),
    ('result', 'finishedAt', '2026-11-11T18:42:59Z'),
    ('result', 'updatedAt', '2026-11-11T18:43:00'),
    ('summary', 'createdAt', '2026-11-11T19:00:00Z'),
    ('result', 'closedReason', 'user_stopped'),
    ('result', 'sessionState', 'active'),
    ('result', 'imageLoad', []),
    ('summary', 'assessment', {'status': 'inconclusive'}),
])
def test_v19_rejects_mismatched_or_malformed_projection(section, field, value):
    summary, projection = v19_payload()
    (summary if section == 'summary' else projection)[field] = value
    assert _report_result(summary, SESSION, projection) is None


@pytest.mark.parametrize('damage', ['extra_private', 'bad_count', 'bad_loss', 'bad_scope', 'missing_etw'])
def test_v19_nested_projection_is_strict_and_allowlisted(damage):
    summary, projection = v19_payload()
    if damage == 'extra_private':
        projection['activity']['security']['rawRecordId'] = 123
    elif damage == 'bad_count':
        projection['activity']['security']['reads'] = -1
    elif damage == 'bad_loss':
        projection['imageLoad']['loss']['dropped'] = 'unknown'
    elif damage == 'bad_scope':
        projection['activity']['security']['verifiedExpected'] = [{'scope': 'arbitrary', 'currentReads': 1, 'carriedReads': 0}]
    else:
        del projection['observation']['channels']['etw']['eventsLost']
        del summary['sensorQuality']['etw']['eventsLost']
    assert _report_result(summary, SESSION, projection) is None


def test_v19_consumes_decisions_without_recomputing_from_legacy_assessment_or_levels():
    summary, projection = v19_payload(outcome='no_findings', sufficient=False)
    assert _report_result(summary, SESSION) is None
    result = _report_result(summary, SESSION, projection)
    assert result['observation_sufficient'] is False
    assert result['result']['eligibility']['status'] == 'not_favorable'
    projection['eligibility']['status'] = 'favorable'
    assert _report_result(summary, SESSION, projection) is None
    projection['observation']['sufficient'] = True
    assert _report_result(summary, SESSION, projection) is None  # conflicting activity
    projection['activity'].update(status='no_findings', attribution='resolved', findings=[],
                                  channels=dict.fromkeys(projection['activity']['channels'], 'no_findings'))
    projection['eligibility'].update(quality='qualified')
    projection['activity']['security'].update(writes=0, issues=[], residualScope='none',
                                               unresolvedCurrentReads=0, unresolvedCarriedReads=0)
    projection['activity']['exercisedRights'] = []
    projection['observation']['reasons'] = []
    summary['channelAssessments']['processAccess']['status'] = 'no_findings'
    summary['channelAssessments']['fileIntegrity'].update(status='no_findings', matched=13)
    assert _report_result(summary, SESSION, projection)['result']['eligibility']['status'] == 'favorable'


@pytest.mark.parametrize(('path', 'value'), [
    (('activity', 'exercisedRights'), ['write_memory']),
    (('activity', 'status'), 'review'),
    (('activity', 'attribution'), 'unknown'),
    (('activity', 'channels', 'processAccess'), 'use_observed'),
    (('activity', 'channels', 'environment'), 'finding'),
    (('activity', 'channels', 'fileIntegrity'), 'pending'),
    (('eligibility', 'assessmentStatus'), 'inconclusive'),
    (('observation', 'sufficient'), False),
    *[(('observation', 'channels', channel, 'level'), 'limited')
      for channel in ('etw', 'census', 'security4663', 'files', 'environment', 'boundaries')],
])
def test_contradictory_favorable_result_is_rejected_live_and_on_restore(settings, path, value):
    summary, projection = favorable_payload()
    assert _report_result(summary, SESSION, projection) is not None
    row = projection
    for key in path[:-1]:
        row = row[key]
    row[path[-1]] = value
    summary['sensorQuality'] = deepcopy(projection['observation']['channels'])
    summary['assessment']['status'] = projection['eligibility']['assessmentStatus']
    assert _report_result(summary, SESSION, projection) is None

    # The stored projection is revalidated independently of the network summary.
    stored = ValidatorReport(REPORT, CREATED, 'report_ready', recording_ids=('capture',), result=projection)
    assert ValidatorReports._write_reports((stored,))
    report = ValidatorReports().for_recording('capture')
    assert report.url == REPORT and report.status == 'report_unconfirmed'
    assert report.result is None and report.assessment is None


@pytest.mark.parametrize('damage', ['summary_finding', 'grade_mismatch', 'eligibility_reason', 'incomplete_query',
                                    'unknown_residual', 'omitted_detail'])
def test_favorable_rejects_additional_explicit_contradictions(damage):
    summary, projection = favorable_payload()
    security = projection['activity']['security']
    if damage == 'summary_finding':
        summary['channelAssessments']['fileIntegrity']['status'] = 'finding'
    elif damage == 'grade_mismatch':
        summary['assessment']['quality'] = 'qualified'
    elif damage == 'eligibility_reason':
        projection['eligibility']['reasons'] = ['network_gap']
    elif damage == 'incomplete_query':
        security['readThrough'] = 'row_budget'
    elif damage == 'unknown_residual':
        security['unresolvedCurrentReads'] = None
    else:
        security['detailOmitted'] = 1
    assert _report_result(summary, SESSION, projection) is None


@pytest.mark.parametrize('damage', ['unreported_read', 'uncredited_read', 'uncredited_carry', 'overcredited_read'])
def test_favorable_read_accounting_consistency_live_and_restored(settings, damage):
    summary, projection = favorable_payload()
    security = projection['activity']['security']
    if damage == 'unreported_read':
        security['reads'] = 1
        security['verifiedExpected'] = [{'scope': 'observer_module', 'currentReads': 1, 'carriedReads': 0}]
    elif damage == 'uncredited_carry':
        security['carriedUnknown'] = 1
    else:
        security['reads'] = 1
        projection['activity']['exercisedRights'] = ['read_memory']
        projection['activity']['channels']['processAccess'] = 'use_observed'
        if damage == 'overcredited_read':
            security['verifiedExpected'] = [{'scope': 'observer_module', 'currentReads': 2, 'carriedReads': 0}]
    assert _report_result(summary, SESSION, projection) is None
    report = ValidatorReport(REPORT, CREATED, 'report_ready', recording_ids=('capture',), result=projection)
    assert ValidatorReports._write_reports((report,))
    restored = ValidatorReports().for_recording('capture')
    assert restored.url == REPORT and restored.result is None
    assert restored.assessment is None and restored.status == 'report_unconfirmed'


def initial_gap_payload(ns):
    summary, projection = favorable_payload()
    projection['observation']['channels']['security4663'].update(
        level='minor_gaps', reason=f'audit_initial_gap_ns_{ns}')
    summary['sensorQuality'] = deepcopy(projection['observation']['channels'])
    projection['activity']['security']['issues'] = ['late_attachment']
    projection['eligibility']['quality'] = 'qualified'
    return summary, projection


@pytest.mark.parametrize('ns', [1, 10_000_000_000])
def test_first_play_qualified_result_survives_lookup_and_reload(settings, ns):
    summary, projection = initial_gap_payload(ns)
    save_pending_ack(settings)['recording_ids'] = ['capture']
    result = _report_result(summary, SESSION, projection)
    assert result is not None
    restored = ValidatorReports(fetch_report=Mock(return_value=result))
    idle = {'enabled': False}
    restored.refresh(idle, '', resume_base=BASE, force=True)
    restored._lookup.job.result(timeout=2)
    restored.refresh(idle, '', resume_base=BASE, force=True)
    assert restored.for_recording('capture').status == 'report_ready'
    assert ValidatorReports().for_recording('capture').result == projection


@pytest.mark.parametrize('ns', [0, '01', 10_000_000_001, 'unknown', '-1'])
def test_invalid_initial_gap_cannot_qualify(ns):
    summary, projection = initial_gap_payload(ns)
    assert _report_result(summary, SESSION, projection) is None


def test_initial_gap_requires_qualified_grade_and_late_attachment():
    summary, projection = initial_gap_payload(1)
    projection['eligibility']['quality'] = 'full'
    assert _report_result(summary, SESSION, projection) is None
    projection['eligibility']['quality'] = 'qualified'
    projection['activity']['security']['issues'] = []
    assert _report_result(summary, SESSION, projection) is None


def test_qualified_favorable_result_accepts_observed_read_and_granted_write():
    summary, projection = favorable_payload()
    projection['observation']['channels']['etw']['level'] = 'minor_gaps'
    summary['sensorQuality'] = deepcopy(projection['observation']['channels'])
    projection['activity']['exercisedRights'] = ['read_memory']
    projection['activity']['grantedRights'] = ['write_memory']
    projection['activity']['channels']['processAccess'] = 'use_observed'
    projection['activity']['security']['reads'] = 1
    projection['activity']['security']['verifiedExpected'] = [
        {'scope': 'observer_module', 'currentReads': 1, 'carriedReads': 0},
    ]
    projection['eligibility']['quality'] = 'qualified'
    result = _report_result(summary, SESSION, projection)
    assert result['result']['eligibility'] == projection['eligibility']


@pytest.mark.parametrize(('state', 'reason', 'status'), [
    ('interrupted', 'inactivity_timeout', 'expired'),
    ('interrupted', 'user_stopped', 'interrupted'),
    ('completed', 'user_stopped', 'interrupted'),
])
def test_v19_interruption_retains_nonfavorable_server_details(state, reason, status):
    summary, projection = v19_payload(state=state, reason=reason, sufficient=False)
    if status == 'expired':
        # Expiry is stamped after the last observed progress.
        summary['updatedAt'] = projection['updatedAt'] = '2026-11-11T18:42:00Z'
    result = _report_result(summary, SESSION, projection)
    assert result['status'] == status
    assert result['result']['activity']['findings'] == ['file_mismatch']


@pytest.mark.parametrize('reply, expected', [('missing', 'report_unavailable'), (None, 'report_unconfirmed')])
def test_v3_lookup_is_bounded_and_preserves_distinct_failure_status(settings, monkeypatch, reply, expected):
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0, 0))
    fetch = Mock(return_value=reply)
    history = ValidatorReports(fetch_report=fetch)
    ack = run(SESSION, protocol_version='3', report_available=True, status='finished', finish_requested=True,
              finish_reason='run_ended', confirmed_run_end_ms=20_000)
    ended = snapshot(None, last=ack)
    history.refresh(ended, BASE, force=True)
    for _ in range(2):
        history._lookup[1].result(timeout=2)
        history.refresh(ended, force=True)
    history.refresh(ended, force=True)
    assert fetch.call_count == 2 and history.live().status == expected
    assert ValidatorReports().recent()[0].status == expected


def test_v3_short_finish_without_public_report_stays_linkless(settings):
    fetch = Mock()
    history = ValidatorReports(fetch_report=fetch)
    ack = run('short', status='finished', protocol_version='3', finish_requested=True, finish_reason='run_ended',
              confirmed_run_end_ms=5_000, report_available=False, observed_ms=5_000)
    history.refresh(snapshot(None, short=ack), BASE, force=True)
    assert history.live().status == 'report_unavailable' and not history.live().url
    assert history.recent() == () and CURRENT_HISTORY_KEY not in settings
    fetch.assert_not_called()


@pytest.mark.parametrize(('acknowledgment', 'accepted_at'), [
    (False, FINISHED), (None, FINISHED), (1, FINISHED),
    (True, None), (True, 'malformed'), (True, '2026-11-11T18:43:00'),
    (True, '2026-11-11T18:43Z'), (True, '2026-11-11T18:43:00+00:00'),
])
def test_v3_no_finish_ack_never_starts_result_lookup(settings, acknowledgment, accepted_at):
    fetch = Mock()
    history = ValidatorReports(fetch_report=fetch)
    ended = run(SESSION, status='finished', protocol_version='3', finish_requested=True,
                finish_acknowledged=acknowledgment, last_ack=accepted_at,
                confirmed_run_end_ms=20_000, report_available=True, finish_reason='run_ended')
    history.refresh(snapshot(None, ended=ended), BASE, force=True)
    assert history.live().status == 'finish_unconfirmed' and history._lookup is None
    assert 'finish_ack' not in settings[CURRENT_HISTORY_KEY][0]
    fetch.assert_not_called()


def test_acknowledged_stop_keeps_interruption_and_can_receive_public_details(settings, monkeypatch):
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0, 0))
    summary, projection = v19_payload(state='interrupted', reason='user_stopped', sufficient=False)
    completed_summary, completed_projection = v19_payload()
    fetch = Mock(side_effect=[
        _report_result(completed_summary, SESSION, completed_projection),
        _report_result(summary, SESSION, projection),
    ])
    history = ValidatorReports(fetch_report=fetch)
    ended = run(SESSION, status='finished', protocol_version='3', finish_requested=True, finish_acknowledged=True,
                report_available=True, finish_reason='user_stopped', observed_ms=20_000, last_ack=FINISHED)
    state = snapshot(None, ended=ended)
    history.refresh(state, BASE, force=True)
    history._lookup[1].result(timeout=2)
    history.refresh(state, force=True)
    assert history.live().status == 'interrupted' and history.live().result is None
    history._lookup[1].result(timeout=2)
    history.refresh(state, force=True)
    assert history.live().status == 'interrupted' and history.live().result == projection
    assert ValidatorReports().recent()[0] == history.live()
    assert fetch.call_count == 2


def test_v19_projection_must_match_the_known_finish_ack_timestamp(settings, monkeypatch):
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0,))
    summary, projection = v19_payload()
    fetch = Mock(return_value=_report_result(summary, SESSION, projection))
    history = ValidatorReports(fetch_report=fetch)
    ended = run(SESSION, status='finished', protocol_version='3', finish_requested=True, finish_acknowledged=True,
                confirmed_run_end_ms=20_000, report_available=True, finish_reason='run_ended',
                last_ack='2026-11-11T18:43:01Z')
    state = snapshot(None, ended=ended)
    history.refresh(state, BASE, force=True)
    history._lookup[1].result(timeout=2)
    history.refresh(state, force=True)
    assert history.live().status == 'report_unconfirmed' and history.live().result is None


@pytest.fixture
def report_server():
    routes, requests = {}, []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append((self.path, self.headers.get('Accept')))
            route = routes.get(self.path)
            if route is None:
                self.send_error(404)
                return
            try:
                route(self)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # Expected if the client aborted by its deadline.

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        worker.start()
        try:
            yield f'http://localhost:{server.server_port}', routes, requests
        finally:
            server.shutdown()
            worker.join()


def report_response(handler, status, payload=None, *, location=None):
    body = json.dumps(payload).encode()
    handler.send_response(status)
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    handler.send_header('Content-Length', str(len(body)))
    if location is not None:
        handler.send_header('Location', location)
    handler.end_headers()
    handler.wfile.write(body)


def fetch_over_loopback(qtbot, url):
    network = QNetworkAccessManager()
    lookup = _HttpReportLookup(network, url, time.monotonic() + 2)
    qtbot.waitUntil(lookup.job.done, timeout=3000)
    return lookup.job.result()


def test_report_lookup_starts_with_versioned_public_endpoint_and_never_follows_redirects(
    monkeypatch, qtbot, report_server,
):
    base, routes, requests = report_server
    path = f'/prefix/v3/sessions/{SESSION}/result-v1'
    url = f'{base}/prefix/reports/{SESSION}'
    summary, projection = v19_payload()
    routes[path] = lambda handler: report_response(handler, 302, location='/redirected')
    assert fetch_over_loopback(qtbot, url) is None
    assert requests == [(path, 'application/json')]

    routes[path] = lambda handler: report_response(handler, 200, {'summary': summary, 'result': projection})
    assert fetch_over_loopback(qtbot, url)['result'] == projection

    monkeypatch.setattr('app.validator_reports.MAX_REPORT_RESPONSE', 64)
    assert fetch_over_loopback(qtbot, url) is None


@pytest.mark.parametrize('damage', ['duplicate_result', 'extra_field', 'unearned_grade'])
def test_report_lookup_rejects_ambiguous_envelope_or_inconsistent_grade(qtbot, report_server, damage):
    base, routes, _ = report_server
    summary, projection = v19_payload()
    envelope = {'summary': summary, 'result': projection}
    if damage == 'extra_field':
        envelope['private'] = {}
    elif damage == 'unearned_grade':
        projection['eligibility']['quality'] = 'qualified'
    raw = json.dumps(envelope).encode()
    if damage == 'duplicate_result':
        raw = b'{"result":null,' + raw[1:]

    def response(handler):
        handler.send_response(200)
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    routes[f'/v3/sessions/{SESSION}/result-v1'] = response
    assert fetch_over_loopback(qtbot, f'{base}/reports/{SESSION}') is None


@pytest.mark.parametrize(('status', 'pin', 'include_projection', 'expected'), [
    (404, '18', False, 'missing'),
    (404, '19', False, 'missing'),
    (503, '18', False, None),
    (200, '18', False, None),
    (200, '18', True, None),
    (200, '19', False, None),
    (200, '19', True, 'report_ready'),
    (200, None, True, None),
])
def test_report_endpoint_never_falls_back_and_requires_v19(
    qtbot, report_server, status, pin, include_projection, expected,
):
    base, routes, requests = report_server
    legacy_path = f'/v3/sessions/{SESSION}'
    result_path = f'{legacy_path}/result-v1'
    summary, projection = v19_payload()
    summary['rules']['assessmentVersion'] = pin
    body = {'summary': summary, 'result': projection if include_projection else None}
    routes[result_path] = lambda handler: report_response(handler, status, body)
    routes[legacy_path] = lambda handler: report_response(handler, 200, {'summary': summary})
    result = fetch_over_loopback(qtbot, f'{base}/reports/{SESSION}')
    assert (result['status'] if isinstance(result, dict) else result) == expected
    assert requests == [(result_path, 'application/json')]


@pytest.mark.parametrize('pin', [*map(str, range(1, 19)), '20', 19, None])
def test_report_rejects_every_unsupported_summary_pin_even_with_current_projection(pin):
    summary, projection = v19_payload()
    summary['rules']['assessmentVersion'] = pin
    assert _report_result(summary, SESSION, projection) is None


def acknowledged_run(session, **fields):
    return run(session, protocol_version='3', report_available=True, status='finished', finish_requested=True,
               finish_reason='run_ended', confirmed_run_end_ms=20_000, **fields)


@pytest.mark.parametrize('stall', ['headers', 'body'])
def test_http_deadline_aborts_stalled_lookup_and_next_report_succeeds(
    settings, monkeypatch, qtbot, report_server, stall,
):
    monkeypatch.setattr('app.validator_reports.REPORT_LOOKUP_TIMEOUT', 0.4)
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0,))
    base, routes, requests = report_server
    legacy_path = f'/v3/sessions/{SESSION}'
    path = f'{legacy_path}/result-v1'
    next_path = f'/v3/sessions/{NEXT_SESSION}/result-v1'
    summary, projection = v19_payload()
    next_summary, next_projection = v19_payload(NEXT_SESSION)
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def delayed(handler):
        if stall == 'body':
            raw = json.dumps({'summary': summary, 'result': projection}).encode()
            handler.send_response(200)
            handler.send_header('Content-Type', 'application/json')
            handler.send_header('Content-Length', str(len(raw) + 1))
            handler.end_headers()
            handler.wfile.write(raw)
        started.set()
        try:
            if release.wait(3) and stall == 'headers':
                report_response(handler, 200, {'summary': summary, 'result': projection})
        finally:
            finished.set()

    routes[path] = delayed
    routes[next_path] = lambda handler: report_response(
        handler, 200, {'summary': next_summary, 'result': next_projection},
    )
    history = ValidatorReports()
    old = snapshot(None, old=acknowledged_run(SESSION))
    both = snapshot(None, old=acknowledged_run(SESSION), new=acknowledged_run(
        NEXT_SESSION, started_at='2026-11-11T18:42:01Z',
    ))
    try:
        history.refresh(old, base, force=True)
        expired = history._lookup
        qtbot.waitUntil(started.is_set, timeout=1500)
        assert not expired.job.done()
        qtbot.waitUntil(expired.job.done, timeout=1500)
        assert expired.job.result() is None
        assert expired.transport._reply is None
        history.refresh(both, force=True)
        assert history._lookup.url.endswith(NEXT_SESSION)
        qtbot.waitUntil(history._lookup.job.done, timeout=1500)
        history.refresh(both, force=True)
        assert history.live().status == 'report_ready' and history.live().result == next_projection
        release.set()
        qtbot.waitUntil(finished.is_set, timeout=1500)
        history.refresh(both, force=True)
        old_report = next(report for report in history.recent() if report.url.endswith(SESSION))
        assert old_report.status == 'report_unconfirmed' and old_report.result is None
        assert [request_path for request_path, _ in requests] == [path, next_path]
    finally:
        release.set()


def test_expired_injection_slot_drops_late_result_without_spawning_workers(settings, monkeypatch):
    now = 100
    monkeypatch.setattr('app.validator_reports.time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0,))
    release = threading.Event()
    summary, projection = v19_payload()
    next_summary, next_projection = v19_payload(NEXT_SESSION)

    def blocked(url):
        if url.endswith(SESSION):
            assert release.wait(3)
            return _report_result(summary, SESSION, projection)
        return _report_result(next_summary, NEXT_SESSION, next_projection)

    fetch = Mock(side_effect=blocked)
    history = ValidatorReports(fetch_report=fetch)
    old = snapshot(None, old=acknowledged_run(SESSION))
    both = snapshot(None, old=acknowledged_run(SESSION), new=acknowledged_run(NEXT_SESSION))
    try:
        history.refresh(old, BASE, force=True)
        expired = history._lookup
        now = expired.deadline + 1
        for _ in range(10):
            history.refresh(both, force=True)
            assert history._lookup is None
        release.set()
        assert expired.job.result(timeout=2) is None
        assert fetch.call_count == 1
        history.refresh(both, force=True)
        history._lookup.job.result(timeout=2)
        history.refresh(both, force=True)
        assert history._reports[REPORT].status == 'report_unconfirmed'
        assert history._reports[f'{BASE}/reports/{NEXT_SESSION}'].status == 'report_ready'
    finally:
        release.set()


def test_stale_active_response_stays_pending_and_retries_for_terminal_result(settings, monkeypatch):
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0, 0))
    summary, projection = v19_payload()
    stale_summary = dict(summary, sessionState='active', finishedAt=None, closedReason=None, freshness='stale')
    stale_result = dict(projection, sessionState='active', finishedAt=None, closedReason=None, lifecycle='collecting')
    fetch = Mock(side_effect=[
        _report_result(stale_summary, SESSION, stale_result),
        _report_result(summary, SESSION, projection),
    ])
    ack = run(SESSION, protocol_version='3', report_available=True, status='finished', finish_requested=True,
              finish_reason='run_ended', confirmed_run_end_ms=20_000)
    ended = snapshot(None, last=ack)
    history = ValidatorReports(fetch_report=fetch)
    history.refresh(ended, BASE, force=True)
    history._lookup[1].result(timeout=2)
    history.refresh(ended, force=True)
    assert history.live().status == 'report_pending' and history.live().result is None
    history._lookup[1].result(timeout=2)
    history.refresh(ended, force=True)
    assert history.live().status == 'report_ready' and history.live().result == projection


def test_inflight_result_from_previous_receiver_is_discarded(settings):
    summary, projection = v19_payload()
    fetch = Mock(return_value=_report_result(summary, SESSION, projection))
    history = ValidatorReports(fetch_report=fetch)
    ack = run(SESSION, protocol_version='3', report_available=True, status='finished', finish_requested=True,
              finish_reason='run_ended', confirmed_run_end_ms=20_000)
    history.refresh(snapshot(None, last=ack), BASE, force=True)
    history._lookup[1].result(timeout=2)
    history.refresh(snapshot(None), 'https://different.example', force=True)
    assert history.recent()[0].status == 'report_pending'
    assert history.recent()[0].result is None and history._lookup is None


@dataclass
class OldValidatorReport:
    # Constructor shape consumed by the pre-v19 history parser.
    url: str
    started: str
    status: str
    partial: bool = False
    recording_ids: tuple[str, ...] = ()
    name: str | None = None
    kills: int | None = None
    short_attempt: bool | None = None


def seed_previous_history(settings, report, *, result=None, **metadata):
    row = {key: getattr(report, key) for key in OldValidatorReport.__dataclass_fields__}
    row['status'] = {
        'report_ready': 'finished', 'report_pending': 'finish_unconfirmed',
        'report_unconfirmed': 'finish_unconfirmed', 'report_unavailable': 'failed',
    }.get(report.status, report.status)
    settings.setdefault(HISTORY_KEY, []).append(row)
    if result is not None:
        metadata['result'] = result
    if metadata or row['status'] != report.status:
        settings.setdefault(HISTORY_RESULTS_KEY, {'version': 1, 'entries': {}})['entries'][report.url] = {
            'started': report.started, 'legacyStatus': row['status'], 'status': report.status, **metadata,
        }


def test_history_round_trip_and_old_rewrite_preserve_associations(settings):
    summary, projection = v19_payload()
    v19 = ValidatorReport(REPORT, CREATED, recording_ids=('first',), name='Dice', kills=100,
                          **_report_result(summary, SESSION, projection))
    seed_previous_history(settings, v19, result=projection)
    legacy = ValidatorReport(f'{BASE}/reports/{NEXT_SESSION}', CREATED, 'report_ready', recording_ids=('legacy',))
    seed_previous_history(settings, legacy, assessmentVersion='18', assessment='no_findings')
    old = OldValidatorReport(f'{BASE}/v2/sessions/old', CREATED, 'finished', True, ('old',), 'Old run', 50, False)
    settings[HISTORY_KEY].append(asdict(old))
    previous = deepcopy(settings)

    pending = ValidatorReport(f'{BASE}/reports/pending', CREATED, 'report_pending', recording_ids=('pending',))
    unconfirmed = replace(pending, url=f'{BASE}/reports/unconfirmed', status='report_unconfirmed')
    unavailable = replace(pending, url=f'{BASE}/reports/unavailable', status='report_unavailable')
    assert ValidatorReports._write_reports((pending, unconfirmed, unavailable))
    restored = ValidatorReports()
    assert restored.recent() == (
        pending, unconfirmed, unavailable, replace(v19, status='report_saved'),
        replace(legacy, status='finished', archived=True), ValidatorReport(**asdict(old), archived=True),
    )
    assert restored.for_recording('legacy').archived
    assert restored.for_recording('old').partial
    assert {key: settings[key] for key in previous} == previous

    old_rows = [OldValidatorReport(**row) for row in settings[HISTORY_KEY]]
    old_rows[0] = replace(old_rows[0], recording_ids=('recorded-in-old',), name='Renamed', kills=200)
    settings[HISTORY_KEY] = json.loads(json.dumps([asdict(row) for row in old_rows]))
    restored = ValidatorReports()
    assert restored.for_recording('first') is None
    assert restored.for_recording('recorded-in-old') == replace(
        v19, status='report_saved', recording_ids=('recorded-in-old',), name='Renamed', kills=200,
    )


def test_old_favorable_history_preserves_assessment_without_claiming_availability(settings):
    started, finished = '2020-01-01T10:00:00Z', '2020-01-01T11:00:00Z'
    summary, projection = favorable_payload()
    summary.update(createdAt=started, finishedAt=finished, updatedAt=finished)
    projection.update(finishedAt=finished, updatedAt=finished)
    accepted = ValidatorReport(REPORT, started, recording_ids=('capture',),
                               **_report_result(summary, SESSION, projection))
    assert ValidatorReports._write_reports((accepted,))
    original = deepcopy(settings)

    fetch = Mock()
    restored = ValidatorReports(fetch_report=fetch)
    for _ in range(3):
        restored.refresh(snapshot(None), BASE, force=True)
    assert restored.live() is None
    report = restored.for_recording('capture')
    assert restored.recent() == (report,)
    assert report == replace(accepted, status='report_saved')
    assert report.result['eligibility']['status'] == 'favorable'
    fetch.assert_not_called()
    assert settings == original

    # Persist the restored object through the unchanged eight-field contract.
    assert ValidatorReports._write_reports((report,))
    assert settings == original


def test_confirmed_availability_ages_to_saved_without_network_poll(settings, monkeypatch):
    now = 100.0
    monkeypatch.setattr('app.validator_reports.time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr('app.validator_reports.REPORT_CONFIRMATION_WINDOW', 5)
    summary, projection = favorable_payload()
    fetch = Mock(return_value=_report_result(summary, SESSION, projection))
    history = ValidatorReports(fetch_report=fetch)
    snap = snapshot(None, ended=acknowledged_run(SESSION))
    history.refresh(snap, BASE, force=True)
    history._lookup.job.result(timeout=2)
    history.refresh(snap, force=True)
    assert history.live().status == 'report_ready'
    now += 6
    assert history.live().status == 'report_saved'
    history.refresh(snap, force=True)
    assert history.recent()[0].status == 'report_saved'
    assert history.recent()[0].result == projection
    assert fetch.call_count == 1


def test_delayed_refresh_consumption_does_not_extend_confirmation_window(settings, monkeypatch):
    now = 100.0
    monkeypatch.setattr('app.validator_reports.time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr('app.validator_reports.REPORT_CONFIRMATION_WINDOW', 5)
    summary, projection = favorable_payload()
    fetch = Mock(return_value=_report_result(summary, SESSION, projection))
    history = ValidatorReports(fetch_report=fetch)
    snap = snapshot(None, ended=acknowledged_run(SESSION))
    history.refresh(snap, BASE, force=True)
    history._lookup.job.result(timeout=2)
    assert history._lookup.job.completed_at == 100
    now += 6
    history.refresh(snap, force=True)
    assert history.live().status == 'report_saved'
    assert history.live().result == projection
    assert fetch.call_count == 1


@pytest.mark.parametrize('damage', ['missing', 'version', 'wrong_start', 'wrong_status', 'malformed', 'orphan'])
def test_bad_or_stale_sidecar_never_replaces_legacy_row(settings, damage):
    summary, projection = v19_payload()
    report = ValidatorReport(REPORT, CREATED, recording_ids=('old-link',), **_report_result(summary, SESSION, projection))
    seed_previous_history(settings, report, result=projection)
    sidecar = settings[HISTORY_RESULTS_KEY]
    entry = sidecar['entries'][REPORT]
    if damage == 'missing':
        settings.pop(HISTORY_RESULTS_KEY)
    elif damage == 'version':
        sidecar['version'] = True
    elif damage == 'wrong_start':
        entry['started'] = FINISHED
    elif damage == 'wrong_status':
        settings[HISTORY_KEY][0]['status'] = 'interrupted'
    elif damage == 'malformed':
        entry['status'] = []
    elif damage == 'orphan':
        sidecar['entries'][REPORT + '-orphan'] = sidecar['entries'].pop(REPORT)
    recovered = ValidatorReports()
    saved = recovered.for_recording('old-link')
    assert saved.url == REPORT and saved.result is None
    assert saved.status == ('interrupted' if damage == 'wrong_status' else 'finished')
    assert saved.archived and saved.assessment is None
    original = deepcopy(settings)
    recovered.save(force=True)
    assert settings == original


def test_transitional_ready_row_remains_archived_without_reverification(settings):
    settings[HISTORY_KEY] = [{
        'url': REPORT, 'started': CREATED, 'status': 'report_ready', 'recording_ids': ['capture'],
        'assessment': 'no_findings', 'observation_sufficient': True,
    }]
    original = deepcopy(settings)
    fetch = Mock()
    history = ValidatorReports(fetch_report=fetch)
    history.refresh(snapshot(None), BASE, force=True)
    report = history.for_recording('capture')
    assert report.archived and report.url == REPORT
    assert report.result is None and report.assessment is None and report.observation_sufficient is None
    assert settings == original
    fetch.assert_not_called()


def save_pending_ack(settings, *, accepted_at=FINISHED):
    history = ValidatorReports()
    ack = dict(acknowledged_run(SESSION), last_ack=accepted_at)
    history.refresh(snapshot(None, last=ack), BASE, persist=False)
    assert history.begin_final_save().result(timeout=2)
    row, = settings[CURRENT_HISTORY_KEY]
    return row


def test_saved_finish_ack_resumes_only_on_consented_receiver(settings):
    legacy = ValidatorReport(f'{BASE}/reports/{NEXT_SESSION}', CREATED, 'report_pending', recording_ids=('old',))
    # Even an ACK-shaped field in the archived history cannot authorize network traffic.
    old_ack = {'receiver': BASE, 'session_id': NEXT_SESSION, 'accepted_at': FINISHED}
    seed_previous_history(settings, legacy, assessmentVersion='18', finish_ack=old_ack)
    settings[HISTORY_KEY][0]['finish_ack'] = old_ack
    original = deepcopy(settings)

    exact_ack = '2026-11-11T18:43:00.000000Z'
    row = save_pending_ack(settings, accepted_at=exact_ack)
    assert row['status'] == 'report_pending'
    assert row['finish_ack'] == {'receiver': BASE, 'session_id': SESSION, 'accepted_at': exact_ack}
    row['recording_ids'] = ['capture']
    # Exercise the same list and dict representation as a profile reload.
    settings[CURRENT_HISTORY_KEY] = json.loads(json.dumps(settings[CURRENT_HISTORY_KEY]))
    summary, projection = v19_payload()
    fetch = Mock(return_value=_report_result(summary, SESSION, projection))
    restored = ValidatorReports(fetch_report=fetch)
    idle = {'enabled': False}
    for selected in ('', BASE + '/other-receiver', 'https://different.example'):
        restored.refresh(idle, BASE, resume_base=selected, force=True)
        assert restored._lookup is None
        assert restored.for_recording('capture').status == 'report_pending'
    fetch.assert_not_called()

    restored.refresh(idle, '', resume_base=BASE, force=True)
    restored._lookup.job.result(timeout=2)
    restored.refresh(idle, '', resume_base=BASE, force=True)
    fetch.assert_called_once_with(REPORT)
    report = restored.for_recording('capture')
    assert report.status == 'report_ready' and report.result == projection
    assert restored.for_recording('old').archived and restored.for_recording('old').result is None
    assert ValidatorReports().for_recording('capture') == replace(report, status='report_saved')
    assert {key: settings[key] for key in original} == original


@pytest.mark.parametrize('damage', [
    None, True, {'receiver': 123}, {'receiver': 'https://different.example'},
    {'session_id': []}, {'session_id': NEXT_SESSION}, {'session_id': 'invalid'},
    {'accepted_at': None}, {'accepted_at': 'malformed'}, {'accepted_at': '2026-02-30T18:43:00Z'},
    {'accepted_at': '2026-11-11T18:43:00'}, {'accepted_at': '2026-11-11T18:43Z'},
    {'accepted_at': '2026-11-11T18:43:00.123456789012Z'}, {'extra': True},
])
def test_malformed_saved_finish_ack_never_authorizes_lookup(settings, damage):
    row = save_pending_ack(settings)
    if damage is None:
        row.pop('finish_ack')
    elif damage is True:
        row['finish_ack'] = True
    else:
        row['finish_ack'].update(damage)
    original = deepcopy(settings)
    fetch = Mock()
    restored = ValidatorReports(fetch_report=fetch)
    restored.refresh(snapshot(None), resume_base=BASE, force=True)
    assert restored._lookup is None and restored.recent()[0].finish_ack is None
    assert restored.recent()[0].result is None and settings == original
    fetch.assert_not_called()


@pytest.mark.parametrize('damage', ['active', 'wrong_session', 'wrong_timestamp', 'submicrosecond',
                                    'missing_seconds', 'summary_fraction', 'updated_fraction'])
def test_resumed_lookup_rejects_stale_or_mismatched_results(settings, monkeypatch, damage):
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0, 0))
    accepted_at = '2026-11-11T18:43:00.0000001Z' if damage == 'submicrosecond' else FINISHED
    save_pending_ack(settings, accepted_at=accepted_at)
    session = NEXT_SESSION if damage == 'wrong_session' else SESSION
    summary, projection = v19_payload(session)
    if damage == 'active':
        summary.update(sessionState='active', finishedAt=None, closedReason=None)
        projection.update(sessionState='active', finishedAt=None, closedReason=None, lifecycle='collecting')
    elif damage == 'wrong_timestamp':
        summary.update(finishedAt=CREATED)
        projection.update(finishedAt=CREATED)
    elif damage == 'missing_seconds':
        summary.update(finishedAt='2026-11-11T18:43Z')
        projection.update(finishedAt='2026-11-11T18:43Z')
    elif damage == 'summary_fraction':
        summary.update(finishedAt='2026-11-11T18:43:00.0000001Z',
                       updatedAt='2026-11-11T18:43:00.0000001Z')
    elif damage == 'updated_fraction':
        summary.update(updatedAt='2026-11-11T18:43:00.0000001Z')
    fetch = Mock(return_value=_report_result(summary, session, projection))
    restored = ValidatorReports(fetch_report=fetch)
    restored.refresh(snapshot(None), resume_base=BASE, force=True)
    for _ in range(2):
        restored._lookup.job.result(timeout=2)
        restored.refresh(snapshot(None), resume_base=BASE, force=True)
    assert restored._lookup is None and fetch.call_count == 2
    report, = restored.recent()
    assert report.status == 'report_unconfirmed' and report.result is None
    reloaded = ValidatorReports(fetch_report=fetch)
    reloaded.refresh(snapshot(None), resume_base=BASE, force=True)
    assert reloaded._lookup is None and fetch.call_count == 2


@pytest.mark.parametrize('damage', [
    'missing', 'empty', 'one_missing', 'wrong_row', 'contradictory_status',
    'missing_reasons', 'missing_findings', 'missing_file_details', 'missing_assessment_reasons',
])
def test_incomplete_favorable_envelope_is_never_saved_on_ack_recovery(settings, monkeypatch, damage):
    monkeypatch.setattr('app.validator_reports.REPORT_REFRESH_DELAYS', (0, 0))
    save_pending_ack(settings)
    summary, projection = favorable_payload()
    assert _report_result(summary, SESSION, projection) is not None
    rows = summary['channelAssessments']
    if damage == 'missing':
        del summary['channelAssessments']
    elif damage == 'empty':
        summary['channelAssessments'] = {}
    elif damage == 'one_missing':
        del rows['environment']
    elif damage == 'wrong_row':
        rows['environment'] = []
    elif damage == 'contradictory_status':
        rows['processAccess']['status'] = 'inconclusive'
    elif damage == 'missing_reasons':
        del rows['environment']['reasons']
    elif damage == 'missing_findings':
        del rows['processAccess']['findings']
    elif damage == 'missing_file_details':
        del rows['fileIntegrity']['latest']
    else:
        del summary['assessment']['reasons']
    assert _report_result(summary, SESSION, projection) is None
    fetch = Mock(return_value=_report_result(summary, SESSION, projection))
    restored = ValidatorReports(fetch_report=fetch)
    restored.refresh(snapshot(None), resume_base=BASE, force=True)
    for _ in range(2):
        restored._lookup.job.result(timeout=2)
        restored.refresh(snapshot(None), resume_base=BASE, force=True)
    report, = restored.recent()
    assert report.status == 'report_unconfirmed' and report.result is None
    assert ValidatorReports().recent()[0].result is None


def test_resumed_lookup_discards_response_after_receiver_changes(settings):
    save_pending_ack(settings)
    summary, projection = v19_payload()
    fetch = Mock(return_value=_report_result(summary, SESSION, projection))
    restored = ValidatorReports(fetch_report=fetch)
    restored.refresh(snapshot(None), resume_base=BASE, force=True)
    restored._lookup.job.result(timeout=2)
    restored.refresh(snapshot(None), resume_base=BASE + '/different', force=True)
    fetch.assert_called_once_with(REPORT)
    assert restored._lookup is None
    report, = restored.recent()
    assert report.status == 'report_pending' and report.result is None


def test_reenrollment_requires_new_samples_and_preserves_each_report(settings):
    history = ValidatorReports()
    first_samples = ((10, 500, 0, 2), (11, 500, 0, 3))
    history.refresh(snapshot('current', current=run(None, first_samples, status='enrolling')), BASE)
    history.observe_recording(recording('recording', 10.5, 2.5), client(), client())
    history.refresh(snapshot('current', current=run(None, first_samples, status='enrolling')))
    history.refresh(snapshot('current', current=run('first', first_samples, observed_ms=2000)), force=True)
    assert history.for_recording('recording').url.endswith('/first')
    assert not history.live().hidden_by_default

    # Expiry clears the transport samples. A replacement alone cannot inherit
    # the old association, even when it belongs to the same run.
    second = run('second', (), previous_session_id='first')
    history.refresh(snapshot('current', current=second), force=True)
    reports = {report.url.rsplit('/', 1)[-1]: report for report in history.recent()}
    assert reports['first'].status == 'interrupted' and reports['first'].partial
    assert reports['first'].recording_ids == ('recording',)
    assert reports['second'].recording_ids == ()
    assert history.for_recording('recording').url.endswith('/first')

    # A new recording snapshot bracketed by the replacement's samples links
    # both reports, with the latest link preferred in the recording UI.
    history.observe_recording(recording('recording', 20.5, 12.5), client(), client())
    second_samples = ((20, 500, 0, 12), (21, 500, 0, 13))
    history.refresh(snapshot('current', current=run('second', second_samples, previous_session_id='first')), force=True)
    assert history.for_recording('recording').url.endswith('/second')
    assert all(report.recording_ids == ('recording',) for report in history.recent())
    assert ValidatorReports().for_recording('recording').url.endswith('/second')

    # A subsequent expiry must likewise wait for its own samples, including
    # when the match arrives while the replacement is still enrolling.
    history.refresh(snapshot('current', current=run(None, (), previous_session_id='second', status='enrolling')))
    history.observe_recording(recording('recording', 30.5, 22.5), client(), client())
    third_samples = ((30, 500, 0, 22), (31, 500, 0, 23))
    history.refresh(snapshot('current', current=run(None, third_samples, previous_session_id='second', status='enrolling')))
    history.refresh(snapshot('current', current=run('third', third_samples, previous_session_id='second')), force=True)
    assert history.for_recording('recording').url.endswith('/third')
    assert len(history.recent()) == 3
    assert all(report.recording_ids == ('recording',) for report in ValidatorReports().recent())

def test_menu_exit_report_is_interrupted_and_preserves_finish_ack(settings):
    history = ValidatorReports()
    exited = run(SESSION, status='finished', finish_requested=True, finish_acknowledged=True,
                 finish_reason='menu_exit', observed_ms=20000, last_ack=FINISHED, partial=True,
                 report_available=True)
    history.refresh(snapshot(None, menu=exited), BASE, force=True)
    report = history.recent()[0]
    assert report.status == 'interrupted'
    assert report.finish_ack is not None
    assert not report.hidden_by_default


def test_menu_exit_without_server_report_does_not_create_history(settings):
    history = ValidatorReports()
    exited = run(SESSION, status='finished', finish_requested=True, finish_acknowledged=True,
                 finish_reason='menu_exit', observed_ms=14999, last_ack=FINISHED, partial=True,
                 report_available=False)
    history.refresh(snapshot(None, menu=exited), BASE, force=True)
    assert not history.recent()


@pytest.mark.parametrize("damage", [None, "overlap", "wrong_count", "current", "write"])
def test_proven_pre_start_projection_preserves_raw_carry(damage):
    summary, projection = favorable_payload()
    projection["projectionVersion"] = "2"
    security = projection["activity"]["security"]
    security.update(carriedUnknown=3, issues=["carried_access_unknown"],
                    verifiedExpected=[{"scope": "proven_pre_start", "currentReads": 0, "carriedReads": 3}])
    if damage == "overlap":
        security["verifiedExpected"].append({"scope": "approved_pre_run", "currentReads": 0, "carriedReads": 1})
    elif damage == "wrong_count":
        security["verifiedExpected"][0]["carriedReads"] = 2
    elif damage == "current":
        security["verifiedExpected"][0]["currentReads"] = 1
    elif damage == "write":
        security["writes"] = 1
    result = _report_result(summary, SESSION, projection)
    assert (result is not None) is (damage is None)
    if result:
        assert result["result"]["activity"]["security"] == security



@pytest.mark.parametrize("verified", [0, 1, 2])
def test_proven_pre_start_review_projection_conserves_current_reads(verified):
    summary, projection = v19_payload(outcome="inconclusive")
    projection["projectionVersion"] = "2"
    activity = projection["activity"]
    activity.update(status="review", attribution="review", exercisedRights=["read_memory"], findings=[])
    activity["channels"]["fileIntegrity"] = "no_findings"
    summary["channelAssessments"]["fileIntegrity"].update(status="no_findings", matched=13)
    security = activity["security"]
    security.update(reads=1, writes=0, carriedUnknown=3, issues=["carried_access_unknown"],
                    verifiedExpected=[{"scope": "proven_pre_start", "currentReads": 0, "carriedReads": 3}])
    if verified:
        security["verifiedExpected"].append({"scope": "approved_windows", "currentReads": verified, "carriedReads": 0})
    result = _report_result(summary, SESSION, projection)
    assert (result is not None) is (verified <= 1)


@pytest.mark.parametrize('damage', [None, 'overcount', 'false_residual', 'legacy_version'])
def test_permitted_operations_projection_reconciles_mixed_carry(damage):
    summary, projection = favorable_payload()
    projection['projectionVersion'] = '3'
    security = projection['activity']['security']
    security.update(carriedUnknown=3, issues=['carried_access_unknown'], verifiedExpected=[
        {'scope': 'proven_pre_start', 'currentReads': 0, 'carriedReads': 1},
        {'scope': 'scanner_handle', 'currentReads': 0, 'carriedReads': 2},
    ])
    if damage == 'overcount':
        security['verifiedExpected'][1]['carriedReads'] = 3
    elif damage == 'false_residual':
        security['unresolvedCarriedReads'] = 1
    elif damage == 'legacy_version':
        projection['projectionVersion'] = '2'
    parsed = _report_result(summary, SESSION, projection)
    assert (parsed is not None) is (damage is None)
    if parsed:
        report = ValidatorReport(url=REPORT, started=CREATED, status='report_ready', **{
            key: value for key, value in parsed.items() if key != 'status'
        })
        rows = _serialize_reports([report])
        assert rows[0]['result'] == projection
        assert 'result_v2' not in rows[0] and 'result_v3' not in rows[0]
        assert _read_history(rows)[REPORT].result == projection


@pytest.mark.parametrize('residual', [(1, 1), (None, None), (0, 1), (None, 1)])
def test_permitted_operations_projection_preserves_residual_review(residual):
    summary, projection = v19_payload(outcome='inconclusive')
    projection['projectionVersion'] = '3'
    activity = projection['activity']
    activity.update(status='review', attribution='review', exercisedRights=['read_memory'], findings=[])
    activity['channels']['fileIntegrity'] = 'no_findings'
    summary['channelAssessments']['fileIntegrity'].update(status='no_findings', matched=13)
    activity['security'].update(reads=2, writes=0, carriedUnknown=3, verifiedExpected=[
        {'scope': 'proven_pre_start', 'currentReads': 0, 'carriedReads': 1},
        {'scope': 'scanner_handle', 'currentReads': 1, 'carriedReads': 1},
    ], unresolvedCurrentReads=residual[0], unresolvedCarriedReads=residual[1])
    assert (_report_result(summary, SESSION, projection) is not None) is (residual in ((1, 1), (None, None)))


def test_pre_start_projection_version_and_single_result_history():
    summary, projection = favorable_payload()
    projection["projectionVersion"] = "2"
    security = projection["activity"]["security"]
    security.update(carriedUnknown=3, issues=["carried_access_unknown"],
                    verifiedExpected=[{"scope": "proven_pre_start", "currentReads": 0, "carriedReads": 3}])
    parsed = _report_result(summary, SESSION, projection)
    assert parsed is not None
    intermediate = dict(projection, projectionVersion="1")
    assert _report_result(summary, SESSION, intermediate) is None
    malformed = deepcopy(intermediate)
    malformed["activity"]["security"]["verifiedExpected"][0]["carriedReads"] = 2
    assert _report_result(summary, SESSION, malformed) is None
    report = ValidatorReport(url=REPORT, started=CREATED, status="report_ready", **{
        key: value for key, value in parsed.items() if key != "status"
    })
    rows = _serialize_reports([report])
    assert rows[0]["result"] == projection
    assert "result_v2" not in rows[0] and "result_v3" not in rows[0]
    restored = _read_history(rows)[REPORT]
    assert restored.status == "report_saved" and restored.result == projection
    assert _serialize_reports([restored]) == rows

    # The historic dual-row reader is bounded and never writes a second result.
    legacy = deepcopy(projection)
    legacy["projectionVersion"] = "1"
    legacy["activity"]["security"]["verifiedExpected"] = [
        {"scope": "approved_pre_run", "currentReads": 0, "carriedReads": 3}]
    assert _report_result(summary, SESSION, legacy) is not None
    old_rows = [dict(rows[0], result=legacy, result_v2=projection)]
    restored = _read_history(old_rows)[REPORT]
    assert restored.status == "report_saved" and restored.result == projection
    assert _serialize_reports([restored]) == rows
    bad_rows = deepcopy(old_rows)
    bad_rows[0]["result_v2"]["activity"]["security"]["issues"] = []
    restored = _read_history(bad_rows)[REPORT]
    assert restored.status == "report_saved" and restored.result == legacy
    assert _serialize_reports([restored])[0]["result"] == legacy

    interim_rows = [dict(rows[0], result=intermediate)]
    assert _read_history(interim_rows)[REPORT].result is None
