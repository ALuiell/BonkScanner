"""Shared modern UI/history and preserved historical Discord decoding."""
from copy import deepcopy
import json
from pathlib import Path

from app.validator_reports import ValidatorReport,_report_result,_read_history,_serialize_reports
from ui.validator_reports import report_details
from test_validator_process_policy42 import current_payload
from test_validator_reports import favorable_payload,SESSION,REPORT,CREATED


def test_current_history_has_generic_counts_without_discord_scope_or_identity():
    summary,projection=current_payload()
    projection['activity']['security']['verifiedExpected']=[]
    parsed=_report_result(summary,SESSION,projection)
    assert parsed is not None
    saved=ValidatorReport(REPORT,CREATED,**parsed)
    restored=_read_history(json.loads(json.dumps(_serialize_reports([saved]))))[REPORT]
    assert restored.result==projection
    assert restored.catalogue_revision==summary['rules']['catalogueRevision']
    details=report_details(restored)
    assert 'Operations (Writes): total 1, permitted 1, denied 0, unexplained 0' in details
    assert 'Discord' not in details and 'discord_helper' not in json.dumps(restored.result)


def test_obsolete_profile_hook_is_excluded_without_losing_localization_hook():
    root=Path(__file__).resolve().parents[2]
    build=(root/'build_exe.bat').read_text(encoding='utf-8')
    for module in ('discord_runtime','discord_operations'):
        assert '--exclude-module=bonkscanner_validator.'+module in build
    assert '--additional-hooks-dir="scripts\\pyinstaller_hooks"' in build
    assert (root/'scripts/pyinstaller_hooks/hook-ui.localization.py').is_file()


def test_historical_v4_discord_scope_and_history_keep_the_original_decoding():
    summary,projection=favorable_payload()
    projection['projectionVersion']='4'
    projection['typedOperations']=dict(version=1,qualifiedReads=1,unresolvedReads=0,qualifiedWrites=1,
        unresolvedWrites=0,baseProjectionVersion='1',baseExercisedRights=[])
    projection['activity']['security'].update(reads=1,writes=1)
    projection['activity']['security']['verifiedExpected'].append(dict(scope='discord_helper',currentReads=1,carriedReads=0))
    projection['activity']['exercisedRights']=['read_memory','write_memory']
    parsed=_report_result(summary,SESSION,projection)
    assert parsed is not None
    original=ValidatorReport(REPORT,CREATED,**parsed)
    reopened=_read_history(json.loads(json.dumps(_serialize_reports([original]))))[REPORT]
    assert reopened.result==projection
    assert 'Allowed Discord activity: reads 1, writes 1' in report_details(reopened)
