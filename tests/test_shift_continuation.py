"""续办：目录更正后凭原交班回执继续签收。"""
import json
from copy import deepcopy
from datetime import datetime

import pytest

from stationbrief.bulletin_editions.contracts import ShiftConflict
from stationbrief.incident_roster.contracts import Principal
from stationbrief.watch_preferences.contracts import InputProblem


CLOCK = datetime.fromisoformat('2030-06-05T14:01:00+00:00')


def continuation(base, receipt, request_id, **extra):
    return dict(deepcopy(base), conversation=receipt, request_id=request_id, **extra)


def correction(scope, identifier='bulletin-900'):
    return {'publication': f'correction-{identifier}', 'expected_cursor': 1, 'changes': [{
        'id': identifier, 'kind': 'bulletin', 'op': 'put', 'body': {
            'label': 'River calibration note', 'scope': scope,
            'attributes': {'issued_at': '2030-06-05T14:02:00Z', 'expires_at': '2030-06-05T15:45:00Z',
                           'severity': 2, 'quality': 'verified', 'zone': 'tidal-reach',
                           'incident': 'calibration-z', 'station': 'WB-10'}}}]}


def severity_rise(scope, cursor):
    body = {'label': 'River tidal reach bulletin', 'scope': scope, 'attributes': {
        'issued_at': '2030-06-05T13:58:00Z', 'expires_at': '2030-06-05T15:45:00Z',
        'severity': 5, 'quality': 'verified', 'zone': 'tidal-reach',
        'incident': 'tide-spill-b', 'station': 'WB-10'}}
    return {'publication': 'raise-tidal', 'expected_cursor': cursor,
            'changes': [{'id': 'bulletin-137', 'kind': 'bulletin', 'op': 'put', 'body': body}]}


