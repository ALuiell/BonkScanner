"""Terminal reason persistence and actual offscreen Validator rendering."""
from dataclasses import replace
from types import SimpleNamespace
from copy import deepcopy
import pytest
from PySide6.QtWidgets import QPushButton
from app import config
from app.validator_reports import (ValidatorReport,ValidatorReports,CURRENT_HISTORY_KEY,_serialize_reports,
                                   _read_history,_report_result,_FinishAck)
from ui.validator import ValidatorTab
from ui.validator_reports import ValidatorReportStrip,report_details
from test_validator_reports import settings,BASE,CREATED,FINISHED,SESSION,NEXT_SESSION,REPORT,v19_payload
from test_validator_ui import Controller


@pytest.mark.parametrize('reason',['expired','server_terminal'])
@pytest.mark.parametrize('existing',[False,True])
def test_reason_requires_successful_new_or_updated_history_revision(settings,monkeypatch,reason,existing):
    if existing:
        settings[CURRENT_HISTORY_KEY]=_serialize_reports([ValidatorReport(REPORT,CREATED,'finish_unconfirmed',
            partial=True,name='Retained metadata',recording_ids=('recording',))])
    history=ValidatorReports();write=history._write_reports
    monkeypatch.setattr(history,'_write_reports',lambda _:False)
    assert not history.restore_unconfirmed(BASE,SESSION,started=CREATED,reason=reason)
    assert not any(row.delivery_failure_reason==reason for row in history._saved)
    assert not any(row.get('delivery_failure_reason')==reason for row in settings.get(CURRENT_HISTORY_KEY,[]))
    assert history._reports[REPORT].delivery_failure_reason==reason
    monkeypatch.setattr(history,'_write_reports',write);history._last_save_attempt-=3
    assert history.restore_unconfirmed(BASE,SESSION,started=CREATED,reason=reason)
    restored=ValidatorReports()._reports[REPORT]
    assert restored.status=='finish_unconfirmed' and restored.delivery_failure_reason==reason
    if existing:assert restored.partial and restored.name=='Retained metadata' and restored.recording_ids==('recording',)


@pytest.mark.parametrize('reason',['expired','server_terminal'])
@pytest.mark.parametrize('confirmation',['ack','result'])
def test_confirmed_history_precedes_stale_terminal_queue(settings,reason,confirmation):
    history=ValidatorReports()
    if confirmation=='ack':assert history.restore_finish(BASE,SESSION,FINISHED,started=CREATED)
    else:
        summary,result=v19_payload();parsed=_report_result(summary,SESSION,result)
        history._reports[REPORT]=ValidatorReport(REPORT,CREATED,**parsed);history.save(force=True)
    before=deepcopy(settings[CURRENT_HISTORY_KEY])
    assert history.restore_unconfirmed(BASE,SESSION,started=CREATED,reason=reason)
    assert settings[CURRENT_HISTORY_KEY]==before and history._reports[REPORT].delivery_failure_reason is None


def test_legacy_and_unknown_reasons_are_generic_and_confirmed_transition_clears_reason(settings):
    for reason in (None,'unrecognized',{'invalid':'shape'}):
        row={'url':REPORT,'started':CREATED,'status':'finish_unconfirmed','delivery_failure_reason':reason}
        assert _read_history([row])[REPORT].delivery_failure_reason is None
    history=ValidatorReports();assert history.restore_unconfirmed(BASE,SESSION,started=CREATED,reason='expired')
    history._last_save_attempt-=3
    assert history.restore_finish(BASE,SESSION,FINISHED,started=CREATED)
    assert history._reports[REPORT].delivery_failure_reason is None
    assert ValidatorReports()._reports[REPORT].finish_ack is not None


@pytest.fixture
def tab(qtbot,settings):
    controller=Controller();button=QPushButton();qtbot.addWidget(button)
    widget=ValidatorTab(controller,button);qtbot.addWidget(widget);widget.stop_polling()
    widget._active_base=BASE
    yield widget,controller
    widget.stop_polling()


def displayed(widget,status='active',ack=1,session=SESSION,run='A',**fields):
    current={'protocol_version':'3','status':status,'session_id':session,'last_ack':ack,
             'finish_requested':False,'loss_count':1,**fields}
    state={'enabled':True,'delivery':{'configured':True,'runs':{run:current}},'active_run_id':run}
    widget._refresh_delivery(state)
    return current,state


