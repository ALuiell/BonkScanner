from copy import deepcopy
import json

import pytest

from app.validator_reports import ValidatorReport,_report_result,_read_history,_serialize_reports
from app.validator_process_result import _process_base_projection
from ui.validator_reports import report_details
from test_validator_reports import favorable_payload,SESSION,REPORT,CREATED


def current_payload():
    summary,projection=favorable_payload()
    summary['rules']['catalogueRevision']='policy42-1'
    projection['projectionVersion']='5'
    row=dict(total=1,assigned=1,unassigned=0,permitted=1,denied=0,unexplained=0)
    projection['processOperations']=dict(version=1,reads=deepcopy(row),writes=deepcopy(row),
        baseProjectionVersion='1',baseExercisedRights=[])
    projection['activity']['security'].update(reads=1,writes=1)
    projection['activity']['exercisedRights']=['read_memory','write_memory']
    projection['activity']['channels']['processAccess']='use_observed'
    return summary,projection


def test_shared_counts_validate_persist_reload_and_have_generic_labels():
    summary,projection=current_payload()
    parsed=_report_result(summary,SESSION,projection)
    assert parsed is not None
    original=ValidatorReport(REPORT,CREATED,**parsed)
    rows=json.loads(json.dumps(_serialize_reports([original])))
    restored=_read_history(rows)[REPORT]
    assert restored.status=='report_saved'
    assert restored.catalogue_revision=='policy42-1'
    assert restored.result==projection
    assert _process_base_projection(restored.result)['activity']['security']['writes']==0
    details=report_details(restored)
    assert 'Operations (Reads): total 1, permitted 1, denied 0, unexplained 0' in details
    assert 'Operations (Writes): total 1, permitted 1, denied 0, unexplained 0' in details
    assert 'Discord' not in details and 'fixture.exe' not in details
    assert _report_result(favorable_payload()[0],SESSION,favorable_payload()[1]) is not None


@pytest.mark.parametrize('damage',[
    lambda p:p['processOperations']['reads'].update(total=2),
    lambda p:p['processOperations']['writes'].update(permitted=True),
    lambda p:p['processOperations']['writes'].update(assigned=0,unassigned=1),
    lambda p:p['processOperations']['writes'].update(denied=1),
    lambda p:p['processOperations'].update(baseExercisedRights=[{}]),
    lambda p:p['processOperations'].update(source='private'),
    lambda p:p['activity']['security'].update(writes=0),
    lambda p:p['activity'].update(exercisedRights=['read_memory']),
    lambda p:p['activity']['security'].update(issues=[{}]),
])
def test_malformed_or_nonconserving_v5_cannot_be_stored(damage):
    summary,projection=current_payload();damage(projection)
    assert _report_result(summary,SESSION,projection) is None


def test_receiver_and_scanner_pure_v5_readers_are_identical():
    from pathlib import Path
    root=Path(__file__).resolve().parents[2]
    server = root.parent / 'validator-server'
    if not server.is_dir():
        pytest.skip('requires the sibling validator-server checkout')
    receiver = server / 'sessions' / 'process_result.py'
    assert receiver.read_bytes() == (root / 'src' / 'app' / 'validator_process_result.py').read_bytes()
