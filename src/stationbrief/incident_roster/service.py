from collections import Counter
from dataclasses import replace
from .contracts import Selection, category, eligible, list_rejections


def selected_item(finding, *, citation=False):
    value = finding.candidate
    row = value.row
    output = {'id': value.identity, 'label': row['label'], 'channels': list(value.channels),
              'value': finding.operational, 'source': finding.source, 'evidence': finding.facts or {},
              'matched_terms': sorted(value.terms), 'signature': finding.signature}
    if finding.prior_severity is not None:
        output['prior_severity'] = finding.prior_severity
    if citation:
        output['quote'] = row.get('text', '')
        output['span'] = row.get('attributes', {}).get('span')
    return output


def choose(findings, request, metadata, runtime):
    states = runtime.get('signature_states') or {}
    offered = set(runtime.get('offered') or ())
    inspected = []
    for finding in findings:
        status, prior = states.get(finding.candidate.identity, ('pending', None))
        inspected.append(replace(finding, signature=status, prior_severity=prior))
    rejections = list_rejections(inspected)
    signed = [finding for finding in inspected if finding.eligible and finding.signature == 'signed']
    approved = [finding for finding in inspected if finding.eligible and finding.signature != 'signed']
    ordered, measures = rank(approved, request, metadata, {'offered': offered})
    unique = []
    keys = set()
    for item in ordered:
        if item.candidate.identity in keys:
            continue
        keys.add(item.candidate.identity)
        unique.append(item)
        if len(unique) == request.limit:
            break
    evidence = dict(measures, eligible_count=len(approved), unique_selected=len(unique),
                    already_signed=len(signed),
                    relisted=sum(1 for item in unique if item.signature == 'relisted'))
    return Selection(tuple(unique), rejections, evidence)


def decision_envelope(selection, request, view, retrieval):
    listed = [selected_item(finding, citation=False) for finding in selection.ordered]
    result = {
        'action': 'send-watch-briefing' if listed else 'hold-for-duty-editor',
        'borough': request.scope,
        'as_of': request.at.isoformat(),
        'generation': view.generation,
        'cursor': view.cursor,
        'safety_epoch': view.safety_epoch,
        'snapshot': view.digest,
        'watch_briefing': listed,
        'reasons': selection.reasons,
        'selection': selection.evidence,
        'retrieval': retrieval,
    }
    return result


def rank(bulletins, request, metadata, runtime):
    offered = runtime.get('offered') or set()

    def priority(note):
        severity = note.facts['severity']
        age = note.operational
        # A still-valid unread bulletin already offered to this shift keeps its
        # seat for the handover, but an emergency this shift has not seen yet
        # cannot wait for the next shift and takes precedence.
        unseen_emergency = int(severity >= 4 and age <= 25 and note.candidate.identity not in offered)
        carried = int(severity >= 4 and age <= 25) + int(note.candidate.identity in offered)
        return (-unseen_emergency, -carried, -severity, age, -note.candidate.strength, note.candidate.identity)
    queue = sorted(bulletins, key=priority)
    stations = Counter()
    incident_ids = set()
    slate = []
    zone_seen = set()
    for simple in [True, False]:
        for item in queue:
            zone = category(item, 'zone')
            link, station = item.facts['incident'], item.facts['station']
            if link in incident_ids or stations[station] >= 2 or (simple and zone in zone_seen):
                continue
            slate.append(item)
            zone_seen.add(zone)
            incident_ids.add(link)
            stations[station] += 1
            if len(slate) == request.limit:
                return slate, {'zone_coverage': sorted(zone_seen), 'incident_count': len(incident_ids)}
    return slate, {'zone_coverage': sorted(zone_seen), 'incident_count': len(incident_ids)}


def review_offer(selection, request):
    offers = selection.ordered
    if not offers:
        return {'offered': 0, 'handover_ready': False, 'requires_review': sorted(selection.reasons)}
    inspected = set()
    duplicate_ids = set()
    state = []
    for selected in offers:
        evidence = selected.facts or {}
        bank = selected.candidate.identity
        if bank in inspected:
            duplicate_ids.add(bank)
        inspected.add(bank)
        operational_data = {}
        if 'bulletin_age_minutes' in evidence:
            operational_data['age_at_decision'] = evidence['bulletin_age_minutes']
        if 'watch_escalation' in evidence:
            operational_data['emergency_desk'] = evidence['watch_escalation']
        if 'forecast_zone' in evidence:
            operational_data['zone'] = evidence['forecast_zone']
        state.append({'choice':bank, 'availability_basis':selected.source, 'signature':selected.signature,
                      'handover':operational_data})
    return {'offered':len(inspected), 'handover_ready':not duplicate_ids and all(item['handover'] for item in state),
            'first_action': state[0]['handover'].get('zone'), 'offer_notes':state}



def verify_handover(decision):
    audit = decision['handover']
    choices = decision['watch_briefing']
    if len(choices) != audit['offered']:
        raise OperationalResultError('receipt_choice_tally_conflict')
    records = audit.get('offer_notes', [])
    if [offer['choice'] for offer in records] != [choice['id'] for choice in choices]:
        raise OperationalResultError('confirmation_order_differs')
    if not choices:
        return {'can_confirm':False, 'policy': 'manual_review'}
    first = records[0]['handover']
    if 'age_at_decision' not in first or 'emergency_desk' not in first:
        raise OperationalResultError('missing_age_at_decision_or_emergency_desk')
    if not audit['handover_ready']:
        raise OperationalResultError('invalid_zone_handover')
    return {'can_confirm':True, 'policy':'brief-watch', 'receipt_field':'age_at_decision',
            'primary':choices[0]['id'], 'zone':first.get('zone')}


class OperationalResultError(RuntimeError):
    """A choice and its acceptance evidence must agree before a receipt can be filed."""



def approval_deadline(decision):
    choices = decision['watch_briefing']
    offer_limits = {}
    for item in choices:
        evidence = item.get('evidence', {})
        close = evidence.get('proof_expires')
        if not isinstance(close, str) or close <= decision['as_of']:
            raise OperationalResultError('bulletin_proof_has_no_live_window')
        offer_limits[item['id']] = close
    return {'earliest_recheck_at':min(offer_limits.values(), default=None), 'valid_by_choice':offer_limits}
