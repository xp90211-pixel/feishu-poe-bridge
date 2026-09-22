"""Explicit schema7 attachment-preview Gateway factory, no live registration.

Construction requires both project locks and existing owner authorization. The
caller supplies transport/resource adapters; this module opens no connection.
Byte-transfer preview and original command replies are supported; ordinary Poe
text submission is disabled because this mode has no compatible text executor.
"""
import json
from pathlib import Path
import time

from .attachment_commands import AttachmentCommandRouter
from .attachment_repository import AttachmentJobRepository, EXECUTOR, MODE, require
from .attachment_startup import AttachmentStartupRecovery
from .config import FeishuConfig
from .domain import BridgeError
from .feishu import Gateway
from .lock import ProcessLock
from .poe_parameters import load_saved
from .poe_test import BOT, fingerprint
from .poe_text import OwnerTextService, load_text_policy

HELP = ('附件传输预览：仅接收本人附件草稿和预览命令，尚不上传到Poe。'
        '普通文字问答在此模式下不执行。/files help 草稿操作；/files 查看；'
        '/status 任务；/settings 预览配置；/params 参数；/new 新附件话题。')


class PreviewOwnerService(OwnerTextService):
    def _act(self, c, msg, p):
        text = msg.text.replace('\r\n','\n').replace('\r','\n').strip()
        if msg.kind == 'text':
            if msg.source_kind == 'post' and text.startswith('/'):
                raise BridgeError('POE_TEXT_FORMATTED_COMMAND_UNAVAILABLE')
            if text in ('/help', '/poe', '设置'): return {'ok':True, 'text':HELP}
            if not text.startswith('/'):
                raise BridgeError('ATTACHMENT_PREVIEW_TEXT_DISABLED')
        result = super()._act(c, msg, p)
        if msg.kind == 'text' and result.get('ok'):
            if text == '/settings':
                value = json.loads(result['text'])
                value.update(mode=MODE, owner_text_enabled=False, poe_send_enabled=False, attachment_transfer_preview=True)
                result = {**result, 'text':json.dumps(value, ensure_ascii=False)}
            elif text == '/new':
                result = {**result, 'text':'已开始新附件话题；已排队任务保留原话题。Poe上传尚未启用。'}
            elif text in ('/bots', '/bot '+BOT):
                result = {**result, 'text':f'附件传输预览仅使用{BOT}的本地记录，Poe上传尚未启用。'}
        return result


class AttachmentPreviewGateway(Gateway):
    def __init__(self, store, catalog, config, transport, *, resource_source,
                 gateway_lock=None, executor_lock=None, file_profile='txt_v1'):
        startup = AttachmentStartupRecovery(store)
        self.retirement = startup.retire(gateway_lock=gateway_lock, executor_lock=executor_lock)
        self._preview_root = Path(store.path).resolve().parent.parent
        self._gateway_lock = gateway_lock
        require(type(config) is FeishuConfig and resource_source is not None,
                'ATTACHMENT_PREVIEW_CONFIGURATION_INVALID')
        policy, owner = load_text_policy(self._preview_root, config.app_id)
        require(policy['v'] == 1, 'POE_MULTI_TEXT_PLAIN_GATEWAY_REQUIRED')
        require(config.allowed == [owner] and config.tenant_key == owner['tenant_key'],
                'ATTACHMENT_PREVIEW_OWNER_CHANGED')
        # Do not let inherited owner initialization create new authorization or
        # an implicit topic when the existing migration state is incomplete.
        with store.transaction() as c:
            startup.lifecycle._locks(gateway_lock, executor_lock)
            grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (policy['grant_id'],)).fetchone()
            require(grant is not None and grant['scope'] == policy['scope'] and grant['policy_hash'] == fingerprint(policy)
                    and grant['max_messages'] == policy['max_messages'] and 0 <= grant['used'] <= grant['max_messages'],
                    'ATTACHMENT_PREVIEW_EXISTING_GRANT_REQUIRED')
            current = c.execute('SELECT s.scope FROM poe_text_current k JOIN poe_text_sessions s ON s.id=k.session_id '
                                'WHERE k.scope=?', (policy['scope'],)).fetchone()
            require(current is not None and current['scope'] == policy['scope'], 'ATTACHMENT_PREVIEW_EXISTING_TOPIC_REQUIRED')
            load_saved(c, policy['scope'])
            require(c.execute("SELECT 1 FROM tasks t LEFT JOIN attachment_upload_jobs j ON j.task_id=t.id "
                "WHERE t.state IN ('QUEUED','RUNNING','NEEDS_REVIEW') AND j.task_id IS NULL").fetchone() is None,
                'ATTACHMENT_PREVIEW_OTHER_WORK_PENDING')
        super().__init__(store, catalog, config, transport, executor='browser_text', poe_policy=policy,
                         parameters_enabled=True, attachment_drafts=True, resource_source=resource_source,
                         file_profile=file_profile)
        owner_service = PreviewOwnerService(store, catalog, config.allowed, policy,
            parameters_enabled=True, attachment_drafts=self.attachment_drafts)
        self.repository = AttachmentJobRepository(store, self.attachment_drafts)
        self.service = AttachmentCommandRouter(self.repository, owner_service)
        self._preview_identity = {'run_id':self._health['run_id'], 'app_id':config.app_id, 'poe_policy_hash':fingerprint(policy)}
        startup.lifecycle._locks(gateway_lock, executor_lock)
        # Retire the previous healthy heartbeat before the object is returned.
        # A new factory is not running until its own worker explicitly says so.
        self.save_health()

    def extra_health(self):return {}

    def save_health(self):
        require(type(self._gateway_lock) is ProcessLock and self._gateway_lock.file is not None
                and not self._gateway_lock.file.closed
                and self._gateway_lock.path.resolve() == self._preview_root/'.local/gateway.lock',
                'ATTACHMENT_PREVIEW_GATEWAY_LOCK_REQUIRED')
        with self._health_lock:
            value = {**self._health, **self._preview_identity, 'heartbeat':time.time(), 'mode':MODE, 'executor':EXECUTOR,
                     'text_post_support':False, 'owner_text_enabled':False, 'poe_send_enabled':False,
                     'attachment_drafts_local_only':True, 'attachment_transfer_preview':True,
                     'poe_attachment_upload_support':False, 'parameter_support':True, **self.extra_health()}
        self.store.set_health(value)
