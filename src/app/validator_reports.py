"""Local history and conservative recording links for registered Validator reports."""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import logging
from math import ceil, isfinite
import re
import threading
import time
from typing import NamedTuple
from urllib.parse import quote, urlsplit
from uuid import UUID

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from app import config
from app.active_recording_feed import RECORDING
from app.validator import permitted_operations_preview
from infra.vod_storage import format_recording_kill_count

HISTORY_KEY = 'LIVE_VALIDATOR_REPORTS'
HISTORY_RESULTS_KEY = 'LIVE_VALIDATOR_REPORT_RESULTS'
CURRENT_HISTORY_KEY = 'LIVE_VALIDATOR_V19_REPORTS'
HISTORY_LIMIT = 100
MIN_HISTORY_OBSERVATION_MS = 15_000
REPORT_REFRESH_DELAYS = (0, 2, 5, 10, 20)
REPORT_LOOKUP_TIMEOUT = 4.0
# Presentation freshness only: no polling or change to server retention.
REPORT_CONFIRMATION_WINDOW = 300.0
REPORT_RETENTION_DAYS = 90
MAX_REPORT_RESPONSE = 128 * 1024
ASSESSMENTS = ('no_findings', 'findings', 'inconclusive')
QUALITY_CHANNELS = ('etw', 'security4663', 'census', 'environment', 'files', 'boundaries')
QUALITY_LEVELS = ('full', 'minor_gaps', 'limited', 'critical', 'unavailable', 'unknown')
ACTIVITY_CHANNELS = ('processAccess', 'environment', 'fileIntegrity')
ACTIVITY_STATES = ('finding', 'no_findings', 'use_observed', 'review', 'unknown', 'pending')
HISTORY_FIELDS = ('url', 'started', 'status', 'partial', 'recording_ids', 'name', 'kills', 'short_attempt', 'delivery_failure_reason')
DELIVERY_FAILURE_REASONS = ('expired', 'server_terminal')
STORED_STATUSES = ('finished', 'interrupted', 'failed', 'expired', 'finish_unconfirmed')
ROLLBACK_STATUSES = {
    'report_ready': 'finished',
    'report_pending': 'finish_unconfirmed',
    'report_unconfirmed': 'finish_unconfirmed',
    'report_unavailable': 'failed',
}


class _FinishAck(NamedTuple):
    receiver: str
    session_id: str
    accepted_at: str


@dataclass(frozen=True)
class ValidatorReport:
    url: str
    started: str
    status: str
    partial: bool = False
    recording_ids: tuple[str, ...] = ()
    name: str | None = None
    kills: int | None = None
    short_attempt: bool | None = None
    assessment: str | None = None
    sensor_quality: tuple[tuple[str, str], ...] = ()
    activity: tuple[tuple[str, str], ...] = ()
    observation_sufficient: bool | None = None
    assessment_version: str | None = None
    result: dict | None = None
    archived: bool = False
    finish_ack: _FinishAck | None = None
    delivery_failure_reason: str | None = None
    catalogue_revision: str | None = None
    check_measurements: dict | None = None

    @property
    def hidden_by_default(self) -> bool:
        # Interrupted rows saved by older versions have no duration metadata.
        return not self.recording_ids and (
            self.short_attempt is True
            or (self.short_attempt is None and self.status == 'interrupted')
        )


class _RecordingSample(NamedTuple):
    captured_at: float
    stage_ptr: int
    stage_index: int | None
    game_time_seconds: float | None


class _LookupFuture(Future):
    """Record completion before publishing the result to the refresh loop."""

    completed_at = None

    def complete(self, result, *, received_at=None):
        self.completed_at = time.monotonic() if received_at is None else received_at
        self.set_result(result)


class _PendingLookup(NamedTuple):
    url: str
    job: Future
    started: str
    status: str
    ack: _FinishAck
    deadline: float
    transport: _HttpReportLookup | None


def report_url(base: str, session_id: str | None) -> str:
    return f"{base}/reports/{quote(session_id, safe='')}" if base and session_id else ''


def report_available(run) -> bool:
    return (run.get('protocol_version') == '3' and bool(run.get('session_id'))
            and run.get('report_available') is True)


def run_display_status(run, *, observing=False):
    status = run.get('status', 'enrolling')
    reason = run.get('finish_reason')
    if status == 'finished':
        if run.get('finish_acknowledged') is not True or _wire_timestamp(run.get('last_ack')) is None:
            return 'finish_unconfirmed'
        if run.get('confirmed_run_end_ms') is None or reason not in (None, 'run_ended'):
            return 'interrupted'
        return 'report_pending' if report_available(run) else 'report_unavailable'
    if run.get('finish_requested') and status in ('active', 'enrolling', 'retrying', 'finish_pending'):
        return 'finish_pending'
    return 'active' if status == 'enrolling' and observing else status


def _timestamp(value):
    if not isinstance(value, str) or 'T' not in value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.tzinfo is not None else None
    except (OverflowError, ValueError):
        return None


def _wire_timestamp(value):
    # The v3 wire format uses UTC and permits up to eleven fractional digits.
    if not isinstance(value, str) or not (match := re.fullmatch(
        r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.([0-9]{1,11}))?Z', value,
    )):
        return None
    stamp = _timestamp(value)
    if stamp is None:
        return None
    # datetime retains only six fractional digits. The remaining five are
    # needed for exact equality and chronological ordering.
    fraction = (match[1] or '').ljust(11, '0')
    return stamp, fraction[6:]


def _matches_finish_ack(accepted_at, finished_at):
    accepted = _wire_timestamp(accepted_at)
    return accepted is not None and accepted == _wire_timestamp(finished_at)


def _terminal_status(state, reason, finished, updated):
    if finished is None or updated is None or not isinstance(reason, str) or not reason:
        return None
    if state == 'completed' and reason == 'run_ended' and finished <= updated:
        return 'report_ready'
    if state == 'interrupted' or (state == 'completed' and reason != 'run_ended'
                                 and finished <= updated):
        return 'expired' if reason == 'inactivity_timeout' else 'interrupted'
    return None


def _quality_levels(quality):
    return tuple((name, value['level']) for name in QUALITY_CHANNELS
                 if isinstance(quality, dict) and isinstance(value := quality.get(name), dict)
                 and value.get('level') in QUALITY_LEVELS)


def _string_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _exact_dict(value, keys):
    return isinstance(value, dict) and set(value) == set(keys.split())


def _unique_json_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate report field")
    return value


def _count(value, *, nullable=False):
    return (nullable and value is None) or type(value) is int and 0 <= value <= (1 << 53) - 1


def _codes(value, *, maximum=32):
    return (isinstance(value, list) and len(value) <= maximum
            and all(isinstance(item, str) and 0 < len(item) <= 160
                    and item.isascii() and all(c.islower() or c.isdigit() or c in '_:' for c in item)
                    for item in value) and len(set(value)) == len(value))


