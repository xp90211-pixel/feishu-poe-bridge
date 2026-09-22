"""Explicit schema7 owner-text entry. Existing policy only; no mode auto-fallback."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .domain import BridgeError, Catalog
from .owner_text_gateway7 import (OwnerTextGatewayStore7, RuntimeOwnerTextHost7,
                                  check_text_work, check_text_outbox, existing_text_context)
from .attachment_store import require


def prepared_text7(root):
    store = OwnerTextGatewayStore7(Path(root)/'.local/state.sqlite3')
    with closing(store._open('ro')) as c:
        policy, owner, grant = existing_text_context(store, c)
        check_text_work(c)
        pending = c.execute("SELECT COUNT(*) FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchone()[0]
        replies = check_text_outbox(c, policy['scope'])
        # Restart may finish charged work or drain/review its original replies.
        # Incoming questions still require an unspent slot in OwnerTextService.
        require(grant['used'] < grant['max_messages'] or pending or replies, 'POE_TEXT_MESSAGE_LIMIT_REACHED')
        usage = dict(grant)
    return store, policy, owner, usage


def owner_text_status7(root):
    try:
        _, policy, _, grant = prepared_text7(root)
        return {'ok':True, 'code':'SCHEMA7_TEXT_PREPARED', 'max_messages':grant['max_messages'],
            'used_messages':grant['used'], 'remaining_messages':grant['max_messages']-grant['used'],
            'expires_at':policy['expires_at'], 'gateway_started':False, 'poe_send_enabled':False,
            'poe_attachment_upload_support':False}
    except BridgeError as exc:
        return {'ok':False, 'code':exc.code, 'poe_send_enabled':False}


def owner_text_native_host(root):
    """Select storage version only; schema7's Host independently requires live opt-in health."""
    path = (Path(root)/'.local/state.sqlite3').resolve()
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as c:
            row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            version = row[0] if row else None
            health_row = c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone() if version == '7' else None
    except sqlite3.Error:
        raise BridgeError('POE_TEXT_DATABASE_UNAVAILABLE') from None
    if version == '7':
        try: health = json.loads(health_row[0]) if health_row else {}
        except (ValueError,TypeError): health = {}
        if isinstance(health,dict) and health.get('schema7_owner_mixed') is True:
            from .owner_mixed import MixedTextHost7
            return MixedTextHost7(root)
        return RuntimeOwnerTextHost7(root)
    from .poe_text import OwnerTextHost
    return OwnerTextHost(root)


def run_text7(root):
    from .config import load_config
    from .feishu import FeishuTransport, require_sdk
    from .attachment_runtime import AttachmentPreviewRuntime
    from .attachment_sdk_session import AttachmentSdkSession
    root = Path(root)
    store, _, owner, _ = prepared_text7(root)
    config = load_config(root)
    require(config.app_id == owner['app_id'] and config.allowed == [owner] and config.tenant_key == owner['tenant_key'],
            'SCHEMA7_TEXT_OWNER_CHANGED')
    catalog = Catalog(json.loads((root/'config/bots.example.json').read_text(encoding='utf-8')))
    lark = require_sdk()
    from lark_oapi.core.log import logger
    previous = logger.disabled; logger.disabled = True
    try:
        client = (lark.Client.builder().app_id(config.app_id).app_secret(config.app_secret)
                  .timeout(10).log_level(lark.LogLevel.ERROR).build())
        runtime = AttachmentPreviewRuntime(store, catalog, config, FeishuTransport(client),
            resource_source=None, owner_text=True)
        def factory(sdk, handler):
            return sdk.ws.Client(config.app_id, config.app_secret, event_handler=handler, log_level=sdk.LogLevel.ERROR)
        with AttachmentSdkSession(runtime, client_factory=factory) as session:
            print('SCHEMA7_TEXT_READY', flush=True)
            try:
                while not session.wait_closed(.25): pass
            except KeyboardInterrupt: pass
        require(runtime.wait_closed(5), 'SCHEMA7_TEXT_SHUTDOWN_PENDING')
        require(session.status['state'] == runtime.status['state'] == 'CLOSED', 'SCHEMA7_TEXT_RUNTIME_FAILED')
    finally:
        logger.disabled = previous
