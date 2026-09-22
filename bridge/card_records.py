"""Fixed record operations shared by the card transaction/delivery engines.

The preview adapter retains its existing tables. The gateway adapter lives in
card_gateway_storage and uses the same transaction in an existing schema7 DB.
Identifiers below are constants, never SQL supplied by an event or a card.
"""
from .domain import BridgeError

TABLES = {'action': 'card_settings_actions', 'event': 'card_settings_events',
          'delivery': 'card_delivery_preview'}
FIELDS = {
    'action': ('id', 'scope', 'session_id', 'parameter_version', 'saved_hash', 'name', 'value',
               'nonce_hash', 'created', 'expires_at', 'message_id', 'state', 'receipt', 'finished'),
    'event': ('app_id', 'event_id', 'action_id', 'fingerprint', 'receipt'),
    'delivery': ('id', 'action_id', 'scope', 'content', 'content_sha256', 'frozen_hash', 'created',
                 'expires_at', 'state', 'intent_at', 'finished_at', 'message_id', 'action_bound', 'code'),
}
KEYS = {'action': ('id',), 'event': ('app_id', 'event_id'), 'delivery': ('id',)}
UNIQUE = {'action': (('scope', 'message_id'),), 'event': (),
          'delivery': (('action_id',), ('scope', 'message_id'))}


def check_fields(kind, values):
    if kind not in FIELDS or not set(values) <= set(FIELDS[kind]):
        raise BridgeError('CARD_STATE_INVALID')


class CardTableRecords:
    def events_for_action(self, c, app_id, action_id):
        return c.execute('SELECT * FROM card_settings_events WHERE app_id=? AND action_id=?',
                         (app_id, action_id)).fetchall()

    def find(self, c, kind, **where):
        check_fields(kind, where)
        sql = 'SELECT * FROM ' + TABLES[kind]
        if where:
            sql += ' WHERE ' + ' AND '.join(k + '=?' for k in where)
        return c.execute(sql, tuple(where.values())).fetchone()

    def count(self, c, kind):
        return c.execute('SELECT COUNT(*) FROM ' + TABLES[kind]).fetchone()[0]

    def insert(self, c, kind, values):
        check_fields(kind, values)
        c.execute('INSERT INTO ' + TABLES[kind] + ' (' + ','.join(values) + ') VALUES ('
                  + ','.join('?' for _ in values) + ')', tuple(values.values()))

    def update(self, c, kind, row, **values):
        check_fields(kind, values)
        keys = KEYS[kind]
        changed = c.execute('UPDATE ' + TABLES[kind] + ' SET ' + ','.join(k + '=?' for k in values)
                            + ' WHERE ' + ' AND '.join(k + '=?' for k in keys),
                            (*values.values(), *(row[k] for k in keys))).rowcount
        if changed != 1:
            raise BridgeError('CARD_STATE_INVALID')

    def delivery_for_action(self, c, action_id):
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='card_delivery_preview'").fetchone():
            return self.find(c, 'delivery', action_id=action_id)
        return None
