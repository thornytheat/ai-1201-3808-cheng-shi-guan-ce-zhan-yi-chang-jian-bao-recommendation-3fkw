from dataclasses import replace
from .contracts import clean_time


def handover_facts(finding, request):
    catalog = finding.candidate.row['attributes']

    published = clean_time(catalog['issued_at'], 'issued_at')
    retires = clean_time(catalog['expires_at'], 'expires_at')
    wave = (retires - request.at).total_seconds()/60
    age_minutes = (request.at - published).total_seconds()/60
    severity = catalog['severity']
    channel = 'supervisor-queue' if severity >= 4 and wave < 20 else 'scheduled-desk-round'
    return dict(finding.facts, bulletin_age_minutes=age_minutes, read_by_minutes=wave,
                watch_escalation=channel, quality_state=catalog['quality'], forecast_zone=catalog.get('zone'))



def attach_handover(finding, request):
    if not finding.eligible:
        return finding
    facts = handover_facts(finding, request)
    return replace(finding, facts=facts)


def explain_limits(findings):
    descriptions = []
    for inspected in findings:
        if not inspected.eligible:
            descriptions.append(inspected.reason)
    return tuple(sorted(set(descriptions)))


from datetime import timedelta


def proof_end(row, request):
    anchor = request.at
    expires = anchor + timedelta(minutes=12)
    event = 'desk-recheck-period'
    that = row.get('attributes', {})
    stops = [('valid_until', row.get('valid_until'), 'published-effective-window')]
    stops.append(('expires_at', that.get('expires_at'), 'bulletin-refresh-clock'))
    for field, raw, explanation in stops:
        if raw is None:
            continue
        time = clean_time(raw, field)
        if time is None:
            return None, 'invalid_proof_expiry'
        if time < expires:
            expires, event = time, explanation
    if expires <= anchor:
        return None, event
    return expires, event


def validity_evidence(finding, request):
    if not finding.eligible:
        return finding
    closes, explanation = proof_end(finding.candidate.row, request)
    if closes is None:
        return replace(finding, eligible=False, reason=explanation, facts=None)
    payload = dict(finding.facts or {}, proof_expires=closes.isoformat(), proof_boundary=explanation)
    return replace(finding, facts=payload)
