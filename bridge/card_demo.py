"""Run with python -m bridge.card_demo; synthetic temporary storage, no SDK/network."""
from contextlib import closing
import json
from pathlib import Path
import tempfile

from .card_settings_preview import CardPreviewStore, CardSettingsPreview
from .domain import Catalog, Incoming, Scope
from .poe_text import OwnerTextService, authorize_text, load_text_policy
from .service import Service


def demo():
    source = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory(prefix='bridge-card-demo-') as directory:
        root = Path(directory)
        store = CardPreviewStore(root / '.local/state.sqlite3')
        owner = Scope('demo-app', 'demo-tenant', 'demo-owner', 'demo-chat')
        allowed = [dict(app_id=owner.app_id, tenant_key=owner.tenant_key, user_id=owner.user_id)]
        catalog = Catalog(json.loads((source / 'config/bots.example.json').read_text(encoding='utf-8')))
        Service(store, catalog, allowed).handle(Incoming(owner, 'setup', '/settings'))
        (root / '.local/access.json').write_text(json.dumps(allowed), encoding='utf-8')
        authorize_text(root, 2, 1, confirmed=True)
        policy, _ = load_text_policy(root, owner.app_id)
        service = OwnerTextService(store, catalog, allowed, policy, parameters_enabled=True)
        cards = CardSettingsPreview(store, owner, authorize=lambda scope: scope == owner)
        first = service.handle(Incoming(owner, 'question-before', '本地合成问题一'))
        issued = cards.issue('verbosity', 'low')
        cards.bind_confirmed_message(issued['card_action']['action_id'], 'synthetic-card')
        event = {'schema': '2.0', 'header': {'event_type': 'card.action.trigger', 'event_id': 'synthetic-click',
                 'app_id': owner.app_id, 'tenant_key': owner.tenant_key},
                 'event': {'host': 'im_message', 'operator': {'open_id': owner.user_id, 'tenant_key': owner.tenant_key},
                           'context': {'open_chat_id': owner.chat_id, 'open_message_id': 'synthetic-card'},
                           'action': {'tag': 'button', 'value': issued['card_action']}}}
        result, repeated = cards.accept(event), cards.accept(event)
        second = service.handle(Incoming(owner, 'question-after', '本地合成问题二'))
        with closing(store.connect()) as c:
            snapshots = {r['id']: json.loads(r['snapshot']) for r in c.execute('SELECT * FROM tasks')}
            replies = c.execute("SELECT COUNT(*) FROM outbox WHERE content LIKE '本地卡片预览%'").fetchone()[0]
        assert result['ok'] and repeated['duplicate'] and replies == 1
        assert snapshots[first['task_id']]['config_version'] == 1
        assert snapshots[first['task_id']]['settings']['verbosity'] == 'medium'
        assert snapshots[second['task_id']]['config_version'] == 2
        assert snapshots[second['task_id']]['settings']['verbosity'] == 'low'
    return {'code': 'CARD_SETTINGS_LOCAL_DEMO_PASSED', 'mode': 'LOCAL_SYNTHETIC_PREVIEW_ONLY',
            'parameter_version_before': 1, 'parameter_version_after': 2,
            'duplicate_click_reused_receipt': True, 'card_reply_rows': replies,
            'queued_snapshot_unchanged': True, 'next_snapshot_uses_saved_value': True,
            'temporary_storage_removed': not root.exists(), 'network_requests': 0,
            'live_feishu_callback_verified': False, 'live_entry_enabled': False, 'applied_in_poe': False}


if __name__ == '__main__':
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
