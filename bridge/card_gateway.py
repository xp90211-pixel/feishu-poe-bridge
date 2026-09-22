"""Optional cards composed with one existing owner-text gateway, no connection.

Requests and callbacks do local work only. The existing reply worker invokes
the injected card transport after durable intent. Defaults leave text intact.
"""
from contextlib import closing
import json
from pathlib import Path
import time

from .card_delivery_preview import (CardDeliveryTransactions, acknowledgement_from_sdk,
                                    build_card_request, render_card, render_saved_card, render_expired_card)
from .card_gateway_storage import CardGatewayRecords
from .card_settings_preview import CardSettingsTransactions, digest, fixed_result, require
from .config import valid_identifier
from .domain import BridgeError, Scope
from .poe_test import fingerprint
from .poe_text import load_text_policy
from . import card_form

MODE = 'OWNER_SETTINGS_CARD'
COMMAND = '/settings-card'


def validate_request_binding(c, controller, send_id):
    request = controller.records.find(c, 'request', send_id=send_id)
    require(request is not None and request['scope'] == controller.owner.key()
            and request['app_id'] == controller.owner.app_id and valid_identifier(request['message_id']),
            'CARD_REQUEST_CONFLICT')
    row = c.execute('SELECT scope,receipt FROM inbound WHERE app_id=? AND message_id=?',
                    (request['app_id'], request['message_id'])).fetchone()
    require(row is not None and row['scope'] == request['scope'], 'CARD_REQUEST_CONFLICT')
    receipt = json.loads(row['receipt'])
    require(type(receipt) is dict and receipt.get('ok') is True and receipt.get('send_id') == send_id
            and receipt.get('card_request_fingerprint') == request['fingerprint'], 'CARD_REQUEST_CONFLICT')


def card_result(code, version=None, *, duplicate=False):
    result = fixed_result(code, version, duplicate=duplicate)
    result.update(mode=MODE, text=(f'网页参数已保存（V{version}），用于下一条问题；尚未在 Poe 应用。'
                                  if result['ok'] else '卡片未修改参数：' + code + '。'))
    return result


class CardSettingsController7(CardSettingsTransactions):
    mode = MODE
    reply_prefix = 'card-settings:'
    result = staticmethod(card_result)

    def __init__(self, store, owner, policy, *, authorize=None, clock=time.time, attachment_guard=None):
        require(policy.get('v') == 1, 'POE_MULTI_TEXT_CARDS_UNAVAILABLE')
        require(type(owner) is Scope and callable(clock) and (authorize is None or callable(authorize)),
                'CARD_GATEWAY_OWNER_REQUIRED')
        require(attachment_guard is None or callable(attachment_guard), 'CARD_GATEWAY_OWNER_REQUIRED')
        self._attachment_guard = attachment_guard
        self.records = CardGatewayRecords(store, owner)
        self.store, self.owner, self.clock = store, owner, clock
        self.policy = json.loads(json.dumps(policy))
        self.policy_hash = fingerprint(self.policy)
        self.root = Path(store.path).resolve().parent.parent

        def authorized(scope):
            current, allowed = load_text_policy(self.root, scope.app_id)
            return (fingerprint(current) == self.policy_hash and current['scope'] == scope.key()
                    and all(allowed[k] == getattr(scope, k) for k in ('app_id', 'tenant_key', 'user_id'))
                    and (authorize is None or authorize(scope) is True))

        self.authorize = authorized
        self.check_owner(owner)
        with self.transaction() as c:
            self.context(c)

    def validate_storage(self, c):
        self.records.validate(c)

    def attachment_active(self, c):
        if super().attachment_active(c):
            return True
        if self._attachment_guard is None:
            return False
        active = self._attachment_guard(c)
        require(type(active) is bool, 'CARD_STATE_INVALID')
        return active

    def attachment_hint(self, code):
        if self._attachment_guard is not None and code == 'CARD_ATTACHMENT_ACTIVE':
            from .card_gateway_mixed import ATTACHMENT_HINT
            return ATTACHMENT_HINT
        return ''

    def paired_owner(self, c):
        super().paired_owner(c)
        row = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (self.policy['grant_id'],)).fetchone()
        require(row is not None and row['scope'] == self.owner.key() and row['policy_hash'] == self.policy_hash
                and row['max_messages'] == self.policy['max_messages'] and type(row['used']) is int
                and 0 <= row['used'] <= row['max_messages'], 'CARD_ACCESS_DENIED')

    def bind_confirmed_message(self, action_id, message_id):
        # Only CardDeliveryTransactions._finish may bind production actions.
        raise BridgeError('CARD_ACTION_NOT_BOUND')

    def accept_in_transaction(self, c, event):
        self.validate_storage(c)
        self.check_owner(event.scope)
        delivery = self.records.find(c, 'delivery', action_id=event.action_id)
        if delivery is not None:
            delivery, _ = CardDelivery7(self)._read(c, delivery['id'])
        require(delivery is None or delivery['state'] != 'CLOSED_UNCONFIRMED',
                'CARD_ACTION_CLOSED_WITHOUT_RETRY')
        require(delivery is not None and delivery['state'] == 'SENT' and delivery['action_bound'] == 1
                and delivery['message_id'] == event.message_id, 'CARD_ACTION_NOT_BOUND')
        validate_request_binding(c, self, delivery['id'])
        return super().accept_in_transaction(c, event)

    def toast(self, result):
        if result['code'] == 'CARD_FORM_VALUES_INVALID':
            return '请填写全部三项：联网搜索 false；回答详略 low 或 high；推理强度 low。'
        if result['code'] == 'CARD_ACTION_EXPIRED':
            return '卡片已过期，未修改参数。请重新获取设置卡片。'
        return (f'已保存 V{result["version"]}，用于下一条问题；尚未在 Poe 应用。'
                if result['ok'] else self.attachment_hint(result['code']) or result['code'])

    def callback_card(self, result):
        if result.get('ok') is True and result.get('code') == 'CARD_SETTINGS_SAVED':
            return {'type': 'raw', 'data': render_saved_card(result['version'])}
        if (result.get('ok') is False and result.get('code') == 'CARD_ACTION_EXPIRED'
                and result.get('version') is not None):
            return {'type': 'raw', 'data': render_expired_card(result['version'])}
        return None


