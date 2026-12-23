"""Local diagnostic presentation must respect confirmed observer ownership."""
from contextlib import ExitStack
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QPushButton

from app import config
from ui.validator import ValidatorTab
from test_validator_ui import Controller


def test_retained_healthy_etw_does_not_render_observing_after_stop():
    app = QApplication.instance() or QApplication([])
    controller = Controller()
    controller.value.update(state='observing', enabled=True, busy=True,
                            observation_stopped=False, observer_cleanup_pending=False,
                            process_access={'mode': 'healthy', 'gaps': [],
                                            'queueDrops': {'etwCallback': 2}})
    with ExitStack() as stack:
        stack.enter_context(patch.object(config, 'user_config', {}))
        stack.enter_context(patch.object(config, 'profile_read_only_reason', return_value=''))
        button = QPushButton()
        tab = ValidatorTab(controller, button)
        try:
            tab.show()
            tab.diagnostics_toggle.setChecked(True)
            tab.refresh(polling=True)
            assert 'Local ETW: Observing' in tab.coverage.text()
            controller.value.update(state='stopping', enabled=False, observer_cleanup_pending=True)
            tab.refresh(polling=True)
            assert 'Local ETW: Observing' not in tab.coverage.text()
            assert 'Stopping' in tab.coverage.text()
            controller.value.update(observation_stopped=True, observer_cleanup_pending=False,
                                    report_delivery='finalizing')
            tab.refresh(polling=True)
            assert 'Local ETW: Off' in tab.coverage.text()
            assert '2' in tab.coverage.toolTip()
            assert controller.value['process_access']['mode'] == 'healthy'
            controller.value.update(state='disabled', busy=False, report_delivery='confirmed')
            tab.refresh(polling=True)
            assert 'Local ETW: Off' in tab.coverage.text()
            assert controller.value['report_delivery'] == 'confirmed'
            controller.value['process_access'] = {'mode': 'fallback'}
            tab.refresh(polling=True)
            assert 'Local ETW: Unavailable' in tab.coverage.text()
        finally:
            tab.stop_polling()
            tab.close()
            tab.deleteLater()
            button.deleteLater()
            app.processEvents()
