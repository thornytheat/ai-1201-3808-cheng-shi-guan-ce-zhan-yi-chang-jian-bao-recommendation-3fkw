def test_shift_slate_prioritizes_current_emergency_without_duplicate_incident(desk, payload, principal):
    current = desk.query(payload, principal)
    offered = current['watch_briefing']
    assert offered[0]['id'] == 'bulletin-001'
    assert offered[1]['id'] == 'bulletin-137'
    links = [result['evidence']['incident'] for result in offered]
    assert len(links) == len(set(links)) == 3
    assert current['selection']['zone_coverage'] == ['east-weir', 'tidal-reach']
    assert 'bulletin-132' not in {result['id'] for result in offered}
    assert current['selection']['incident_count'] == 3