class CardDelivery7(CardDeliveryTransactions):
    mode = MODE

    def __init__(self, controller):
        require(type(controller) is CardSettingsController7, 'CARD_GATEWAY_CONTROLLER_REQUIRED')
        self.controller = controller

    @staticmethod
    def render(*args):
        card = render_card(*args)
        card['header']['title']['content'] = '网页参数设置'
        return card

    def validate_send_origin(self, c, row):
        validate_request_binding(c, self.controller, row['id'])

    def _read(self, c, send_id):
        from .card_review_records import read_closure
        row, action = super()._read(c, send_id)
        read_closure(c, self.records, row, action)
        return row, action


class OfficialCardTransport:
    """Use the existing authenticated SDK client; no new client or retries."""
    def __init__(self, client):
        self.client = client

    def __call__(self, envelope):
        return acknowledgement_from_sdk(self.client.im.v1.message.create(build_card_request(envelope)))


class CardCommandRouter:
    def __init__(self, owner_service, controller, delivery):
        self.owner, self.controller, self.delivery = owner_service, controller, delivery

    def handle(self, incoming):
        text = incoming.text.strip() if type(incoming.text) is str else ''
        if incoming.kind != 'text' or not any(text == cmd or text.startswith(cmd + ' ')
                                             for cmd in (COMMAND, card_form.COMMAND)):
            return self.owner.handle(incoming)
        ctl, msg = self.controller, incoming
        ctl.check_owner(msg.scope)
        require(valid_identifier(msg.message_id) and len(msg.text) <= 8000, 'CARD_EVENT_INVALID')
        signature = digest([msg.scope.key(), msg.message_id, msg.text, msg.source_kind, msg.input_error])
        with ctl.transaction() as c:
            ctl.check_owner(msg.scope)
            ctl.paired_owner(c)
            old = c.execute('SELECT * FROM inbound WHERE app_id=? AND message_id=?',
                            (msg.scope.app_id, msg.message_id)).fetchone()
            if old:
                require(old['scope'] == msg.scope.key(), 'MESSAGE_SCOPE_CONFLICT')
                receipt = json.loads(old['receipt'])
                require(type(receipt) is dict and receipt.get('card_request_fingerprint') == signature,
                        'CARD_REQUEST_CONFLICT')
                if receipt.get('ok'):
                    request = ctl.records.find(c, 'request', app_id=msg.scope.app_id, message_id=msg.message_id)
                    require(request is not None and request['fingerprint'] == signature
                            and request['scope'] == msg.scope.key() and request['send_id'] == receipt.get('send_id'),
                            'CARD_REQUEST_CONFLICT')
                return {**receipt, 'duplicate': True}
            c.execute('SAVEPOINT card_request')
            try:
                require(msg.source_kind in (None, 'text') and not msg.input_error, 'CARD_REQUEST_TEXT_REQUIRED')
                parts = text.split(maxsplit=2)
                if parts[0] == card_form.COMMAND:
                    require(len(parts) == 1, 'CARD_REQUEST_FORMAT_REQUIRED')
                    issued = ctl.issue_form_in_transaction(c)
                else:
                    require(len(parts) == 3, 'CARD_REQUEST_FORMAT_REQUIRED')
                    try:
                        value = json.loads(parts[2])
                    except (ValueError, TypeError):
                        raise BridgeError('CARD_PARAMETER_INVALID') from None
                    issued = ctl.issue_in_transaction(c, parts[1], value)
                receipt = self.delivery.prepare_in_transaction(c, issued)
                ctl.records.insert(c, 'request', dict(app_id=msg.scope.app_id, message_id=msg.message_id,
                                   scope=msg.scope.key(), fingerprint=signature, send_id=receipt['send_id']))
                receipt['text'] = '设置卡片已登记；点击卡片后才保存参数。'
            except BridgeError as exc:
                c.execute('ROLLBACK TO card_request')
                receipt = {'ok': False, 'code': exc.code, 'mode': MODE, 'applied_in_poe': False,
                           'text': '卡片未创建：' + exc.code + '。' + ctl.attachment_hint(exc.code)
                                   + '用法：/settings-card 参数 JSON值，或 /settings-form。'}
            finally:
                c.execute('RELEASE card_request')
            receipt['card_request_fingerprint'] = signature
            c.execute('INSERT INTO inbound VALUES(?,?,?,?)', (msg.scope.app_id, msg.message_id,
                      msg.scope.key(), json.dumps(receipt, ensure_ascii=False)))
            if not receipt['ok']:
                ctl.store.emit(c, msg.scope.app_id + ':' + msg.message_id, msg.scope.key(), msg.scope.chat_id, receipt['text'])
            return {**receipt, 'duplicate': False}


