import json
from secrets import token_hex
from .contracts import (audience_signature, bulletin_edition, conversation_ticket, input_signature,
                        same_edition, same_principal, ticket_id)
from ..watch_preferences.contracts import InputProblem
from ..bulletin_editions.contracts import ShiftConflict, serialize


LOG_DDL = """
CREATE TABLE IF NOT EXISTS bulletin_receipts (
    ticket TEXT PRIMARY KEY, subject TEXT NOT NULL, scope TEXT NOT NULL,
    audience TEXT NOT NULL, generation INTEGER NOT NULL, cursor INTEGER NOT NULL,
    safety_epoch INTEGER NOT NULL, request_hash TEXT NOT NULL, created TEXT NOT NULL,
    result TEXT NOT NULL, conversation TEXT NOT NULL DEFAULT '',
    request_text TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS bulletin_subject_receipts ON bulletin_receipts(scope, subject, cursor, created);
CREATE INDEX IF NOT EXISTS bulletin_conversation ON bulletin_receipts(conversation);
"""


def setup(con):
    con.executescript(LOG_DDL)
    _ensure_column(con, 'bulletin_receipts', 'conversation', "TEXT NOT NULL DEFAULT ''")
    _ensure_column(con, 'bulletin_receipts', 'request_text', "TEXT NOT NULL DEFAULT ''")
    con.executescript(OPERATIONS_DDL)
    con.executescript(SIGNATURE_DDL)


def _ensure_column(con, table, column, declaration):
    """Existing state directories predate the shift-continuation link."""
    columns = {row[1] for row in con.execute(f'PRAGMA table_info({table})')}
    if column not in columns:
        con.execute(f'ALTER TABLE {table} ADD COLUMN {column} {declaration}')


def look_up(con, ticket):
    return con.execute('SELECT * FROM bulletin_receipts WHERE ticket=?', (ticket,)).fetchone()


def check_replay(con, request, principal, view, payload, *, conversation=None):
    if request.request_id is None:
        identity = token_hex(14)
    elif conversation is not None:
        # Continuation retries are keyed by the shift as well as the request
        # id, so the same id may name a later slate with the same wording.
        identity = conversation_ticket(request, principal, view, conversation)
    else:
        identity = ticket_id(request, principal, view)
    existing = look_up(con, identity)
    if existing is None:
        return identity, None
    return identity, replay(existing, request, principal, view, payload)


def replay(existing, request, principal, view, payload):
    if not same_principal(existing, principal) or not same_edition(existing, view):
        raise ShiftConflict('receipt_identity_conflict', head=view.cursor)
    if existing['request_hash'] != input_signature(payload):
        raise ShiftConflict('request_id_reused', head=view.cursor)
    recorded = json.loads(existing['result'])
    if safety_changed(recorded, view) or potential_expiry(recorded, request.at):
        raise ShiftConflict('request_receipt_expired', head=view.cursor)
    return recorded


def file_receipt(con, evidence, request, principal, view, payload, ticket, *, conversation=None):
    result = dict(evidence, receipt=ticket)
    root = conversation or ticket
    con.execute('INSERT INTO bulletin_receipts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (ticket, principal.subject, request.scope, audience_signature(principal.groups),
                 view.generation, view.cursor, view.safety_epoch, input_signature(payload),
                 request.at.isoformat(), serialize(result), root, request.text))
    store_duty_projection(con, ticket, result)
    return result


def open_receipt(con, ticket, principal, view):
    stored = look_up(con, ticket)
    if stored is not None and same_principal(stored, principal) and same_edition(stored, view):
        saved = json.loads(stored['result'])
        if not safety_changed(saved, view):
            return saved
    return None


def open_in_conversation(con, ticket, principal, view, scope):
    """Find a shift's receipt again after the catalog has moved on.

    Continuations deliberately outlive a single publication cursor, so a
    receipt minted against an earlier catalog can still be signed as long as
    its subject, scope and allocation survive.  The plain `open_receipt` rules
    keep every non-continuation read strict.
    """
    stored = look_up(con, ticket)
    if stored is None or not same_principal(stored, principal) or stored['scope'] != scope:
        return None
    saved = json.loads(stored['result'])
    if saved.get('borough') != scope:
        return None
    return saved


