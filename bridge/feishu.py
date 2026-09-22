"""Official SDK transport: authenticated WebSocket events -> mock -> outbox.

Importing this module never opens a connection. Network entry is run() only.
normalize() validates event shape/scope; authentication belongs to the SDK's
outbound WebSocket connection. No HTTP endpoint accepts unverified payloads.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from importlib.metadata import version, PackageNotFoundError
import json
import logging
from pathlib import Path
import threading
import time
import uuid

from .config import load_config, valid_identifier, SDK_VERSION
from .domain import Scope, Incoming, BridgeError, Catalog
from .store import Store
from .service import Service, work_once
from .lock import ProcessLock
from . import __version__
from .feishu_post import parse_text_post

LOG = logging.getLogger('bridge')


def normalize(payload: dict, expected_app_id: str, expected_tenant: str | None = None,
              *, allow_text_posts=False, allow_file_drafts=False, file_profile='txt_v1') -> Incoming | None:
    if not isinstance(payload, dict):
        return None
    header, event = payload.get('header'), payload.get('event')
    if not isinstance(header, dict) or not isinstance(event, dict):
        return None
    if header.get('event_type') != 'im.message.receive_v1' or header.get('app_id') != expected_app_id:
        return None
    sender, message = event.get('sender'), event.get('message')
    if not isinstance(sender, dict) or not isinstance(message, dict):
        return None
    if sender.get('sender_type') != 'user' or message.get('chat_type') != 'p2p':
        return None
    tenant, sender_id = header.get('tenant_key'), sender.get('sender_id')
    if (not valid_identifier(tenant) or sender.get('tenant_key') != tenant
            or (expected_tenant is not None and tenant != expected_tenant)
            or not isinstance(sender_id, dict)):
        return None
    user_id = sender_id.get('open_id')
    if not all(valid_identifier(value) for value in (user_id, message.get('chat_id'), message.get('message_id'))):
        return None
    kind, text = message.get('message_type'), ''
    if not isinstance(kind, str) or not 0 < len(kind) <= 64:
        return None
    if kind == 'text':
        raw = message.get('content')
        if not isinstance(raw, str) or len(raw) > 64000:
            return None
        try:
            content = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(content, dict) or not isinstance(content.get('text'), str):
            return None
        text = content['text']
    source_kind, input_error = kind, None
    file_reference, reply_to = None, None
    if allow_file_drafts is True:
        parent = message.get('parent_id')
        if valid_identifier(parent):
            reply_to = parent
        if kind == 'file':
            from .feishu_files import parse_file_reference
            try:
                file_reference = parse_file_reference(message.get('content'), profile=file_profile)
            except BridgeError as exc:
                input_error = exc.code
    if kind == 'post' and allow_text_posts is True:
        try:
            text = parse_text_post(message.get('content'))
            kind = 'text'
        except BridgeError as exc:
            input_error = exc.code
    ids = {}
    for key in ('thread_id', 'root_id', 'parent_id'):
        value = message.get(key)
        if value not in (None, '') and not valid_identifier(value):
            return None
        ids[key] = value or None
    return Incoming(Scope(expected_app_id, tenant, user_id, message['chat_id']), message['message_id'],
                    text, kind, source_kind, input_error, file_reference, reply_to, **ids)


def require_sdk():
    try:
        installed = version('lark-oapi')
    except PackageNotFoundError:
        raise BridgeError('FEISHU_SDK_MISSING') from None
    if installed != SDK_VERSION:
        raise BridgeError('FEISHU_SDK_VERSION_MISMATCH')
    import lark_oapi as lark
    return lark


def build_event_dispatcher(message_callback, *, card_callback=None):
    """One official SDK dispatcher; cards are opt-in, no connection is opened."""
    if not callable(message_callback) or card_callback is not None and not callable(card_callback):
        raise BridgeError('FEISHU_CALLBACK_INVALID')
    lark = require_sdk()
    builder = lark.EventDispatcherHandler.builder('', '').register_p2_im_message_receive_v1(message_callback)
    if card_callback is not None:
        builder = builder.register_p2_card_action_trigger(card_callback)
    return builder.build()


def build_request(item: dict):
    from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody
    body = (CreateMessageRequestBody.builder().receive_id(item['chat_id']).msg_type('text')
            .content(json.dumps({'text': item['content']}, ensure_ascii=False)).uuid(item['id']).build())
    return CreateMessageRequest.builder().receive_id_type('chat_id').request_body(body).build()


class FeishuTransport:
    def __init__(self, client):
        self.client = client

    def send(self, item: dict) -> tuple[bool, str]:
        response = self.client.im.v1.message.create(build_request(item))
        code = response.code
        if type(code) is not int:
            return False, 'INVALID_FEISHU_RESPONSE'
        return response.success() is True and code == 0, 'FEISHU_' + str(code)[:12]


class Gateway:
    """Injectable transport permits SDK-builder and fault tests without a network."""
    def __init__(self, store: Store, catalog: Catalog, config, transport, executor='local_mock', poe_policy=None,
                 *, parameters_enabled=False, attachment_drafts=False, resource_source=None, file_profile='txt_v1'):
        if executor not in ('local_mock', 'browser_mock', 'browser_poe', 'browser_text'):
            raise BridgeError('EXECUTOR_NOT_IMPLEMENTED')
        if type(parameters_enabled) is not bool or parameters_enabled and executor != 'browser_text':
            raise BridgeError('PARAMETERS_REQUIRE_OWNER_TEXT')
        if (type(attachment_drafts) is not bool or attachment_drafts and
                (executor != 'browser_text' or not parameters_enabled)):
            raise BridgeError('FILE_DRAFTS_REQUIRE_OWNER_PARAMETERS')
        if not attachment_drafts:
            with closing(store.connect()) as c:
                if c.execute("SELECT 1 FROM attachment_drafts WHERE state IN ('OPEN','BLOCKED','SEALED') AND expires_at>?",
                             (time.time(),)).fetchone():
                    raise BridgeError('FILE_DRAFTS_PENDING_USE_FLAG')
        self.store, self.config, self.transport = store, config, transport
        self.executor = executor
        self.attachment_drafts = None
        self.service = Service(store, catalog, config.allowed)
        if executor == 'browser_poe':
            from .poe_test import PoeTestService
            if poe_policy is None:
                raise BridgeError('POE_TEST_POLICY_REQUIRED')
            self.service = PoeTestService(store, catalog, config.allowed, poe_policy)
        if executor == 'browser_text':
            from .poe_text import OwnerTextService
            if poe_policy is None:
                raise BridgeError('POE_TEXT_POLICY_REQUIRED')
            if attachment_drafts:
                from .attachment_drafts import AttachmentDrafts
                from .feishu_files import FeishuResourceSource
                if resource_source is None:
                    if not isinstance(transport, FeishuTransport):
                        raise BridgeError('FILE_RESOURCE_SOURCE_REQUIRED')
                    resource_source = FeishuResourceSource(transport.client, profile=file_profile)
                self.attachment_drafts = AttachmentDrafts(store, poe_policy, resource_source, profile=file_profile)
            self.service = OwnerTextService(store,catalog,config.allowed,poe_policy,parameters_enabled=parameters_enabled,
                                            attachment_drafts=self.attachment_drafts)
        self._health_lock = threading.Lock()
        self._health = {'gateway': 'starting', 'worker': 'idle', 'connection': 'not-yet-observed',
                        'accepted_events': 0, 'rejected_events': 0, 'delivery_unknown': 0,
                        'executor': executor, 'run_id': uuid.uuid4().hex, 'app_id': config.app_id,
                        'gateway_version': __version__, 'text_post_support': executor == 'browser_text',
                        'parameter_support': parameters_enabled,
                        'attachment_drafts_local_only': attachment_drafts,
                        'poe_attachment_upload_support': False}
        if executor in ('browser_poe','browser_text'):
            from .poe_test import fingerprint
            self._health['poe_policy_hash'] = fingerprint(poe_policy)

    def update_health(self, **values):
        with self._health_lock:
            self._health.update(values)

    def count(self, key):
        with self._health_lock:
            self._health[key] += 1

    def save_health(self):
        with self._health_lock:
            value = {**self._health, 'heartbeat': time.time(),
                     'mode': {'browser_poe':'POE_TEXT_TEST_ONLY','browser_text':'POE_OWNER_TEXT'}.get(self.executor,'MOCK_ONLY')}
        self.store.set_health(value)

    def accept(self, payload):
        incoming = normalize(payload, self.config.app_id, self.config.tenant_key,
                             allow_text_posts=self.executor == 'browser_text',
                             allow_file_drafts=self.attachment_drafts is not None,
                             file_profile=self.attachment_drafts.profile if self.attachment_drafts else 'txt_v1')
        if incoming is None:
            self.count('rejected_events')
            return None
        try:
            result = self.service.handle(incoming)
        except BridgeError:
            self.count('rejected_events')
            LOG.warning('EVENT_REJECTED')
            return None
        self.count('accepted_events')
        self.update_health(connection='authenticated-event-received')
        return result

    def on_sdk_message(self, data):
        import lark_oapi as lark
        try:
            self.accept(json.loads(lark.JSON.marshal(data)))
        except Exception:
            # A failed acknowledgement permits redelivery after storage failure.
            LOG.error('BRIDGE_EVENT_FAILURE')
            raise RuntimeError('BRIDGE_EVENT_FAILURE') from None

    def poll_once(self) -> bool:
        worked = work_once(self.store) if self.executor == 'local_mock' else False
        item = self.store.claim_delivery()
        if item is None:
            return worked
        try:
            ok, code = self.transport.send(item)
        except Exception:
            ok, code = False, 'TRANSPORT_ERROR'
        self.store.delivered(item['id'], ok, code)
        if not ok:
            self.count('delivery_unknown')
            LOG.error('DELIVERY_UNKNOWN_REVIEW_REQUIRED')
        return True


def run(root: Path, executor='local_mock', *, attachment_drafts=False):
    if executor not in ('local_mock', 'browser_mock', 'browser_poe', 'browser_text'):
        raise BridgeError('EXECUTOR_NOT_IMPLEMENTED')
    if attachment_drafts and executor != 'browser_text':
        raise BridgeError('FILE_DRAFTS_REQUIRE_OWNER_PARAMETERS')
    config = load_config(root)
    poe_policy = None
    if executor == 'browser_poe':
        from .poe_test import load_policy
        poe_policy, _ = load_policy(root, config.app_id)
    if executor == 'browser_text':
        from .poe_text import load_text_policy
        poe_policy, _ = load_text_policy(root,config.app_id)
    lark = require_sdk()
    from lark_oapi.core.log import logger as sdk_logger
    from lark_oapi.ws import client as ws_runtime
    asyncio.set_event_loop(ws_runtime.loop)

    # ERROR-level SDK logs can contain connection URLs or raw exception values.
    # Keep only our own fixed-code diagnostics in this live process.
    previous_disabled = sdk_logger.disabled
    sdk_logger.disabled = True
    stop, failed = threading.Event(), threading.Event()
    try:
        with ProcessLock(root / '.local/gateway.lock'):
            store = Store(root / '.local/state.sqlite3')
            try:
                catalog = Catalog(json.loads((root / 'config/bots.example.json').read_text(encoding='utf-8')))
                catalog.default()
            except (OSError, ValueError, TypeError, KeyError):
                raise BridgeError('CATALOG_FILE_INVALID') from None
            store.recover_execution()
            store.recover_delivery()
            client = (lark.Client.builder().app_id(config.app_id).app_secret(config.app_secret)
                      .timeout(10).log_level(lark.LogLevel.ERROR).build())
            gateway = Gateway(store, catalog, config, FeishuTransport(client), executor=executor,
                              poe_policy=poe_policy, parameters_enabled=executor == 'browser_text',
                              attachment_drafts=attachment_drafts)
            if gateway.attachment_drafts is not None:
                gateway.attachment_drafts.recover()
            handler = lark.EventDispatcherHandler.builder('', '').register_p2_im_message_receive_v1(gateway.on_sdk_message).build()
            ws = lark.ws.Client(config.app_id, config.app_secret, event_handler=handler, log_level=lark.LogLevel.ERROR)
            ws.on_reconnecting = lambda: gateway.update_health(connection='reconnecting')
            ws.on_reconnected = lambda: gateway.update_health(connection='reconnected')

            def worker():
                last_heartbeat = 0
                while not stop.wait(0.25):
                    try:
                        gateway.poll_once()
                        if time.monotonic() - last_heartbeat >= 5:
                            gateway.save_health()
                            last_heartbeat = time.monotonic()
                    except Exception:
                        gateway.update_health(worker='failed')
                        LOG.error('GATEWAY_WORKER_FAILED')
                        failed.set()
                        stop.set()

            def file_worker():
                # Resource download never blocks the heartbeat or reply worker.
                while not stop.wait(0.5):
                    try:
                        gateway.attachment_drafts.poll_once(cancelled=stop.is_set)
                    except Exception:
                        gateway.update_health(worker='failed')
                        LOG.error('FILE_DRAFT_WORKER_FAILED')
                        failed.set()
                        stop.set()

            async def supervise():
                while not stop.is_set():
                    await asyncio.sleep(0.25)
                if failed.is_set():
                    # v1.7.3 has no public stop(). Stop its inspected event loop
                    # so a dead worker cannot leave a gateway accepting forever.
                    ws_runtime.loop.stop()

            gateway.update_health(gateway='running', worker='running')
            gateway.save_health()
            thread = threading.Thread(target=worker, name='bridge-worker', daemon=True)
            thread.start()
            attachment_thread = None
            if gateway.attachment_drafts is not None:
                attachment_thread = threading.Thread(target=file_worker, name='attachment-worker', daemon=True)
                attachment_thread.start()
            supervisor = ws_runtime.loop.create_task(supervise())
            try:
                ws.start()
            except KeyboardInterrupt:
                pass
            except Exception:
                raise BridgeError('GATEWAY_WORKER_FAILED' if failed.is_set() else 'FEISHU_CONNECTION_FAILED') from None
            finally:
                stop.set()
                thread.join(timeout=25)
                if attachment_thread is not None:
                    attachment_thread.join(timeout=45)
                supervisor.cancel()
                # Cleanup is tied to the pinned SDK and covered offline.
                try:
                    async def drain():
                        pending = asyncio.all_tasks() - {asyncio.current_task()}
                        for task in pending:
                            task.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                    ws_runtime.loop.run_until_complete(drain())
                    ws_runtime.loop.run_until_complete(asyncio.wait_for(ws._disconnect(), timeout=5))
                except Exception:
                    LOG.error('FEISHU_SHUTDOWN_INCOMPLETE')
                gateway.update_health(gateway='stopped', worker='failed' if failed.is_set() else 'stopped')
                try:
                    gateway.save_health()
                except Exception:
                    LOG.error('HEALTH_WRITE_FAILED')
                if thread.is_alive() or attachment_thread is not None and attachment_thread.is_alive():
                    raise BridgeError('WORKER_SHUTDOWN_INCOMPLETE')
    finally:
        sdk_logger.disabled = previous_disabled
