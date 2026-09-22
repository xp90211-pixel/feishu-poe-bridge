"""Standard-library-only delivery demo, with synthetic receipts and no network."""
from contextlib import closing
import json
from pathlib import Path
import tempfile

from .card_delivery_preview import CardAcknowledgement, CardDeliveryPreview
from .card_settings_preview import CardPreviewStore, CardSettingsPreview
from .domain import Catalog, Incoming, Scope
from .poe_text import OwnerTextService, authorize_text, load_text_policy
from .service import Service


def demo():
    source = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory(prefix='bridge-card-delivery-demo-') as directory:
        root = Path(directory)
        store = CardPreviewStore(root / '.local/state.sqlite3')
        owner = Scope('demo-app', 'demo-tenant', 'demo-owner', 'demo-chat')
        allowed = [dict(app_id=owner.app_id, tenant_key=owner.tenant_key, user_id=owner.user_id)]
        catalog = Catalog(json.loads((source / 'config/bots.example.json').read_text(encoding='utf-8')))
        Service(store, catalog, allowed).handle(Incoming(owner, 'setup', '/settings'))
        (root / '.local/access.json').write_text(json.dumps(allowed), encoding='utf-8')
        authorize_text(root, 2, 1, confirmed=True)
        policy, _ = load_text_policy(root, owner.app_id)
        OwnerTextService(store, catalog, allowed, policy, parameters_enabled=True)
        controller = CardSettingsPreview(store, owner, authorize=lambda scope: scope == owner)
        delivery = CardDeliveryPreview(controller)
        issued = controller.issue('verbosity', 'low')
        send_id = delivery.prepare(issued)['send_id']
        calls = []

        def synthetic_success(envelope):
            calls.append('synthetic-success')
            assert delivery.status(envelope.send_id)['state'] == 'INTENT_RECORDED'
            return CardAcknowledgement('synthetic-delivered-card', owner.chat_id)

        first = delivery.send_once(send_id, synthetic_success)
        event = {'schema': '2.0', 'header': {'event_type': 'card.action.trigger', 'event_id': 'synthetic-click',
                 'app_id': owner.app_id, 'tenant_key': owner.tenant_key},
                 'event': {'host': 'im_message', 'operator': {'open_id': owner.user_id},
                           'context': {'open_chat_id': owner.chat_id, 'open_message_id': 'synthetic-delivered-card'},
                           'action': {'tag': 'button', 'value': issued['card_action']}}}
        saved = controller.accept(event)
        unknown_id = delivery.prepare(controller.issue('web_search', False))['send_id']

        def synthetic_timeout(envelope):
            calls.append('synthetic-timeout')
            raise TimeoutError('synthetic-only')

        unknown = delivery.send_once(unknown_id, synthetic_timeout)
        reopened = CardDeliveryPreview(CardSettingsPreview(CardPreviewStore(store.path), owner,
                                                           authorize=lambda scope: scope == owner))
        assert reopened.send_once(send_id, synthetic_success) == first
        assert reopened.send_once(unknown_id, synthetic_timeout) == unknown
        assert calls == ['synthetic-success', 'synthetic-timeout']
        with closing(store.connect()) as c:
            task_count = c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
        assert task_count == 0 and saved['ok'] and saved['version'] == 2 and not saved['applied_in_poe']
    return {'code': 'CARD_DELIVERY_LOCAL_DEMO_PASSED', 'mode': 'LOCAL_SYNTHETIC_PREVIEW_ONLY',
            'synthetic_delivery_confirmed': first['delivery_confirmed'],
            'action_bound_after_confirmation': first['action_bound'], 'parameter_version': saved['version'],
            'unknown_receipt_preserved_after_reopen': unknown['state'] == 'UNKNOWN',
            'synthetic_transport_calls': len(calls), 'duplicate_transport_calls': 0,
            'network_requests': 0, 'poe_tasks_created': task_count, 'temporary_storage_removed': not root.exists(),
            'live_card_rendering_verified': False, 'live_feishu_callback_verified': False,
            'live_entry_enabled': False, 'applied_in_poe': False}


if __name__ == '__main__':
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