from .validator_typed_result import _typed_base_projection
from .validator_process_result import _process_base_projection


def _valid_projection_details(projection):
    if isinstance(projection,dict) and projection.get('projectionVersion')=='5':
        base=_process_base_projection(projection)
        return base is not None and _valid_projection_details(base)
    if isinstance(projection,dict) and projection.get('projectionVersion')=='4':
        base=_typed_base_projection(projection)
        return base is not None and _valid_projection_details(base)
    # Validate the versioned allowlisted structure before storing it in the
    # local sidecar. No additional dependency or recomputed verdict.
    if not _exact_dict(projection, 'projectionVersion sessionId assessmentVersion sessionState lifecycle closedReason finishedAt updatedAt observation activity imageLoad eligibility'):
        return False
    version = projection['projectionVersion']
    if version not in ('1', '2', '3'):
        return False
    observation, activity = projection['observation'], projection['activity']
    image, eligibility = projection['imageLoad'], projection['eligibility']
    if not (_exact_dict(observation, 'sufficient reasons channels')
            and _exact_dict(activity, 'status attribution channels requestedRights grantedRights exercisedRights security findings')
            and _exact_dict(eligibility, 'status assessmentStatus reasons quality')
            and _exact_dict(image, 'status negotiated routeStatus observedThroughMs confirmedRunEndMs terminalUncertaintyMs loaded unloaded retainedModuleGroups positiveEvidence loss')
            and _codes(observation['reasons']) and _codes(eligibility['reasons']) and _codes(activity['findings'])):
        return False
    quality = observation['channels']
    if not isinstance(quality, dict) or set(quality) != set(QUALITY_CHANNELS):
        return False
    for name, item in quality.items():
        keys = 'level reason' + (' observationPercent longestGapMs gapCount eventsLost buffersLost recordsDropped' if name == 'etw' else '')
        if (not _exact_dict(item, keys) or item['level'] not in ('full', 'minor_gaps', 'limited', 'critical')
                or not isinstance(item['reason'], str) or not 0 < len(item['reason']) <= 128):
            return False
        if name == 'etw':
            percent = item['observationPercent']
            if (percent is not None and (type(percent) not in (int, float) or not isfinite(percent) or not 0 <= percent <= 100)
                    or not _count(item['longestGapMs'], nullable=True)
                    or not all(_count(item[key]) for key in ('gapCount', 'eventsLost', 'buffersLost', 'recordsDropped'))):
                return False
    rights = {'read_memory', 'write_memory', 'operate_memory', 'create_thread'}
    for key in ('requestedRights', 'grantedRights', 'exercisedRights'):
        values = activity[key]
        allowed = {'read_memory', 'write_memory'} if key == 'exercisedRights' else rights
        if not _codes(values, maximum=len(allowed)) or not set(values) <= allowed:
            return False
    security = activity['security']
    proven = False
    if security is not None:
        if not _exact_dict(security, 'readThrough reads writes moduleReads carriedUnknown sharedPrevious detailOmitted issues claimsConsistent verifiedExpected residualScope unresolvedCurrentReads unresolvedCarriedReads'):
            return False
        if (security['readThrough'] not in ('exhausted', 'row_budget', 'time_budget', 'failed', 'unknown')
                or not all(_count(security[key], nullable=True) for key in ('reads', 'writes', 'moduleReads', 'carriedUnknown', 'sharedPrevious', 'detailOmitted', 'unresolvedCurrentReads', 'unresolvedCarriedReads'))
                or type(security['claimsConsistent']) is not bool
                or security['residualScope'] not in ('none', 'unknown')
                or not _codes(security['issues'])):
            return False
        scopes = security['verifiedExpected']
        scope_names = {'observer_module', 'approved_pre_run', 'approved_windows',
                       'scanner_module', 'scanner_handle', 'proven_pre_start'}
        if version == '3':
            scope_names.add('permitted_mixed')
        if not isinstance(scopes, list) or len(scopes) > (len(scope_names) if version == '3' else 5):
            return False
        seen = set()
        for row in scopes:
            if (not _exact_dict(row, 'scope currentReads carriedReads')
                    or not isinstance(row['scope'], str) or row['scope'] not in scope_names
                    or row['scope'] in seen or not _count(row['currentReads']) or not _count(row['carriedReads'])):
                return False
            seen.add(row['scope'])
        proven = 'proven_pre_start' in seen
        if version == '3':
            if not _valid_reconciled_security(security, scopes):
                return False
        elif proven:
            prior = next(row for row in scopes if row['scope'] == 'proven_pre_start')
            if ('approved_pre_run' in seen or prior['currentReads'] != 0 or prior['carriedReads'] <= 0
                    or prior['carriedReads'] != security['carriedUnknown']
                    or security['writes'] != 0 or security['sharedPrevious'] != 0
                    or security['detailOmitted'] != 0 or security['readThrough'] != 'exhausted'
                    or not security['claimsConsistent']
                    or any(row['carriedReads'] for row in scopes if row is not prior)
                    or security['reads'] is None
                    or sum(row['currentReads'] for row in scopes) > security['reads']):
                return False
        if (version != '3' and security['residualScope'] == 'unknown'
                and (security['unresolvedCurrentReads'] is not None or security['unresolvedCarriedReads'] is not None)):
            return False
    if (image['status'] not in ('observed', 'partial', 'unavailable', 'unknown')
            or image['routeStatus'] != ('unknown' if image['status'] == 'unknown' else 'reported_' + image['status'])
            or type(image['negotiated']) is not bool
            or (image['positiveEvidence'] is not None and type(image['positiveEvidence']) is not bool)
            or not all(_count(image[key], nullable=True) for key in ('observedThroughMs', 'confirmedRunEndMs', 'terminalUncertaintyMs', 'loaded', 'unloaded', 'retainedModuleGroups'))
            or not _exact_dict(image['loss'], 'modulesOmitted dropped decodeErrors unassigned')
            or not all(_count(value, nullable=True) for value in image['loss'].values())):
        return False
    if version == '3':
        return security is not None
    return version == ('2' if proven else '1')


def _valid_reconciled_security(security, scopes):
    # Public v3 can report exact residuals when the private record partition is
    # reconciled. Scanner verifies the accounting envelope, not the proof.
    if security['reads'] is None or security['carriedUnknown'] is None:
        return False
    if any((row['currentReads'] == row['carriedReads'] == 0)
           or (row['scope'] in ('proven_pre_start', 'approved_pre_run', 'permitted_mixed')
               and row['currentReads'] != 0)
           for row in scopes):
        return False
    current = security['reads'] - sum(row['currentReads'] for row in scopes)
    carried = security['carriedUnknown'] - sum(row['carriedReads'] for row in scopes)
    actual = security['unresolvedCurrentReads'], security['unresolvedCarriedReads']
    if min(current, carried) < 0:
        return False
    if security['residualScope'] == 'none':
        return (current, carried) == actual == (0, 0)
    return actual == (None, None) or actual == (current, carried)