def conversation_root(con, ticket, principal=None, scope=None):
    stored = look_up(con, ticket)
    if stored is not None:
        if principal is not None and (not same_principal(stored, principal) or stored['scope'] != scope):
            return None
        return stored['conversation'] or stored['ticket']
    # A caller may hand back the shift root itself instead of a member receipt.
    for row in con.execute('SELECT * FROM bulletin_receipts WHERE conversation=? LIMIT 1', (ticket,)):
        if principal is not None and (not same_principal(row, principal) or row['scope'] != scope):
            return None
        return ticket
    return None


def conversation_offers(con, root, principal, scope):
    """Every bulletin already put in front of this shift, newest receipt first."""
    rows = con.execute(
        'SELECT result, cursor FROM bulletin_receipts WHERE scope=? AND subject=? AND audience=? '
        'AND (ticket=? OR conversation=?) ORDER BY cursor DESC, created DESC LIMIT 200',
        (scope, principal.subject, audience_signature(principal.groups), root, root))
    offered = []
    seen = set()
    for row in rows:
        for item in json.loads(row['result']).get('watch_briefing', ()):
            identity = item.get('id')
            if isinstance(identity, str) and identity not in seen:
                seen.add(identity)
                offered.append(identity)
    return offered


def conversation_text(con, root, principal, scope, *, ticket=None):
    """The query wording that opened the shift, for inherited negative terms."""
    values = [scope, principal.subject, audience_signature(principal.groups), root, root, '']
    clause = ''
    if ticket is not None:
        clause = ' AND ticket<>?'
        values.append(ticket)
    for row in con.execute(
            'SELECT request_text FROM bulletin_receipts WHERE scope=? AND subject=? AND audience=? '
            'AND (ticket=? OR conversation=?) AND request_text<>?' + clause +
            ' ORDER BY cursor, created LIMIT 1', values):
        return row['request_text']
    return ''


def summarize(con, principal, scope, view):
    counters = {}
    for row in con.execute('SELECT result FROM bulletin_receipts WHERE scope=? AND subject=? AND audience=? AND cursor=? LIMIT 500',
                           (scope, principal.subject, audience_signature(principal.groups), view.cursor)):
        action = json.loads(row['result'])['action']
        counters[action] = counters.get(action, 0) + 1
    return {'counts': counters, 'cursor': view.cursor, 'generation': view.generation,
            'duty_readings': duty_readings(con, scope, principal, view.cursor),
            'recent_handovers': handover_history(con, principal, scope)}


OPERATIONS_DDL = """
CREATE TABLE IF NOT EXISTS bulletin_duty_projection (
    receipt TEXT NOT NULL REFERENCES bulletin_receipts(ticket) ON DELETE CASCADE,
    choice_id TEXT NOT NULL, choice_position INTEGER NOT NULL,
    label TEXT NOT NULL, source TEXT, operational_value REAL,
    incident_severity REAL,
    incident_cluster TEXT,
    reading_station TEXT,
    expire_cutoff TEXT,
    PRIMARY KEY(receipt, choice_id)
);
"""


def operational_evidence(item):
    source = item['evidence']
    incident_severity = source.get('severity')
    incident_cluster = source.get('incident')
    reading_station = source.get('station')
    expire_cutoff = source.get('expires_at')
    return (
        incident_severity,
        incident_cluster,
        reading_station,
        expire_cutoff,
    )


def store_duty_projection(con, ticket, outcome):
    for position, choice in enumerate(outcome['watch_briefing'], start=1):
        detail = operational_evidence(choice)
        con.execute(
            'INSERT INTO bulletin_duty_projection VALUES (?,?,?,?,?,?,?,?,?,?)',
            (ticket, choice['id'], position, choice['label'], choice['source'], choice['value'], *detail),
        )


def duty_readings(con, scope, principal, cursor):
    return dict(con.execute("""
        SELECT COUNT(*) AS offered_choices,
            MAX(incident_severity) AS incident_severity,
            COUNT(DISTINCT incident_cluster) AS distinct_incident_cluster,
            COUNT(DISTINCT reading_station) AS distinct_reading_station,
            MIN(expire_cutoff) AS first_expire_cutoff,
            MAX(expire_cutoff) AS last_expire_cutoff
        FROM bulletin_duty_projection offer
        JOIN bulletin_receipts review ON review.ticket=offer.receipt
        WHERE review.scope=? AND review.subject=? AND review.audience=? AND review.cursor=?
        """, (scope, principal.subject, audience_signature(principal.groups), cursor)).fetchone())


