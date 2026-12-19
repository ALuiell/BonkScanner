from types import SimpleNamespace
from threading import get_ident
from unittest.mock import Mock

from app.validator_delivery import DeliveryBridge, create_delivery


BASE = 'http://127.0.0.1:8765'


def test_no_store_without_explicit_consent(monkeypatch):
    monkeypatch.setenv('BONKSCANNER_VALIDATOR_DELIVERY_TEST', '1')
    monkeypatch.setenv('BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST', '1')
    assert create_delivery(BASE, False) is None
    assert create_delivery('https://example.invalid', True) is None
    monkeypatch.delenv('BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST')
    assert create_delivery(BASE, True) is None


def test_handoff_waits_for_gui_history_save(monkeypatch):
    monkeypatch.setenv('BONKSCANNER_VALIDATOR_DELIVERY_TEST', '1')
    monkeypatch.setenv('BONKSCANNER_VALIDATOR_CATALOGUE_READ_TEST', '1')
    gui = get_ident()
    events = []

    def factory(store, *, receiver_url, consent, sender, restore_finish, record_unconfirmed):
        def step():
            assert get_ident() != gui
            if events == ['retired']:
                return {'status': 'idle'}
            if restore_finish(BASE, 'session', 'accepted', started='start'):
                events.append('retired')
                return {'status': 'delivered'}
            return {'status': 'history_pending'}
        return SimpleNamespace(step=step)

    reports = Mock()
    reports.restore_finish.side_effect = [False, True]
    bridge = DeliveryBridge(BASE, object(), factory, None)
    assert not bridge.consented(BASE + '/other')
    bridge.poll(reports)
    bridge._worker.join(2)
    reports.restore_finish.assert_not_called()
    bridge.poll(reports)
    assert not events
    bridge.poll(reports)
    bridge._worker.join(2)
    assert events == ['retired']
    assert reports.restore_finish.call_count == 2
    assert bridge.consented(BASE)
    bridge.revoke()
    assert not bridge.consented(BASE)
