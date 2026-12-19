"""Shared closed v4 result normalization; peer sessions/typed_result.py."""
def _exact_dict(value, keys):
    return type(value) is dict and set(value)==set(keys.split())
def _count(value):
    return type(value) is int and 0<=value<2**53
def _string_list(value):
    return type(value) is list and len(value)<=16 and all(type(v) is str for v in value)

def _typed_base_projection(projection):
    if not isinstance(projection,dict) or projection.get('projectionVersion')!='4':return None
    typed=projection.get('typedOperations')
    if not _exact_dict(typed,'version qualifiedReads unresolvedReads qualifiedWrites unresolvedWrites baseProjectionVersion baseExercisedRights'):
        return None
    if (type(typed['version']) is not int or typed['version']!=1 or typed['baseProjectionVersion'] not in ('1','2','3')
            or not all(_count(typed[k]) for k in ('qualifiedReads','unresolvedReads','qualifiedWrites','unresolvedWrites'))
            or not _string_list(typed['baseExercisedRights'])):return None
    from copy import deepcopy
    base=deepcopy(projection);base.pop('typedOperations');base['projectionVersion']=typed['baseProjectionVersion']
    activity=base.get('activity')
    if not isinstance(activity,dict):return None
    security=activity.get('security')
    if not isinstance(security,dict):return None
    for raw,qualified,unresolved in (('reads','qualifiedReads','unresolvedReads'),('writes','qualifiedWrites','unresolvedWrites')):
        if not _count(security.get(raw)) or security[raw]!=typed[qualified]+typed[unresolved]:return None
        security[raw]=typed[unresolved]
    expected_rights=set(typed['baseExercisedRights'])
    if typed['qualifiedReads']+typed['unresolvedReads']:expected_rights.add('read_memory')
    if typed['qualifiedWrites']+typed['unresolvedWrites']:expected_rights.add('write_memory')
    if activity.get('exercisedRights')!=sorted(expected_rights):return None
    scopes=security.get('verifiedExpected')
    if not isinstance(scopes,list):return None
    discord=[v for v in scopes if isinstance(v,dict) and v.get('scope')=='discord_helper']
    expected=[{'scope':'discord_helper','currentReads':typed['qualifiedReads'],'carriedReads':0}] if typed['qualifiedReads'] else []
    if discord!=expected:return None
    security['verifiedExpected']=[v for v in scopes if v not in discord]
    base['activity']['exercisedRights']=typed['baseExercisedRights']
    return base

