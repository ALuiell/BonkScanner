"""Compact report actions and the Validator run list."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache

from PySide6.QtCore import QDateTime, QLocale, QPointF, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

from app.validator_reports import initial_security_gap_ns
from ui import i18n as l10n


@lru_cache(maxsize=24)
def validator_icon(kind, color, size=14):
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 16, size / 16)
    painter.setPen(QPen(QColor(color), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if kind == 'copy':
        painter.drawRoundedRect(QRectF(6, 5, 7.5, 8.5), 1.4, 1.4)
        path = QPainterPath(QPointF(3.5, 11))
        path.lineTo(3.5, 3.5)
        path.quadTo(3.5, 2, 5, 2)
        path.lineTo(11, 2)
        painter.drawPath(path)
    elif kind == 'open':
        painter.drawLine(QPointF(4, 12), QPointF(12, 4))
        painter.drawLine(QPointF(7, 4), QPointF(12, 4))
        painter.drawLine(QPointF(12, 4), QPointF(12, 9))
    elif kind == 'shield':
        path = QPainterPath(QPointF(8, 2))
        path.lineTo(13, 4)
        path.lineTo(13, 7)
        path.cubicTo(13, 10, 11, 12, 8, 14)
        path.cubicTo(5, 12, 3, 10, 3, 7)
        path.lineTo(3, 4)
        path.closeSubpath()
        painter.drawPath(path)
    elif kind == 'dot':
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QRectF(2, 2, 12, 12))
    painter.end()
    return QIcon(pixmap)


def report_status(status):
    return {
        'archived': l10n.tr('Archived report'),
        'active': l10n.tr('Collecting'),
        'retrying': l10n.tr('Collecting'),
        'finish_pending': l10n.tr('Finalizing'),
        'report_pending': l10n.tr('Finalizing'),
        'finish_unconfirmed': l10n.tr('Completion is unconfirmed'),
        'finished': l10n.tr('Completion confirmed'),
        'report_ready': l10n.tr('Report ready'),
        'report_saved': l10n.tr('Saved assessment'),
        'report_unavailable': l10n.tr('Report unavailable'),
        'report_unconfirmed': l10n.tr('Report could not be verified'),
        'offline': l10n.tr('Offline'),
        'interrupted': l10n.tr('Interrupted'),
        'expired': l10n.tr('Observation interrupted'),
        'failed': l10n.tr('Delivery interrupted'),
    }.get(status, l10n.tr('Waiting'))


def _warning(report):
    return (report.status in ('interrupted', 'expired', 'failed', 'finish_unconfirmed', 'retrying',
                              'report_unavailable', 'report_unconfirmed')
            or report.assessment in ('findings', 'inconclusive')
            or (report.result or {}).get('eligibility', {}).get('status') == 'not_favorable')


def report_details(report, *, detailed=True):
    if report is None:
        return ''
    if report.status=='finish_unconfirmed' and report.result is None and report.finish_ack is None:
        if report.delivery_failure_reason=='expired':
            return str(l10n.tr('Delivery window expired. Finish is unconfirmed; retries stopped. A complete report for this run can no longer be obtained.'))
        if report.delivery_failure_reason=='server_terminal':
            return str(l10n.tr('The server refused further delivery. Finish is unconfirmed; retries stopped.'))
    outcomes = {
        'no_findings': l10n.tr('No findings'), 'findings': l10n.tr('Findings'),
        'inconclusive': l10n.tr('Inconclusive'),
    }
    channels = {
        'etw': l10n.tr('ETW'), 'security4663': l10n.tr('Security 4663'),
        'census': l10n.tr('Handle census'), 'environment': l10n.tr('Game environment'),
        'files': l10n.tr('File integrity'), 'fileIntegrity': l10n.tr('File integrity'),
        'boundaries': l10n.tr('Run boundaries'), 'imageLoad': l10n.tr('Image loads'),
        'processAccess': l10n.tr('Process access'),
    }
    levels = {
        'full': l10n.tr('Complete'), 'minor_gaps': l10n.tr('Minor gaps'),
        'limited': l10n.tr('Limited'), 'critical': l10n.tr('Critical gaps'),
        'unknown': l10n.tr('Unknown'), 'unavailable': l10n.tr('Unavailable'),
    }
    activity = {'finding': l10n.tr('Findings'), 'no_findings': l10n.tr('No findings'),
                'use_observed': l10n.tr('Access use recorded'), 'review': l10n.tr('Material activity requires review')}
    result = report.result
    historical = report.status == 'report_saved'
    lines = [l10n.tr('Current report availability is unverified.')] if historical else []
    if report.archived or not result:
        return ''
    lines.append(_result_details(result, channels, levels, outcomes, activity, detailed=detailed,
                                 coverage=getattr(report,'check_measurements',None)))
    if detailed:
        lines.append(l10n.tr('Catalogue revision: {p0}', p0=report.catalogue_revision or l10n.tr('Unknown')))
    return '\n'.join(map(str, lines))


def _safe_detail(value):
    """Bound untrusted report text and keep Qt tooltips from interpreting markup."""
    if isinstance(value, bool):
        return str(l10n.tr('Yes') if value else l10n.tr('No'))
    if isinstance(value, (int, float)):
        return str(value)[:40]
    if isinstance(value, str):
        return ''.join(c if c.isprintable() and c not in '<>&' else ' ' for c in value[:120])
    return ''


def _result_details(result, channels, levels, outcomes, activity_states, *, detailed, coverage=None):
    pending = l10n.tr('Pending')
    unknown = l10n.tr('Unknown')
    states = {**activity_states, 'pending': pending, 'unknown': unknown,
              'findings': l10n.tr('Findings'), 'review': l10n.tr('Material activity requires review')}
    eligibility = result.get('eligibility') or {}
    observation = result.get('observation') or {}
    activity = result.get('activity') or {}
    eligibility_values = {'pending': pending, 'favorable': l10n.tr('Favorable'),
                          'not_favorable': l10n.tr('Not favorable')}
    lines = [l10n.tr('Eligibility: {p0}', p0=eligibility_values.get(eligibility.get('status'), unknown))]
    assessment = eligibility.get('assessmentStatus')
    if assessment in outcomes:
        lines.append(l10n.tr('Server assessment: {p0}', p0=outcomes[assessment]))
    grade = {'full': l10n.tr('Complete'), 'qualified': l10n.tr('Qualified')}
    if eligibility.get('quality') in grade:
        lines.append(l10n.tr('Eligibility quality: {p0}', p0=grade[eligibility['quality']]))
    sufficient = observation.get('sufficient')
    lines.append(l10n.tr('Sufficient required observation') if sufficient is True else
                 l10n.tr('Insufficient required observation') if sufficient is False else
                 l10n.tr('Required observation: Unknown'))
    if activity.get('status') in states:
        lines.append(l10n.tr('Activity: {p0}', p0=states[activity['status']]))
    image = result.get('imageLoad') or {}
    image_states = {'unknown': unknown, 'unavailable': l10n.tr('Unavailable'),
                    'partial': l10n.tr('Partial coverage'), 'observed': l10n.tr('Observed')}
    image_status = image_states.get(image.get('status'), unknown)
    if not detailed:
        lines.append(l10n.tr('Image loads: {p0}', p0=image_status))
        return '\n'.join(map(str, lines))
    for section in (eligibility, observation):
        reasons = section.get('reasons') or []
        if reasons:
            details = ', '.join(filter(None, (_safe_detail(reason) for reason in reasons[:10])))
            if details:
                lines.append(l10n.tr('Reasons: {p0}', p0=details))
    quality = observation.get('channels') or {}
    if isinstance(quality, dict):
        entries = []
        for channel, value in quality.items():
            if channel not in channels:
                continue
            reason = _safe_detail(value.get('reason')) if isinstance(value, dict) else ''
            if channel == 'security4663' and (gap := initial_security_gap_ns(value)) is not None:
                reason = f'≤ {(gap + 999_999) // 1_000_000} ms'
            value = value.get('level') if isinstance(value, dict) else value
            entries.append(f'{channels[channel]}: {levels.get(value, unknown)}' + (f' ({reason})' if reason else ''))
        if entries:
            lines.append(l10n.tr('Observation quality: {p0}', p0=' · '.join(entries)))
    def measurement(value):
        return str(value) if type(value) in (int,float) else str(unknown)
    etw=quality.get('etw') or {}
    percent=etw.get('observationPercent')
    lines.append(l10n.tr('ETW measurements: time {p0}, gaps {p1}, longest gap {p2} ms, lost events {p3}, lost buffers {p4}, dropped records {p5}',
        p0=f'{percent:.2f}%' if type(percent) in (int,float) else str(unknown),
        p1=measurement(etw.get('gapCount')),p2=measurement(etw.get('longestGapMs')),
        p3=measurement(etw.get('eventsLost')),p4=measurement(etw.get('buffersLost')),p5=measurement(etw.get('recordsDropped'))))
    for source,channel in (('processAccess','census'),('environment','environment'),('fileIntegrity','files')):
        measured=(coverage or {}).get(source) or {}
        lines.append(l10n.tr('Check measurements ({p0}): checks {p1}, failed {p2}, unresolved {p3}, last success {p4} ms',
            p0=str(channels[channel]),p1=measurement(measured.get('checks')),p2=measurement(measured.get('failed')),
            p3=measurement(measured.get('unresolved')),p4=measurement(measured.get('lastSuccessOffsetMs'))))
    attribution = {'not_assessed': l10n.tr('Not assessed'), 'resolved': l10n.tr('Resolved'),
                   'review': l10n.tr('Requires review'), 'unknown': unknown}
    if activity.get('attribution') in attribution:
        lines.append(l10n.tr('Attribution: {p0}', p0=attribution[activity['attribution']]))
    activity_channels = activity.get('channels') or {}
    if isinstance(activity_channels, dict):
        entries = []
        for channel, value in activity_channels.items():
            if channel not in channels:
                continue
            value = value.get('status') if isinstance(value, dict) else value
            entries.append(f'{channels[channel]}: {states.get(value, unknown)}')
        if entries:
            lines.append(l10n.tr('Activity: {p0}', p0=' · '.join(entries)))
    for key, label in (('requestedRights', lambda value: l10n.tr('Requested rights: {p0}', p0=value)),
                       ('grantedRights', lambda value: l10n.tr('Granted rights: {p0}', p0=value)),
                       ('exercisedRights', lambda value: l10n.tr('Exercised rights: {p0}', p0=value))):
        value = activity.get(key)
        if isinstance(value, list):
            value = ', '.join(filter(None, (_safe_detail(item) for item in value[:10])))
        else:
            value = _safe_detail(value)
        if value:
            lines.append(label(value))
    security = activity.get('security')
    if isinstance(security, dict):
        fields = []
        for key, label in (('reads', l10n.tr('Reads')), ('writes', l10n.tr('Writes')),
                           ('moduleReads', l10n.tr('Module reads')), ('carriedUnknown', l10n.tr('Carried unknown')),
                           ('sharedPrevious', l10n.tr('Shared previous')), ('detailOmitted', l10n.tr('Details omitted')),
                           ('residualScope', l10n.tr('Residual scope'))):
            value = _safe_detail(security.get(key))
            if value:
                fields.append(f'{label}: {value}')
        issues = security.get('issues')
        if isinstance(issues, list) and issues:
            fields.append(f"{l10n.tr('Reasons')}: " + ', '.join(_safe_detail(v) for v in issues[:10]))
        if fields:
            lines.append(l10n.tr('Security: {p0}', p0=' · '.join(fields)))
        typed=result.get('typedOperations')
        operations=result.get('processOperations')
        if isinstance(operations,dict):
            for key,label in (('reads',l10n.tr('Reads')),('writes',l10n.tr('Writes'))):
                counts=operations[key]
                lines.append(l10n.tr('Operations ({p0}): total {p1}, permitted {p2}, denied {p3}, unexplained {p4}',
                    p0=str(label),p1=str(counts['total']),p2=str(counts['permitted']),
                    p3=str(counts['denied']),p4=str(counts['unexplained'])))
        elif result.get('projectionVersion')=='4' and isinstance(typed,dict):
            lines.append(l10n.tr('Allowed Discord activity: reads {p0}, writes {p1}', p0=str(typed.get('qualifiedReads',0)), p1=str(typed.get('qualifiedWrites',0))))
        expected = security.get('verifiedExpected')
        for scope in expected[:10] if isinstance(expected, list) else ():
            if isinstance(scope, dict):
                name, current, carried = (_safe_detail(scope.get(key)) for key in ('scope', 'currentReads', 'carriedReads'))
                if name and current and carried:
                    if scope.get('scope') == 'proven_pre_start':
                        lines.append(l10n.tr('Proven before run start (report only): {p0}', p0=carried))
                    else:
                        lines.append(l10n.tr('Verified expected reads ({p0}): {p1} current, {p2} carried',
                                             p0=name, p1=current, p2=carried))
    fields = [str(image_status)]
    for key, label in (('routeStatus', l10n.tr('Route status')), ('loaded', l10n.tr('Loaded')),
                       ('unloaded', l10n.tr('Unloaded')), ('retainedModuleGroups', l10n.tr('Retained module groups')),
                       ('observedThroughMs', l10n.tr('Observed through (ms)')),
                       ('terminalUncertaintyMs', l10n.tr('End uncertainty (ms)'))):
        value = _safe_detail(image.get(key))
        if value:
            fields.append(f'{label}: {value}')
    loss = image.get('loss')
    if isinstance(loss, dict):
        for key, label in (('modulesOmitted', l10n.tr('Modules omitted')), ('dropped', l10n.tr('Dropped')),
                           ('decodeErrors', l10n.tr('Decode errors')), ('unassigned', l10n.tr('Unassigned'))):
            value = _safe_detail(loss.get(key))
            if value:
                fields.append(f'{label}: {value}')
    lines.append(l10n.tr('Image loads: {p0}', p0=' · '.join(fields)))
    findings = activity.get('findings')
    if isinstance(findings, list) and findings:
        values = [_safe_detail(item) for item in findings[:10] if isinstance(item, str)]
        if any(values):
            lines.append(l10n.tr('Findings: {p0}', p0=', '.join(filter(None, values))))
    return '\n'.join(map(str, lines))


def _action(text, kind, hint, *, inline=False):
    button = l10n.localized(QPushButton, text)
    button.setObjectName('validatorInlineAction' if inline else 'validatorHistoryAction')
    button.setCursor(Qt.PointingHandCursor)
    button.setIcon(validator_icon(kind, '#A2CCED'))
    button.setIconSize(QSize(13, 13))
    l10n.display(button, 'setToolTip', hint)
    l10n.display(button, 'setAccessibleName', hint)
    if not text:
        button.setFixedWidth(28)
    return button


class ValidatorReportStrip(QFrame):
    def __init__(self, current_report, *, copy=False):
        super().__init__()
        self.setObjectName('validatorReportStrip')
        self._current_report = current_report
        self._copy = copy
        self._url = ''
        self._display = None
        row = QHBoxLayout(self)
        row.setContentsMargins(7, 2, 4, 2)
        row.setSpacing(6)
        self._marker = QLabel()
        self._marker.setFixedSize(13, 13)
        self._marker.setAlignment(Qt.AlignCenter)
        self._status = QLabel()
        self._divider = QFrame()
        self._divider.setObjectName('validatorDivider')
        self._divider.setFixedSize(1, 13)
        self._action_hint = l10n.tr('Copy Validator report link') if copy else l10n.tr('Open Validator report')
        self.action = _action(
            l10n.tr('Copy link') if copy else l10n.tr('Report'),
            'copy' if copy else 'open',
            self._action_hint,
            inline=True,
        )
        self.action.clicked.connect(self._activate)
        for widget in (self._marker, self._status, self._divider, self.action):
            row.addWidget(widget)
        self.hide()

    def update_report(self, report, fallback=None, *, last=False):
        label = fallback if report is None else report_status('archived' if report.archived else report.status)
        if report and report.status=='finish_unconfirmed' and not report.result and report.finish_ack is None:
            if report.delivery_failure_reason=='expired':label=l10n.tr('Finish unconfirmed: delivery expired')
            elif report.delivery_failure_reason=='server_terminal':label=l10n.tr('Finish unconfirmed: server refused delivery')
        detail = label
        if report and last:
            detail = l10n.tr('Last report: {p0}', p0=label)
            if report.status == 'finished' and not report.archived:
                label = l10n.tr('Last report')
        partial = bool(report and report.partial)
        warning = bool(report and _warning(report))
        if report and report.status == 'finished' and partial and not self._copy and not report.archived:
            label = l10n.tr('Partial coverage')
            detail = label
            warning = True
        url = report.url if report is not None and not report.archived else ''
        summary = report_details(report)
        display = (str(label) if label is not None else '', str(detail), url, partial, warning, summary)
        if display == self._display:
            return
        self._display = display
        self._url = url
        l10n.display(self.action, 'setToolTip', self._action_hint)
        self.setVisible(label is not None)
        self.action.setVisible(bool(url))
        self._divider.setVisible(bool(url))
        if label is None:
            return
        color = '#DFB773' if warning else '#A1CCEA'
        kind = 'shield' if self._copy else 'dot'
        size = 13 if self._copy else 8
        self._marker.setPixmap(validator_icon(kind, color, size).pixmap(QSize(size, size)))
        l10n.display(self._status, 'setText', label)
        self._status.setStyleSheet(f'color: {color}; background: transparent;')
        detail = str(detail)
        if report and report.status == 'retrying':
            detail = f'{detail} · {l10n.tr("Retrying delivery")}'
        if partial and detail != str(l10n.tr('Partial coverage')):
            detail = f'{detail} · {l10n.tr("Partial coverage")}'
        tooltip = f'{l10n.tr("Live Validator")} · {detail}'
        self.setToolTip(f'{tooltip}\n{summary}' if summary else tooltip)
        self._status.setAccessibleDescription(summary)

    def _activate(self):
        displayed = self._url
        report = self._current_report()
        if not displayed or report is None or report.archived or report.url != displayed:
            return
        if self._copy:
            QApplication.clipboard().setText(displayed)
            l10n.display(self.action, 'setToolTip', l10n.tr('Link copied'))
        else:
            QDesktopServices.openUrl(QUrl(displayed))


class _RunTitle(QLabel):
    def __init__(self):
        super().__init__()
        self.setObjectName('validatorRunName')
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._title = ''

    def set_title(self, title):
        if self._title == title:
            return
        self._title = title
        self.setToolTip(title)
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self._title, Qt.ElideRight, self.contentsRect().width()))


def _columns(layout, cells):
    for column, (cell, stretch) in enumerate(zip(cells, (28, 11, 17, 26, 0))):
        layout.addWidget(cell, 0, column)
        layout.setColumnStretch(column, stretch)
    layout.setColumnMinimumWidth(4, 110)


class _ReportRow(QFrame):
    def __init__(self, url):
        super().__init__()
        self.setObjectName('validatorHistoryRow')
        self._title = _RunTitle()
        self._kills = QLabel()
        self._kills.setObjectName('validatorRunKills')
        self._date = QLabel()
        self._date.setObjectName('validatorHistoryMuted')
        status = QWidget()
        status.setObjectName('validatorHistoryCell')
        status_layout = QVBoxLayout(status)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(1)
        status_line = QHBoxLayout()
        status_line.setSpacing(5)
        self._dot = QLabel()
        self._dot.setFixedSize(8, 8)
        self._status = QLabel()
        self._partial = l10n.localized(QLabel, l10n.tr('Partial coverage'))
        self._partial.setIndent(13)
        self._partial.setObjectName('validatorCoverageNote')
        status_line.addWidget(self._dot)
        status_line.addWidget(self._status)
        status_line.addStretch()
        status_layout.addLayout(status_line)
        status_layout.addWidget(self._partial)
        actions = QWidget()
        actions.setObjectName('validatorHistoryCell')
        links = QHBoxLayout(actions)
        links.setContentsMargins(0, 0, 0, 0)
        links.setSpacing(5)
        open_button = _action(l10n.tr('Open'), 'open', l10n.tr('Open Validator report'))
        copy_button = _action('', 'copy', l10n.tr('Copy Validator report link'))
        open_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        copy_button.clicked.connect(lambda: QApplication.clipboard().setText(url))
        links.addWidget(open_button)
        links.addWidget(copy_button)
        links.addStretch()
        self._cells = (self._title, self._kills, self._date, status, actions)
        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(12, 7, 9, 7)
        self._layout.setHorizontalSpacing(10)
        self._layout.setVerticalSpacing(4)
        self._compact = None
        self._displayed_report = None
        self._dividers = []
        for cell in self._cells[1:]:
            divider = QFrame(cell)
            divider.setObjectName('validatorDivider')
            divider.setFixedSize(1, 24)
            divider.move(0, 2)
            self._dividers.append(divider)
        self.set_compact(False)

    def set_compact(self, compact):
        if self._compact == compact:
            return
        self._compact = compact
        for cell in self._cells:
            self._layout.removeWidget(cell)
            cell.setContentsMargins(0 if compact else 10, 0, 0, 0)
            if cell.layout() is not None:
                cell.layout().setContentsMargins(0 if compact else 10, 0, 0, 0)
        if compact:
            title, kills, date, status, actions = self._cells
            for column, cell in enumerate((kills, date, status)):
                self._layout.addWidget(cell, 1, column)
            self._layout.addWidget(title, 0, 0, 1, 3)
            self._layout.addWidget(actions, 0, 3)
            for column in range(5):
                self._layout.setColumnStretch(column, 0)
            self._layout.setColumnMinimumWidth(4, 0)
            self._layout.setColumnStretch(2, 1)
        else:
            _columns(self._layout, self._cells)
        for divider in self._dividers:
            divider.setVisible(not compact)

    def update_report(self, report, language):
        display = report, language
        if display == self._displayed_report:
            return
        self._displayed_report = display
        self._title.set_title(report.name or str(l10n.tr('Run')))
        locale = QLocale(language)
        self._kills.setText(locale.toString(report.kills) if report.kills is not None else '—')
        started = datetime.fromisoformat(report.started)
        self._date.setText(locale.toString(QDateTime(started.astimezone()), 'dd MMM · HH:mm'))
        status = report_status('archived' if report.archived else report.status)
        self._cells[-1].setVisible(not report.archived)
        l10n.display(self._status, 'setText', status)
        color = '#DFB773' if _warning(report) else '#8DBDE6'
        self._dot.setPixmap(validator_icon('dot', color, 8).pixmap(self._dot.size()))
        self._status.setStyleSheet('color: #DFB773;' if _warning(report) else 'color: #CBDCED;')
        self._partial.setVisible(report.partial)
        summary = report_details(report)
        self._status.setToolTip(summary)
        self._status.setAccessibleDescription(summary)


class ValidatorHistory(QWidget):
    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._rows = {}
        self._reports = None
        self._language = None
        self._compact = False
        self._reflow = QTimer(self)
        self._reflow.setSingleShot(True)
        self._reflow.setInterval(50)
        self._reflow.timeout.connect(self._apply_width)
        self._layout = QVBoxLayout(self)
        # The wide row's minimum must not prevent the history from ever
        # crossing the breakpoint that replaces it with the compact layout.
        self._layout.setSizeConstraint(QLayout.SetNoConstraint)
        self._layout.setContentsMargins(0, 3, 0, 0)
        self._layout.setSpacing(7)
        title_row = QHBoxLayout()
        title = l10n.localized(QLabel, l10n.tr('Recent reports'))
        title.setObjectName('validatorHistoryTitle')
        title_row.addWidget(title, 1)
        self.show_all = l10n.localized(QCheckBox, l10n.tr('Show all'))
        self.show_all.hide()
        self.show_all.toggled.connect(self._render_reports)
        title_row.addWidget(self.show_all)
        self._layout.addLayout(title_row)
        self._headers = QWidget()
        columns = QGridLayout(self._headers)
        columns.setContentsMargins(12, 0, 9, 0)
        columns.setHorizontalSpacing(10)
        headings = []
        for source in ('Run', 'Kills', 'Date', 'Validator status', 'Link'):
            label = l10n.localized(QLabel, l10n.tr(source))
            label.setObjectName('validatorHistoryMuted')
            label.setContentsMargins(10, 0, 0, 0)
            headings.append(label)
        _columns(columns, headings)
        self._layout.addWidget(self._headers)
        self._empty = l10n.localized(QLabel, l10n.tr('No Validator reports yet'))
        self._empty.setObjectName('dialogHint')
        self._layout.addWidget(self._empty)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if (event.size().width() < 680) != self._compact:
            # Crossing the breakpoint can reposition every row. Coalesce
            # resize events so a drag does not rebuild the layout repeatedly.
            self._reflow.start()
        else:
            self._reflow.stop()

    def _apply_width(self):
        compact = self.width() < 680
        if compact != self._compact:
            self._compact = compact
            self._headers.setVisible(bool(self._rows) and not compact)
            for row in self._rows.values():
                row.set_compact(compact)

    def update_reports(self, reports):
        language = l10n.active_translator().language
        if reports == self._reports and language == self._language:
            return
        self._reports = reports
        self._language = language
        self._render_reports()

    def _render_reports(self):
        reports = self._reports or ()
        visible = tuple(report for report in reports if not report.hidden_by_default)
        self.show_all.setVisible(len(visible) != len(reports))
        if not self.show_all.isChecked():
            reports = visible
        existing = set(self._rows)
        for index, report in enumerate(reports):
            row = self._rows.get(report.url)
            if row is None:
                row = self._rows[report.url] = _ReportRow(report.url)
                row.set_compact(self._compact)
            position = index + 3
            item = self._layout.itemAt(position)
            if item is None or item.widget() is not row:
                self._layout.insertWidget(position, row)
            row.update_report(report, self._language)
            existing.discard(report.url)
        for url in existing:
            row = self._rows.pop(url)
            self._layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._headers.setVisible(bool(reports) and not self._compact)
        self._empty.setVisible(not self._reports)
