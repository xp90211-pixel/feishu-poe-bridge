"""Shared durable card delivery and the explicit synthetic preview adapter.

CardDeliveryPreview accepts only the scratch controller. The separate gateway
adapter reuses this state machine. Importing never creates a client or sends.
The optional SDK builder only builds a request; it performs no network I/O.
"""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
import sqlite3
import uuid

from .card_settings_preview import CardSettingsPreview, HEX32, HEX64, digest, require
from .config import valid_identifier
from .domain import BridgeError, Scope
from . import poe_parameters as parameters
from . import card_form

MODE = 'LOCAL_CARD_DELIVERY_PREVIEW'
MARKER = 'card_delivery_preview_schema'
MAX_CONTENT_BYTES = 8192
SCHEMA = '''CREATE TABLE card_delivery_preview (
 id TEXT PRIMARY KEY, action_id TEXT NOT NULL UNIQUE, scope TEXT NOT NULL,
 content TEXT NOT NULL, content_sha256 TEXT NOT NULL, frozen_hash TEXT NOT NULL,
 created REAL NOT NULL, expires_at REAL NOT NULL, state TEXT NOT NULL,
 intent_at REAL, finished_at REAL, message_id TEXT, action_bound INTEGER NOT NULL,
 code TEXT NOT NULL, UNIQUE(scope,message_id))'''