from ..watch_preferences.contracts import key


SIGNATURE_DDL = """
CREATE TABLE IF NOT EXISTS bulletin_signatures (
    operator_subject TEXT NOT NULL, scope TEXT NOT NULL, audience TEXT NOT NULL,
    bulletin TEXT NOT NULL, edition TEXT NOT NULL, severity REAL NOT NULL,
    conversation TEXT NOT NULL, origin TEXT NOT NULL,
    label TEXT, checked_at TEXT NOT NULL, watch_escalation TEXT NOT NULL,
    PRIMARY KEY(operator_subject, scope, audience, bulletin, edition, conversation)
);
CREATE INDEX IF NOT EXISTS bulletin_signature_clock ON bulletin_signatures(scope, operator_subject, checked_at);
"""


def _signature_scope(principal):
    return (principal.subject, audience_signature(principal.groups))


def signature_states(con, principal, scope, findings, *, conversation=None):
    """Read standing for a continuation; a plain briefing starts fresh."""
    if conversation is None:
        return {finding.candidate.identity: ('pending', None) for finding in findings}
    accepted = signatures(con, principal, scope, conversation=conversation)
    states = {}
    for finding in findings:
        states[finding.candidate.identity] = _state(finding.candidate.row,
                                                   accepted.get(finding.candidate.identity, ()))
    return states


def signatures(con, principal, scope, *, conversation=None):
    """Bulletin editions this operator has already signed, highest risk kept.

    Signatures are bound to the shift (`conversation`); a separate desk session
    starts from a clean reading list, while a continuation keeps what its own
    shift has signed.
    """
    subject, audience = _signature_scope(principal)
    query = ('SELECT * FROM bulletin_signatures WHERE operator_subject=? AND audience=? AND scope=?')
    values = [subject, audience, scope]
    clause = ''
    if conversation is not None:
        clause = ' AND conversation=?'
        values.append(conversation)
    grouped = {}
    for row in con.execute(query + clause + ' ORDER BY checked_at, rowid', values):
        grouped.setdefault(row['bulletin'], []).append(dict(row))
    return grouped


def _state(row, accepted):
    if not accepted:
        return 'pending', None
    current = bulletin_edition(row)
    if any(entry['edition'] == current for entry in accepted):
        return 'signed', None
    severity = (row.get('attributes') or {}).get('severity')
    previous = max(entry['severity'] for entry in accepted)
    if type(severity) in (int, float) and severity > previous:
        return 'relisted', previous
    return 'signed', None


def refresh_standing(con, result, principal, scope, view, moment):
    """Re-state only the signature standing of an already filed slate.

    A retried continuation must not mint a second receipt, but its list of
    what can still be signed has to reflect reads and withdrawals that
    happened since.  The decision itself (selection, proof window, receipt
    identity) is left untouched.
    """
    root = result.get('conversation')
    accepted = signatures(con, principal, scope, conversation=root)
    choices = []
    withdrawn = set()
    for item in result.get('watch_briefing', ()):
        row = live_bulletin(view, scope, item['id'], moment) if item['id'] not in view.masked else None
        if row is None:
            # Withdrawn bulletins are off the list at once, even when the
            # receipt that named them is merely being re-read.
            withdrawn.add(item['id'])
            continue
        status, prior = _state(row, accepted.get(item['id'], ()))
        updated = dict(item, signature=status)
        if prior is not None:
            updated['prior_severity'] = prior
        else:
            updated.pop('prior_severity', None)
        choices.append(updated)
    notes = []
    for note in result.get('handover', {}).get('offer_notes', ()):
        if note['choice'] in withdrawn:
            continue
        notes.append(dict(note, signature=_state(live_bulletin(view, scope, note['choice'], moment),
                                                 accepted.get(note['choice'], ()))[0]))
    refreshed = dict(result, watch_briefing=choices,
                     handover=dict(result.get('handover', {}), offer_notes=notes, offered=len(notes)))
    con.execute('UPDATE bulletin_receipts SET result=? WHERE ticket=?',
                (serialize(refreshed), result['receipt']))
    return refreshed


