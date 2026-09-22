"""Local operator inspection and one-way closure; no network or SDK clients.

Review authority is the explicitly supplied, still-paired local owner. Active
business authorization is intentionally not required for closing old records.
Nothing here admits work, binds a card, writes settings or changes a quota.
"""
from contextlib import closing
import json
import time

from .attachment_migration import _held
from .card_delivery_preview import CardDeliveryTransactions
from .card_gateway import validate_request_binding
from .card_gateway_storage import CardGatewayRecords, canonical
from .card_review_records import (CLOSED, CLOSE_CODE, DECISION, REVIEWABLE, owner_value,
                                  read_closure, validate_evidence)
from .card_settings_preview import CardSettingsTransactions, HEX32, digest, require


class _ReviewContext(CardSettingsTransactions):
    def __init__(self, store, operator, clock):
        owner_value(operator)
        require(callable(clock), 'CARD_CLOCK_INVALID')
        self.store, self.owner, self.clock = store, operator, clock
        self.records = CardGatewayRecords(store, operator)
        # Inherited issue/send/callback methods never receive business authority.
        self.authorize = lambda _: False

    def validate_storage(self, c):
        self.records.validate(c)


class _ReviewReader(CardDeliveryTransactions):
    def __init__(self, controller):
        self.controller = controller


class CardReview7:
    def __init__(self, store, operator, *, clock=time.time):
        self.context = _ReviewContext(store, operator, clock)
        self.reader = _ReviewReader(self.context)
        self.store, self.records, self.operator = store, self.context.records, operator

    def _owner(self, c):
        self.store.require_transaction(c)
        require(c.execute('SELECT COUNT(*) FROM principals').fetchone()[0] == 1,
                'CARD_REVIEW_OPERATOR_REQUIRED')
        self.context.paired_owner(c)
        self.records.validate(c)

    def _load(self, c, send_id):
        self._owner(c)
        require(type(send_id) is str and HEX32.fullmatch(send_id), 'CARD_REVIEW_SEND_ID_INVALID')
        row, action = self.reader._read(c, send_id)
        validate_request_binding(c, self.context, send_id)
        request = self.records.find(c, 'request', send_id=send_id)
        inbound = c.execute('SELECT * FROM inbound WHERE app_id=? AND message_id=?',
                            (request['app_id'], request['message_id'])).fetchone()
        session = c.execute('SELECT scope FROM poe_text_sessions WHERE id=?', (action['session_id'],)).fetchone()
        require(session is not None and session['scope'] == self.operator.key(), 'CARD_REVIEW_TOPIC_CHANGED')
        if row['state'] in REVIEWABLE:
            require(action['state'] == 'PREPARED'
                    and all(action[k] is None for k in ('message_id', 'receipt', 'finished')),
                    'CARD_REVIEW_ACTION_CONFLICT')
        review = read_closure(c, self.records, row, action)
        snapshot = dict(delivery=dict(row), action=dict(action), request=dict(request),
                        inbound=dict(inbound), operator=owner_value(self.operator))
        return snapshot, review

    def _summary(self, snapshot, review):
        row, action, request = (snapshot[k] for k in ('delivery', 'action', 'request'))
        result = dict(ok=True, mode='LOCAL_CARD_REVIEW', send_id=row['id'], state=row['state'], code=row['code'],
                      operator=owner_value(self.operator), action_id=action['id'],
                      source_message_id=request['message_id'], card_message_id=row['message_id'],
                      session_id=action['session_id'], parameter_version=action['parameter_version'],
                      parameter_name=action['name'], parameter_value=json.loads(action['value']),
                      created_at=row['created'], expires_at=row['expires_at'], intent_at=row['intent_at'],
                      finished_at=row['finished_at'], content_sha256=row['content_sha256'],
                      frozen_hash=row['frozen_hash'], snapshot_sha256=digest(snapshot),
                      close_eligible=row['state'] in REVIEWABLE, delivery_confirmed=row['state'] == 'SENT',
                      automatic_retry=False, gateway_started=False, action_bound=bool(row['action_bound']))
        # No recoverable button nonce or raw card/source content in diagnostics.
        if review:
            result['review'] = {k: review[k] for k in ('decision', 'closed_at', 'evidence_sha256', 'snapshot_sha256')}
            result['review']['previous_state'] = review['snapshot']['delivery']['state']
            result['review']['observation'] = review['evidence']['observation']
        return result

    def inspect(self, send_id):
        with closing(self.store._open('ro')) as c:
            c.execute('PRAGMA query_only=ON')
            c.execute('BEGIN')
            return self._summary(*self._load(c, send_id))

    def list(self):
        with closing(self.store._open('ro')) as c:
            c.execute('PRAGMA query_only=ON')
            c.execute('BEGIN')
            self._owner(c)
            rows = self.records.all(c, 'delivery')
            results = [self._summary(*self._load(c, row['id']))
                       for row in sorted(rows, key=lambda r: (r['created'], r['id']))]
            return dict(ok=True, mode='LOCAL_CARD_REVIEW', deliveries=results,
                        automatic_retry=False, gateway_started=False)

    def _locks(self, gateway_lock, executor_lock):
        _held(gateway_lock, self.store._root / '.local/gateway.lock')
        _held(executor_lock, self.store._root / '.local/browser-executor.lock')

    @staticmethod
    def _idle(c):
        require(c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone() is None
                and c.execute("SELECT 1 FROM outbox WHERE state='SENDING' LIMIT 1").fetchone() is None,
                'CARD_REVIEW_WORK_PENDING')

    def close(self, send_id, *, evidence, gateway_lock=None, executor_lock=None):
        self._locks(gateway_lock, executor_lock)
        # Freeze the caller's evidence before any write or wait on SQLite.
        raw = canonical(evidence)
        require(len(raw.encode('utf-8')) <= 8192, 'CARD_REVIEW_EVIDENCE_INVALID')
        proof = json.loads(raw)
        validate_evidence(proof, send_id, self.operator)
        with self.context.transaction() as c:
            self._locks(gateway_lock, executor_lock)
            self._idle(c)
            snapshot, review = self._load(c, send_id)
            if review is not None:
                require(review['evidence'] == proof and review['evidence_sha256'] == digest(proof),
                        'CARD_REVIEW_EVIDENCE_CONFLICT')
                result = self._summary(snapshot, review)
                changed = False
            else:
                row, action = snapshot['delivery'], snapshot['action']
                require(row['state'] in REVIEWABLE, 'CARD_REVIEW_STATE_CONFLICT')
                require(digest(snapshot) == proof['snapshot_sha256'], 'CARD_REVIEW_SNAPSHOT_CHANGED')
                now = self.context.now()
                require((row['finished_at'] or row['intent_at']) <= proof['observed_at'] <= now,
                        'CARD_REVIEW_OBSERVATION_TIME_INVALID')
                review = dict(send_id=send_id, action_id=action['id'], scope=row['scope'],
                              operator=owner_value(self.operator), decision=DECISION, closed_at=now,
                              evidence=proof, evidence_sha256=digest(proof), snapshot=snapshot,
                              snapshot_sha256=digest(snapshot))
                self.records.insert(c, 'review', review)
                self.records.update(c, 'action', action, state=CLOSED, finished=now)
                self.records.update(c, 'delivery', row, state=CLOSED, code=CLOSE_CODE, finished_at=now)
                result = self._summary(*self._load(c, send_id))
                changed = True
            self._locks(gateway_lock, executor_lock)
        return {**result, 'changed': changed, 'resubmitted': False, 'quota_restored': False,
                'settings_changed': False, 'reply_queued': False}