def test_receipt_from_earlier_catalog_still_signs_after_correction(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    desk.publish(correction(scope))
    later = desk.query(continuation(payload, first['receipt'], 'after-correction'), principal)
    signed = desk.handover(later['receipt'], scope, {'choice': 'bulletin-150'}, principal, clock=CLOCK)
    assert signed['action'] == 'mark-read'
    assert signed['changed']


def test_continuation_lists_what_can_still_be_signed(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    desk.publish(correction(scope))
    next_slate = desk.query(continuation(payload, first['receipt'], 'next-slate'), principal)
    assert next_slate['conversation'] == first['receipt']
    assert next_slate['action'] == 'send-watch-briefing'
    identities = {item['id'] for item in next_slate['watch_briefing']}
    assert 'bulletin-001' not in identities, '已签的简报不再占席位'
    assert {'bulletin-137', 'bulletin-150'} <= identities
    assert all(item['signature'] for item in next_slate['watch_briefing'])


def test_withdrawn_bulletin_cannot_be_signed_even_with_old_receipt(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    # A receipt issued while the bulletin was still live, but before it was
    # withdrawn, must not be usable to sign the withdrawn bulletin afterwards.
    later = desk.query(continuation(payload, first['receipt'], 'before-withdrawal'), principal)
    assert 'bulletin-137' in {item['id'] for item in later['watch_briefing']}
    desk.publish({'publication': 'withdraw-tidal', 'expected_cursor': 1, 'changes': [
        {'id': 'bulletin-137', 'kind': 'bulletin', 'op': 'delete'}]})
    with pytest.raises(ShiftConflict, match='bulletin_choice_withdrawn'):
        desk.handover(later['receipt'], scope, {'choice': 'bulletin-137'}, principal, clock=CLOCK)
    # A standalone receipt is invalidated with its catalog outright.
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.handover(first['receipt'], scope, {'choice': 'bulletin-150'}, principal, clock=CLOCK)
    assert desk.activity(scope, principal)['recent_handovers'] == []


def test_live_block_on_old_receipt_is_refused(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.publish({'publication': 'stop-tidal', 'expected_cursor': 1, 'changes': [
        {'id': 'stop-tidal', 'kind': 'block', 'op': 'put',
         'body': {'scope': scope, 'target': 'bulletin-137'}}]})
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.handover(first['receipt'], scope, {'choice': 'bulletin-137'}, principal, clock=CLOCK)


def test_severity_rise_relists_an_already_signed_bulletin(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.handover(first['receipt'], scope, {'choice': 'bulletin-137'}, principal, clock=CLOCK)
    desk.publish(severity_rise(scope, 1))
    next_slate = desk.query(continuation(payload, first['receipt'], 'after-rise'), principal)
    relisted = next((item for item in next_slate['watch_briefing'] if item['id'] == 'bulletin-137'), None)
    assert relisted is not None
    assert relisted['signature'] == 'relisted'
    assert relisted['prior_severity'] == 4.0
    signed = desk.handover(next_slate['receipt'], scope, {'choice': 'bulletin-137'}, principal, clock=CLOCK)
    assert signed['changed'] is True


def test_retrying_the_same_edition_records_one_read(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    one = desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    two = desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal,
                        clock=datetime.fromisoformat('2030-06-05T14:03:00+00:00'))
    assert one['changed'] is True
    assert two['changed'] is False
    assert one['first_checked_at'] == two['first_checked_at']
    assert len(desk.activity(scope, principal)['recent_handovers']) == 1


def test_a_different_receipt_for_the_same_edition_does_not_repeat_the_read(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    later = desk.query(continuation(payload, first['receipt'], 'next-slate'), principal)
    assert later['receipt'] != first['receipt']
    assert 'bulletin-001' not in {item['id'] for item in later['watch_briefing']}
    # A receipt for the newer slate no longer carries bulletin-001, so signing
    # through it is refused as a choice outside that decision.
    with pytest.raises(InputProblem, match='not_on_bulletin_decision'):
        desk.handover(later['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    assert len(desk.activity(scope, principal)['recent_handovers']) == 1


def test_retried_receipt_does_not_duplicate_a_read_across_a_new_slate(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    desk.query(continuation(payload, first['receipt'], 'next-slate'), principal)
    # The original receipt still lists bulletin-001; signing it again is a
    # retry of an already recorded read, not a second entry.
    replay = desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal,
                           clock=datetime.fromisoformat('2030-06-05T14:03:00+00:00'))
    assert replay['changed'] is False
    assert len(desk.activity(scope, principal)['recent_handovers']) == 1


def test_continuation_must_name_a_shift_the_subject_owns(desk, payload, principal):
    first = desk.query(payload, principal)
    outsider = Principal('shift-visitor', principal.groups, True)
    with pytest.raises(InputProblem, match='subject_mismatch'):
        desk.query(continuation(payload, first['receipt'], 'stolen'), outsider)
    stolen = dict(continuation(payload, first['receipt'], 'stolen'), subject=outsider.subject)
    with pytest.raises(InputProblem, match='unknown_conversation'):
        desk.query(stolen, outsider)
    with pytest.raises(InputProblem, match='unknown_conversation'):
        desk.query(continuation(payload, 'f' * 28, 'unknown'), principal)


def test_replaying_a_continuation_restates_current_standing(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    second = desk.query(continuation(payload, first['receipt'], 'standing'), principal)
    desk.handover(second['receipt'], scope, {'choice': 'bulletin-137'}, principal, clock=CLOCK)
    replay = desk.query(continuation(payload, first['receipt'], 'standing'), principal)
    assert replay['receipt'] == second['receipt']
    standing = {item['id']: item['signature'] for item in replay['watch_briefing']}
    assert standing['bulletin-137'] == 'signed'
    desk.publish({'publication': 'withdraw-level', 'expected_cursor': 1, 'changes': [
        {'id': 'bulletin-150', 'kind': 'bulletin', 'op': 'delete'}]})
    after = desk.query(continuation(payload, first['receipt'], 'standing'), principal)
    assert 'bulletin-150' not in {item['id'] for item in after['watch_briefing']}
    assert after['handover']['offered'] == len(after['watch_briefing'])


def test_single_seat_keeps_a_still_valid_unread_bulletin(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    desk.publish({'publication': 'pause-tide-competitor', 'expected_cursor': 1, 'changes': [
        {'id': 'pause-132', 'kind': 'block', 'op': 'put',
         'body': {'scope': scope, 'target': 'bulletin-132'}}]})
    desk.publish({**correction(scope, 'bulletin-901'), 'expected_cursor': 2})
    one_seat = desk.query(continuation(payload, first['receipt'], 'one-seat', limit=1), principal)
    assert [item['id'] for item in one_seat['watch_briefing']] == ['bulletin-137']


def test_single_seat_yields_to_a_new_emergency(desk, payload, principal):
    first = desk.query(payload, principal)
    scope = payload['borough']
    desk.handover(first['receipt'], scope, {'choice': 'bulletin-001'}, principal, clock=CLOCK)
    desk.publish({'publication': 'pause-tide-competitor', 'expected_cursor': 1, 'changes': [
        {'id': 'pause-132', 'kind': 'block', 'op': 'put',
         'body': {'scope': scope, 'target': 'bulletin-132'}}]})
    desk.publish({'publication': 'sudden-surge', 'expected_cursor': 2, 'changes': [{
        'id': 'bulletin-777', 'kind': 'bulletin', 'op': 'put', 'body': {
            'label': 'Sudden gate surge', 'scope': scope,
            'attributes': {'issued_at': '2030-06-05T14:05:00Z', 'expires_at': '2030-06-05T15:45:00Z',
                           'severity': 5, 'quality': 'verified', 'zone': 'east-weir',
                           'incident': 'surge-new', 'station': 'WB-07'}}}]})
    moment = datetime.fromisoformat('2030-06-05T14:06:00+00:00')
    one_seat = desk.query(continuation(payload, first['receipt'], 'one-seat', limit=1, at=moment.isoformat()),
                          principal)
    assert [item['id'] for item in one_seat['watch_briefing']] == ['bulletin-777']
