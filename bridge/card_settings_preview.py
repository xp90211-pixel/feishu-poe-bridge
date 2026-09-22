"""Shared settings-card transactions and the isolated scratch-store adapter.

The caller must receive events through the authenticated official SDK. Shape
validation here does not authenticate JSON or provide an HTTP callback endpoint.
CardSettingsPreview accepts only CardPreviewStore, never business databases.
The separate card_gateway module supplies explicit schema7 storage and routing;
this module never opens a connection to Feishu or performs a browser action.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid

from .config import valid_identifier
from .domain import BridgeError, Scope
from . import poe_parameters as parameters
from . import card_form
from .store import Store
from .card_records import CardTableRecords

MODE = 'LOCAL_CARD_SETTINGS_PREVIEW'
MARKER = 'card_settings_preview_schema'
MAX_ACTIONS = 1000
MAX_EVENTS = 4000
LOCK_WAIT_MS = 250
HEX32 = re.compile(r'[0-9a-f]{32}\Z')
HEX64 = re.compile(r'[0-9a-f]{64}\Z')
SCHEMA = """
CREATE TABLE card_settings_actions (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, session_id TEXT NOT NULL,
 parameter_version INTEGER NOT NULL, saved_hash TEXT NOT NULL,
 name TEXT NOT NULL, value TEXT NOT NULL, nonce_hash TEXT NOT NULL,
 created REAL NOT NULL, expires_at REAL NOT NULL, message_id TEXT,
 state TEXT NOT NULL, receipt TEXT, finished REAL,
 UNIQUE(scope,message_id));
CREATE TABLE card_settings_events (
 app_id TEXT NOT NULL, event_id TEXT NOT NULL, action_id TEXT NOT NULL,
 fingerprint TEXT NOT NULL, receipt TEXT NOT NULL,
 PRIMARY KEY(app_id,event_id));