def test_offscreen_temporary_loss_requires_new_ack_for_recovery_and_stays_run_scoped(tab):
    widget,controller=tab
    _,state=displayed(widget,'retrying',1)
    assert 'Connection interrupted' in widget.delivery.text() and 'retries continue' in widget.delivery.text()
    displayed(widget,'active',1);assert 'Connection restored' not in widget.delivery.text()
    current,state=displayed(widget,'active',2);assert 'Connection restored' in widget.delivery.text()
    controller.value.update(state='observing',enabled=True,active_run_id='A',delivery=state['delivery'])
    widget.refresh();assert 'Observation data lost' in widget.state.text()
    assert 'Connection restored' in widget.delivery.text()
    displayed(widget,'active',3,NEXT_SESSION,'B',loss_count=0)
    assert 'restored' not in widget.delivery.text() and 'interrupted' not in widget.delivery.text()
    displayed(widget,'retrying',3,NEXT_SESSION,'B')
    displayed(widget,'active',4,SESSION,'B')  # different session cannot inherit B's recovery
    assert 'Connection restored' not in widget.delivery.text()


@pytest.mark.parametrize(('reason','text'),[('expired','Delivery window expired'),('server_terminal','server refused')])
def test_offscreen_tab_and_history_show_reason_no_finish_and_stopped_retries(tab,qtbot,reason,text):
    widget,_=tab;report=ValidatorReport(REPORT,CREATED,'finish_unconfirmed',delivery_failure_reason=reason)
    widget._reports=SimpleNamespace(live=lambda:report)
    widget._refresh_delivery({'enabled':False,'delivery':{'configured':True,'runs':{}},'active_run_id':None})
    assert text.lower() in widget.delivery.text().lower()
    assert 'Finish is unconfirmed' in widget.delivery.text() and 'retries stopped' in widget.delivery.text()
    if reason=='expired':
        assert 'complete report for this run can no longer be obtained' in widget.delivery.text()
    assert widget.delivery.accessibleDescription()==widget.delivery.text()
    badge=ValidatorReportStrip(lambda:report);qtbot.addWidget(badge);badge.update_report(report)
    assert 'delivery expired' in badge._status.text() if reason=='expired' else 'server refused' in badge._status.text()
    assert 'retries stopped' in badge.toolTip() and 'Finish is unconfirmed' in badge._status.accessibleDescription()
    assert not badge.isHidden()


def test_offscreen_confirmed_report_overrides_expired_live_queue(tab):
    widget,_=tab
    summary,result=v19_payload();parsed=_report_result(summary,SESSION,result)
    report=ValidatorReport(REPORT,CREATED,**parsed)
    widget._reports=SimpleNamespace(live=lambda:report)
    displayed(widget,'expired',2,finish_requested=True,failure_reason='delivery_failed')
    assert 'Delivery window expired' not in widget.delivery.text()
    assert 'Finish is unconfirmed' not in widget.delivery.text()


def test_pending_finish_retry_and_witness_warning_are_independent(tab):
    widget,_=tab
    displayed(widget,'finish_pending',1,finish_requested=True,retry_pending=True,
              census_witness_delivery={'counts':{'unconfirmed':1}})
    assert 'retries continue' in widget.delivery.text() and 'Witness storage is unconfirmed' in widget.delivery.text()
    displayed(widget,'finished',2,finish_requested=True,finish_acknowledged=True,
              census_witness_delivery={'counts':{'unconfirmed':1,'committed':1}})
    assert 'Connection restored' in widget.delivery.text() and 'Witness storage is unconfirmed' in widget.delivery.text()


