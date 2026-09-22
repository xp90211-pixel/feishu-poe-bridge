"""Explicit opt-in CLI. Import/status/init never starts SDK or browser work."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path

from .card_gateway_storage import CardGatewayRecords, initialize_card_storage
from .domain import BridgeError, Catalog, Scope
from .lock import ProcessLock
from .owner_text_entry7 import prepared_text7


def context(root):
    store, policy, allowed, _ = prepared_text7(root)
    with closing(store.connect()) as c:
        principal = c.execute('SELECT * FROM principals WHERE scope=?', (policy['scope'],)).fetchone()
        owner = Scope(*(principal[k] for k in ('app_id', 'tenant_key', 'user_id', 'chat_id')))
    return store, owner, allowed


def initialize(root):
    # Both locks precede opening/validating the chosen business database.
    root = Path(root).resolve()
    with ProcessLock(root / '.local/gateway.lock') as gate, ProcessLock(root / '.local/browser-executor.lock') as executor:
        store, owner, _ = context(root)
        return initialize_card_storage(store, owner, gateway_lock=gate, executor_lock=executor)


def status(root):
    from .owner_text_gateway7 import OwnerTextGatewayStore7
    from .card_settings_preview import require
    # Diagnostics must remain usable after authorization expiry/exhaustion.
    store = OwnerTextGatewayStore7(Path(root) / '.local/state.sqlite3')
    with closing(store._open('ro')) as c:
        c.execute('BEGIN')
        principals = c.execute('SELECT * FROM principals').fetchall()
        require(len(principals) == 1, 'CARD_GATEWAY_OWNER_REQUIRED')
        owner = Scope(*(principals[0][k] for k in ('app_id', 'tenant_key', 'user_id', 'chat_id')))
        records = CardGatewayRecords(store, owner)
        deliveries = records.all(c, 'delivery')
        return {'code': 'CARD_GATEWAY_STORAGE_READY', 'business_schema': 7,
                'actions': records.count(c, 'action'), 'events': records.count(c, 'event'),
                'requests': records.count(c, 'request'),
                'deliveries': dict(Counter(row['state'] for row in deliveries)),
                'automatic_retry': False, 'gateway_started': False,
                'live_card_callback_verified': False, 'sdk_raw_card_frame_supported': False}


def run(root, *, enable_cards=False):
    from .card_settings_preview import require
    # A CLI flag is needed in addition to deliberate storage initialization.
    require(enable_cards is True, 'CARD_GATEWAY_DISABLED')
    from .config import load_config
    from .feishu import FeishuTransport, require_sdk
    from .card_gateway_runtime import CardOwnerTextRuntime
    from .attachment_sdk_session import AttachmentSdkSession
    root = Path(root).resolve()
    store, _, allowed = context(root)
    status(root)  # Fail on missing card storage before constructing a client.
    config = load_config(root)
    require(config.allowed == [allowed] and config.app_id == allowed['app_id']
            and config.tenant_key == allowed['tenant_key'], 'CARD_ACCESS_DENIED')
    catalog = Catalog(json.loads((root / 'config/bots.example.json').read_text(encoding='utf-8')))
    lark = require_sdk()
    from lark_oapi.core.log import logger
    previous = logger.disabled
    logger.disabled = True
    try:
        client = (lark.Client.builder().app_id(config.app_id).app_secret(config.app_secret)
                  .timeout(10).log_level(lark.LogLevel.ERROR).build())
        runtime = CardOwnerTextRuntime(store, catalog, config, FeishuTransport(client), card_callbacks=True)
        def factory(sdk, handler):
            return sdk.ws.Client(config.app_id, config.app_secret, event_handler=handler, log_level=sdk.LogLevel.ERROR)
        with AttachmentSdkSession(runtime, client_factory=factory) as session:
            print('CARD_GATEWAY_READY_UNVERIFIED_LIVE_CALLBACK', flush=True)
            try:
                while not session.wait_closed(.25):
                    pass
            except KeyboardInterrupt:
                pass
        require(runtime.wait_closed(5), 'CARD_GATEWAY_SHUTDOWN_PENDING')
        require(session.status['state'] == runtime.status['state'] == 'CLOSED', 'CARD_GATEWAY_RUNTIME_FAILED')
    finally:
        logger.disabled = previous


def main(argv=None):
    parser = argparse.ArgumentParser(description='Optional owner-text settings cards; explicit schema7 root required.')
    parser.add_argument('mode', choices=('status', 'init', 'run'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--enable-cards', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.mode == 'run':
            run(args.root, enable_cards=args.enable_cards)
        else:
            result = initialize(args.root) if args.mode == 'init' else status(args.root)
            print(json.dumps(result, ensure_ascii=False))
        return 0
    except BridgeError as exc:
        print(json.dumps({'ok': False, 'code': exc.code}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