STATES = {
    'PREPARED': {'CARD_SEND_PREPARED'},
    'INTENT_RECORDED': {'CARD_SEND_IN_FLIGHT_OR_UNKNOWN'},
    'UNKNOWN': {'CARD_SEND_RECEIPT_UNKNOWN'},
    'CLOSED_UNCONFIRMED': {'CARD_SEND_CLOSED_WITHOUT_RETRY'},
    'SENT': {'CARD_SEND_CONFIRMED', 'CARD_SEND_CONFIRMED_INACTIVE'},
    'CANCELLED': {'CARD_SEND_EXPIRED', 'CARD_SEND_SESSION_CHANGED',
                  'CARD_SEND_VERSION_CONFLICT', 'CARD_SEND_ATTACHMENT_ACTIVE',
                  'CARD_SEND_ACTION_UNAVAILABLE'},
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def content_hash(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def render_card(name, value, version, action, seconds):
    """Fixed legacy MessageCard layout, supported by the official Java models.

    Values come from the stored action. The button contains only an opaque
    reference and nonce, never an owner, command, parameter or reply destination.
    """
    if name == card_form.NAME:
        return card_form.render(value, version, action, seconds)
    labels = {'web_search': '联网搜索', 'verbosity': '回答详略', 'reasoning_effort': '推理强度'}
    require(name in labels and parameters.version_valid(version)
            and parameters.values_valid({**parameters.DEFAULTS, name: value})
            and type(seconds) is int and 1 <= seconds <= 300, 'CARD_SEND_CONTENT_INVALID')
    require(type(action) is dict and set(action) == {'v', 'action_id', 'nonce'}
            and type(action['v']) is int and action['v'] == 1
            and type(action['action_id']) is str and HEX32.fullmatch(action['action_id'])
            and type(action['nonce']) is str and HEX64.fullmatch(action['nonce']), 'CARD_SEND_CONTENT_INVALID')
    plain = lambda text: {'tag': 'plain_text', 'content': text}
    return {'config': {'wide_screen_mode': True, 'update_multi': True},
            'header': {'title': plain('网页参数设置 · 本地预览')},
            'elements': [
                {'tag': 'div', 'text': plain(f'将{labels[name]}（{name}）保存为 {canonical(value)}。\n'
                                            f'基于当前配置 V{version}，只影响之后的新问题。')},
                {'tag': 'action', 'actions': [{'tag': 'button', 'type': 'primary',
                                              'text': plain('保存设置'), 'value': dict(action)}]},
                {'tag': 'div', 'text': plain('保存后本卡片显示保存回执；Poe 会在下一条问题发送前应用并回读。\n'
                                            f'有效期 {seconds} 秒。')} ]}


def render_saved_card(version):
    """A historical save receipt with no reusable action or browser claim."""
    require(parameters.version_valid(version), 'CARD_SEND_CONTENT_INVALID')
    plain = lambda text: {'tag': 'plain_text', 'content': text}
    return {'config': {'wide_screen_mode': True, 'update_multi': True},
            'header': {'title': plain('网页参数设置 · 已保存'), 'template': 'green'},
            'elements': [
                {'tag': 'div', 'text': plain(f'本次保存版本：V{version}。')},
                {'tag': 'div', 'text': plain('Poe 会在下一条问题发送前应用并回读参数。')},
                {'tag': 'div', 'text': plain('这是本次保存的回执。当前设置及网页回读结果请发送 /settings 查询。')}]}


def render_expired_card(version):
    """A committed rejection receipt; the old form has no reusable controls."""
    require(parameters.version_valid(version), 'CARD_SEND_CONTENT_INVALID')
    plain = lambda text: {'tag': 'plain_text', 'content': text}
    return {'config': {'wide_screen_mode': True, 'update_multi': True},
            'header': {'title': plain('网页参数设置 · 已过期')},
            'elements': [
                {'tag': 'div', 'text': plain('这张卡片已过期，本次输入未保存。')},
                {'tag': 'div', 'text': plain(f'拒绝时的配置版本：V{version}。当前设置请发送 /settings 查询。')},
                {'tag': 'div', 'text': plain('如需修改参数，请发送 /settings-form 获取新的设置卡片。')}]}


@dataclass(frozen=True)
class CardEnvelope:
    send_id: str
    action_id: str
    scope: Scope = field(repr=False)
    content: str = field(repr=False)
    content_sha256: str


@dataclass(frozen=True)
class CardAcknowledgement:
    """Successful, route-checked SDK result, or a synthetic equivalent in tests."""
    message_id: str
    chat_id: str


def build_card_request(envelope):
    """Optional SDK 1.7.3 builder only. Never constructs a client or retries."""
    require(type(envelope) is CardEnvelope and type(envelope.scope) is Scope
            and type(envelope.send_id) is str and HEX32.fullmatch(envelope.send_id)
            and type(envelope.action_id) is str and HEX32.fullmatch(envelope.action_id)
            and type(envelope.content) is str
            and 0 < len(envelope.content.encode('utf-8')) <= MAX_CONTENT_BYTES
            and envelope.content_sha256 == content_hash(envelope.content), 'CARD_SEND_CONTENT_INVALID')
    envelope.scope.key()
    from .feishu import require_sdk
    require_sdk()
    from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody
    return (CreateMessageRequest.builder().receive_id_type('chat_id')
            .request_body(CreateMessageRequestBody.builder().receive_id(envelope.scope.chat_id)
                          .msg_type('interactive').content(envelope.content).uuid(envelope.send_id).build()).build())


def acknowledgement_from_sdk(response):
    """Treat malformed, unsuccessful or incomplete replies as unknown delivery.

    No error text, message body, credentials or raw response is persisted.
    The actual chat must also match the frozen envelope in send_once().
    """
    try:
        from .feishu import require_sdk
        require_sdk()
        from lark_oapi.api.im.v1 import CreateMessageResponse
        if (type(response) is not CreateMessageResponse or type(response.code) is not int
                or response.code != 0 or response.success() is not True):
            return None
        data = response.data
        if (data is None or data.msg_type != 'interactive' or data.deleted is True
                or not valid_identifier(data.message_id) or not valid_identifier(data.chat_id)):
            return None
        return CardAcknowledgement(data.message_id, data.chat_id)
    except Exception:
        return None


class CardDeliveryTransactions:
    """One delivery state machine, with explicit preview/gateway adapters."""
    mode = MODE
    render = staticmethod(render_card)

    @property
    def records(self):
        return self.controller.records

    def _owner(self, c):
        self.controller.check_owner(self.controller.owner)
        self.controller.paired_owner(c)

    def _action(self, c, action_id):
        require(type(action_id) is str and HEX32.fullmatch(action_id), 'CARD_SEND_STATE_INVALID')
        row = self.records.find(c, 'action', id=action_id)
        require(row is not None and row['scope'] == self.controller.owner.key(), 'CARD_SEND_STATE_INVALID')
        require(all(type(row[k]) in (int, float) and math.isfinite(row[k]) and row[k] > 0
                    for k in ('created', 'expires_at'))
                and float(row['expires_at'] - row['created']).is_integer()
                and 1 <= row['expires_at'] - row['created'] <= 300, 'CARD_SEND_STATE_INVALID')
        return row

    def _available(self, c, action, now):
        if action['state'] != 'PREPARED' or action['message_id'] is not None:
            return 'CARD_SEND_ACTION_UNAVAILABLE'
        require(now >= action['created'], 'CARD_CLOCK_INVALID')
        if now >= action['expires_at']:
            return 'CARD_SEND_EXPIRED'
        session, version, saved = self.controller.context(c)
        if session != action['session_id']:
            return 'CARD_SEND_SESSION_CHANGED'
        if version != action['parameter_version'] or digest(saved) != action['saved_hash']:
            return 'CARD_SEND_VERSION_CONFLICT'
        if self.controller.attachment_active(c):
            return 'CARD_SEND_ATTACHMENT_ACTIVE'
        return None

    @staticmethod
    def _frozen(send_id, action, content):
        return digest([send_id, content, {key: action[key] for key in (
            'id', 'scope', 'session_id', 'parameter_version', 'saved_hash', 'name', 'value',
            'nonce_hash', 'created', 'expires_at')}])

    def _read(self, c, send_id):
        require(type(send_id) is str and HEX32.fullmatch(send_id), 'CARD_SEND_STATE_INVALID')
        row = self.records.find(c, 'delivery', id=send_id)
        require(row is not None and row['scope'] == self.controller.owner.key(), 'CARD_SEND_STATE_INVALID')
        action = self._action(c, row['action_id'])
        require(row['state'] in STATES and row['code'] in STATES[row['state']]
                and row['created'] == action['created'] and row['expires_at'] == action['expires_at']
                and type(row['content']) is str and 0 < len(row['content'].encode('utf-8')) <= MAX_CONTENT_BYTES
                and row['content_sha256'] == content_hash(row['content'])
                and row['frozen_hash'] == self._frozen(send_id, action, row['content']), 'CARD_SEND_STATE_INVALID')
        require((row['state'] == 'SENT') == (row['message_id'] is not None)
                and row['action_bound'] in (0, 1)
                and (not row['action_bound'] or row['state'] == 'SENT'), 'CARD_SEND_STATE_INVALID')
        if row['state'] == 'SENT':
            require(valid_identifier(row['message_id'])
                    and bool(row['action_bound']) == (row['code'] == 'CARD_SEND_CONFIRMED')
                    and (not row['action_bound'] or (action['message_id'] == row['message_id']
                         and action['state'] in ('BOUND', 'APPLIED', 'REJECTED'))), 'CARD_SEND_STATE_INVALID')
        for key in ('intent_at', 'finished_at'):
            if row[key] is not None:
                require(type(row[key]) in (int, float) and math.isfinite(row[key])
                        and row[key] >= row['created'], 'CARD_SEND_STATE_INVALID')
        require((row['intent_at'] is None) == (row['state'] in ('PREPARED', 'CANCELLED'))
                and (row['finished_at'] is None) == (row['state'] in ('PREPARED', 'INTENT_RECORDED'))
                and (row['finished_at'] is None or row['intent_at'] is None
                     or row['finished_at'] >= row['intent_at']), 'CARD_SEND_STATE_INVALID')
        return row, action

    def _result(self, row):
        return {'ok': row['state'] in ('PREPARED', 'SENT'), 'code': row['code'], 'state': row['state'],
                'mode': self.mode, 'send_id': row['id'], 'delivery_confirmed': row['state'] == 'SENT',
                'action_bound': bool(row['action_bound']), 'applied_in_poe': False,
                'automatic_retry': False, 'manual_review_required': row['state'] in ('UNKNOWN', 'INTENT_RECORDED')}

    def prepare(self, issued):
        """Persist the exact content/UUID once, without marking a send intent."""
        with self.controller.transaction() as c:
            return self.prepare_in_transaction(c, issued)

    def prepare_in_transaction(self, c, issued):
        self.controller.store.require_transaction(c)
        self.controller.validate_storage(c)
        require(type(issued) is dict and set(issued) == {'mode', 'card_action', 'display', 'expires_at'},
                'CARD_SEND_CONTENT_INVALID')
        token = issued['card_action']
        require(type(token) is dict and type(token.get('action_id')) is str, 'CARD_SEND_CONTENT_INVALID')
        self._owner(c)
        action = self._action(c, token['action_id'])
        require(issued['mode'] == self.controller.mode and issued['display'] == {
                'name': action['name'], 'value': json.loads(action['value']),
                'version': action['parameter_version'], 'applied_in_poe': False}
                and issued['expires_at'] == action['expires_at'], 'CARD_SEND_CONTENT_INVALID')
        card = self.render(action['name'], json.loads(action['value']), action['parameter_version'], token,
                           int(action['expires_at'] - action['created']))
        require(hmac.compare_digest(digest(token['nonce']), action['nonce_hash']), 'CARD_SEND_CONTENT_INVALID')
        content = canonical(card)
        require(len(content.encode('utf-8')) <= MAX_CONTENT_BYTES, 'CARD_SEND_CONTENT_INVALID')
        old = self.records.find(c, 'delivery', action_id=action['id'])
        if old:
            row, _ = self._read(c, old['id'])
            require(row['content'] == content, 'CARD_SEND_CONTENT_INVALID')
            return self._result(row)
        require(self._available(c, action, self.controller.now()) is None, 'CARD_SEND_ACTION_UNAVAILABLE')
        send_id = uuid.uuid4().hex
        self.records.insert(c, 'delivery', dict(id=send_id, action_id=action['id'], scope=action['scope'],
                            content=content, content_sha256=content_hash(content),
                            frozen_hash=self._frozen(send_id, action, content), created=action['created'],
                            expires_at=action['expires_at'], state='PREPARED', action_bound=0, code='CARD_SEND_PREPARED'))
        row, _ = self._read(c, send_id)
        return self._result(row)

    def status(self, send_id):
        with self.controller.transaction() as c:
            self._owner(c)
            row, _ = self._read(c, send_id)
            return self._result(row)

    def validate_send_origin(self, c, row):
        """Concrete gateway adapters may require an original inbound request."""

    def send_once(self, send_id, transport):
        """One injected transport invocation after durable intent, no replay API.

        A process death leaves INTENT_RECORDED. Calling this again only reports
        that record, even if the previous call never reached the transport.
        """
        require(callable(transport), 'CARD_SEND_TRANSPORT_INVALID')
        with self.controller.transaction() as c:
            self._owner(c)
            row, action = self._read(c, send_id)
            self.validate_send_origin(c, row)
            if row['state'] != 'PREPARED':
                return self._result(row)
            now = self.controller.now()
            unavailable = self._available(c, action, now)
            if unavailable:
                self.records.update(c, 'delivery', row, state='CANCELLED', code=unavailable, finished_at=now)
                return self._result(self._read(c, send_id)[0])
            envelope = CardEnvelope(send_id, action['id'], self.controller.owner, row['content'], row['content_sha256'])
            self.records.update(c, 'delivery', row, state='INTENT_RECORDED',
                                code='CARD_SEND_IN_FLIGHT_OR_UNKNOWN', intent_at=now)
        # Never keep a database transaction open across external work.
        try:
            ack = transport(envelope)
        except Exception:
            ack = None
        # BaseException deliberately leaves durable intent for later review.
        try:
            return self._finish(envelope, ack)
        except (BridgeError, sqlite3.Error, OSError, TypeError, ValueError):
            return {'ok': False, 'state': 'INTENT_RECORDED', 'code': 'CARD_SEND_RECORD_UNCONFIRMED',
                    'mode': self.mode, 'send_id': send_id, 'automatic_retry': False,
                    'manual_review_required': True, 'delivery_confirmed': False,
                    'action_bound': False, 'applied_in_poe': False}

    def _finish(self, envelope, ack):
        with self.controller.transaction() as c:
            row, action = self._read(c, envelope.send_id)
            require(row['content'] == envelope.content and row['content_sha256'] == envelope.content_sha256
                    and action['id'] == envelope.action_id and envelope.scope == self.controller.owner,
                    'CARD_SEND_STATE_INVALID')
            # A reviewed closure is final even if a previously started sender
            # later returns. It cannot bind a message or replace the audit.
            if row['state'] == 'CLOSED_UNCONFIRMED':
                return self._result(row)
            require(row['state'] == 'INTENT_RECORDED', 'CARD_SEND_STATE_INVALID')
            now = self.controller.now()
            require(now >= row['intent_at'], 'CARD_CLOCK_INVALID')
            confirmed = (type(ack) is CardAcknowledgement and valid_identifier(ack.message_id)
                         and ack.chat_id == envelope.scope.chat_id)
            if not confirmed:
                self.records.update(c, 'delivery', row, state='UNKNOWN', code='CARD_SEND_RECEIPT_UNKNOWN', finished_at=now)
            else:
                # A late, revoked or obsolete confirmed send is still recorded,
                # but it cannot activate a setting action.
                try:
                    self._owner(c)
                    bind = self._available(c, action, now) is None
                except BridgeError:
                    bind = False
                if bind:
                    self.records.update(c, 'action', action, state='BOUND', message_id=ack.message_id)
                self.records.update(c, 'delivery', row, state='SENT',
                                    code='CARD_SEND_CONFIRMED' if bind else 'CARD_SEND_CONFIRMED_INACTIVE',
                                    message_id=ack.message_id, action_bound=int(bind), finished_at=now)
            return self._result(self._read(c, envelope.send_id)[0])


class CardDeliveryPreview(CardDeliveryTransactions):
    def __init__(self, controller):
        require(type(controller) is CardSettingsPreview, 'CARD_PREVIEW_DATABASE_REQUIRED')
        self.controller = controller
        controller.check_owner(controller.owner)
        with controller.transaction() as c:
            row = c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone()
            if row is None:
                require(c.execute("SELECT 1 FROM sqlite_master WHERE name='card_delivery_preview'").fetchone() is None,
                        'CARD_SEND_STATE_INVALID')
                c.execute(SCHEMA)
                c.execute('INSERT INTO meta VALUES(?,?)', (MARKER, '1'))
            else:
                require(row[0] == '1', 'CARD_SEND_STATE_INVALID')
