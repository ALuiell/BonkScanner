"""Pure v5 aggregate-result normalization; mirrored by the Scanner reader.

No identities, catalogue lookup, requalification or permission decision here.
"""
from copy import deepcopy

ACTIVITY_ISSUES = frozenset(('audit_right_use_requires_review','target_unverified','carried_access_unknown'))
BUCKETS = frozenset(('total','assigned','unassigned','permitted','denied','unexplained'))


def _process_base_projection(projection):
    if not isinstance(projection,dict) or projection.get('projectionVersion') != '5':
        return None
    counts = projection.get('processOperations')
    if (type(counts) is not dict or set(counts) != {'version','reads','writes','baseProjectionVersion','baseExercisedRights'}
            or type(counts['version']) is not int or counts['version'] != 1
            or counts['baseProjectionVersion'] not in ('1','2','3')):
        return None
    for key in ('reads','writes'):
        row=counts[key]
        if (type(row) is not dict or set(row) != BUCKETS
                or any(type(v) is not int or not 0 <= v < 2**53 for v in row.values())
                or row['total'] != row['assigned']+row['unassigned']
                or row['total'] != row['permitted']+row['denied']+row['unexplained']
                or row['permitted']+row['denied'] > row['assigned']
                or row['unassigned'] > row['unexplained']):
            return None
    rights=counts['baseExercisedRights']
    if (type(rights) is not list or any(type(v) is not str for v in rights)
            or rights != sorted(set(rights)) or any(v not in ('read_memory','write_memory') for v in rights)):
        return None
    base=deepcopy(projection);base.pop('processOperations');base['projectionVersion']=counts['baseProjectionVersion']
    activity=base.get('activity')
    if not isinstance(activity,dict) or not isinstance(activity.get('security'),dict):
        return None
    security=activity['security'];expected=set(rights)
    for key,right in (('reads','read_memory'),('writes','write_memory')):
        row=counts[key]
        if type(security.get(key)) is not int or security[key] != row['total']:
            return None
        security[key]=row['total']-row['permitted']
        if row['total']:expected.add(right)
    if activity.get('exercisedRights') != sorted(expected):
        return None
    if (type(security.get('moduleReads')) is not int
            or not 0 <= security['moduleReads'] <= counts['reads']['total']
            or type(security.get('issues')) is not list or any(type(v) is not str for v in security['issues'])):
        return None
    # Module markers remain raw diagnostics, not an additional generic grant.
    security['moduleReads']=0
    if not any(security.get(k) for k in ('reads','writes','carriedUnknown','sharedPrevious')):
        security['issues']=[v for v in security['issues'] if v not in ACTIVITY_ISSUES]
    activity['exercisedRights']=rights
    if isinstance(activity.get('channels'),dict) and activity['channels'].get('processAccess')=='use_observed' and not rights:
        activity['channels']['processAccess']='no_findings'
    return base