@pytest.mark.parametrize('status',['expired','failed'])
@pytest.mark.parametrize('available',[False,True])
@pytest.mark.parametrize('confirmation',['ack','result'])
def test_full_refresh_and_reload_keeps_confirmation_over_stale_terminal(tab,settings,status,available,confirmation):
    widget,controller=tab
    history=ValidatorReports()
    if confirmation=='ack':assert history.restore_finish(BASE,SESSION,FINISHED,started=CREATED)
    else:
        summary,result=v19_payload();history._reports[REPORT]=ValidatorReport(REPORT,CREATED,**_report_result(summary,SESSION,result))
        history.save(force=True)
    assert history.restore_unconfirmed(BASE,SESSION,started=CREATED,
        reason='expired' if status=='expired' else 'server_terminal')
    widget._reports=ValidatorReports();widget._reports._last_save_attempt-=3
    controller.value.update(state='waiting_game',enabled=True,active_run_id=None,
        delivery={'configured':True,'runs':{'A':{'protocol_version':'3','status':status,
            'session_id':SESSION,'started_at':CREATED,'finish_requested':True,'finish_reason':'run_ended',
            'failure_reason':'delivery_failed','report_available':available}}})
    widget.refresh()
    current=widget._reports.live()
    assert current is not None and current.url==REPORT
    assert current.result is not None if confirmation=='result' else current.finish_ack is not None
    assert 'Finish is unconfirmed' not in widget.delivery.text()
    assert 'retries stopped' not in widget.delivery.text()
    restored=ValidatorReports()._reports[REPORT]
    assert restored.result is not None if confirmation=='result' else restored.finish_ack is not None


def test_interrupted_full_refresh_keeps_actual_local_partial_warning(tab,qtbot):
    widget,controller=tab
    widget._reports=ValidatorReports()
    controller.value.update(state='waiting_game',enabled=False,active_run_id=None,
        delivery={'configured':True,'runs':{'A':{'protocol_version':'3','status':'finished',
            'session_id':SESSION,'started_at':CREATED,'finish_requested':True,'finish_reason':'user_stopped',
            'finish_acknowledged':True,'last_ack':FINISHED,'report_available':True,
            'local_report_available':True,'partial':True}}})
    widget.refresh();widget._reports.save(force=True)
    restored=ValidatorReports()._reports[REPORT]
    assert restored.status=='interrupted' and restored.partial
    badge=ValidatorReportStrip(lambda:restored);qtbot.addWidget(badge);badge.update_report(restored)
    assert 'Partial coverage' in badge.toolTip()
    from ui.validator_reports import ValidatorHistory
    history=ValidatorHistory();qtbot.addWidget(history);history.update_reports((restored,))
    assert not history._rows[REPORT]._partial.isHidden()


@pytest.mark.parametrize('reason,status',[('expired','expired'),('server_terminal','failed')])
@pytest.mark.parametrize('available',[False,True])
def test_full_refresh_keeps_genuine_terminal_reason_without_confirmation(tab,reason,status,available):
    widget,controller=tab
    history=ValidatorReports();assert history.restore_unconfirmed(BASE,SESSION,started=CREATED,reason=reason)
    widget._reports=ValidatorReports();widget._reports._last_save_attempt-=3
    controller.value.update(state='waiting_game',enabled=False,active_run_id=None,
        delivery={'configured':True,'runs':{'A':{'protocol_version':'3','status':status,
            'session_id':SESSION,'started_at':CREATED,'finish_requested':True,'finish_reason':'run_ended',
            'failure_reason':'delivery_failed','report_available':available}}})
    widget.refresh()
    restored=ValidatorReports()._reports[REPORT]
    assert restored.status=='finish_unconfirmed' and restored.delivery_failure_reason==reason
    assert restored.result is None and restored.finish_ack is None
    assert 'Finish is unconfirmed' in widget.delivery.text() and 'retries stopped' in widget.delivery.text()


@pytest.mark.parametrize('available',[False,True])
def test_different_session_does_not_inherit_a_saved_confirmation(tab,available):
    widget,controller=tab;history=ValidatorReports()
    assert history.restore_finish(BASE,SESSION,FINISHED,started=CREATED)
    widget._reports=ValidatorReports();widget._reports._last_save_attempt-=3
    controller.value.update(state='waiting_game',enabled=False,active_run_id=None,
        delivery={'configured':True,'runs':{'B':{'protocol_version':'3','status':'expired',
            'session_id':NEXT_SESSION,'started_at':CREATED,'finish_requested':True,'finish_reason':'run_ended',
            'failure_reason':'delivery_failed','report_available':available}}})
    widget.refresh()
    assert ValidatorReports()._reports[REPORT].finish_ack is not None
    assert 'Delivery window expired' in widget.delivery.text()
    assert widget._reports.live().finish_ack is None
