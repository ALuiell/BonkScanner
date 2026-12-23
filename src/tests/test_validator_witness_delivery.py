"""Real Scanner bridge consumes optional progress before advancing delivery."""
from app.validator_delivery import DeliveryBridge
from bonkscanner_validator import witness_transport as witness

BASE='http://127.0.0.1:1'


def receipt(session,seq,status):
    row={'checkRef':f'{seq:032x}','checkIndex':1,'owner':{'pid':71,'created':'2026-12-19T12:00:00Z'},
         'slotRef':'a'*32,'observationRef':f'{seq+32:032x}'}
    packet={'version':1,'runId':session,'periodId':'P','target':{'pid':42,'created':'2026-12-19T12:00:00Z'},
            'batchSeq':seq,'omitted':0,'rows':[row]}
    headers={} if status=='missing' else {witness.RECEIPT:(
        'committed; sha256='+witness.receipt_digest(packet) if status=='committed' else status)}
    return witness.parse_receipt(packet,headers)


def bridge():
    class Delivery:
        def __init__(self,*args,**kwargs):pass
    result=DeliveryBridge(BASE,object(),Delivery,object());result.consented=lambda _:True
    return result


def test_bridge_keeps_mixed_issues_before_next_step_and_finish():
    owner=bridge();steps=iter((('omitted',1),('missing',2),('committed',3)))
    class Delivery:
        def step(self):
            try:status,seq=next(steps)
            except StopIteration:return {'status':'idle'}
            before=owner.diagnostics()['census_witness'].get('A')
            if seq>1:assert before['last']['context']['seq']==seq-1
            return {'status':'progress','receiver':BASE,'session':'A','census_witness':receipt('A',seq,status)}
    owner._delivery=Delivery();owner._run()
    summary=owner.diagnostics()['census_witness']['A']
    assert summary['last']['status']=='committed'
    assert summary['issue_counts']=={'omitted':1,'missing_receipt':1}
    assert len(summary['issues'])==2 and summary['counts']['committed']==1


def test_bridge_separates_sessions_and_rejects_other_receiver_context():
    owner=bridge()
    for session in ('A','B'):
        owner._consume_witness({'receiver':BASE,'session':session,'census_witness':receipt(session,1,'missing')})
    owner._consume_witness({'receiver':BASE,'session':'B','census_witness':receipt('A',2,'committed')})
    owner._consume_witness({'receiver':BASE+'/other','session':'A','census_witness':receipt('A',2,'committed')})
    data=owner.diagnostics()
    assert set(data['census_witness'])=={'A','B'} and data['sessions_omitted']==2
    assert all(row['counts']['committed']==0 for row in data['census_witness'].values())