def initial_security_gap_ns(item):
    """Read the bounded measurement published by Receiver for a qualified first Play."""
    if not isinstance(item, dict) or item.get('level') != 'minor_gaps':
        return None
    reason = item.get('reason')
    match = isinstance(reason, str) and re.fullmatch(r'audit_initial_gap_ns_([1-9][0-9]{0,10})', reason)
    if match and (gap := int(match[1])) <= 10_000_000_000:
        return gap
    return None


def _projection_result(projection, session_id):
    if isinstance(projection,dict) and projection.get('projectionVersion')=='5':
        base=_process_base_projection(projection)
        checked=_projection_result(base,session_id) if base is not None else None
        return {**checked,'result':projection} if checked is not None else None
    if isinstance(projection,dict) and projection.get('projectionVersion')=='4':
        base=_typed_base_projection(projection)
        checked=_projection_result(base,session_id) if base is not None else None
        return {**checked,'result':projection} if checked is not None else None
    if (not _valid_projection_details(projection)
            or projection.get('sessionId') != session_id or projection.get('assessmentVersion') != '19'):
        return None
    state, reason = projection.get('sessionState'), projection.get('closedReason')
    status = _terminal_status(state, reason, _wire_timestamp(projection.get('finishedAt')),
                              _wire_timestamp(projection.get('updatedAt')))
    if status is None or projection.get('lifecycle') != ('report_ready' if status == 'report_ready' else 'interrupted'):
        return None
    observation = projection.get('observation')
    activity = projection.get('activity')
    eligibility = projection.get('eligibility')
    image = projection.get('imageLoad')
    if (not all(isinstance(row, dict) for row in (observation, activity, eligibility, image))
            or image.get('status') not in ('observed', 'partial', 'unavailable', 'unknown')):
        return None
    sufficient = observation.get('sufficient')
    quality = observation.get('channels')
    levels = _quality_levels(quality)
    if ('sufficient' not in observation or (sufficient is not None and type(sufficient) is not bool)
            or len(levels) != len(QUALITY_CHANNELS) or set(quality) != set(QUALITY_CHANNELS)
            or not _string_list(observation.get('reasons'))
            or any('reason' in row and not isinstance(row['reason'], str) for row in quality.values())):
        return None
    activity_status, attribution = activity.get('status'), activity.get('attribution')
    channels = activity.get('channels')
    security = activity.get('security')
    if (activity_status not in ('pending', 'no_findings', 'review', 'findings', 'unknown')
            or attribution not in ('not_assessed', 'resolved', 'review', 'unknown')
            or not isinstance(channels, dict) or set(channels) != set(ACTIVITY_CHANNELS)
            or any(value not in ACTIVITY_STATES for value in channels.values())
            or not all(_string_list(activity.get(name))
                       for name in ('requestedRights', 'grantedRights', 'exercisedRights', 'findings'))
            or 'security' not in activity or (security is not None and not isinstance(security, dict))):
        return None
    material_activity = activity['findings'] or any(value in ('finding', 'review') for value in channels.values())
    if activity_status == 'no_findings' and (material_activity or attribution == 'review'):
        return None
    decision, outcome, grade = (eligibility.get(key) for key in ('status', 'assessmentStatus', 'quality'))
    security_level = quality['security4663']
    if decision == 'favorable' and security_level['level'] != 'full':
        if (initial_security_gap_ns(security_level) is None or grade != 'qualified'
                or not security or security['carriedUnknown'] != 0
                or 'late_attachment' not in security['issues']
                or set(security['issues']) - {'late_attachment', 'target_unverified', 'audit_right_use_requires_review'}
                or (security['reads'] == security['moduleReads'] and security['issues'] != ['late_attachment'])):
            return None
    elif security_level['level'] == 'full' and security_level['reason'].startswith('audit_initial_gap_ns_'):
        return None
    if (not {'assessmentStatus', 'quality'} <= eligibility.keys() or outcome not in (None, *ASSESSMENTS)
            or grade not in (None, 'full', 'qualified') or not _string_list(eligibility.get('reasons'))
            or (status == 'report_ready' and (type(sufficient) is not bool or outcome is None
                                            or decision not in ('favorable', 'not_favorable')))
            or (status != 'report_ready' and decision not in ('pending', 'not_favorable'))
            or (decision != 'favorable' and grade is not None)
            or (decision == 'pending' and outcome is not None)
            or (decision == 'favorable' and (outcome != 'no_findings' or sufficient is not True
                                             or grade not in ('full', 'qualified')
                                             or activity_status != 'no_findings'
                                             or attribution != 'resolved'
                                             or observation['reasons'] or eligibility['reasons']
                                             or any(level not in (('full', 'minor_gaps') if name in ('etw', 'census', 'security4663')
                                                                  else ('full',)) for name, level in levels)
                                             or 'write_memory' in activity['exercisedRights']
                                             or channels['environment'] != 'no_findings'
                                             or channels['fileIntegrity'] != 'no_findings'
                                             or channels['processAccess'] != (
                                                 'use_observed' if activity['exercisedRights'] else 'no_findings')
                                             or security is None or security['residualScope'] != 'none'
                                             or not security['claimsConsistent'] or security['writes'] != 0
                                             or security['sharedPrevious'] != 0
                                             or security['readThrough'] != 'exhausted'
                                             or security['detailOmitted'] != 0
                                             or security['unresolvedCurrentReads'] != 0
                                             or security['unresolvedCarriedReads'] != 0
                                             or security['reads'] is None or security['carriedUnknown'] is None
                                             or bool(security['reads']) != ('read_memory' in activity['exercisedRights'])
                                             or sum(row['currentReads'] for row in security['verifiedExpected']) != security['reads']
                                             or sum(row['carriedReads'] for row in security['verifiedExpected']) != security['carriedUnknown']))):
        return None
    return {
        'status': status, 'assessment': outcome, 'assessment_version': '19',
        'sensor_quality': levels, 'activity': tuple((name, channels[name]) for name in ACTIVITY_CHANNELS),
        'observation_sufficient': sufficient, 'result': projection,
    }


def _catalogue_revision(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,63}', value, flags=re.ASCII) else None


def _check_measurements(value):
    if not isinstance(value,dict):return None
    return {channel:{field:item.get(field) if _count(item.get(field)) else None
                     for field in ('checks','failed','unresolved','lastSuccessOffsetMs')}
            for channel in ('processAccess','environment','fileIntegrity')
            if isinstance(item:=value.get(channel),dict)}


