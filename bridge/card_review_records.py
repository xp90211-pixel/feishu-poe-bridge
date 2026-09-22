"""Validation of immutable card closure evidence in the schema7 namespace."""
import math

from .card_gateway_storage import RECORD_FIELDS
from .card_settings_preview import HEX32, HEX64, digest, require
from .config import valid_identifier
from .domain import Scope

CLOSED = 'CLOSED_UNCONFIRMED'
CLOSE_CODE = 'CARD_SEND_CLOSED_WITHOUT_RETRY'
DECISION = 'close-without-retry'
REVIEWABLE = frozenset(('UNKNOWN', 'INTENT_RECORDED'))
OWNER_FIELDS = ('app_id', 'tenant_key', 'user_id', 'chat_id')
EVIDENCE_FIELDS = {'v', 'send_id', 'operator', 'decision', 'snapshot_sha256', 'observed_at', 'observation'}


def owner_value(operator):
    require(type(operator) is Scope and all(valid_identifier(getattr(operator, k)) for k in OWNER_FIELDS),
            'CARD_REVIEW_OPERATOR_REQUIRED')
    return {k: getattr(operator, k) for k in OWNER_FIELDS}


def timestamp(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def validate_evidence(evidence, send_id, operator):
    require(type(evidence) is dict and set(evidence) == EVIDENCE_FIELDS
            and type(evidence['v']) is int and evidence['v'] == 1
            and evidence['decision'] == DECISION and evidence['send_id'] == send_id
            and evidence['operator'] == owner_value(operator)
            and type(evidence['snapshot_sha256']) is str and HEX64.fullmatch(evidence['snapshot_sha256'])
            and timestamp(evidence['observed_at'])
            and type(evidence['observation']) is str and bool(evidence['observation'].strip())
            and len(evidence['observation'].encode('utf-8')) <= 4096,
            'CARD_REVIEW_EVIDENCE_INVALID')


def read_closure(c, records, row, action):
    """Check a terminal record and its preserved source; never repair it.

    A closed state without its audit, or an audit next to a reopened state,
    fails closed. Hashes detect mismatches; they do not authenticate a local
    operator against another program running as the same Windows user.
    """
    review = records.find(c, 'review', send_id=row['id'])
    if row['state'] != CLOSED:
        require(review is None and action['state'] != CLOSED, 'CARD_REVIEW_AUDIT_CONFLICT')
        return None
    require(review is not None, 'CARD_REVIEW_AUDIT_REQUIRED')
    require(type(review['operator']) is dict and review['operator'] == owner_value(records.owner)
            and review['decision'] == DECISION and review['scope'] == row['scope'] == records.owner.key()
            and review['action_id'] == action['id'] and review['send_id'] == row['id']
            and timestamp(review['closed_at']), 'CARD_REVIEW_AUDIT_CONFLICT')
    proof, snapshot = review['evidence'], review['snapshot']
    validate_evidence(proof, row['id'], records.owner)
    require(type(snapshot) is dict and set(snapshot) == {'delivery', 'action', 'request', 'inbound', 'operator'}
            and snapshot['operator'] == review['operator']
            and all(type(snapshot[k]) is dict and set(snapshot[k]) == set(RECORD_FIELDS[k])
                    for k in ('delivery', 'action', 'request'))
            and type(snapshot['inbound']) is dict
            and set(snapshot['inbound']) == {'app_id', 'message_id', 'scope', 'receipt'},
            'CARD_REVIEW_AUDIT_CONFLICT')
    previous, old_action = snapshot['delivery'], snapshot['action']
    require(type(previous['id']) is str and HEX32.fullmatch(previous['id'])
            and previous['state'] in REVIEWABLE and previous['message_id'] is None
            and previous['action_bound'] == 0 and old_action['state'] == 'PREPARED'
            and all(old_action[k] is None for k in ('message_id', 'receipt', 'finished')),
            'CARD_REVIEW_AUDIT_CONFLICT')
    require(previous['code'] == ('CARD_SEND_RECEIPT_UNKNOWN' if previous['state'] == 'UNKNOWN'
                                else 'CARD_SEND_IN_FLIGHT_OR_UNKNOWN')
            and timestamp(previous['intent_at'])
            and (previous['finished_at'] is None if previous['state'] == 'INTENT_RECORDED'
                 else timestamp(previous['finished_at']) and previous['finished_at'] >= previous['intent_at'])
            and previous['created'] <= previous['intent_at']
            and (previous['finished_at'] or previous['intent_at']) <= proof['observed_at'] <= review['closed_at'],
            'CARD_REVIEW_AUDIT_CONFLICT')
    require(row == {**previous, 'state': CLOSED, 'code': CLOSE_CODE, 'finished_at': review['closed_at']}
            and action == {**old_action, 'state': CLOSED, 'finished': review['closed_at']}
            and review['snapshot_sha256'] == digest(snapshot) == proof['snapshot_sha256']
            and review['evidence_sha256'] == digest(proof), 'CARD_REVIEW_AUDIT_CONFLICT')
    request = records.find(c, 'request', send_id=row['id'])
    source = snapshot['inbound']
    inbound = c.execute('SELECT * FROM inbound WHERE app_id=? AND message_id=?',
                        (source['app_id'], source['message_id'])).fetchone()
    require(request == snapshot['request'] and request['send_id'] == row['id']
            and request['scope'] == row['scope']
            and inbound is not None and dict(inbound) == source
            and source['scope'] == row['scope'] and source['app_id'] == request['app_id']
            and source['message_id'] == request['message_id'], 'CARD_REVIEW_AUDIT_CONFLICT')
    return review