def live_bulletin(view, scope, choice, moment):
    when = moment.isoformat()
    for row in view.records:
        if row['id'] != choice or row['kind'] != 'bulletin':
            continue
        if row['scope'] not in (scope, 'global'):
            continue
        if row.get('valid_from', '') <= when < row.get('valid_until', '9999'):
            return row
    return None


def register_handover(con, receipt, choice, scope, view, principal, moment):
    key(choice, 'bulletin_choice')
    stored = look_up(con, receipt)
    if stored is None:
        raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
    # Corrections inside an ongoing shift keep the shift's receipts valid.  A
    # standalone briefing still expires with its catalog, exactly as before.
    if stored['conversation'] and stored['conversation'] != stored['ticket']:
        source = open_in_conversation(con, receipt, principal, view, scope)
    else:
        source = open_receipt(con, receipt, principal, view)
    if source is None or source['borough'] != scope:
        raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
    if choice in view.masked:
        raise ShiftConflict('bulletin_choice_on_operational_hold', head=view.cursor)
    candidates = [entry for entry in source['watch_briefing'] if entry['id'] == choice]
    if len(candidates) != 1:
        raise InputProblem('not_on_bulletin_decision', 'choice')
    current = live_bulletin(view, scope, choice, moment)
    if current is None:
        raise ShiftConflict('bulletin_choice_withdrawn', head=view.cursor)
    required = frozenset(current.get('groups', ()))
    if required and required.isdisjoint(principal.groups):
        raise ShiftConflict('bulletin_choice_restricted', head=view.cursor)
    evidence = candidates[0]['evidence']
    if 'watch_escalation' not in evidence:
        raise InputProblem('missing_watch_escalation', 'evidence')
    limit = source['decision_window']['valid_by_choice'].get(choice)
    if limit is not None and not source['as_of'] <= moment.isoformat() < limit:
        raise InputProblem('handover_outside_current_proof_window', 'choice')
    marker = serialize(evidence['watch_escalation'])
    severity = (current.get('attributes') or {}).get('severity')
    severity = float(severity) if type(severity) in (int, float) else 0.0
    edition = bulletin_edition(current)
    stored = look_up(con, receipt)
    root = (stored['conversation'] or stored['ticket']) if stored is not None else receipt
    subject, audience = _signature_scope(principal)
    covered = con.execute(
        'SELECT * FROM bulletin_signatures WHERE operator_subject=? AND audience=? AND scope=? '
        'AND bulletin=? AND edition=? AND conversation=? ORDER BY checked_at, rowid LIMIT 1',
        (subject, audience, scope, choice, edition, root)).fetchone()
    changed = False
    if covered is None:
        status = con.execute(
            'INSERT OR IGNORE INTO bulletin_signatures '
            '(operator_subject,scope,audience,bulletin,edition,severity,conversation,origin,label,checked_at,watch_escalation) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (subject, scope, audience, choice, edition, severity, root, receipt,
             candidates[0].get('label'), moment.isoformat(), marker))
        recorded = con.execute(
            'SELECT * FROM bulletin_signatures WHERE operator_subject=? AND audience=? AND scope=? '
            'AND bulletin=? AND edition=? AND conversation=? ORDER BY checked_at, rowid LIMIT 1',
            (subject, audience, scope, choice, edition, root)).fetchone()
        changed = status.rowcount == 1
    else:
        recorded = covered
    return {'receipt': receipt, 'bulletin_choice': choice, 'action': 'mark-read', 'label': '交班简报已读',
             'first_checked_at': recorded['checked_at'], 'changed': changed,
             'watch_escalation': json.loads(recorded['watch_escalation']), 'cursor': view.cursor}


def handover_history(con, principal, scope):
    subject, audience = _signature_scope(principal)
    query = """SELECT bulletin, checked_at, watch_escalation
        FROM bulletin_signatures
        WHERE scope=? AND operator_subject=? AND audience=?
        ORDER BY checked_at DESC, bulletin LIMIT 40"""
    values = con.execute(query, (scope, subject, audience))
    return [{'bulletin_choice': row['bulletin'], 'checked_at': row['checked_at'],
             'watch_escalation': json.loads(row['watch_escalation'])} for row in values]



def safety_changed(result, view):
    return any(choice['id'] in view.masked for choice in result.get('watch_briefing', ()))


def potential_expiry(result, at):
    deadline = result.get('decision_window', {}).get('earliest_recheck_at')
    return deadline is not None and at.isoformat() >= deadline
