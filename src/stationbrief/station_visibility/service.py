from .handover import attach_handover, validity_evidence
from .contracts import Finding, clean_time, number, private_groups
from ..anomaly_recall.contracts import reachable


def admit(candidate, view, request, groups):
    row = candidate.row
    if candidate.identity in view.masked:
        return Finding(candidate, False, 'operational_hold')
    if not reachable(row, request):
        return Finding(candidate, False, 'outside_effective_scope')
    required = private_groups(row)
    if required and required.isdisjoint(groups):
        return Finding(candidate, False, 'restricted_material')
    attributes = row.get('attributes', {})
    reason, value, evidence = check(attributes, request.facts, request.at)
    if reason:
        return Finding(candidate, False, reason)
    return attach_handover(Finding(candidate, True, 'admissible', value, 'catalog', evidence), request)


def evaluate(candidates, view, request, groups):
    return [validity_evidence(admit(candidate, view, request, groups), request) for candidate in candidates]


def check(bulletin, watch, at):
    raised = clean_time(bulletin.get('issued_at'), 'issued_at')
    expires = clean_time(bulletin.get('expires_at'), 'expires_at')
    if raised is None or expires is None or not raised <= at < expires:
        return 'bulletin_not_current', None, None
    impact = number(bulletin, 'severity', minimum=1, maximum=5)
    if impact is None or impact < watch.get('min_severity', 1):
        return 'below_watch_threshold', None, None
    if bulletin.get('quality') not in ('verified', 'duty-confirmed'):
        return 'unconfirmed_monitor_reading', None, None
    if watch.get('only_watched_zones') and bulletin.get('zone') not in watch.get('zones', ()):
        return 'outside_subscribed_zones', None, None
    if not isinstance(bulletin.get('incident'), str) or not isinstance(bulletin.get('station'), str):
        return 'missing_incident_link', None, None
    return None, (at - raised).total_seconds() / 60, {'severity': impact, 'incident': bulletin['incident'],
                                                     'station': bulletin['station'], 'expires_at': expires.isoformat()}



def duty_review(findings, request):
    count = {}
    for finding in findings:
        if not finding.eligible:
            count[finding.reason] = count.get(finding.reason, 0) + 1
    result = {'observed':len(findings), 'admissible':len(findings)-sum(count.values())}
    if result['admissible']:
        return result
    missing = []
    intake = request.facts
    if 'min_severity' not in intake:
        missing.append('min_severity')
    if 'zones' not in intake:
        missing.append('zones')
    if 'only_watched_zones' not in intake:
        missing.append('only_watched_zones')
    highest = min(count, key=lambda reason: (-count[reason], reason), default='no_live_candidate')
    result.update(top_blocker=highest, unresolved_fields=missing, operator_action='请登记订阅读取片区并复核预警级别')
    return result
