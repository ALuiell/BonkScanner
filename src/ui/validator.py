"""Live Validator controls and header status for the Scanner window."""
from __future__ import annotations

import os

from PySide6.QtCore import QRectF, QSignalBlocker, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from app import config
from app.validator import enable_validator
from ui import i18n as l10n


SETTINGS_KEY = 'LIVE_VALIDATOR'


def _preferences(settings):
    values = settings.get(SETTINGS_KEY)
    return values if isinstance(values, dict) else {}


def _dot_icon(color):
    pixmap = QPixmap(20, 20)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(QRectF(1.25, 1.25, 7.5, 7.5))
    painter.end()
    return QIcon(pixmap)


class ValidatorTab(QScrollArea):
    def __init__(self, controller, header_button, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.header_button = header_button
        self.header_button.setText('VAL')
        self.header_button.setIconSize(QSize(10, 10))
        self._startup_checked = False
        self._activation_error = None

        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        self.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)
        title = l10n.localized(QLabel, l10n.tr('Live Validator'))
        title.setObjectName('validatorTitle')
        layout.addWidget(title)

        settings = _preferences(config.user_config)
        self.autostart = l10n.localized(QCheckBox, l10n.tr('Start Validator with Scanner'))
        self.autostart.setChecked(settings.get('autostart') is True)
        self.autostart.toggled.connect(self._save_autostart)
        layout.addWidget(self.autostart)
        self.autostart_hint = l10n.localized(
            QLabel, l10n.tr('Windows will ask for administrator permission each time Scanner starts.')
        )
        self.autostart_hint.setObjectName('dialogHint')
        self.autostart_hint.setWordWrap(True)
        layout.addWidget(self.autostart_hint)
        self.autostart_hint.setVisible(self.autostart.isChecked())
        self.settings_feedback = self._plain_label()
        self.settings_feedback.hide()
        layout.addWidget(self.settings_feedback)

        run_card = QFrame()
        run_card.setObjectName('validatorRunCard')
        run_layout = QVBoxLayout(run_card)
        run_layout.setContentsMargins(12, 12, 12, 12)
        run_title = l10n.localized(QLabel, l10n.tr('Current run'))
        run_title.setObjectName('groupTitle')
        run_layout.addWidget(run_title)
        self.state = self._plain_label()
        run_layout.addWidget(self.state)
        self.delivery = self._plain_label()
        self.delivery.setObjectName('dialogHint')
        run_layout.addWidget(self.delivery)
        self._report = None  # address of the shown run's page
        self.open_report = l10n.localized(QPushButton, l10n.tr('Open Validator report'))
        self.open_report.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._report)))
        run_layout.addWidget(self.open_report, alignment=Qt.AlignLeft)
        layout.addWidget(run_card)

        actions = QHBoxLayout()
        self.enable = l10n.localized(QPushButton, l10n.tr('Enable Validator'))
        self.enable.setObjectName('primary')
        self.enable.clicked.connect(self._enable)
        self.disable = l10n.localized(QPushButton, l10n.tr('Stop for this launch'))
        self.disable.clicked.connect(self._disable)
        self.diagnostics_toggle = l10n.localized(QPushButton, l10n.tr('Diagnostics'))
        self.diagnostics_toggle.setCheckable(True)
        actions.addWidget(self.enable)
        actions.addWidget(self.disable)
        actions.addStretch()
        actions.addWidget(self.diagnostics_toggle)
        layout.addLayout(actions)

        self.diagnostics = self._build_diagnostics(settings)
        self.diagnostics.hide()
        self.diagnostics_toggle.toggled.connect(self.diagnostics.setVisible)
        layout.addWidget(self.diagnostics)
        layout.addStretch()

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        self.refresh()

    @staticmethod
    def _plain_label():
        label = QLabel()
        label.setWordWrap(True)
        label.setTextFormat(Qt.PlainText)
        return label

    def _build_diagnostics(self, settings):
        panel = QFrame()
        panel.setObjectName('card')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        self.problems = self._plain_label()
        layout.addWidget(self.problems)
        url_label = l10n.localized(QLabel, l10n.tr('Validator service:'))
        layout.addWidget(url_label)
        stored_url = settings.get('service_url_v3')
        env_url = os.environ.get('BONKSCANNER_VALIDATOR_URL', '')
        saved_url = env_url or (stored_url if isinstance(stored_url, str) else '')
        self.url = QLineEdit(saved_url)
        self.url.setPlaceholderText('http://127.0.0.1:…')
        url_label.setBuddy(self.url)
        layout.addWidget(self.url)
        self.local_test = l10n.localized(QCheckBox, l10n.tr('Allow a local test receiver'))
        self.local_test.setChecked(
            isinstance(stored_url, str) and saved_url == stored_url and settings.get('allow_loopback_v3') is True
        )
        # Consent applies to the displayed address. Editing it requires a new opt-in.
        self.url.textChanged.connect(lambda _text: self.local_test.setChecked(False))
        self.local_test.toggled.connect(self._consent_changed)
        layout.addWidget(self.local_test)
        self.save_service = l10n.localized(QPushButton, l10n.tr('Save service settings'))
        self.save_service.clicked.connect(self._save_service)
        layout.addWidget(self.save_service, alignment=Qt.AlignLeft)
        return panel

    def start_if_configured(self):
        if self._startup_checked:
            return
        self._startup_checked = True
        if self.autostart.isChecked():
            self._enable()

    def _consent_changed(self, enabled):
        if enabled:
            return
        if _preferences(config.user_config).get('allow_loopback_v3') is True:
            self._save_preferences(allow_loopback_v3=False)

    def _save_preferences(self, **changes):
        def update(settings):
            settings[SETTINGS_KEY] = {**_preferences(settings), **changes}

        if not config.profile_read_only_reason() and config.update_config(update).success:
            return True
        self._show_settings_feedback(l10n.tr('Could not save Validator settings.'))
        return False

    def _show_settings_feedback(self, message):
        l10n.display(self.settings_feedback, 'setText', message)
        self.settings_feedback.show()

    def _save_autostart(self, enabled):
        if self._save_preferences(autostart=enabled):
            self.settings_feedback.hide()
        else:
            with QSignalBlocker(self.autostart):
                self.autostart.setChecked(_preferences(config.user_config).get('autostart') is True)
        self.autostart_hint.setVisible(self.autostart.isChecked())

    def _endpoint(self):
        return self.url.text().strip().rstrip('/'), self.local_test.isChecked()

    def _save_service(self):
        from bonkscanner_validator.run_sender import parse_service_url

        base, allow_loopback = self._endpoint()
        try:
            parse_service_url(base, allow_loopback=allow_loopback)
        except ValueError:
            self._show_settings_feedback(l10n.tr('Invalid service address'))
            return
        if self._save_preferences(service_url_v3=base, allow_loopback_v3=allow_loopback):
            self._show_settings_feedback(l10n.tr('Validator service settings saved.'))

    def _enable(self):
        self.refresh()
        base, allow_loopback = self._endpoint()
        enabled, refusal = enable_validator(self.controller, base, allow_loopback=allow_loopback)
        self._activation_error = None if enabled else refusal or 'activation_failed'
        self.refresh()

    def _disable(self):
        self.controller.disable(timeout=0)
        self.refresh()

    def _poll(self):
        self.refresh(polling=True)

    def stop_polling(self):
        self._timer.stop()

    def refresh(self, *, polling=False):
        if polling and self.window().isMinimized():
            return
        snapshot = self.controller.snapshot()
        state = snapshot['state']
        active_id = snapshot['active_run_id']
        runs = snapshot['delivery']['runs']
        run = runs.get(active_id, {})
        limited = active_id and state == 'partial'
        if limited:
            state = 'observing'
        observing = l10n.tr('Collecting')
        labels = {
            'disabled': (l10n.tr('Off'), l10n.tr('Validator is off'), 'idle'),
            'starting': (l10n.tr('Starting'), l10n.tr('Waiting for administrator confirmation'), 'pending'),
            'waiting_game': (l10n.tr('Waiting for run'), l10n.tr('Waiting for a supported game run'), 'pending'),
            'observing': (observing, observing, 'active'),
            'partial': (l10n.tr('Limited'), l10n.tr('Observation interrupted'), 'warning'),
            'unsupported': (l10n.tr('Unavailable'), l10n.tr('Unsupported game profile'), 'warning'),
            'stopping': (l10n.tr('Stopping'), l10n.tr('Stopping'), 'idle'),
            'stopped': (l10n.tr('Off'), l10n.tr('Observer stopped'), 'warning'),
        }
        short, detail, tone = labels.get(state, (l10n.tr('Unknown'), l10n.tr('Unknown'), 'warning'))
        error_labels = {
            'local_opt_in_required': l10n.tr('Validator requires local test opt-in and loopback consent.'),
            'activation_failed': l10n.tr('Validator could not start.'),
            'invalid_service_url': l10n.tr('Invalid service address'),
            'observer_not_started': l10n.tr('Administrator permission was not granted.'),
            'observer_stopped': l10n.tr('Observation interrupted'),
        }
        delivery_state = snapshot['report_delivery']
        # A partial snapshot before the first run cannot imply a run interruption.
        if (state == 'partial' and not active_id and snapshot['enabled'] and not runs
                and not delivery_state and not snapshot['error'] and not self._activation_error):
            detail = f"{short} · {l10n.tr('Waiting for run')}"
        if delivery_state:
            delivery_label = {'finalizing': l10n.tr('Finalizing'),
                              'confirmed': l10n.tr('Completion confirmed'),
                              'unconfirmed': l10n.tr('Completion is unconfirmed')}[delivery_state]
            detail = f'{detail} · {delivery_label}'
            if delivery_state == 'unconfirmed':
                tone = 'warning'
        error = (self._activation_error if self._activation_error == 'local_opt_in_required'
                 else snapshot['error'] or self._activation_error)
        if error:
            if self._activation_error and state == 'disabled':
                short = l10n.tr('Unavailable')
            detail = f"{detail} · {error_labels.get(error, l10n.tr('Incomplete observation'))}"
            tone = 'warning'
        if state == 'observing':
            issues = []
            if limited and not error:
                issues.append(l10n.tr('Observation interrupted'))
            if run.get('status') in ('retrying', 'failed', 'expired'):
                issues.append(l10n.tr('Retrying delivery') if run['status'] == 'retrying'
                              else l10n.tr('Delivery interrupted'))
            if issues:
                detail = ' · '.join((str(detail), *map(str, issues)))
                tone = 'warning'
        caption = l10n.tr('Validator · {p0}', p0=short)
        if self.header_button.accessibleName() != caption:
            self.header_button.setAccessibleName(caption)
        tooltip = f'{l10n.tr("Live Validator")} · {detail}'
        if self.header_button.toolTip() != tooltip:
            self.header_button.setToolTip(tooltip)
        if self.header_button.property('tone') != tone:
            self.header_button.setProperty('tone', tone)
            color = {'active': '#75B9E4', 'warning': '#DFB773'}.get(tone, '#5C6675')
            self.header_button.setIcon(_dot_icon(color))

        if not polling or self.isVisible():
            self.state.setText(detail)
            self._refresh_delivery(snapshot)
            problems = snapshot['problems']
            self.problems.setVisible(bool(problems))
            self.problems.setText(l10n.tr('Issues: {p0}', p0=', '.join(f'{part}: {text}' for part, text in problems.items())))
            self.enable.setVisible(not snapshot['enabled'])
            self.enable.setEnabled(not snapshot['busy'])
            self.disable.setVisible(snapshot['enabled'])
            self.disable.setEnabled(snapshot['enabled'])
            for widget in (self.url, self.local_test, self.save_service):
                widget.setEnabled(not snapshot['busy'])

    def _refresh_delivery(self, snapshot):
        runs = snapshot['delivery']['runs']
        active_id = snapshot['active_run_id']
        if active_id:
            run = runs.get(active_id, {}) if snapshot['enabled'] else {}
        else:
            run = next(reversed(runs.values()), {})
        delivery_states = {'enrolling': l10n.tr('Registering session'),
                           'active': l10n.tr('Connected'), 'retrying': l10n.tr('Retrying delivery'),
                           'finish_pending': l10n.tr('Sending final data'),
                           'expired': l10n.tr('Observation interrupted'), 'failed': l10n.tr('Delivery interrupted')}
        results = {'favorable': l10n.tr('Run confirmed'), 'not_confirmed': l10n.tr('Run not confirmed'),
                   'violation': l10n.tr('Violation found')}
        status = run.get('status')
        if run.get('finish_requested') and status not in ('finished', 'failed', 'expired'):
            status = 'finish_pending'
        if not snapshot['delivery']['configured']:
            message = l10n.tr('Service not configured; local observation only')
        else:
            message = results.get(run.get('result')) or l10n.tr(
                'Delivery: {p0}', p0=delivery_states.get(status, l10n.tr('Waiting')))
        notice = self._connection_notice(run)
        if notice:
            message = f'{message} · {notice}'
        self.delivery.setText(message)
        self.delivery.setToolTip(str(message))
        self.delivery.setAccessibleDescription(str(message))
        self._report = run.get('report')
        self.open_report.setVisible(bool(self._report))

    @staticmethod
    def _connection_notice(run):
        status, reason = run.get('status'), run.get('failure_reason')
        if status == 'retrying':
            return l10n.tr('Connection interrupted; delivery retries continue.')
        if status == 'expired':
            return l10n.tr('Delivery window expired. Finish is unconfirmed; retries stopped. A complete report for this run can no longer be obtained.')
        if reason == 'nothing_observed':
            return l10n.tr('No data was collected for this run.')
        if status == 'failed':
            return f"{l10n.tr('The server refused further delivery. Finish is unconfirmed; retries stopped.')} ({reason})"
        return ''

    def add_to(self, tabs):
        l10n.tab(tabs, self, l10n.tr('Validator'))
        self.header_button.clicked.connect(lambda: tabs.setCurrentWidget(self))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