def _report_result(summary, session_id, projection=None):
    if not isinstance(summary, dict) or summary.get('sessionId') != session_id:
        return None
    state, reason = summary.get('sessionState'), summary.get('closedReason')
    created, updated, finished = (_wire_timestamp(summary.get(key)) for key in ('createdAt', 'updatedAt', 'finishedAt'))
    rules = summary.get('rules')
    if not isinstance(rules, dict) or rules.get('assessmentVersion') != '19':
        return None
    if created is None or updated is None or finished is None or min(updated, finished) < created:
        return None
    assessment = summary.get('assessment')
    outcome = assessment.get('status') if isinstance(assessment, dict) else None
    result = _projection_result(projection, session_id)
    if (result is None or projection['sessionState'] != state or projection['closedReason'] != reason
            or _wire_timestamp(projection['finishedAt']) != finished or _wire_timestamp(projection['updatedAt']) != updated
            or projection['observation']['channels'] != summary.get('sensorQuality')
            or (result['assessment'] is not None and result['assessment'] != outcome)):
        return None
    if projection['eligibility']['status'] == 'favorable':
        grade = assessment.get('quality')
        if grade is not None and grade != projection['eligibility']['quality']:
            return None
        if assessment.get('reasons') != []:
            return None
        rows = summary.get('channelAssessments')
        # The current envelope must contain all three authoritative channel
        # assessments. Validate their shape and agreement, not a new verdict.
        if (not isinstance(rows, dict) or set(rows) != set(ACTIVITY_CHANNELS)
                or any(not isinstance(row, dict) or row.get('status') != 'no_findings'
                       or not _string_list(row.get('reasons')) for row in rows.values())
                or not isinstance(rows['processAccess'].get('findings'), list)
                or not isinstance(rows['fileIntegrity'].get('latest'), list)
                or not isinstance(rows['fileIntegrity'].get('retainedFindings'), list)
                or not _count(rows['fileIntegrity'].get('expected'))
                or not _count(rows['fileIntegrity'].get('matched'))):
            return None
    revision = rules.get('catalogueRevision')
    if revision is not None and _catalogue_revision(revision) is None:
        return None
    return {**result, 'catalogue_revision': revision, 'check_measurements':_check_measurements(summary.get('coverage'))}


def _result_endpoint(url):
    try:
        endpoint = urlsplit(url)
        port = endpoint.port
    except ValueError:
        return None
    host = endpoint.hostname
    if (endpoint.scheme not in ('http', 'https') or not host or endpoint.username is not None
            or endpoint.password is not None or endpoint.query or endpoint.fragment
            or (endpoint.scheme == 'http' and host not in ('localhost', '127.0.0.1', '::1'))):
        return None
    prefix, separator, session = endpoint.path.rpartition('/reports/')
    if not separator or _session_uuid(session) is None:
        return None
    path = f'{prefix}/v3/sessions/{session}/result-v1'
    request_url = QUrl.fromEncoded(endpoint._replace(path=path).geturl().encode(), QUrl.StrictMode)
    if not request_url.isValid() or request_url.host().lower() != host or request_url.port() != (port if port is not None else -1):
        return None
    if host == 'localhost' and endpoint.scheme == 'http':
        request_url.setHost('127.0.0.1')
    return session, request_url


class _HttpReportLookup:
    """One cancellable lookup against the versioned public result endpoint."""

    def __init__(self, network, url, deadline):
        self.job = _LookupFuture()
        self._network = network
        self._deadline = deadline
        self._started = time.monotonic()
        self._reply = None
        self._timer = QTimer(network)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self.cancel)
        endpoint = _result_endpoint(url)
        if endpoint is None:
            self.cancel()
            return
        self._session, request_url = endpoint
        self._timer.start(max(0, ceil((deadline - time.monotonic()) * 1000)))
        self._start(request_url)

    def _start(self, url):
        if time.monotonic() >= self._deadline:
            self.cancel()
            return
        request = QNetworkRequest(url)
        attr = QNetworkRequest.Attribute
        request.setAttribute(attr.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy.value)
        manual = QNetworkRequest.LoadControl.Manual.value
        request.setAttribute(attr.AuthenticationReuseAttribute, manual)
        request.setAttribute(attr.CookieLoadControlAttribute, manual)
        request.setAttribute(attr.CookieSaveControlAttribute, manual)
        request.setRawHeader(b'Accept', b'application/json')
        request.setRawHeader(b'X-Validator-Result-Projection', b'5')
        reply = self._reply = self._network.get(request)
        reply.setReadBufferSize(MAX_REPORT_RESPONSE + 1)
        reply.readyRead.connect(self._check_size)
        reply.finished.connect(self._finished)

    def _check_size(self):
        if self._reply is not None and self._reply.bytesAvailable() > MAX_REPORT_RESPONSE:
            self.cancel()

    def _finished(self):
        received_at = time.monotonic()
        reply, self._reply = self._reply, None
        if reply is None:
            return
        reply.deleteLater()
        if time.monotonic() >= self._deadline or reply.bytesAvailable() > MAX_REPORT_RESPONSE:
            self.cancel()
            return
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        error = reply.error()
        if status == 404 and error == QNetworkReply.ContentNotFoundError:
            self._complete('missing', received_at=received_at)
            return
        result = None
        content_type = bytes(reply.rawHeader('Content-Type')).partition(b';')[0].strip().lower()
        if status == 200 and error == QNetworkReply.NoError and content_type == b'application/json':
            try:
                payload = json.loads(bytes(reply.readAll()), object_pairs_hook=_unique_json_fields)
                if _exact_dict(payload, 'summary result'):
                    result = _report_result(payload['summary'], self._session, payload['result'])
            except (ValueError, RecursionError):
                pass
        self._complete(result, received_at=received_at)

    def _complete(self, result, *, received_at=None):
        completed_at = time.monotonic()
        timely = completed_at < self._deadline
        self.job.complete(result if timely else None,
                          received_at=completed_at if received_at is None else received_at)
        self._timer.stop()
        self._timer.deleteLater()
        elapsed = completed_at - self._started
        if elapsed > 1.0:
            try:
                from infra.scenario_trace import trace
                trace('validator_report_http_slow', elapsed_ms=round(elapsed * 1000, 2),
                      received=result is not None, timely=timely)
            except Exception:
                pass
            try:
                logging.getLogger(__name__).info('validator_report_http_slow elapsed_ms=%.2f received=%s',
                    elapsed * 1000, result is not None)
            except Exception:
                pass  # Diagnostic sinks must not change report completion.

    def cancel(self):
        if self.job.done():
            return
        reply, self._reply = self._reply, None
        self._complete(None)
        if reply is not None:
            reply.abort()
            reply.deleteLater()


def _session_uuid(value):
    try:
        return value if str(UUID(value)) == value else None
    except (AttributeError, ValueError):
        return None


