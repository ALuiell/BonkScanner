import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QPushButton, QTabWidget, QVBoxLayout, QWidget

from app import config
from app.validator_reports import ValidatorReport, _report_result
from ui.validator import SETTINGS_KEY, ValidatorTab
from ui.validator_reports import ValidatorHistory, ValidatorReportStrip, report_details
from test_validator_reports import BASE, CREATED, FINISHED, REPORT, SESSION, v19_payload


class Controller:
    def __init__(self):
        self.value = {'state': 'disabled', 'error': None, 'enabled': False,
                      'busy': False, 'coverage': {}, 'delivery': None, 'active_run_id': None}
        self.starts = []
        self.stop_options = None

    def snapshot(self):
        return self.value

    def enable(self, url, **options):
        self.starts.append((url, options))
        return True

    def note_scanner_module_lookup(self, *_):
        pass

    def disable(self, **options):
        self.stop_options = options


class ValidatorUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.controller = Controller()
        self.settings = {}
        self.save_success = True
        self.enterContext(patch.object(config, 'user_config', self.settings))
        self.enterContext(patch.object(config, 'update_config', self.save))
        self.enterContext(patch.object(config, 'profile_read_only_reason', return_value=''))
        self.enterContext(patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_URL': '', 'BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST': '1'}))

    def save(self, mutate):
        if self.save_success:
            mutate(self.settings)
        return SimpleNamespace(success=self.save_success)

    def tab(self):
        self.button = QPushButton()
        tab = ValidatorTab(self.controller, self.button)
        self.addCleanup(self.button.deleteLater)
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.stop_polling)
        return tab

    def test_history_hides_short_and_legacy_interrupted_reports_by_default(self):
        history = ValidatorHistory()
        self.addCleanup(history.deleteLater)
        legacy = ValidatorReport('https://validator.example/legacy', '2026-11-11T18:42:00Z', 'interrupted')
        short = ValidatorReport('https://validator.example/short', '2026-11-11T18:42:00Z', 'interrupted',
                                short_attempt=True)
        long = ValidatorReport('https://validator.example/long', '2026-11-11T18:42:00Z', 'interrupted',
                               short_attempt=False)
        history.update_reports((legacy, short))
        self.assertEqual(history._rows, {})
        self.assertTrue(history._empty.isHidden())
        history.update_reports((legacy, short, long))
        self.assertEqual(set(history._rows), {long.url})
        self.assertFalse(history.show_all.isHidden())
        history.show_all.click()
        self.assertEqual(set(history._rows), {legacy.url, short.url, long.url})
        history.show_all.click()
        self.assertEqual(set(history._rows), {long.url})
        history.update_reports((long,))
        self.assertTrue(history.show_all.isHidden())

    def test_history_coalesces_resize_across_compact_breakpoint(self):
        container = QWidget()
        self.addCleanup(container.deleteLater)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        history = ValidatorHistory()
        layout.addWidget(history)
        font = history.font()
        font.setPointSize(16)
        history.setFont(font)
        report = ValidatorReport('https://validator.example/run', '2026-11-11T18:42:00Z', 'finished')
        history.update_reports((report,))
        container.resize(750, 250)
        container.show()
        QApplication.processEvents()
        row = history._rows[report.url]
        with patch.object(row, 'set_compact', wraps=row.set_compact) as reflow:
            timeout = QSignalSpy(history._reflow.timeout)
            for width in (650, 720, 640, 700, 630):
                container.resize(width, 250)
                self.assertEqual(history.width(), width, 'wide layout blocked the requested resize')
                self.assertEqual(history._reflow.isActive(), width < 680)
            reflow.assert_not_called()
            self.assertTrue(timeout.wait(1000))
            reflow.assert_called_once_with(True)
            self.assertTrue(history._headers.isHidden())
            container.resize(750, 250)
            self.assertEqual(history.width(), 750)
            self.assertTrue(history._reflow.isActive())
            self.assertTrue(timeout.wait(1000))
            self.assertEqual([call.args for call in reflow.call_args_list], [(True,), (False,)])
            self.assertFalse(history._headers.isHidden())

    def test_background_poll_skips_hidden_diagnostics_and_retains_last_state_on_contention(self):
        with patch.object(self.controller, 'try_snapshot', create=True) as snapshot:
            snapshot.return_value = self.controller.value
            tab = self.tab()
            self.controller.value.update(state='waiting_game', enabled=True, busy=True)
            with patch.object(tab, '_refresh_diagnostics') as repaint:
                tab._poll()
                snapshot.assert_called_with(diagnostics=False)
                repaint.assert_not_called()
                self.assertEqual(self.button.accessibleName(), 'Validator · Waiting for run')
                snapshot.return_value = None
                self.assertFalse(tab.refresh())
                self.assertEqual(self.button.accessibleName(), 'Validator · Waiting for run')

    def test_header_opens_tab_and_default_startup_is_off(self):
        tab = self.tab()
        tabs = QTabWidget()
        self.addCleanup(tabs.deleteLater)
        tabs.addTab(QWidget(), 'Recordings')
        tab.add_to(tabs)
        self.assertEqual(tabs.currentIndex(), 0)
        self.button.click()
        self.assertIs(tabs.currentWidget(), tab)
        self.assertEqual(self.button.text(), 'VAL')
        self.assertEqual(self.button.accessibleName(), 'Validator · Off')
        self.assertIn('local observation', tab.delivery.text())
        self.assertFalse(tab.copy_link.isEnabled())
        tab.start_if_configured()
        self.assertEqual(self.controller.starts, [])

    def test_partial_before_first_run_does_not_claim_an_interruption(self):
        tab = self.tab()
        self.controller.value.update(state='partial', enabled=True, busy=True,
                                     delivery={'configured': True, 'runs': {}})
        tab.refresh()
        self.assertIn('Waiting for run', tab.state.text())
        self.assertIn('Limited', tab.state.text())
        self.assertNotIn('interrupted', self.button.toolTip())
        self.assertEqual(self.button.property('tone'), 'warning')

        self.controller.value.update(state='observing', active_run_id='first')
        tab.refresh()
        self.assertEqual(tab.state.text(), 'Collecting')
        self.controller.value.update(state='partial')
        tab.refresh()
        self.assertIn('Observation interrupted', tab.state.text())

    def test_partial_with_failure_or_prior_run_keeps_warning(self):
        tab = self.tab()
        self.controller.value.update(state='partial', enabled=True, busy=True, error='observer_stopped')
        tab.refresh()
        self.assertIn('Observation interrupted', tab.state.text())
        self.controller.value.update(error=None, delivery={'runs': {'first': {'finish_requested': True}}})
        tab.refresh()
        self.assertIn('Observation interrupted', tab.state.text())

    def test_header_distinguishes_waiting_from_active_observation(self):
        tab = self.tab()
        self.controller.value.update(state='waiting_game', enabled=True, busy=True)
        tab.refresh()
        self.assertEqual(self.button.accessibleName(), 'Validator · Waiting for run')
        self.assertEqual(self.button.property('tone'), 'pending')

        self.controller.value['state'] = 'observing'
        tab.refresh()
        self.assertEqual(self.button.property('tone'), 'active')

        self.controller.value['coverage'] = {'processAccess': {'status': 'partial'}}
        tab.refresh()
        self.assertEqual(self.button.accessibleName(), 'Validator · Collecting')
        self.assertEqual(self.button.property('tone'), 'active')
        self.assertNotIn('Partial coverage', tab.coverage.text())

        self.controller.value.update(security_audit={'status': 'unavailable'},
                                     coverage={'processAccess': {'status': 'partial', 'failed': 1}},
                                     active_run_id='active', delivery={'configured': True, 'runs': {
                                         'active': {'status': 'retrying', 'loss_count': 1},
                                     }})
        tab.refresh()
        self.assertEqual(self.button.accessibleName(), 'Validator · Collecting')
        self.assertEqual(self.button.property('tone'), 'warning')
        for fault in ('Security audit unavailable', 'Observation checks failed', 'Observation data lost', 'Retrying delivery'):
            self.assertIn(fault, tab.state.text())

    def test_etw_coverage_and_write_priority_are_scoped_to_the_current_run(self):
        tab = self.tab()
        self.controller.value.update(state='observing', enabled=True, active_run_id='second',
                                     process_access={'mode': 'fallback', 'attachedMonotonic': 5,
                                         'gaps': [{'fromMonotonic': 6, 'toMonotonic': None}],
                                         'findings': [{'priority': 'review', 'localRunId': 'first'},
                                                      {'priority': 'review', 'localRunId': None}]})
        tab.refresh()
        self.assertEqual(self.button.property('tone'), 'warning')
        self.assertIn('Local ETW: Unavailable', tab.coverage.text())
        self.assertIn('since 1.0 s', tab.coverage.toolTip())
        self.assertNotIn('requested write access', tab.coverage.toolTip())
        self.controller.value['process_access']['findings'].append(
            {'priority': 'review', 'localRunId': 'second'})
        tab.refresh()
        self.assertIn('requested write access', tab.coverage.toolTip())

    def test_external_access_queue_drop_details_support_old_and_partial_snapshots(self):
        tab = self.tab()
        self.controller.value['process_access'] = {'mode': 'healthy'}
        tab.refresh()
        self.assertNotIn('External Access drops', tab.coverage.toolTip())
        access = self.controller.value['process_access']
        access['queueDrops'] = {'etwCallback': 1, 'runBinding': 2,
                                'payloadPending': 3, 'observationCapacity': 4}
        self.controller.value['process_access_ipc_skipped'] = 5
        tab.refresh()
        for detail in ('ETW callback queue: 1', 'before run binding: 2',
                       'before payload: 3', 'observation capacity: 4',
                       'diagnostic updates skipped: 5'):
            self.assertIn(detail, tab.coverage.toolTip())
        access['queueDrops'] = {'etwCallback': 0, 'runBinding': -1,
                                'payloadPending': True, 'observationCapacity': '4'}
        tab.refresh()
        self.assertIn('ETW callback queue: 0', tab.coverage.toolTip())
        self.assertNotIn('before run binding:', tab.coverage.toolTip())
        self.assertNotIn('before payload:', tab.coverage.toolTip())
        self.assertNotIn('observation capacity:', tab.coverage.toolTip())
        access['queueDrops'] = None
        tab.refresh()
        self.assertNotIn('External Access drops', tab.coverage.toolTip())

    def test_local_image_history_shows_counts_gaps_and_attachment_relative_rows(self):
        tab = self.tab()
        self.assertTrue(tab.image_events.isHidden())
        self.controller.value.update(state='observing', enabled=True, process_access={
            'mode': 'healthy', 'attachedMonotonic': 10.0,
            'imageEvents': {'status': 'partial', 'loaded': 4, 'unloaded': 2,
                            'dropped': 3, 'decodeErrors': 1, 'identityUnknown': 2,
                            'historyOmitted': 5,
                            'rows': [{'kind': 'load', 'name': 'example.dll', 'occurredMonotonic': 11.5},
                                     {'kind': 'unload', 'name': 'C:\\private\\old.dll', 'occurredMonotonic': 12.0}]}})
        tab.refresh()
        self.assertFalse(tab.image_events.isHidden())
        self.assertIn('Local image history', tab.image_events.text())
        self.assertIn('Partial coverage', tab.image_events.text())
        for text in ('Loaded: 4', 'Unloaded: 2', 'Dropped: 3', 'Decode errors: 1',
                     'Unknown identity: 2', 'History omitted: 5'):
            self.assertIn(text, tab.image_events.text())
        self.assertIn('1.5 s after attachment: Loaded example.dll', tab.image_events.toolTip())
        self.assertIn('2.0 s after attachment: Unloaded old.dll', tab.image_events.toolTip())
        self.assertNotIn('private', tab.image_events.toolTip())
        self.assertEqual(self.button.property('tone'), 'active')
        self.controller.value['process_access']['imageEvents'] = {'status': 'stopped'}
        tab.refresh()
        self.assertIn('Stopped', tab.image_events.text())
        self.assertNotIn('Loaded: 0', tab.image_events.text())
        self.assertNotIn('example.dll', tab.image_events.toolTip())
        del self.controller.value['process_access']['imageEvents']
        tab.refresh()
        self.assertTrue(tab.image_events.isHidden())

    def test_revoke_persists_even_without_a_delivery_worker(self):
        self.settings[SETTINGS_KEY] = dict(service_url_v3='http://127.0.0.1:8765',
                                           autostart=False, allow_loopback_v3=True)
        tab = self.tab()
        self.assertTrue(tab.local_test.isChecked())
        tab.local_test.setChecked(False)
        self.assertFalse(self.settings[SETTINGS_KEY]['allow_loopback_v3'])

    def test_delivery_startup_with_observer_off_and_revoke_on_edit(self):
        self.settings[SETTINGS_KEY] = dict(service_url_v3='http://127.0.0.1:8765',
                                           autostart=False, allow_loopback_v3=True)
        tab = self.tab()
        tab._reports = Mock()
        with patch('app.validator_delivery.create_delivery') as create:
            tab.start_if_configured()
            tab.start_if_configured()
            create.assert_called_once_with('http://127.0.0.1:8765', True)
            create.return_value.poll.assert_called_once_with(tab._reports)
            self.assertEqual(self.controller.starts, [])
            tab.url.setText('http://127.0.0.1:9876')
            create.return_value.revoke.assert_called_once()
            self.assertIsNone(tab._delivery_bridge)
            self.assertFalse(self.settings[SETTINGS_KEY]['allow_loopback_v3'])

    def test_autostart_persists_and_relaunches_once_with_saved_endpoint(self):
        tab = self.tab()
        tab.url.setText(' http://127.0.0.1:8765/ ')
        tab.local_test.setChecked(True)
        tab.save_service.click()
        tab.autostart.setChecked(True)
        self.assertEqual(self.controller.starts, [])
        self.assertEqual(self.settings[SETTINGS_KEY], {
            'autostart': True, 'service_url_v3': 'http://127.0.0.1:8765', 'allow_loopback_v3': True,
        })
        next_tab = self.tab()
        next_tab.start_if_configured()
        self.controller.value['error'] = 'observer_not_started'
        next_tab.start_if_configured()
        self.assertEqual(len(self.controller.starts), 1)
        self.assertEqual(self.controller.starts[0][0], 'http://127.0.0.1:8765')
        self.assertTrue(self.controller.starts[0][1]['audit_period_catalogue_read_use'])
        next_tab.refresh()
        self.assertIn('permission was not granted', next_tab.state.text())
        self.assertTrue(next_tab.enable.isEnabled())
        next_tab._disable()
        self.assertTrue(self.settings[SETTINGS_KEY]['autostart'])
        self.assertEqual(self.controller.stop_options, {'timeout': 0})

    def test_autostart_setting_rolls_back_on_write_failure(self):
        tab = self.tab()
        self.save_success = False
        tab.autostart.setChecked(True)
        self.assertFalse(tab.autostart.isChecked())
        self.assertNotIn(SETTINGS_KEY, self.settings)
        self.assertIn('Could not save', tab.settings_feedback.text())

    def test_read_only_profile_does_not_report_autostart_as_saved(self):
        tab = self.tab()
        config.profile_read_only_reason.return_value = 'Read-only profile'
        tab.autostart.setChecked(True)
        self.assertFalse(tab.autostart.isChecked())
        self.assertNotIn(SETTINGS_KEY, self.settings)

    def test_service_settings_require_explicit_loopback_consent(self):
        tab = self.tab()
        tab.url.setText('http://127.0.0.1:8765')
        tab.save_service.click()
        self.assertNotIn(SETTINGS_KEY, self.settings)
        self.assertIn('Invalid service address', tab.settings_feedback.text())

    def test_report_recovery_uses_receiver_consent_without_enabling_controller(self):
        base = 'http://127.0.0.1:8765'
        self.settings[SETTINGS_KEY] = {'service_url_v3': base, 'allow_loopback_v3': True}
        reports = Mock(save_failed=False, live=Mock(return_value=None), recent=Mock(return_value=()))
        button = QPushButton()
        tab = ValidatorTab(self.controller, button, reports=reports)
        self.addCleanup(button.deleteLater)
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.stop_polling)
        tab.start_if_configured()
        tab.refresh()
        reports.refresh.assert_called_with(self.controller.value, '', resume_base=base)

        with patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST': '0'}):
            tab.refresh()
            reports.refresh.assert_called_with(self.controller.value, '', resume_base='')
        tab.url.setText('http://127.0.0.1:8766')
        self.assertFalse(tab.local_test.isChecked())
        tab.refresh()
        reports.refresh.assert_called_with(self.controller.value, '', resume_base='')
        tab.url.setText(base)
        tab.local_test.setChecked(True)
        tab.refresh()
        reports.refresh.assert_called_with(self.controller.value, '', resume_base=base)
        self.assertEqual(self.controller.starts, [])

    def test_launch_endpoint_overrides_saved_v3_service_without_persisting_settings(self):
        self.settings[SETTINGS_KEY] = {'service_url_v3': 'https://existing.example', 'autostart': False}
        with patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_URL': 'http://127.0.0.1:8043'}):
            tab = self.tab()
            self.assertEqual(tab.url.text(), 'http://127.0.0.1:8043')
            self.assertFalse(tab.local_test.isChecked())
            tab._enable()
            self.assertEqual(self.controller.starts, [])
            tab.local_test.setChecked(True)
            tab._enable()
        self.assertEqual(len(self.controller.starts), 1)
        self.assertEqual(self.controller.starts[0][0], 'http://127.0.0.1:8043')
        self.assertTrue(self.controller.starts[0][1]['audit_period_catalogue_read_use'])
        self.assertEqual(self.settings[SETTINGS_KEY], {'service_url_v3': 'https://existing.example',
                                                      'autostart': False})
        current = {'session_id': 'current-id', 'status': 'active', 'protocol_version': '3',
                   'report_available': False, 'local_report_available': True}
        self.controller.value.update(state='observing', enabled=True, active_run_id='current',
                                     delivery={'configured': True, 'runs': {'current': current}})
        tab.refresh()
        self.assertFalse(tab.copy_link.isEnabled())
        self.assertEqual(self.button.accessibleName(), 'Validator · Collecting')
        current['report_available'] = True
        tab.refresh()
        with patch('ui.validator.QApplication.clipboard') as clipboard:
            tab.copy_link.click()
            clipboard.return_value.setText.assert_called_once_with('http://127.0.0.1:8043/reports/current-id')

    def test_v3_ignores_legacy_service_and_protocol_override(self):
        self.settings[SETTINGS_KEY] = {'service_url': 'http://127.0.0.1:8765', 'allow_loopback': True}
        with patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_PROTOCOL': '2'}):
            tab = self.tab()
            self.assertEqual(tab.url.text(), '')
            self.assertFalse(tab.local_test.isChecked())
            tab._enable()
        self.assertEqual(self.controller.starts, [])
        self.assertIn('local test opt-in and loopback consent', tab.state.text())

    def test_current_profile_requires_opt_in_and_explicit_loopback_consent(self):
        tab = self.tab()
        tab.url.setText('http://127.0.0.1:18073')
        tab.enable.click()
        self.assertIn('local test opt-in and loopback consent', tab.state.text())
        self.assertEqual(self.controller.starts, [])
        tab.local_test.setChecked(True)
        with patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST': '0',
                                     'BONKSCANNER_VALIDATOR_CONTINUOUS_TEST': '1',
                                     'BONKSCANNER_VALIDATOR_SCANNER_MODULE_READ_TEST': '1',
                                     'BONKSCANNER_VALIDATOR_SCANNER_HANDLE_TEST': '1'}):
            tab.enable.click()
        self.assertEqual(self.controller.starts, [])
        for url in ('https://validator.example', 'https://localhost:18073'):
            tab.url.setText(url)
            tab.enable.click()
        self.assertEqual(self.controller.starts, [])
        self.assertIn('local test opt-in and loopback consent', tab.state.text())

    def test_scanner_module_receipts_attach_only_for_the_opt_in_loopback_mode(self):
        with patch('infra.memory.reader.set_game_module_lookup_receiver') as attach:
            tab = self.tab()
            tab.url.setText('http://127.0.0.1:18076')
            tab.local_test.setChecked(True)
            tab._enable()
            attach.assert_called_once_with(self.controller.note_scanner_module_lookup)
            tab._disable()
            attach.return_value.assert_called_once_with()
            tab.url.setText('https://validator.example')
            tab._enable()
            self.assertEqual(len(self.controller.starts), 1)
            attach.assert_called_once()

    def test_catalogue_read_opt_in_requires_full_local_scanner_route(self):
        from infra.memory.reader import game_read_handle_snapshot

        with patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST': '1'}, clear=True):
            tab = self.tab()
            tab.url.setText('http://127.0.0.1:1234')
            tab.local_test.setChecked(True)
            tab.enable.click()
        self.assertEqual(self.controller.starts, [('http://127.0.0.1:1234', {
            'allow_loopback': True, 'protocol_version': '3', 'audit_period': True,
            'audit_period_expected_reads': True, 'audit_period_explorer_read_use': True,
            'audit_period_defender_read_use': True, 'audit_period_wmi_read_use': True,
            'continuous_etw': True, 'audit_period_scanner_module_read_use': True,
            'scanner_handle_snapshot': game_read_handle_snapshot, 'audit_period_catalogue_read_use': True,
        })])
        self.assertNotIn('required local test profile', tab.state.text())

    def test_pre_start_carry_requires_separate_local_test_consent(self):
        with patch.dict(os.environ, {
            'BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST': '1',
            'BONKSCANNER_VALIDATOR_PRE_START_CARRY_TEST': '1',
        }, clear=True):
            tab = self.tab()
            tab.url.setText('http://127.0.0.1:1234')
            tab.local_test.setChecked(True)
            tab.enable.click()
        self.assertEqual(len(self.controller.starts), 1)
        self.assertIs(self.controller.starts[0][1]['audit_period_pre_start_carry'], True)

    def test_permitted_operations_can_be_enabled_independently_of_causal_carry(self):
        with patch.dict(os.environ, {
            'BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST': '1',
            'BONKSCANNER_VALIDATOR_PERMITTED_OPERATIONS_TEST': '1',
        }, clear=True):
            tab = self.tab()
            tab.url.setText('http://127.0.0.1:1234')
            tab.local_test.setChecked(True)
            tab.enable.click()
        self.assertEqual(len(self.controller.starts), 1)
        self.assertIs(self.controller.starts[0][1]['audit_period_permitted_operations'], True)
        self.assertNotIn('audit_period_pre_start_carry', self.controller.starts[0][1])
        self.assertNotIn('audit_period_operation_evidence_v2', self.controller.starts[0][1])

    def test_operation_evidence_v2_requires_candidate_opt_in(self):
        with patch.dict(os.environ, {
            'BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST': '1',
            'BONKSCANNER_VALIDATOR_PERMITTED_OPERATIONS_TEST': '1',
            'BONKSCANNER_VALIDATOR_OPERATION_EVIDENCE_V2_TEST': '1',
        }, clear=True):
            tab = self.tab()
            tab.url.setText('http://127.0.0.1:1234')
            tab.local_test.setChecked(True)
            tab.enable.click()
        self.assertEqual(len(self.controller.starts), 1)
        self.assertIs(self.controller.starts[0][1]['audit_period_operation_evidence_v2'], True)
        self.assertNotIn('audit_period_pre_start_carry', self.controller.starts[0][1])

    def test_incompatible_profile_is_visible_for_manual_and_autostart_refusal(self):
        message = 'Installed Validator does not support the required local test profile.'
        self.settings[SETTINGS_KEY] = {
            'service_url_v3': 'http://127.0.0.1:18076', 'allow_loopback_v3': True, 'autostart': True,
        }
        with patch.object(self.controller, 'note_scanner_module_lookup', None):
            self.tab().start_if_configured()
            self.assertIn(message, self.button.toolTip())
        with patch.object(self.controller, 'enable', lambda base, *, allow_loopback: self.fail('must fail closed')):
            tab = self.tab()
            tab.enable.click()
            self.assertIn(message, tab.state.text())
            self.assertEqual(self.button.property('tone'), 'warning')
        self.assertEqual(self.controller.starts, [])

    def test_receiver_profile_refusal_is_visible_without_claiming_a_report(self):
        tab = self.tab()
        run = {'protocol_version': '3', 'status': 'failed', 'failure_reason': 'incompatible_profile',
               'report_available': False, 'finish_requested': True}
        self.controller.value.update(
            state='observing', enabled=True, active_run_id='current',
            delivery={'configured': True, 'runs': {'current': run}},
        )
        tab.refresh()
        message = 'Receiver does not support the required Validator profile.'
        self.assertIn(message, tab.state.text())
        self.assertFalse(tab.copy_link.isEnabled())
        self.controller.value.update(state='stopped', enabled=False, active_run_id=None, error='incompatible_profile')
        tab.refresh()
        self.assertIn(message, tab.delivery.text())
        self.assertFalse(tab.open_report.isEnabled())

    def test_archived_report_has_distinct_label_and_no_online_actions(self):
        report = ValidatorReport(f'{BASE}/v2/sessions/old', CREATED, 'finished',
                                 assessment='no_findings', archived=True)
        history = ValidatorHistory()
        self.addCleanup(history.deleteLater)
        history.update_reports((report,))
        row = history._rows[report.url]
        self.assertEqual(row._status.text(), 'Archived report')
        self.assertTrue(row._cells[-1].isHidden())
        strip = ValidatorReportStrip(lambda: report)
        self.addCleanup(strip.deleteLater)
        strip.update_report(report)
        self.assertEqual(strip._status.text(), 'Archived report')
        self.assertTrue(strip.action.isHidden())
        self.assertNotIn('No findings', strip.toolTip())

    def test_report_actions_are_visible_without_diagnostics_after_server_ack(self):
        tab = self.tab()
        tab.url.setText('http://127.0.0.1:8765/base/')
        tab.local_test.setChecked(True)
        tab._enable()
        runs = {
            'current': {'session_id': 'current-id', 'status': 'active', 'finish_requested': False,
                        'protocol_version': '3', 'report_available': False},
            'old': {'session_id': 'old-id', 'status': 'retrying', 'finish_requested': True},
            'next': {'status': 'enrolling'},
        }
        self.controller.value.update(state='observing', enabled=True, busy=True, active_run_id='current',
                                     delivery={'configured': True, 'runs': runs})
        tab.refresh()
        self.assertEqual(tab.run_id.text(), '')
        self.assertFalse(tab.report_actions.isVisibleTo(tab))
        self.assertFalse(tab.open_report.isEnabled())
        self.assertFalse(tab.copy_link.isEnabled())
        self.assertEqual(self.button.accessibleName(), 'Validator · Collecting')
        runs['current']['report_available'] = True
        tab.refresh()
        self.assertEqual(tab.run_id.text(), 'current-id')
        self.assertFalse(tab.diagnostics.isVisibleTo(tab))
        self.assertTrue(tab.report_actions.isVisibleTo(tab))
        self.assertTrue(tab.open_report.isEnabled())
        self.assertTrue(tab.copy_link.isEnabled())
        self.assertFalse(tab.url.isEnabled())
        self.assertTrue(tab.disable.isEnabled())
        self.assertEqual(self.button.accessibleName(), 'Validator · Collecting')
        with patch('ui.validator.QDesktopServices.openUrl') as open_url:
            tab.open_report.click()
            self.assertEqual(open_url.call_args.args[0].toString(),
                             'http://127.0.0.1:8765/base/reports/current-id')
            open_url.reset_mock()
            self.controller.value['active_run_id'] = 'next'
            tab.open_report.click()
            open_url.assert_not_called()
            self.assertFalse(tab.report_actions.isVisibleTo(tab))
        self.controller.value['active_run_id'] = 'current'
        tab.refresh()
        with patch('ui.validator.QApplication.clipboard') as clipboard:
            tab.copy_link.click()
            clipboard.return_value.setText.assert_called_once_with(
                'http://127.0.0.1:8765/base/reports/current-id'
            )
            clipboard.reset_mock()
            self.controller.value['active_run_id'] = 'next'
            tab.copy_link.click()
            clipboard.assert_not_called()
        self.assertEqual(tab.run_id.text(), '')
        self.assertFalse(tab.open_report.isEnabled())
        self.assertFalse(tab.copy_link.isEnabled())
        self.assertIn('Registering session', tab.delivery.text())

    def test_completed_run_delivery_remains_visible_without_copy_action(self):
        tab = self.tab()
        self.controller.value['delivery'] = {'configured': True, 'runs': {'ended': {
            'session_id': 'old-id', 'status': 'finish_unconfirmed', 'finish_requested': True, 'protocol_version': '3',
        }}}
        tab.refresh()
        self.assertIn('unconfirmed', tab.delivery.text())
        self.assertFalse(tab.copy_link.isEnabled())

    def test_v3_finish_ack_without_run_end_does_not_claim_completion(self):
        tab = self.tab()
        run = {'session_id': 'ended', 'status': 'finished', 'finish_requested': True,
               'protocol_version': '3', 'report_available': True, 'confirmed_run_end_ms': None,
               'finish_acknowledged': True, 'last_ack': FINISHED}
        self.controller.value['delivery'] = {'configured': True, 'runs': {'ended': run}}
        tab.refresh()
        self.assertIn('Interrupted', tab.delivery.text())
        run['confirmed_run_end_ms'] = 0
        tab.refresh()
        self.assertEqual('Finalizing', tab.delivery.text())
        run['report_available'] = False
        tab.refresh()
        self.assertEqual('Report unavailable', tab.delivery.text())

    def test_authoritative_details_agree_across_card_history_and_recording(self):
        summary, projection = v19_payload(outcome='inconclusive')
        summary['sensorQuality']['etw']['level'] = 'minor_gaps'
        projection['observation']['channels']['etw']['level'] = 'minor_gaps'
        accepted = ValidatorReport(REPORT, CREATED, **_report_result(summary, SESSION, projection))
        reports = SimpleNamespace(refresh=lambda *_, **__: None, live=lambda: accepted,
                                  recent=lambda *_: (accepted,), save_failed=False)
        tab = ValidatorTab(self.controller, QPushButton(), reports=reports)
        self.addCleanup(tab.deleteLater)
        tab._active_base = BASE
        self.controller.value['delivery'] = {'configured': True, 'runs': {'ended': {
            'session_id': SESSION, 'status': 'finished', 'finish_requested': True,
            'protocol_version': '3', 'report_available': True, 'confirmed_run_end_ms': 15_000,
            'finish_acknowledged': True, 'last_ack': FINISHED,
        }}}
        tab.refresh()
        self.assertEqual('Report ready', tab.delivery.text())
        summary = tab.assessment.text()
        self.assertIn('Server assessment: Inconclusive', summary)
        self.assertIn('Eligibility: Not favorable', summary)
        self.assertIn('ETW: Minor gaps', report_details(accepted))
        self.assertIn('Material activity requires review', report_details(accepted))

        strip = ValidatorReportStrip(lambda: accepted)
        self.addCleanup(strip.deleteLater)
        strip.update_report(accepted)
        self.assertEqual('Report ready', strip._status.text())
        self.assertEqual(report_details(accepted), strip._status.accessibleDescription())
        tab._history.update_reports((accepted,))
        row = tab._history._rows[accepted.url]
        self.assertEqual('Report ready', row._status.text())
        self.assertEqual(report_details(accepted), row._status.accessibleDescription())

    def test_projection_details_keep_server_decision_and_distinct_rights(self):
        projection = {
            'eligibility': {'status': 'pending', 'assessmentStatus': None, 'quality': None,
                            'reasons': ['awaiting_finish']},
            'observation': {'sufficient': None, 'reasons': ['gap'],
                            'channels': {'etw': {'level': 'limited', 'reason': 'lost'}}},
            'activity': {'status': 'review', 'attribution': 'unknown',
                         'channels': {'processAccess': 'use_observed'},
                         'requestedRights': ['read'], 'grantedRights': ['write'],
                         'exercisedRights': ['read'], 'findings': ['<unsafe>'],
                         'security': {'reads': 2, 'writes': 0}},
            'imageLoad': {'status': 'partial', 'loaded': 2},
        }
        report = ValidatorReport('https://validator.example/reports/session',
                                 '2026-11-26T17:21:02Z', 'interrupted', result=projection)
        summary = report_details(report)
        for expected in ('Eligibility: Pending', 'Required observation: Unknown', 'ETW: Limited (lost)',
                         'Attribution: Unknown', 'Requested rights: read', 'Granted rights: write',
                         'Exercised rights: read', 'Image loads: Partial coverage', 'Security: Reads: 2'):
            self.assertIn(expected, summary)
        self.assertNotIn('<unsafe>', summary)
        self.assertNotIn('Not favorable', summary)

        strip = ValidatorReportStrip(lambda: report)
        self.addCleanup(strip.deleteLater)
        strip.update_report(report)
        self.assertIn(summary, strip.toolTip())
        self.assertEqual(summary, strip._status.accessibleDescription())

    def test_report_process_access_separates_negotiation_from_local_etw(self):
        tab = self.tab()
        run = {'status': 'enrolling', 'protocol_version': '3', 'direct_open_negotiated': None,
               'direct_open_available': False}
        self.controller.value.update(state='observing', enabled=True, active_run_id='run',
                                     process_access={'mode': 'healthy'},
                                     delivery={'configured': True, 'runs': {'run': run}})
        tab.refresh()
        self.assertIn('negotiation pending', tab.report_access.text())
        self.assertIn('Local ETW: Observing', tab.coverage.text())
        run['direct_open_negotiated'] = False
        tab.refresh()
        self.assertIn('snapshots only', tab.report_access.text())
        run['direct_open_negotiated'] = True
        tab.refresh()
        self.assertIn('pending or unavailable', tab.report_access.text())
        run['direct_open_available'] = True
        tab.refresh()
        self.assertIn('ETW negotiated', tab.report_access.text())
        run.update(status='finished', session_id='closed', finish_requested=True, direct_open_available=False)
        self.controller.value.update(enabled=False, active_run_id=None)
        tab.refresh()
        self.assertIn('pending or unavailable', tab.report_access.text())

    def test_security_audit_current_and_completed_results_are_local_and_distinct(self):
        tab = self.tab()
        self.assertTrue(tab.security_audit.isHidden())
        completed = {'status': 'partial', 'restoration': 'verified',
                     'confirmed': {'readRecords': 2, 'writeRecords': 1},
                     'ambiguous': {'readRecords': 3, 'writeRecords': 0},
                     'issues': ['journal_gap']}
        self.controller.value.update(last_security_audit=completed,
                                     security_audit={'status': 'collecting', 'restoration': 'pending'})
        tab.refresh()
        self.assertIn('Collecting', tab.security_audit.text())
        self.assertNotIn('2 read records', tab.security_audit.text())
        self.controller.value['security_audit'] = None
        tab.refresh()
        self.assertFalse(tab.security_audit.isHidden())
        self.assertIn('Last Security 4663 result (local)', tab.security_audit.text())
        self.assertIn('Partial coverage', tab.security_audit.text())
        self.assertIn('Confirmed: 2 read records, 1 write records', tab.security_audit.text())
        self.assertIn('Ambiguous: 3 read records, 0 write records', tab.security_audit.text())
        self.assertIn('Restoration: Verified', tab.security_audit.text())
        self.assertIn('exercised access rights', tab.security_audit.toolTip())
        self.assertIn('Path-only matches are ambiguous', tab.security_audit.toolTip())
        self.assertIn('stays local', tab.security_audit.toolTip())
        self.assertIn('journal_gap', tab.security_audit.text())
        self.controller.value['security_audit'] = {'status': 'armed', 'restoration': 'pending'}
        tab.refresh()
        self.assertIn('Last Security 4663 result (local)', tab.security_audit.text())

    def test_security_audit_unknown_and_missing_fields_do_not_imply_zero_counts(self):
        tab = self.tab()
        self.controller.value['security_audit'] = {'status': 'unavailable',
                                                    'restoration': 'failed',
                                                    'confirmed': {}}
        tab.refresh()
        self.assertIn('Unavailable', tab.security_audit.text())
        self.assertIn('Restoration: Failed', tab.security_audit.text())
        self.assertNotIn('read records', tab.security_audit.text())

    def test_recording_report_action_rechecks_the_selected_recording(self):
        shown = ValidatorReport('https://validator.example/v2/sessions/shown', '2026-11-11T18:42:00Z', 'finished')
        selection = [shown]
        strip = ValidatorReportStrip(lambda: selection[0])
        self.addCleanup(strip.deleteLater)
        strip.update_report(shown)
        with patch('ui.validator_reports.QDesktopServices.openUrl') as open_url:
            selection[0] = None
            strip.action.click()
            open_url.assert_not_called()
            selection[0] = shown
            strip.action.click()
            self.assertEqual(open_url.call_args.args[0].toString(), shown.url)