class CardGateway:
    """Facade over one gateway; reuses its text admission, ACKs and outbox.

    With enabled=False it reads no card namespace and changes no service.
    The caller owns the existing gateway lifecycle and authenticates callbacks.
    """
    def __init__(self, gateway, *, enabled=False, card_transport=None, authorize=None, clock=time.time,
                 mixed_cards=False):
        require(type(enabled) is bool and type(mixed_cards) is bool and (enabled or not mixed_cards),
                'CARD_GATEWAY_FLAG_INVALID')
        self.gateway, self.enabled = gateway, enabled
        self.controller = self.delivery = None
        if not enabled:
            return
        require(getattr(gateway, '_card_gateway_attached', False) is False, 'CARD_GATEWAY_OWNER_TEXT_REQUIRED')
        attachment_guard = None
        if mixed_cards:
            from .card_gateway_mixed import mixed_card_context
            service, authorize, attachment_guard = mixed_card_context(gateway, authorize)
        else:
            require(gateway.executor == 'browser_text' and getattr(gateway.service, 'parameters_enabled', False) is True,
                    'CARD_GATEWAY_OWNER_TEXT_REQUIRED')
            service = gateway.service
        policy = service.policy
        with closing(gateway.store.connect()) as c:
            row = c.execute('SELECT * FROM principals WHERE scope=?', (policy['scope'],)).fetchone()
            require(row is not None, 'CARD_ACCESS_DENIED')
            owner = Scope(*(row[k] for k in ('app_id', 'tenant_key', 'user_id', 'chat_id')))
        require(gateway.config.app_id == owner.app_id and gateway.config.tenant_key == owner.tenant_key
                and gateway.config.allowed == [{k: getattr(owner, k) for k in ('app_id', 'tenant_key', 'user_id')}],
                'CARD_ACCESS_DENIED')
        if card_transport is None:
            from .feishu import FeishuTransport
            require(isinstance(gateway.transport, FeishuTransport), 'CARD_SEND_TRANSPORT_INVALID')
            card_transport = OfficialCardTransport(gateway.transport.client)
        require(callable(card_transport), 'CARD_SEND_TRANSPORT_INVALID')
        self.controller = CardSettingsController7(gateway.store, owner, policy, authorize=authorize, clock=clock,
                                                attachment_guard=attachment_guard)
        self.delivery = CardDelivery7(self.controller)
        self.card_transport = card_transport
        gateway.service = CardCommandRouter(gateway.service, self.controller, self.delivery)
        gateway._card_gateway_attached = True

    def __getattr__(self, name):
        return getattr(self.gateway, name)

    def on_sdk_card(self, data):
        require(self.enabled, 'CARD_GATEWAY_DISABLED')
        return self.controller.on_sdk_card(data)

    def build_event_handler(self):
        from .feishu import build_event_dispatcher
        return build_event_dispatcher(self.gateway.on_sdk_message,
                                      card_callback=self.on_sdk_card if self.enabled else None)

    def poll_once(self):
        # Always give existing text replies a turn. Never execute Poe here.
        worked = self.gateway.poll_once()
        if not self.enabled:
            return worked
        # Inspect the committed queue without competing for the writer held by
        # attachment admission. The short write deadline belongs to callbacks
        # and send intent; an empty background scan must not stop the gateway.
        with closing(self.controller.store._open('ro')) as c:
            c.execute('BEGIN')
            pending = [row for row in self.controller.records.all(c, 'delivery') if row['state'] == 'PREPARED']
        if not pending:
            return worked
        row = min(pending, key=lambda item: (item['created'], item['id']))
        self.delivery.send_once(row['id'], self.card_transport)
        return True
