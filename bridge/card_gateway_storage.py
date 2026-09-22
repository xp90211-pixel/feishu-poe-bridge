"""Explicit schema7 card namespace; no new tables, sidecar DB or auto migration.

Keeping the exact schema7 catalog lets its typed Native/store readers continue
to validate the same database. Card rows, settings, inbound and outbox writes
share one SQLite transaction. This is not the scratch CardPreviewStore.
"""
import json

from .attachment_migration import _held
from .attachment_store import AttachmentStore7
from .card_records import FIELDS, KEYS, UNIQUE, check_fields
from .card_settings_preview import digest, require
from .domain import Scope

PREFIX = 'card.gateway.v1:'
MARKER = PREFIX + 'schema'
RECORD_FIELDS = {**FIELDS, 'request': ('app_id', 'message_id', 'scope', 'fingerprint', 'send_id'),
                 'review': ('send_id', 'action_id', 'scope', 'operator', 'decision', 'closed_at',
                            'evidence', 'evidence_sha256', 'snapshot', 'snapshot_sha256')}
RECORD_KEYS = {**KEYS, 'request': ('app_id', 'message_id'), 'review': ('send_id',)}
LIMITS = {'action': 1000, 'event': 4000, 'delivery': 1000, 'request': 1000, 'review': 1000}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def marker_value(owner):
    require(type(owner) is Scope, 'CARD_GATEWAY_OWNER_REQUIRED')
    return canonical({'version': 1, 'scope': owner.key(), 'business_schema': 7})


def initialize_card_storage(store, owner, *, gateway_lock=None, executor_lock=None):
    """Explicit, idempotent initialization under the project's two idle locks.

    The caller must select its database deliberately. Tests call this only on
    temporary synthetic schema7 copies. Construction/enabling never calls it.
    """
    require(isinstance(store, AttachmentStore7), 'CARD_GATEWAY_SCHEMA7_REQUIRED')
    expected = marker_value(owner)
    root = store._root
    _held(gateway_lock, root / '.local/gateway.lock')
    _held(executor_lock, root / '.local/browser-executor.lock')
    with store.transaction() as c:
        store.require_transaction(c)
        principal = c.execute('SELECT * FROM principals WHERE scope=?', (owner.key(),)).fetchone()
        require(principal is not None and all(principal[k] == v for k, v in owner.__dict__.items()),
                'CARD_ACCESS_DENIED')
        marker = c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone()
        if marker is not None:
            require(marker[0] == expected, 'CARD_GATEWAY_STORAGE_CHANGED')
            return {'changed': False, 'business_schema': 7, 'callbacks_enabled': False}
        require(c.execute('SELECT 1 FROM meta WHERE key LIKE ? LIMIT 1', (PREFIX + '%',)).fetchone() is None,
                'CARD_GATEWAY_STORAGE_CHANGED')
        c.execute('INSERT INTO meta(key,value) VALUES(?,?)', (MARKER, expected))
        _held(gateway_lock, root / '.local/gateway.lock')
        _held(executor_lock, root / '.local/browser-executor.lock')
    return {'changed': True, 'business_schema': 7, 'callbacks_enabled': False}


