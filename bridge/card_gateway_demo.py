"""Standard-library synthetic gateway flow; no client, browser or live data."""
from contextlib import closing
import json
from pathlib import Path
import tempfile

from .attachment_migration import TARGET_CATALOG, catalog_digest, migrate_schema7
from .card_delivery_preview import CardAcknowledgement
from .card_gateway import CardGateway
from .card_gateway_entry import status
from .card_gateway_storage import initialize_card_storage
from .config import FeishuConfig
from .domain import Catalog, Incoming, Scope
from .feishu import Gateway
from .lock import ProcessLock
from .owner_text_gateway7 import OwnerTextGatewayStore7
from .poe_text import OwnerTextService, authorize_text, load_text_policy
from .service import Service
from .store import Store


def demo():
    source = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='bridge-card-gateway-') as directory:
        root = Path(directory)
        store = Store(root / '.local/state.sqlite3')
        owner = Scope('demo-app', 'demo-tenant', 'demo-owner', 'demo-chat')
        allowed = [{k: getattr(owner, k) for k in ('app_id', 'tenant_key', 'user_id')}]
        catalog = Catalog(json.loads((source / 'config/bots.example.json').read_text(encoding='utf-8')))
        Service(store, catalog, allowed).handle(Incoming(owner, 'setup', '/settings'))
        (root / '.local/access.json').write_text(json.dumps(allowed), encoding='utf-8')
        authorize_text(root, 2, 1, confirmed=True)
        policy, _ = load_text_policy(root, owner.app_id)
        OwnerTextService(store, catalog, allowed, policy, parameters_enabled=True)
        with store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT'")
        with ProcessLock(root / '.local/gateway.lock') as gate, \
             ProcessLock(root / '.local/browser-executor.lock') as executor:
            with store.transaction() as c:
                migrate_schema7(c, gateway_lock=gate, executor_lock=executor)
            store = OwnerTextGatewayStore7(store.path)
            initialize_card_storage(store, owner, gateway_lock=gate, executor_lock=executor)
        cards, replies = [], []
        class TextTransport:
            def send(self, item):
                replies.append(item)
                return True, 'SYNTHETIC_OK'
        def card_transport(envelope):
            cards.append(envelope)
            return CardAcknowledgement('synthetic-card', owner.chat_id) if len(cards) == 1 else None
        def gateway():
            return CardGateway(Gateway(store, catalog, FeishuConfig('demo-app', 'synthetic-only', 'demo-tenant', allowed),
                TextTransport(), executor='browser_text', poe_policy=policy, parameters_enabled=True),
                enabled=True, card_transport=card_transport)
        def message(text, mid):
            return {'schema': '2.0', 'header': {'event_type': 'im.message.receive_v1',
                    'app_id': owner.app_id, 'tenant_key': owner.tenant_key}, 'event': {
                    'sender': {'sender_type': 'user', 'tenant_key': owner.tenant_key, 'sender_id': {'open_id': owner.user_id}},
                    'message': {'chat_type': 'p2p', 'chat_id': owner.chat_id, 'message_id': mid,
                                'message_type': 'text', 'content': json.dumps({'text': text})}}}
        first = gateway()
        request = first.accept(message('/settings-card verbosity "low"', 'request-1'))
        assert request['ok'] and not cards
        first.poll_once()
        token = json.loads(cards[0].content)['elements'][1]['actions'][0]['value']
        event = {'schema': '2.0', 'header': {'event_type': 'card.action.trigger', 'event_id': 'click-1',
                 'app_id': owner.app_id, 'tenant_key': owner.tenant_key}, 'event': {
                 'host': 'im_message', 'operator': {'open_id': owner.user_id},
                 'context': {'open_chat_id': owner.chat_id, 'open_message_id': 'synthetic-card'},
                 'action': {'tag': 'button', 'value': token}}}
        saved = first.controller.accept(event)
        assert saved['ok'] and saved['version'] == 2 and not saved['applied_in_poe']
        first.poll_once()
        assert len(replies) == 1 and replies[0]['chat_id'] == owner.chat_id
        unknown = first.accept(message('/settings-card web_search false', 'request-2'))
        first.poll_once()
        restarted = gateway()
        assert restarted.accept(message('/settings-card web_search false', 'request-2'))['duplicate']
        assert restarted.controller.accept(event)['duplicate']
        assert restarted.delivery.send_once(unknown['send_id'], card_transport)['state'] == 'UNKNOWN'
        restarted.poll_once()
        report = status(root)
        with closing(store.connect()) as c:
            assert catalog_digest(c) == TARGET_CATALOG
            assert c.execute('SELECT used FROM poe_text_grants').fetchone()[0] == 0
            assert c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0] == 0
        assert len(cards) == 2 and len(replies) == 1 and report['events'] == 1
    return {'code': 'CARD_GATEWAY_SYNTHETIC_DEMO_PASSED', 'business_schema': 7,
            'confirmed_cards': 1, 'unknown_cards': 1, 'card_transport_calls': 2,
            'parameter_version': 2, 'persisted_callback_receipts': 1, 'original_chat_replies': 1,
            'restart_duplicate_sends': 0, 'poe_tasks_created': 0, 'quota_consumed': 0,
            'network_requests': 0, 'temporary_storage_removed': not root.exists(),
            'live_card_callback_verified': False, 'applied_in_poe': False}


if __name__ == '__main__':
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