def _read_report(value) -> ValidatorReport | None:
    if not isinstance(value, dict):
        return None
    try:
        report = ValidatorReport(**{key: value[key] for key in HISTORY_FIELDS if key in value})
        url = urlsplit(report.url)
        if (
            url.scheme not in ('https', 'http') or not url.hostname
            or url.username or url.password or url.query or url.fragment
        ):
            return None
        datetime.fromisoformat(report.started)
        if not isinstance(report.recording_ids, (tuple, list)) or not all(
            isinstance(value, str) for value in report.recording_ids
        ):
            return None
        if report.kills is not None and type(report.kills) is not int:
            return None
        if report.name is not None and not isinstance(report.name, str):
            return None
    except (TypeError, AttributeError, ValueError):
        return None
    status = report.status
    if status not in (*STORED_STATUSES, *ROLLBACK_STATUSES):
        status = 'finish_unconfirmed'
    short_attempt = report.short_attempt if type(report.short_attempt) is bool else None
    return replace(report, status=status, partial=report.partial is True,
                   recording_ids=tuple(report.recording_ids), short_attempt=short_attempt,
                   delivery_failure_reason=(report.delivery_failure_reason
                       if status=='finish_unconfirmed' and report.delivery_failure_reason in DELIVERY_FAILURE_REASONS else None))


def _restore_projection(report, projection):
    path = urlsplit(report.url).path
    _, separator, session = path.rpartition('/reports/')
    parsed = _projection_result(projection, session) if separator and _session_uuid(session) else None
    if parsed and parsed['status'] == report.status:
        if report.status == 'report_ready':
            parsed['status'] = 'report_saved'
        return replace(report, delivery_failure_reason=None, **parsed)
    return None


def _finish_ack(receiver, session, accepted_at, url):
    if (not isinstance(receiver, str) or not receiver
            or not isinstance(session, str) or _session_uuid(session) is None
            or url != report_url(receiver, session)
            or _wire_timestamp(accepted_at) is None or _result_endpoint(url) is None):
        return None
    return _FinishAck(receiver, session, accepted_at)


def _legacy_projection(projection):
    # Read-only check for previously saved dual-projection history rows.
    # New rows retain the exact validated receiver result instead.
    if projection['projectionVersion'] == '5':
        return _legacy_projection(_process_base_projection(projection))
    if projection['projectionVersion'] == '4':
        return _legacy_projection(_typed_base_projection(projection))
    if projection['projectionVersion'] == '1':
        return projection
    result = deepcopy(projection)
    result['projectionVersion'] = '1'
    security = result['activity']['security']
    if security['residualScope'] == 'unknown':
        security['unresolvedCurrentReads'] = security['unresolvedCarriedReads'] = None
    scopes = []
    accounted_carry = None
    for row in security['verifiedExpected']:
        if row['scope'] not in ('proven_pre_start', 'approved_pre_run', 'permitted_mixed'):
            scopes.append(row)
        elif accounted_carry is None:
            row['scope'] = 'approved_pre_run'
            accounted_carry = row
            scopes.append(row)
        else:
            accounted_carry['carriedReads'] += row['carriedReads']
    security['verifiedExpected'] = scopes
    return result


def _read_history(rows, *, archived_entries=None):
    if not isinstance(rows, list):
        return {}
    reports = {}
    for value in rows[:HISTORY_LIMIT]:
        report = _read_report(value)
        if report is None:
            continue
        if archived_entries is None:
            projection = value.get('result')
            restored = _restore_projection(report, projection)
            if restored is not None:
                for version in ('5', '4', '3', '2'):
                    detail = value.get('result_v' + version)
                    if isinstance(detail, dict) and detail.get('projectionVersion') == version:
                        candidate = _restore_projection(report, detail)
                        if candidate is not None and _legacy_projection(detail) == projection:
                            restored = candidate
                            break
            if restored is None and report.status == 'report_ready':
                report = replace(report, status='report_unconfirmed')
            ack = value.get('finish_ack')
            if ('result' not in value and report.status in ('report_pending', 'interrupted')
                    and _exact_dict(ack, 'receiver session_id accepted_at')):
                report = replace(report, finish_ack=_finish_ack(
                    ack['receiver'], ack['session_id'], ack['accepted_at'], report.url,
                ))
        else:
            entry = archived_entries.get(report.url)
            restored = None
            if (isinstance(entry, dict) and entry.get('started') == report.started
                    and entry.get('legacyStatus') == report.status):
                status = entry.get('status')
                if isinstance(status, str) and ROLLBACK_STATUSES.get(status, status) == report.status:
                    restored = _restore_projection(replace(report, status=status), entry.get('result'))
                    if status in ('report_pending', 'report_unconfirmed', 'report_unavailable'):
                        report = replace(report, status=status)
            report = replace(report, archived=True)
        if restored is not None and archived_entries is None:
            restored = replace(restored, catalogue_revision=_catalogue_revision(value.get('catalogue_revision')))
            restored = replace(restored, check_measurements=_check_measurements(value.get('check_measurements')))
        reports[report.url] = restored or report
    return reports


def _serialize_reports(reports):
    history = []
    for report in reports:
        entry = {key: getattr(report, key) for key in HISTORY_FIELDS}
        if report.status == 'report_saved':
            entry['status'] = 'report_ready'
        if report.result is not None:
            entry['result'] = report.result
            if report.catalogue_revision is not None:
                entry['catalogue_revision'] = report.catalogue_revision
            if report.check_measurements is not None:
                entry['check_measurements'] = _check_measurements(report.check_measurements)
        elif report.finish_ack is not None:
            entry['finish_ack'] = report.finish_ack._asdict()
        history.append(entry)
    return history


def _clear_result(report):
    return replace(report, assessment=None, sensor_quality=(), activity=(), observation_sufficient=None,
                   assessment_version=None, result=None, catalogue_revision=None, check_measurements=None)


def _process_identity(client):
    try:
        pid, ticks = map(int, client.memory.process_identity().split(':'))
        if pid > 0 and ticks > 0:
            created = datetime.fromtimestamp((ticks - 116444736000000000) / 1e7, timezone.utc)
            return pid, created.isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (AttributeError, OSError, OverflowError, ValueError):
        pass
    return None


def _recording_name(metadata, kills) -> str:
    character = metadata.character_name or 'Run'
    generated = {f'{character} {metadata.created_label}'}
    if kills is not None:
        generated.add(f'{character} {format_recording_kill_count(kills)} {metadata.created_label}')
        legacy_count = format_recording_kill_count(kills, whole_millions=True)
        generated.add(f'{character} {legacy_count} {metadata.created_label}')
    return character if metadata.name in generated else metadata.name