class CardGatewayRecords:
    def events_for_action(self, c, app_id, action_id):
        return [row for row in self.all(c, 'event') if row['app_id'] == app_id and row['action_id'] == action_id]

    def __init__(self, store, owner):
        require(isinstance(store, AttachmentStore7), 'CARD_GATEWAY_SCHEMA7_REQUIRED')
        self.store, self.owner = store, owner
        self.marker = marker_value(owner)

    def validate(self, c):
        self.store.require_transaction(c)
        row = c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone()
        require(row is not None and row[0] == self.marker, 'CARD_GATEWAY_STORAGE_REQUIRED')

    @staticmethod
    def key(kind, row):
        require(kind in RECORD_KEYS, 'CARD_STATE_INVALID')
        return PREFIX + kind + ':' + digest([row[k] for k in RECORD_KEYS[kind]])

    def _decode(self, kind, row):
        require(type(row['value']) is str and len(row['value'].encode('utf-8')) <= 65536,
                'CARD_STATE_INVALID')
        value = json.loads(row['value'])
        require(type(value) is dict and set(value) == set(RECORD_FIELDS[kind])
                and row['key'] == self.key(kind, value), 'CARD_STATE_INVALID')
        # Also rejects non-finite JSON values even when SQLite itself accepts text.
        canonical(value)
        return value

    def all(self, c, kind):
        require(kind in RECORD_FIELDS, 'CARD_STATE_INVALID')
        self.validate(c)
        rows = c.execute('SELECT key,value FROM meta WHERE key LIKE ? ORDER BY key LIMIT ?',
                         (PREFIX + kind + ':%', LIMITS[kind] + 1)).fetchall()
        require(len(rows) <= LIMITS[kind], 'CARD_LIMIT_REACHED')
        return [self._decode(kind, row) for row in rows]

    def find(self, c, kind, **where):
        require(kind in RECORD_FIELDS and set(where) <= set(RECORD_FIELDS[kind]), 'CARD_STATE_INVALID')
        self.validate(c)
        if set(RECORD_KEYS[kind]) <= set(where):
            row = c.execute('SELECT key,value FROM meta WHERE key=?', (self.key(kind, where),)).fetchone()
            values = [self._decode(kind, row)] if row else []
        else:
            values = self.all(c, kind)
        found = [value for value in values if all(value[k] == v for k, v in where.items())]
        require(len(found) <= 1, 'CARD_STATE_INVALID')
        return found[0] if found else None

    def count(self, c, kind):
        require(kind in RECORD_FIELDS, 'CARD_STATE_INVALID')
        self.validate(c)
        return c.execute('SELECT COUNT(*) FROM meta WHERE key LIKE ?', (PREFIX + kind + ':%',)).fetchone()[0]

    def _unique(self, c, kind, value):
        for columns in UNIQUE.get(kind, ()):
            if any(value[k] is None for k in columns):
                continue
            old = self.find(c, kind, **{k: value[k] for k in columns})
            require(old is None or self.key(kind, old) == self.key(kind, value), 'CARD_STATE_INVALID')

    def insert(self, c, kind, values):
        require(kind in RECORD_FIELDS and set(values) <= set(RECORD_FIELDS[kind]), 'CARD_STATE_INVALID')
        self.validate(c)
        require(self.count(c, kind) < LIMITS[kind], 'CARD_LIMIT_REACHED')
        value = {k: values.get(k) for k in RECORD_FIELDS[kind]}
        require(all(value[k] is not None for k in RECORD_KEYS[kind]), 'CARD_STATE_INVALID')
        self._unique(c, kind, value)
        encoded = canonical(value)
        require(len(encoded.encode('utf-8')) <= 65536, 'CARD_STATE_INVALID')
        c.execute('INSERT INTO meta(key,value) VALUES(?,?)', (self.key(kind, value), encoded))

    def update(self, c, kind, row, **values):
        check_fields(kind, values)
        self.validate(c)
        require(not set(values).intersection(RECORD_KEYS[kind]), 'CARD_STATE_INVALID')
        current = self.find(c, kind, **{k: row[k] for k in RECORD_KEYS[kind]})
        require(current == row, 'CARD_STATE_INVALID')
        updated = {**row, **values}
        self._unique(c, kind, updated)
        encoded = canonical(updated)
        require(len(encoded.encode('utf-8')) <= 65536, 'CARD_STATE_INVALID')
        require(c.execute('UPDATE meta SET value=? WHERE key=?',
                          (encoded, self.key(kind, row))).rowcount == 1, 'CARD_STATE_INVALID')

    def delivery_for_action(self, c, action_id):
        return self.find(c, 'delivery', action_id=action_id)
