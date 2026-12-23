"""Real local Witness disposal reaches the displayed run's offscreen notices."""
from copy import deepcopy
from uuid import uuid4

import pytest

from bonkscanner_validator import witness_transport as witness
from bonkscanner_validator.transport import TransportManager
from test_witness_transport import census_packet, block
from test_completed_run_delivery import ack_for
from tests.current_profile import LOCAL_URL, binding
from test_validator_delivery_reasons import tab
from test_validator_reports import settings

WARNING = 'Some Census Witness evidence was not stored.'
UNKNOWN = 'Census Witness storage is unconfirmed.'


def receipt_summary(session, kind):
    # Independent receipt input, not a receipt for the locally disposed packet.
    envelope = dict(version=1, runId=session.local_id, periodId=session.period.id,
                    target=dict(pid=session.binding['game']['pid'], created=session.binding['game']['processCreatedAt']),
                    batchSeq=7, fromMs=0, toMs=1000, omitted=0,
                    rows=[dict(checkRef='a'*32, checkIndex=1, slotRef='b'*32, observationRef='c'*32,
                               owner=dict(pid=71, created='2026-12-19T12:00:00Z'))])
    headers = ({witness.RECEIPT:'committed; sha256='+witness.receipt_digest(envelope)} if kind=='success'
               else {witness.RECEIPT:'omitted'} if kind=='overlap' else {})
    state = witness.DeliveryDiagnostics(); state.add(witness.parse_receipt(envelope, headers))
    return state.snapshot()


@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('receipt', ['none', 'success', 'overlap', 'unconfirmed'])
def test_local_omission_survives_no_or_independent_receipt_without_counting_or_run_transfer(tab, active, receipt):
    widget, _ = tab
    manager = TransportManager(LOCAL_URL, allow_loopback=True); manager._configured = False
    try:
        run = manager.start_run(binding(), security_period_id=str(uuid4()))
        s = manager._sessions[run]
        s.session_id = run; s.period_bound = True; s.witness_negotiated = False
        assert manager.finish_run(run, 'run_ended', census_packet(), confirmed_run_end_ms=1000, census_witness=block())
        manager._prepare(s)
        original = s.inflight
        assert original[0]=='finish' and witness.FIELD.encode() not in original[2]
        snapshot = manager._run_snapshot(s)
        assert snapshot['census_witness_omitted']==2 and snapshot['census_witness_delivery'] is None
        if receipt!='none':
            snapshot['census_witness_delivery'] = receipt_summary(s, receipt)
        before = deepcopy(snapshot); budget = manager._budget.used
        state = dict(enabled=True, active_run_id=run if active else None,
                     delivery=dict(configured=True, runs={run:snapshot}))
        for _ in range(2):
            widget._refresh_delivery(state)
            for text in (widget.delivery.text(), widget.delivery.toolTip(), widget.delivery.accessibleDescription()):
                assert text.count(WARNING)==1
                assert text.count(UNKNOWN)==int(receipt=='unconfirmed')
        assert snapshot==before and s.inflight==original and manager._budget.used==budget
        assert s.witness_omitted+s.buffer.witness_omitted==2  # no UI mutation or summing overlapping counters
        if receipt=='success':
            assert snapshot['census_witness_delivery']['counts']['committed']==1
        action = original[0], original[2], s.session_id, s.token
        manager._handle_result(s, action, ack_for(original[2]), 0)
        assert s.finish_acknowledged and s.inflight is None
        successor = manager.start_run(binding(), security_period_id=str(uuid4()))
        b = manager._sessions[successor]; b.session_id = successor; b.status = 'active'
        clean = manager._run_snapshot(b)
        assert clean['census_witness_omitted']==0 and clean['census_witness_delivery'] is None
        widget._refresh_delivery(dict(enabled=True,active_run_id=successor,
            delivery=dict(configured=True,runs={run:snapshot,successor:clean})))
        assert WARNING not in widget.delivery.text() and UNKNOWN not in widget.delivery.text()
    finally:
        manager.close(0)