def _matches_recording(samples, snapshot) -> bool:
    timer = snapshot.game_time_seconds
    if not snapshot.stage_ptr or snapshot.stage_index is None or timer is None or not isfinite(timer):
        return False
    for before, after in zip(samples, samples[1:]):
        left, right = before[0], after[0]
        if left is None or right is None or not 0 < right - left <= 2.5:
            continue
        if not left <= snapshot.captured_at <= right:
            continue
        stage = (snapshot.stage_ptr, snapshot.stage_index)
        if tuple(before[1:3]) == tuple(after[1:3]) == stage and before[3] <= timer <= after[3]:
            return True
    return False


class ValidatorReports:
    """Keeps report links and display metadata. Transport and write keys stay in RAM."""

    def __init__(self, *, save_in_background=False, fetch_report=None):
        sidecar = config.user_config.get(HISTORY_RESULTS_KEY)
        entries = (sidecar.get('entries') if isinstance(sidecar, dict)
                   and type(sidecar.get('version')) is int and sidecar['version'] == 1 else None)
        # Previous releases used two keys and sometimes stored unpinned results.
        # Read those keys without rewriting them, including when new history is saved.
        self._previous_reports = _read_history(
            config.user_config.get(HISTORY_KEY), archived_entries=entries if isinstance(entries, dict) else {},
        )
        self._reports = _read_history(config.user_config.get(CURRENT_HISTORY_KEY))
        self._saved = tuple(self._reports.values())
        self._run_reports = {}
        self._pending_recordings = deque(maxlen=32)
        self._recording_runs = {}
        self._recording_details = {}
        self._active_id = None
        self._active_report = None
        self._last_run_report = None
        self._last_url = ''
        self._base = ''
        self._enabled = False
        self._last_save_attempt = float('-inf')
        self._save_in_background = save_in_background
        self._saving = None
        self._fetch_report = fetch_report
        self._fetch_slot = threading.Lock() if fetch_report is not None else None
        self._network = None
        self._lookup = None
        self._lookup_retries = {}
        self._confirmed_until = {}
        self.save_failed = False

    def observe_recording(self, state, stats_client, game_client):
        recording_id = state.metadata.recording_id
        if not recording_id or not state.snapshots:
            return
        if not self._enabled and recording_id not in self._recording_runs:
            return
        snapshot = state.snapshots[-1]
        previous = self._recording_details.get(recording_id)
        kills = state.metadata.mob_kills
        if kills is None:
            kills = snapshot.mob_kills
        if previous and (kills is None or previous[1] is not None and previous[1] > kills):
            kills = previous[1]
        self._recording_details[recording_id] = (state.metadata, kills, snapshot.captured_at)
        if len(self._recording_details) > HISTORY_LIMIT:
            old = next(iter(self._recording_details))
            del self._recording_details[old]
            self._recording_runs.pop(old, None)
        if (
            state.status == RECORDING and self._enabled
            and (previous is None or previous[2] != snapshot.captured_at)
        ):
            process = _process_identity(stats_client)
            if process is not None and process == _process_identity(game_client):
                self._pending_recordings.append((recording_id, process, _RecordingSample(
                    snapshot.captured_at, snapshot.stage_ptr, snapshot.stage_index, snapshot.game_time_seconds,
                )))

    def refresh(self, snapshot, base=None, *, resume_base='', force=False, persist=True):
        # The delivery snapshot belongs to the active receiver. History recovery
        # only uses the receiver selected with current consent.
        if base is not None:
            self._base = base
        base = self._base
        self._enabled = snapshot.get('enabled', False)
        runs = {run_id: run for run_id, run in (snapshot.get('delivery') or {}).get('runs', {}).items()
                if run.get('protocol_version') == '3'}
        # Do not keep presenting a previously fetched result as currently
        # available forever, even if the application stays open.
        self._reports = {url: self._present_report(report) for url, report in self._reports.items()}
        self._active_id = snapshot.get('active_run_id')
        self._match_recordings(runs)
        self._run_reports = {}
        self._last_run_report = None
        live_acks = set()
        for run_id, run in runs.items():
            previous_url = report_url(base, run.get('previous_session_id'))
            if previous_url in self._reports:
                self._reports[previous_url] = replace(
                    _clear_result(self._reports[previous_url]), status='interrupted', partial=True, finish_ack=None,
                )
            status = run_display_status(run, observing=snapshot.get('state') == 'observing')
            url = report_url(base, run.get('session_id'))
            retained = self._reports.get(url)
            if (status in ('failed', 'expired') and retained is not None
                    and (retained.result is not None or retained.finish_ack is not None
                         or retained.status=='finish_unconfirmed'
                         and retained.delivery_failure_reason in DELIVERY_FAILURE_REASONS)):
                # A stale delivery snapshot cannot supersede durable acceptance
                # or erase a terminal reason already saved by the queue bridge.
                # This also applies when it no longer advertises availability.
                self._run_reports[run_id] = url
                if retained.finish_ack is not None:
                    live_acks.add(url)
                if not self._active_id:
                    self._last_run_report = None
                continue
            if not report_available(run):
                if (run_id == self._active_id or (not self._active_id and run.get('finish_requested'))):
                    self._last_run_report = ValidatorReport('', run.get('started_at') or '', status)
                continue
            if not url:
                continue
            report = self._reports.get(url)
            if report is None:
                report = ValidatorReport(url, run.get('started_at') or datetime.now(timezone.utc).isoformat(), 'active')
                self._reports = {url: report, **self._reports}
            reason = run.get('finish_reason')
            if status == 'report_pending' and report.status in (
                'report_ready', 'report_saved', 'report_unavailable', 'report_unconfirmed', 'interrupted', 'expired',
            ):
                status = report.status
            finished = run.get('status') == 'finished' and run.get('finish_acknowledged') is True
            if finished and status == 'interrupted' and report.status == 'expired':
                status = 'expired'
            short_attempt = report.short_attempt
            observed_ms = run.get('observed_ms')
            if run.get('local_report_available') is True or reason == 'run_ended' or status in ('failed', 'expired'):
                short_attempt = False
            elif type(observed_ms) is int and observed_ms >= 0:
                short_attempt = observed_ms < MIN_HISTORY_OBSERVATION_MS
            if status != report.status:
                report = _clear_result(report)
            finish_ack = None
            if finished and status in ('report_pending', 'interrupted') and report.result is None:
                finish_ack = _finish_ack(base, run['session_id'], run.get('last_ack'), url)
                if finish_ack is not None:
                    live_acks.add(url)
            report = replace(report, status=status, short_attempt=short_attempt, finish_ack=finish_ack,
                             partial=bool(run.get('partial')) if status == 'interrupted' else False)
            self._reports[url] = report
            self._run_reports[run_id] = url
            if not self._active_id:
                self._last_run_report = None

        self._apply_recording_details(runs)
        # Sessions from the same run can share a start time. Prefer the newer
        # report on ties, including after a history reload.
        ordered = sorted(self._reports.values(), key=lambda item: item.started, reverse=True)
        prioritized = sorted(ordered, key=lambda item: item.hidden_by_default)
        retained = {report.url for report in prioritized[:HISTORY_LIMIT]}
        self._reports = {report.url: report for report in ordered if report.url in retained}
        self._confirmed_until = {url: deadline for url, deadline in self._confirmed_until.items()
                                 if url in retained and self._reports[url].status == 'report_ready'}
        self._refresh_results(start=persist, live_acks=live_acks, resume_base=resume_base)
        self._active_report = self._reports.get(self._run_reports.get(self._active_id))
        last = self._reports.get(self._last_url)
        if last is None or last.hidden_by_default:
            self._last_url = ''
        for url in self._run_reports.values():
            report = self._reports.get(url)
            if report is not None and not report.hidden_by_default and (
                not self._last_url
                or report.started >= self._reports[self._last_url].started
            ):
                self._last_url = url
        if persist:
            self.save(force=force)

    def _recover_history_slot(self, started):
        if _wire_timestamp(started) is None:
            return False
        if len(self._reports) < HISTORY_LIMIT:
            return True
        # Apply the existing history limit without evicting an outstanding
        # ACK or a newer run when recovering an older delivery.
        candidates = [report for report in self._reports.values()
                      if report.finish_ack is None and report.started < started
                      and report.status not in ('active', 'retrying', 'finish_pending', 'enrolling')]
        if not candidates:
            return False
        oldest = min(candidates, key=lambda report: (not report.hidden_by_default, report.started))
        del self._reports[oldest.url]
        return True

    def restore_unconfirmed(self, receiver, session, *, started, reason=None):
        """Keep an expired or refused delivery visible without inventing a result."""
        if not isinstance(receiver, str) or not isinstance(session, str) or _session_uuid(session) is None:
            return False
        url = report_url(receiver, session)
        if _result_endpoint(url) is None or _wire_timestamp(started) is None:
            return False
        if reason not in DELIVERY_FAILURE_REASONS:reason=None
        if url not in self._reports:
            if not self._recover_history_slot(started):
                return False
            self._reports[url] = ValidatorReport(url, started, 'finish_unconfirmed', short_attempt=False)
        # Existing acknowledged reports take precedence over a stale queue.
        report=self._reports[url]
        if report.result is None and report.finish_ack is None:
            if report.started!=started:return False
            self._reports[url]=replace(report,status='finish_unconfirmed',short_attempt=False,
                                       delivery_failure_reason=reason)
        self.save()
        return any(saved.url==url and (saved.result is not None or saved.finish_ack is not None or
                   (saved.status=='finish_unconfirmed' and saved.started==started
                    and saved.delivery_failure_reason==reason)) for saved in self._saved)

    def restore_finish(self, receiver, session, accepted_at, *, started=None):
        """GUI thread only. A delivery checkpoint can retire after durable handoff."""
        if not isinstance(session, str) or not isinstance(receiver, str):
            return False
        url = report_url(receiver, session)
        ack = _finish_ack(receiver, session, accepted_at, url)
        if ack is None:
            return False
        report = self._reports.get(url)
        if report is None:
            if not self._recover_history_slot(started):
                return False
            report = ValidatorReport(url, started, 'finish_unconfirmed')
        if report.result is not None:
            if not _matches_finish_ack(accepted_at, report.result.get('finishedAt')):
                return False
        elif report.finish_ack is not None:
            if report.finish_ack != ack:
                return False
        elif report.status in ('finish_unconfirmed', 'finish_pending', 'retrying', 'active'):
            report = replace(report, status='report_pending', finish_ack=ack, short_attempt=False,delivery_failure_reason=None)
            self._reports[url] = report
        else:
            return False
        self.save()
        return any(saved.url == url and (
            saved.finish_ack == ack or (saved.result is not None
                and _matches_finish_ack(accepted_at, saved.result.get('finishedAt')))
        ) for saved in self._saved)

    def _refresh_results(self, *, start, live_acks, resume_base):
        now = time.monotonic()
        pending = {
            url: report for url, report in self._reports.items()
            if report.finish_ack is not None and report.result is None
            and report.status in ('report_pending', 'interrupted')
        }
        authorized = {
            url for url, report in pending.items() if url in live_acks or report.finish_ack.receiver == resume_base
        }
        if self._lookup is not None:
            lookup = self._lookup
            url, job, started, expected_status, ack, deadline, _ = lookup
            report = pending.get(url)
            same_report = (report is not None and report.started == started
                           and report.status == expected_status and report.finish_ack == ack)
            if not same_report or url not in authorized:
                self._cancel_lookup()
                if not same_report:
                    self._lookup_retries.pop(url, None)
            else:
                if not job.done() and now < deadline:
                    return
                result = job.result() if job.done() else None
                self._cancel_lookup()
                if isinstance(result, dict):
                    projection = result.get('result')
                    if (result.get('assessment_version') != '19' or not isinstance(projection, dict)
                            or projection.get('assessmentVersion') != '19'
                            or projection.get('sessionId') != ack.session_id
                            or not _matches_finish_ack(ack.accepted_at, projection.get('finishedAt'))
                            or (expected_status == 'interrupted' and result.get('status') not in ('interrupted', 'expired'))):
                        result = None
                if isinstance(result, dict):
                    self._reports[url] = replace(report, finish_ack=None, **result)
                    if result.get('status') == 'report_ready':
                        self._confirmed_until[url] = job.completed_at + REPORT_CONFIRMATION_WINDOW
                        self._reports[url] = self._present_report(self._reports[url])
                    pending.pop(url)
                else:
                    attempt, _ = self._lookup_retries.get(url, (0, 0))
                    if attempt + 1 == len(REPORT_REFRESH_DELAYS):
                        if expected_status == 'report_pending':
                            status = 'report_unavailable' if result == 'missing' else 'report_unconfirmed'
                            self._reports[url] = replace(report, status=status, finish_ack=None)
                            pending.pop(url)
                        else:
                            self._lookup_retries[url] = attempt, float('inf')
                    else:
                        self._lookup_retries[url] = attempt + 1, now + REPORT_REFRESH_DELAYS[attempt + 1]
        self._lookup_retries = {url: self._lookup_retries[url] for url in pending if url in self._lookup_retries}
        if not start:
            return
        for url, report in pending.items():
            if url not in authorized:
                continue
            if now < self._lookup_retries.get(url, (0, 0))[1]:
                continue
            deadline = time.monotonic() + REPORT_LOOKUP_TIMEOUT
            transport = None
            if self._fetch_report is None:
                if self._network is None:
                    self._network = QNetworkAccessManager()
                transport = _HttpReportLookup(self._network, url, deadline)
                job = transport.job
            else:
                job = self._start_injected_lookup(url, deadline)
                if job is None:
                    return
            self._lookup = _PendingLookup(url, job, report.started, report.status,
                                          report.finish_ack, deadline, transport)
            break

    def _cancel_lookup(self):
        lookup, self._lookup = self._lookup, None
        if lookup is not None and lookup.transport is not None:
            lookup.transport.cancel()

    def _start_injected_lookup(self, url, deadline):
        # A blocking test adapter gets one worker slot, even after a timeout.
        if not self._fetch_slot.acquire(blocking=False):
            return None
        job = _LookupFuture()

        def work():
            try:
                result = self._fetch_report(url)
            except Exception:
                result = None
            finally:
                self._fetch_slot.release()
            completed_at = time.monotonic()
            job.complete(result if completed_at < deadline else None, received_at=completed_at)

        try:
            threading.Thread(target=work, name='ValidatorReportLookupTest', daemon=True).start()
        except RuntimeError:
            self._fetch_slot.release()
            job.complete(None)
        return job

    def _match_recordings(self, runs):
        if not self._pending_recordings:
            return
        consumed = set()
        for index, (recording_id, process, snapshot) in enumerate(self._pending_recordings):
            if recording_id not in self._recording_details:
                continue
            # Both samples must bracket the recording's actual capture on
            # the Windows monotonic clock, on the same process and stage.
            # Timer rollback and reused seeds alone cannot establish a link.
            candidates = [
                run_id for run_id, run in runs.items()
                if run.get('process') == process and _matches_recording(run.get('samples', ()), snapshot)
            ]
            if len(candidates) == 1:
                run_id = candidates[0]
                generation = (run_id, runs[run_id].get('previous_session_id'))
                self._recording_runs.setdefault(recording_id, set()).add(generation)
                consumed.add(index)
        self._pending_recordings = deque(
            (entry for index, entry in enumerate(self._pending_recordings)
             if index not in consumed and entry[0] in self._recording_details),
            maxlen=self._pending_recordings.maxlen,
        )

    def _apply_recording_details(self, runs):
        current_generations = {(run_id, run.get('previous_session_id')) for run_id, run in runs.items()}
        for recording_id, generations in self._recording_runs.items():
            # Earlier associations are already in history. Keep pending matches
            # only for transport generations that can still receive metadata.
            generations.intersection_update(current_generations)
            for run_id, _ in generations:
                url = self._run_reports.get(run_id)
                if not url or url not in self._reports:
                    continue
                report = self._reports[url]
                metadata, kills, _ = self._recording_details[recording_id]
                recording_ids = tuple(dict.fromkeys((*report.recording_ids, recording_id)))
                name = _recording_name(metadata, kills) if recording_ids[0] == recording_id else report.name
                kills = max((count for count in (report.kills, kills) if count is not None), default=None)
                self._reports[url] = replace(report, recording_ids=recording_ids, name=name, kills=kills)

    def save(self, *, force=False):
        if self._saving is not None:
            job, saved = self._saving
            if not force and not job.done():
                return
            self._saving = None
            self.save_failed = not job.result()
            if not self.save_failed:
                self._saved = saved
        reports = self._reports_to_save()
        now = time.monotonic()
        if reports == self._saved or not force and now - self._last_save_attempt < 2:
            return
        self._last_save_attempt = now
        if self._save_in_background and not force:
            job = Future()
            worker = threading.Thread(
                target=lambda: job.set_result(self._write_reports(reports)),
                name='ValidatorHistorySave', daemon=True,
            )
            try:
                worker.start()
            except RuntimeError:
                self.save_failed = True
            else:
                self._saving = job, reports
            return
        self.save_failed = not self._write_reports(reports)
        if not self.save_failed:
            self._saved = reports

    def _reports_to_save(self):
        return tuple(
            replace(report, status='finish_unconfirmed', kills=None)
            if report.status in ('active', 'retrying', 'finish_pending', 'enrolling') else report
            for report in self._reports.values()
        )

    def begin_final_save(self):
        self._cancel_lookup()
        reports = self._reports_to_save()
        result = Future()
        previous = self._saving
        self._saving = None
        saved = self._saved
        if previous is None and reports == saved:
            result.set_result(True)
            return result

        def work():
            last_saved = saved
            if previous is not None:
                job, pending = previous
                if job.result():
                    last_saved = pending
            result.set_result(reports == last_saved or self._write_reports(reports))

        def finish():
            try:
                work()
            except Exception as exc:
                result.set_exception(exc)

        thread = threading.Thread(target=finish, name='ValidatorHistoryFinalize', daemon=True)
        thread.start()
        return result

    @staticmethod
    def _write_reports(reports):
        try:
            if config.profile_read_only_reason():
                return False
            history = _serialize_reports(reports)

            def update(settings):
                settings[CURRENT_HISTORY_KEY] = history

            return config.update_config(update).success
        except Exception:
            logging.getLogger(__name__).exception('Could not save Validator report history')
            return False

    def _present_report(self, report):
        if report is None or report.status != 'report_ready':
            return report
        # A successful GET is only a recent availability observation. Keep
        # the saved verdict when it becomes stale, without re-fetching history.
        finished = _timestamp((report.result or {}).get('finishedAt'))
        past_retention = (finished is not None and
                          datetime.now(timezone.utc) - finished >= timedelta(days=REPORT_RETENTION_DAYS))
        if past_retention or time.monotonic() >= self._confirmed_until.get(report.url, 0):
            return replace(report, status='report_saved')
        return report

    def recent(self, recordings=()):
        combined = {**self._reports}
        for url, report in self._previous_reports.items():
            combined.setdefault(url, report)
        ordered = sorted(combined.values(), key=lambda item: item.started, reverse=True)
        retained = {report.url for report in sorted(ordered, key=lambda item: item.hidden_by_default)[:HISTORY_LIMIT]}
        by_id = {recording.recording_id: recording for recording in recordings if recording.recording_id}
        reports = []
        for report in ordered:
            if report.url not in retained:
                continue
            metadata = by_id.get(report.recording_ids[0]) if report.recording_ids else None
            if metadata is not None:
                kills = metadata.mob_kills if metadata.mob_kills is not None else report.kills
                report = replace(report, name=_recording_name(metadata, kills), kills=kills)
            reports.append(self._present_report(report))
        return tuple(reports)

    def live(self) -> ValidatorReport | None:
        if self._active_id:
            return self._present_report(self._active_report or self._last_run_report)
        return self._present_report(self._last_run_report or self._reports.get(self._last_url))

    def for_recording(self, recording_id) -> ValidatorReport | None:
        if not recording_id:
            return None
        candidates = (report for report in (*self._reports.values(), *self._previous_reports.values())
                      if recording_id in report.recording_ids)
        return self._present_report(max(candidates, key=lambda item: item.started, default=None))