"""
TERMINAL_CODES = {
    'CARD_SETTINGS_SAVED', 'CARD_ACTION_EXPIRED', 'CARD_SESSION_CHANGED',
    'CARD_VERSION_CONFLICT', 'CARD_ATTACHMENT_ACTIVE', 'CARD_VERSION_LIMIT',
}
ERROR_CODES = TERMINAL_CODES | {
    'CARD_EVENT_INVALID', 'CARD_ACCESS_DENIED', 'CARD_ACTION_MISMATCH',
    'CARD_ACTION_NOT_BOUND', 'CARD_EVENT_CONFLICT', 'CARD_CLOCK_INVALID',
    'CARD_STORAGE_UNAVAILABLE', 'CARD_STATE_INVALID', 'CARD_LIMIT_REACHED',
    'CARD_ACTION_CLOSED_WITHOUT_RETRY',
    'CARD_FORM_VALUES_INVALID',
}


def require(condition, code):
    if not condition:
        raise BridgeError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def fixed_result(code, version=None, *, duplicate=False):
    require(code in ERROR_CODES, 'CARD_STATE_INVALID')
    require(version is None or parameters.version_valid(version), 'CARD_STATE_INVALID')
    ok = code == 'CARD_SETTINGS_SAVED'
    require(not ok or parameters.version_valid(version), 'CARD_STATE_INVALID')
    text = (f'本地卡片预览已保存网页参数（V{version}）。用于下一条问题；尚未在 Poe 应用。'
            if ok else '本地卡片预览未修改参数：' + code + '。')
    return dict(ok=ok, code=code, version=version, text=text, duplicate=duplicate,
                mode=MODE, applied_in_poe=False)


class CardPreviewStore(Store):
    """Explicit fresh scratch database, reopenable only with its own marker."""
    def __init__(self, path):
        path = Path(path).absolute()
        if path.exists() or path.is_symlink():
            try:
                require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
                        'CARD_PREVIEW_DATABASE_REQUIRED')
                with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as c:
                    c.execute('PRAGMA query_only=ON')
                    require(c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone() == ('1',),
                            'CARD_PREVIEW_DATABASE_REQUIRED')
            except (sqlite3.Error, OSError):
                raise BridgeError('CARD_PREVIEW_DATABASE_REQUIRED') from None
            super().__init__(path)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb'):
                pass
            super().__init__(path)
            with closing(self.connect()) as c:
                c.executescript('BEGIN IMMEDIATE;\n' + SCHEMA)
                c.execute('INSERT INTO meta VALUES(?,?)', (MARKER, '1'))
                c.commit()


@dataclass(frozen=True)
class CardEvent:
    scope: Scope
    event_id: str
    message_id: str
    action_id: str
    nonce: str = field(repr=False)
    version: int = 1
    form_values: tuple | None = field(default=None, repr=False)

    def fingerprint(self):
        # A second click can have a new event id. Its semantic action is the same.
        identity = [self.scope.key(), self.message_id, self.action_id, self.nonce]
        return digest(identity if self.version == 1 else identity + [self.version, self.form_values])


def normalize_card(payload, expected_app_id, expected_tenant):
    """Validate the SDK v2 callback shape; never trust identity in action.value."""
    try:
        require(type(payload) is dict and len(json.dumps(payload, allow_nan=False)) <= 32768,
                'CARD_EVENT_INVALID')
        header, event = payload.get('header'), payload.get('event')
        require(payload.get('schema') == '2.0' and type(header) is dict and type(event) is dict,
                'CARD_EVENT_INVALID')
        require(header.get('event_type') == 'card.action.trigger'
                and header.get('app_id') == expected_app_id
                and header.get('tenant_key') == expected_tenant, 'CARD_EVENT_INVALID')
        operator, context, action = event.get('operator'), event.get('context'), event.get('action')
        require(all(type(x) is dict for x in (operator, context, action)), 'CARD_EVENT_INVALID')
        require(event.get('host') == 'im_message' and action.get('tag') == 'button'
                and operator.get('tenant_key') in (None, expected_tenant)
                and not context.get('url') and not context.get('preview_token'), 'CARD_EVENT_INVALID')
        identifiers = (expected_app_id, expected_tenant, operator.get('open_id'),
                       context.get('open_chat_id'), context.get('open_message_id'), header.get('event_id'))
        require(all(valid_identifier(x) for x in identifiers), 'CARD_EVENT_INVALID')
        value = action.get('value')
        require(type(value) is dict and set(value) == {'v', 'action_id', 'nonce'}
                and type(value['v']) is int and value['v'] in (1, 2)
                and type(value['action_id']) is str and HEX32.fullmatch(value['action_id'])
                and type(value['nonce']) is str and HEX64.fullmatch(value['nonce']), 'CARD_EVENT_INVALID')
        require(all(action.get(k) is None for k in ('option', 'options', 'checked', 'input_value')),
                'CARD_EVENT_INVALID')
        form_values = None
        if value['v'] == 2:
            form_values = card_form.normalize(action)
        else:
            require(action.get('form_value') is None, 'CARD_EVENT_INVALID')
        return CardEvent(Scope(*identifiers[:4]), identifiers[5], identifiers[4],
                         value['action_id'], value['nonce'], value['v'], form_values)
    except BridgeError as exc:
        # BridgeError is a ValueError. Keep this one actionable form rejection
        # distinct; all malformed event/identity errors retain the old code.
        if exc.code == 'CARD_FORM_VALUES_INVALID':
            raise
        raise BridgeError('CARD_EVENT_INVALID') from None
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise BridgeError('CARD_EVENT_INVALID') from None


class CardSettingsTransactions:
    """Shared state machine; concrete adapters choose explicit storage and mode.

    authorize must be a fast local check and return the literal True. It must
    not perform network I/O. Activation belongs to the concrete gateway adapter.
    """
    mode = MODE
    reply_prefix = 'card-preview:'
    result = staticmethod(fixed_result)

    def validate_storage(self, c):
        marker = c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone()
        require(marker is not None and marker[0] == '1', 'CARD_PREVIEW_DATABASE_REQUIRED')

    @contextmanager
    def transaction(self):
        with closing(self.store.connect()) as c:
            c.execute(f'PRAGMA busy_timeout={LOCK_WAIT_MS}')
            try:
                c.execute('BEGIN IMMEDIATE')
                self.store.require_transaction(c)
                self.validate_storage(c)
                yield c
                c.commit()
            except BaseException:
                c.rollback()
                raise

    def check_owner(self, scope):
        try:
            allowed = scope == self.owner and self.authorize(scope) is True
        except Exception:
            allowed = False
        require(allowed, 'CARD_ACCESS_DENIED')

    def now(self):
        now = self.clock()
        require(type(now) in (int, float) and math.isfinite(now) and now > 0, 'CARD_CLOCK_INVALID')
        return now

    def paired_owner(self, c):
        key = self.owner.key()
        principal = c.execute('SELECT * FROM principals WHERE scope=?', (key,)).fetchone()
        require(principal is not None and all(principal[k] == v for k, v in self.owner.__dict__.items()),
                'CARD_ACCESS_DENIED')

    def context(self, c):
        self.paired_owner(c)
        key = self.owner.key()
        session = c.execute('SELECT s.* FROM poe_text_current k JOIN poe_text_sessions s ON s.id=k.session_id '
                            'WHERE k.scope=? AND s.scope=?', (key, key)).fetchone()
        require(session is not None, 'CARD_STATE_INVALID')
        version, saved = parameters.load_saved(c, key)
        return session['id'], version, saved

    def issue(self, name, value, *, seconds=300):
        with self.transaction() as c:
            return self.issue_in_transaction(c, name, value, seconds=seconds)

    def issue_in_transaction(self, c, name, value, *, seconds=300):
        require(type(name) is str and name in parameters.DEFAULTS
                and parameters.values_valid({**parameters.DEFAULTS, name: value}), 'CARD_PARAMETER_INVALID')
        return self._issue_validated(c, name, value, seconds=seconds)

    def issue_form_in_transaction(self, c, *, seconds=300):
        return self._issue_validated(c, card_form.NAME, card_form.specification(), seconds=seconds)

    def _issue_validated(self, c, name, value, *, seconds):
        self.store.require_transaction(c)
        self.validate_storage(c)
        self.check_owner(self.owner)
        require(type(seconds) is int and 1 <= seconds <= 300, 'CARD_EXPIRY_INVALID')
        now = self.now()
        session, version, saved = self.context(c)
        require(self.records.count(c, 'action') < MAX_ACTIONS, 'CARD_LIMIT_REACHED')
        require(not self.attachment_active(c), 'CARD_ATTACHMENT_ACTIVE')
        action_id, nonce = uuid.uuid4().hex, secrets.token_hex(32)
        self.records.insert(c, 'action', dict(id=action_id, scope=self.owner.key(), session_id=session,
                            parameter_version=version, saved_hash=digest(saved), name=name,
                            value=json.dumps(value), nonce_hash=digest(nonce), created=now,
                            expires_at=now + seconds, state='PREPARED'))
        return {'mode': self.mode, 'card_action': {'v': 2 if name == card_form.NAME else 1,
                'action_id': action_id, 'nonce': nonce},
                'display': {'name': name, 'value': value, 'version': version, 'applied_in_poe': False},
                'expires_at': now + seconds}

    def bind_confirmed_message(self, action_id, message_id):
        """Future sender must obtain message_id from its confirmed SDK result.

        The local demo uses synthetic message ids. Unknown delivery cannot call
        this method, and a bound id cannot be replaced with a different one.
        """
        self.check_owner(self.owner)
        require(type(action_id) is str and HEX32.fullmatch(action_id) and valid_identifier(message_id),
                'CARD_ACTION_MISMATCH')
        with self.transaction() as c:
            row = self.records.find(c, 'action', id=action_id)
            require(row is not None and row['scope'] == self.owner.key(), 'CARD_ACTION_MISMATCH')
            # The delivery preview owns binding after it freezes this action.
            # Its send intent/receipt cannot be bypassed by the demo-only API.
            delivery = self.records.delivery_for_action(c, action_id)
            require(delivery is None or (delivery['state'] == 'SENT' and delivery['action_bound'] == 1
                    and delivery['message_id'] == message_id), 'CARD_ACTION_NOT_BOUND')
            if row['message_id'] == message_id and row['state'] == 'BOUND':
                return
            require(row['state'] == 'PREPARED' and row['message_id'] is None, 'CARD_ACTION_MISMATCH')
            require(row['created'] <= self.now() < row['expires_at'], 'CARD_ACTION_EXPIRED')
            self.records.update(c, 'action', row, message_id=message_id, state='BOUND')

    def attachment_active(self, c):
        return c.execute("SELECT 1 FROM attachment_drafts WHERE scope=? AND state IN ('OPEN','BLOCKED','SEALED')",
                         (self.owner.key(),)).fetchone() is not None

    @staticmethod
    def read_receipt(raw):
        require(type(raw) is str and len(raw) <= 256, 'CARD_STATE_INVALID')
        value = json.loads(raw)
        require(type(value) is dict and set(value) == {'code', 'version'}
                and value['code'] in TERMINAL_CODES, 'CARD_STATE_INVALID')
        fixed_result(**value)
        return value

    def accept(self, payload):
        try:
            event = normalize_card(payload, self.owner.app_id, self.owner.tenant_key)
            self.check_owner(event.scope)
            with self.transaction() as c:
                return self.accept_in_transaction(c, event)
        except BridgeError as exc:
            return self.result(exc.code if exc.code in ERROR_CODES else 'CARD_STATE_INVALID')
        except (sqlite3.Error, OSError):
            return self.result('CARD_STORAGE_UNAVAILABLE')
        except (TypeError, ValueError, KeyError, IndexError, RecursionError):
            return self.result('CARD_STATE_INVALID')

    def accept_in_transaction(self, c, event):
        self.store.require_transaction(c)
        self.validate_storage(c)
        self.check_owner(event.scope)
        self.paired_owner(c)
        now = self.now()
        row = self.records.find(c, 'action', id=event.action_id)
        require(row is not None and row['scope'] == event.scope.key()
                and hmac.compare_digest(row['nonce_hash'], digest(event.nonce)), 'CARD_ACTION_MISMATCH')
        require(row['state'] != 'PREPARED' and row['message_id'] is not None, 'CARD_ACTION_NOT_BOUND')
        require(row['message_id'] == event.message_id, 'CARD_ACTION_MISMATCH')
        is_form = row['name'] == card_form.NAME
        require(event.version == (2 if is_form else 1), 'CARD_ACTION_MISMATCH')
        form_wanted = card_form.wanted(json.loads(row['value']), event.form_values) if is_form else None
        require(type(row['created']) in (int, float) and type(row['expires_at']) in (int, float)
                and math.isfinite(row['created']) and math.isfinite(row['expires_at'])
                and 1 <= row['expires_at'] - row['created'] <= 300, 'CARD_STATE_INVALID')
        fingerprint = event.fingerprint()
        old = self.records.find(c, 'event', app_id=event.scope.app_id, event_id=event.event_id)
        if old:
            require(old['action_id'] == row['id'] and old['fingerprint'] == fingerprint, 'CARD_EVENT_CONFLICT')
            require(row['state'] in ('APPLIED', 'REJECTED') and row['receipt'] == old['receipt'],
                    'CARD_STATE_INVALID')
            return self.result(**self.read_receipt(old['receipt']), duplicate=True)
        require(self.records.count(c, 'event') < MAX_EVENTS,
                'CARD_LIMIT_REACHED')
        if row['state'] in ('APPLIED', 'REJECTED'):
            if is_form:
                previous = self.records.events_for_action(c, event.scope.app_id, row['id'])
                require(previous and all(item['fingerprint'] == fingerprint for item in previous),
                        'CARD_EVENT_CONFLICT')
            receipt = self.read_receipt(row['receipt'])
            require((row['state'] == 'APPLIED') == (receipt['code'] == 'CARD_SETTINGS_SAVED'),
                    'CARD_STATE_INVALID')
            duplicate = True
        else:
            require(row['state'] == 'BOUND' and row['receipt'] is None, 'CARD_STATE_INVALID')
            require(now >= row['created'], 'CARD_CLOCK_INVALID')
            session, version, saved = self.context(c)
            if is_form:
                wanted = form_wanted
            else:
                value = json.loads(row['value'])
                require(row['name'] in parameters.DEFAULTS
                        and parameters.values_valid({**saved, row['name']: value}), 'CARD_STATE_INVALID')
                wanted = {**saved, row['name']: value}
            code = 'CARD_SETTINGS_SAVED'
            if now >= row['expires_at']:
                code = 'CARD_ACTION_EXPIRED'
            elif session != row['session_id']:
                code = 'CARD_SESSION_CHANGED'
            elif version != row['parameter_version'] or digest(saved) != row['saved_hash']:
                code = 'CARD_VERSION_CONFLICT'
            elif self.attachment_active(c):
                code = 'CARD_ATTACHMENT_ACTIVE'
            elif saved != wanted and version == 2147483647:
                code = 'CARD_VERSION_LIMIT'
            if code == 'CARD_SETTINGS_SAVED' and saved != wanted:
                changed = c.execute('UPDATE poe_text_settings SET version=?,settings=? WHERE scope=? AND version=?',
                                    (version + 1, json.dumps(wanted), row['scope'], version)).rowcount
                require(changed == 1, 'CARD_STATE_INVALID')
                version += 1
            receipt, duplicate = {'code': code, 'version': version}, False
            self.records.update(c, 'action', row, state='APPLIED' if code == 'CARD_SETTINGS_SAVED' else 'REJECTED',
                                receipt=json.dumps(receipt), finished=now)
            result = self.result(**receipt)
            Store.emit(c, self.reply_prefix + row['id'], row['scope'], self.owner.chat_id, result['text'])
        self.records.insert(c, 'event', dict(app_id=event.scope.app_id, event_id=event.event_id,
                            action_id=row['id'], fingerprint=fingerprint, receipt=json.dumps(receipt)))
        return self.result(**receipt, duplicate=duplicate)

    def on_sdk_card(self, data):
        """Optional official SDK callback adapter; no network I/O in this handler."""
        from .feishu import require_sdk
        lark = require_sdk()
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse
        try:
            result = self.accept(json.loads(lark.JSON.marshal(data)))
            content = self.toast(result)
        except Exception:
            result, content = {'ok': False}, 'CARD_STORAGE_UNAVAILABLE'
        response = {'toast': {'type': 'success' if result['ok'] else 'error', 'content': content}}
        # accept() has committed before a presentation is built. A display failure
        # cannot turn that durable save into an error or cause another save/send.
        try:
            card = self.callback_card(result)
            if card is not None:
                response['card'] = card
        except Exception:
            pass
        return P2CardActionTriggerResponse(response)

    def callback_card(self, result):
        # The isolated preview retains its toast-only contract.
        return None

    def toast(self, result):
        return (f'本地预览已保存 V{result["version"]}；尚未在 Poe 应用。'
                if result['ok'] else result['code'])


class CardSettingsPreview(CardSettingsTransactions):
    """Explicit scratch-table adapter; still cannot adopt any business DB."""
    def __init__(self, store, owner, *, authorize, clock=time.time):
        require(type(store) is CardPreviewStore and type(owner) is Scope and callable(authorize)
                and callable(clock), 'CARD_PREVIEW_DATABASE_REQUIRED')
        owner.key()
        self.store, self.owner, self.authorize, self.clock = store, owner, authorize, clock
        self.records = CardTableRecords()
