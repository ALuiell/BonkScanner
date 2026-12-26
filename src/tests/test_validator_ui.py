import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPushButton, QTabWidget, QWidget

from app import config
from ui.dialogs.shell import show_app_notice
from ui.validator import SETTINGS_KEY, ValidatorTab


def delivery(**runs):
    return {'runs': runs}


def delivered_run(**changes):
    return {'status': 'active', 'failure_reason': None, 'result': None, 'report': None, 'finish_requested': False,
            **changes}


class Controller:
    def __init__(self):
        self.value = {'state': 'disabled', 'error': None, 'enabled': False, 'busy': False, 'active_run_id': None,
                      'problems': {}, 'settings_left': False, 'delivery': delivery()}
        self.starts = []
        self.stop_options = None

    def snapshot(self):
        return self.value

    def enable(self, url, **options):
        self.starts.append((url, options))
        return True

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
        self.enterContext(patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_URL': ''}))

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

    def test_background_poll_of_a_hidden_tab_updates_only_the_header(self):
        tab = self.tab()
        self.controller.value.update(state='waiting_game', enabled=True, busy=True)
        tab._poll()
        self.assertEqual(self.button.accessibleName(), 'Validator · Waiting for run')
        self.assertIn('Validator is off', tab.state.text())
        tab.show()
        self.assertIn('Waiting for a supported game run', tab.state.text())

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
        self.assertTrue(tab.delivery.isHidden())
        tab.start_if_configured()
        self.assertEqual(self.controller.starts, [])

    def test_each_state_before_a_run_has_its_words(self):
        tab = self.tab()
        waiting = 'Waiting for run', 'Waiting for a supported game run', 'pending'
        for state, (short, detail, tone) in {
                'waiting_game': waiting, 'waiting_run': waiting,
                'preparing': ('Starting', 'Getting ready. A run started now will not be confirmed.', 'pending'),
                'ambiguous_game': ('Unavailable', 'Two copies of the game are open. Close one of them.', 'warning'),
        }.items():
            with self.subTest(state=state):
                self.controller.value.update(state=state, enabled=True, busy=True)
                tab.refresh()
                self.assertEqual(self.button.accessibleName(), f'Validator · {short}')
                self.assertEqual(self.button.property('tone'), tone)
                self.assertEqual(tab.state.text(), detail)

    def test_audit_settings_left_behind_are_told_also_after_stop(self):
        tab = self.tab()
        self.controller.value['settings_left'] = True
        for state in ('waiting_game', 'disabled'):
            self.controller.value['state'] = state
            tab.refresh()
            for text in (tab.state.text(), self.button.toolTip()):
                self.assertIn('The audit settings of Windows may not be back', text)
            self.assertEqual(self.button.property('tone'), 'warning')

    def test_audit_settings_left_behind_are_told_before_the_scanner_exits(self):
        tab = self.tab()
        with patch('ui.validator.show_app_notice') as notice:
            tab.tell_before_exit()
            notice.assert_not_called()
            self.controller.value['settings_left'] = True
            tab.tell_before_exit()
        self.assertIn('The audit settings of Windows may not be back', notice.call_args.kwargs['message'])
        self.assertIsNotNone(notice.call_args.kwargs['close_after'])  # the player may have left already

    def test_a_notice_nobody_answers_closes_by_itself(self):
        watchdog = QTimer(singleShot=True)
        watchdog.timeout.connect(lambda: QApplication.activeModalWidget().reject())
        watchdog.start(5000)
        show_app_notice(None, title='Title', message='Message', close_after=0)
        self.assertTrue(watchdog.isActive())
        watchdog.stop()

    def test_a_lost_observer_is_told(self):
        tab = self.tab()
        self.controller.value.update(state='stopped', error='observer_stopped')
        tab.refresh()
        self.assertEqual(tab.state.text(), 'Observer stopped · Observation interrupted')
        self.assertEqual(self.button.property('tone'), 'warning')

    def test_header_distinguishes_waiting_from_active_observation(self):
        tab = self.tab()
        self.controller.value.update(state='waiting_game', enabled=True, busy=True)
        tab.refresh()
        self.assertEqual(self.button.accessibleName(), 'Validator · Waiting for run')
        self.assertEqual(self.button.property('tone'), 'pending')

        self.controller.value['state'] = 'observing'
        tab.refresh()
        self.assertEqual(self.button.property('tone'), 'active')

        self.controller.value.update(active_run_id='active', delivery=delivery(active=delivered_run(status='retrying')))
        tab.refresh()
        self.assertEqual(self.button.accessibleName(), 'Validator · Collecting')
        self.assertEqual(self.button.property('tone'), 'warning')
        self.assertIn('Retrying delivery', tab.state.text())

    def test_service_settings_are_locked_while_the_observer_runs(self):
        tab = self.tab()
        self.controller.value.update(state='observing', enabled=True, busy=True)
        tab.refresh()
        for widget in (tab.url, tab.local_test, tab.save_service):
            self.assertFalse(widget.isEnabled())
        self.assertTrue(tab.disable.isEnabled())
        self.assertFalse(tab.enable.isVisibleTo(tab))

    def test_revoked_consent_is_saved(self):
        self.settings[SETTINGS_KEY] = dict(service_url_v3='http://127.0.0.1:8765',
                                           autostart=False, allow_loopback_v3=True)
        tab = self.tab()
        self.assertTrue(tab.local_test.isChecked())
        tab.local_test.setChecked(False)
        self.assertFalse(self.settings[SETTINGS_KEY]['allow_loopback_v3'])

    def test_editing_the_address_revokes_saved_consent(self):
        self.settings[SETTINGS_KEY] = dict(service_url_v3='http://127.0.0.1:8765',
                                           autostart=False, allow_loopback_v3=True)
        tab = self.tab()
        tab.start_if_configured()
        self.assertEqual(self.controller.starts, [])
        tab.url.setText('http://127.0.0.1:9876')
        self.assertFalse(tab.local_test.isChecked())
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
        self.assertEqual(self.controller.starts[0][1], {'allow_loopback': True})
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

    def test_launch_endpoint_overrides_saved_v3_service_without_persisting_settings(self):
        self.settings[SETTINGS_KEY] = {'service_url_v3': 'https://existing.example', 'autostart': False}
        with patch.dict(os.environ, {'BONKSCANNER_VALIDATOR_URL': 'http://127.0.0.1:8043'}):
            tab = self.tab()
            self.assertEqual(tab.url.text(), 'http://127.0.0.1:8043')
            self.assertFalse(tab.local_test.isChecked())
            tab.local_test.setChecked(True)
            tab._enable()
        self.assertEqual(self.controller.starts, [('http://127.0.0.1:8043', {'allow_loopback': True})])
        self.assertEqual(self.settings[SETTINGS_KEY], {'service_url_v3': 'https://existing.example',
                                                      'autostart': False})

    def test_settings_of_the_previous_service_are_ignored(self):
        self.settings[SETTINGS_KEY] = {'service_url': 'http://127.0.0.1:8765', 'allow_loopback': True}
        tab = self.tab()
        self.assertEqual(tab.url.text(), '')
        self.assertFalse(tab.local_test.isChecked())

    def test_a_saved_address_with_consent_is_enough_to_start(self):
        self.settings[SETTINGS_KEY] = dict(service_url_v3='http://127.0.0.1:8765',
                                           autostart=True, allow_loopback_v3=True)
        self.tab().start_if_configured()
        self.assertEqual(self.controller.starts, [('http://127.0.0.1:8765', {'allow_loopback': True})])

    def test_an_address_the_package_refuses_is_named(self):
        from bonkscanner_validator.client import ValidatorClient
        self.controller = ValidatorClient(link=None, sender=None)  # nothing could be started
        tab = self.tab()
        for url, consent in (('', False), ('http://127.0.0.1:18073', False), ('http://192.0.2.1:18073', True)):
            tab.url.setText(url)
            tab.local_test.setChecked(consent)
            tab.enable.click()
            self.assertEqual(tab.state.text(), 'Validator is off · Invalid service address')
            self.assertTrue(tab.enable.isEnabled())

    def test_result_of_the_last_run_and_its_delivery(self):
        tab = self.tab()
        run = delivered_run(status='enrolling')
        self.controller.value.update(state='observing', enabled=True, active_run_id='run', delivery=delivery(run=run))
        tab.refresh()
        self.assertIn('Registering session', tab.delivery.text())
        run['status'] = 'active'
        tab.refresh()
        self.assertIn('Connected', tab.delivery.text())
        self.controller.value.update(state='waiting_game', active_run_id=None)
        run.update(status='retrying', finish_requested=True)
        tab.refresh()
        self.assertIn('Sending final data', tab.delivery.text())
        self.assertIn('retries continue', tab.delivery.text())
        run.update(status='finished')
        for result, expected in (('favorable', 'Run confirmed'), ('not_confirmed', 'Run not confirmed'),
                                 ('violation', 'Violation found')):
            run['result'] = result
            tab.refresh()
            self.assertEqual(tab.delivery.text(), expected)
        run.update(status='expired', result=None)
        tab.refresh()
        self.assertIn('retries stopped', tab.delivery.text())

    def test_the_previous_run_stays_reachable_while_the_next_one_is_active(self):
        tab = self.tab()
        first = delivered_run(status='finished', result='not_confirmed', report='https://example.test/runs/first')
        second = delivered_run(report='https://example.test/runs/second')
        self.controller.value.update(state='observing', enabled=True, active_run_id='second',
                                     delivery=delivery(first=first, second=second))
        tab.refresh()
        self.assertEqual(tab.delivery.text(), 'Delivery: Connected')
        self.assertEqual(tab.previous.text(), 'Previous run: Run not confirmed')
        self.assertEqual(tab._report, first['report'])
        first.update(status='retrying', result=None, finish_requested=True)  # not over yet
        tab.refresh()
        self.assertTrue(tab.previous.isHidden())
        self.assertEqual(tab._report, second['report'])
        first.update(status='finished', result='favorable')
        self.controller.value.update(state='waiting_run', active_run_id=None)
        tab.refresh()
        self.assertTrue(tab.previous.isHidden())
        self.assertEqual(tab._report, second['report'])

    def test_an_older_result_is_never_shown_as_the_one_of_the_previous_run(self):
        tab = self.tab()
        older, lost = delivered_run(status='finished', result='favorable'), delivered_run(finish_requested=True)
        self.controller.value.update(state='observing', enabled=True, active_run_id='next',
                                     delivery=delivery(older=older, lost=lost, next=delivered_run()))
        tab.refresh()
        self.assertTrue(tab.previous.isHidden())  # still being sent
        for status, reason, notice in (('failed', 'unknown_release', 'The server refused further delivery'),
                                       ('expired', 'no_answer', 'Delivery window expired')):
            lost.update(status=status, failure_reason=reason)
            tab.refresh()
            self.assertIn(f'Previous run: {notice}', tab.previous.text())

    def test_the_report_of_the_shown_run_opens_in_the_browser(self):
        tab = self.tab()
        run = delivered_run(status='enrolling', report=None)
        self.controller.value.update(state='observing', enabled=True, active_run_id='run', delivery=delivery(run=run))
        tab.refresh()
        self.assertFalse(tab.open_report.isVisibleTo(tab))  # the server does not know the run yet
        run.update(status='active', report='https://example.test/runs/run')
        tab.refresh()
        self.assertTrue(tab.open_report.isVisibleTo(tab))
        with patch('ui.validator.QDesktopServices.openUrl') as opened:
            tab.open_report.click()
        self.assertEqual(opened.call_args.args[0].toString(), run['report'])

    def test_failed_run_names_its_reason(self):
        tab = self.tab()
        run = delivered_run(status='failed', failure_reason='unknown_release')
        self.controller.value.update(state='observing', enabled=True, active_run_id='run', delivery=delivery(run=run))
        for active in ('run', None):
            self.controller.value['active_run_id'] = active
            tab.refresh()
            self.assertIn('The server refused further delivery', tab.delivery.text())
            self.assertIn('(unknown_release)', tab.delivery.text())
        run['failure_reason'] = 'nothing_observed'
        tab.refresh()
        self.assertIn('No data was collected', tab.delivery.text())
        self.assertNotIn('refused', tab.delivery.text())

    def test_problems_of_the_observer_are_in_diagnostics(self):
        tab = self.tab()
        self.assertTrue(tab.problems.isHidden())
        self.controller.value.update(state='observing', enabled=True, problems={'census': 'OSError()'})
        tab.refresh()
        self.assertFalse(tab.problems.isHidden())
        self.assertIn('census: OSError()', tab.problems.text())
