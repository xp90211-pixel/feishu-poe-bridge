"""Opt-in first-turn synthetic entry. Never migrates or renews a policy."""
from contextlib import closing
import json
from pathlib import Path

from .attachment_acceptance import AttachmentAcceptanceRepository,load_case,case_profile
from .attachment_formats import PDF, PNG
from .attachment_drafts import AttachmentDrafts
from .attachment_repository import require,object_json,hex_id
from .attachment_store import AttachmentStore7
from .attachment_transfer import canonical
from .domain import BridgeError,Catalog
from .poe_text import load_text_policy
from .poe_test import fingerprint


def prepared(root):
    root=Path(root).resolve()
    case,checksum=load_case(root)
    store=AttachmentStore7(root/'.local/state.sqlite3')
    with closing(store._open('ro')) as c:
        principal=c.execute('SELECT app_id FROM principals WHERE scope=?',(case['scope'],)).fetchone()
        require(principal is not None,'ATTACHMENT_ACCEPTANCE_OWNER_REQUIRED')
        policy,owner=load_text_policy(root,principal[0])
        require(case['scope']==policy['scope'] and case['grant_id']==policy['grant_id']
            and case['policy_sha256']==fingerprint(policy) and case['expires_at']<=policy['expires_at']
            and case['created_at']>=policy['created_at'],'ATTACHMENT_ACCEPTANCE_POLICY_CHANGED')
        grant=c.execute('SELECT * FROM poe_text_grants WHERE id=?',(policy['grant_id'],)).fetchone()
        require(grant is not None and grant['scope']==case['scope'] and grant['policy_hash']==fingerprint(policy)
            and grant['max_messages']==policy['max_messages'] and 0<=grant['used']<=grant['max_messages'],
            'ATTACHMENT_ACCEPTANCE_EXISTING_BUDGET_REQUIRED')
        if grant['used']==grant['max_messages']:
            audit=c.execute("SELECT decision FROM review_audit WHERE object_type='attachment_synthetic_case' AND object_id=?",
                (case['case_id'],)).fetchall()
            require(len(audit)==1,'ATTACHMENT_ACCEPTANCE_EXISTING_BUDGET_REQUIRED')
            record=object_json(audit[0][0],'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
            require(hex_id(record.get('task_id')),'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
            task=c.execute("SELECT state FROM tasks WHERE id=?",(record.get('task_id'),)).fetchone()
            require(record.get('case_sha256')==checksum and task is not None and task[0] in ('QUEUED','RUNNING'),
                'ATTACHMENT_ACCEPTANCE_EXISTING_BUDGET_REQUIRED')
    return store,policy,owner,case,checksum


def acceptance_status(root):
    try:
        _,policy,_,case,checksum=prepared(root)
        return {'ok':True,'code':'ATTACHMENT_ACCEPTANCE_PREPARED','case_id':case['case_id'],
            'case_sha256':checksum,'max_case_questions':1,'expires_at':min(case['expires_at'],policy['expires_at']),
            'gateway_started':False,'poe_send_enabled':False}
    except BridgeError as exc:return {'ok':False,'code':exc.code,'poe_send_enabled':False}


class InitialFrameTransport:
    def __init__(self,first,transport):self.first,self.transport=first,transport
    def read(self,stopped=lambda:False):
        if self.first is not None:
            require(not stopped(),'NATIVE_PREVIEW_IO_STOPPED')
            first=self.first;self.first=None;return first
        return self.transport.read(stopped)
    def write(self,value,stopped=lambda:False):return self.transport.write(value,stopped)


def serve_acceptance_native(root,first,input_fd,output_fd):
    from .attachment_completion_native import serve_completion_preview, serve_pdf_completion, serve_png_completion
    from .attachment_native_preview import CancellablePipeIO,LIMIT
    require(len(canonical(first))<=LIMIT,'NATIVE_PREVIEW_FRAME_TOO_LARGE')
    store,policy,_,case,_=prepared(root)
    profile=case_profile(case)
    require(first.get('v') == ({PDF:11,PNG:12}.get(profile,9)), 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')
    with closing(store._open('ro')) as c:
        row=c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
        health=object_json(row[0],'ATTACHMENT_ACCEPTANCE_GATEWAY_REQUIRED') if row else {}
    repository_type=AttachmentAcceptanceRepository
    if health.get('schema7_owner_mixed') is True:
        from .owner_mixed import MixedAttachmentRepository
        repository_type=MixedAttachmentRepository
    repository=repository_type(store,AttachmentDrafts(store,policy,None,profile=profile))
    with closing(store._open('ro')) as c:repository._context(c)
    transport=InitialFrameTransport(first,CancellablePipeIO(input_fd,output_fd))
    return ({PDF:serve_pdf_completion,PNG:serve_png_completion}.get(profile,serve_completion_preview))(repository,transport)


def run_acceptance(root):
    from .config import load_config
    from .feishu import FeishuTransport,require_sdk
    from .feishu_files import FeishuResourceSource
    from .attachment_runtime import AttachmentPreviewRuntime
    from .attachment_sdk_session import AttachmentSdkSession
    store,_,owner,case,_=prepared(root)
    config=load_config(Path(root))
    require(config.app_id==owner['app_id'] and config.tenant_key==owner['tenant_key']
        and config.allowed==[owner],'ATTACHMENT_ACCEPTANCE_OWNER_REQUIRED')
    catalog=Catalog(json.loads((Path(root)/'config/bots.example.json').read_text(encoding='utf-8')))
    lark=require_sdk()
    from lark_oapi.core.log import logger
    previous=logger.disabled;logger.disabled=True
    try:
        client=(lark.Client.builder().app_id(config.app_id).app_secret(config.app_secret)
            .timeout(10).log_level(lark.LogLevel.ERROR).build())
        runtime=AttachmentPreviewRuntime(store,catalog,config,FeishuTransport(client),
            resource_source=FeishuResourceSource(client,profile=case_profile(case)),acceptance=True)
        def factory(sdk,handler):
            return sdk.ws.Client(config.app_id,config.app_secret,event_handler=handler,log_level=sdk.LogLevel.ERROR)
        with AttachmentSdkSession(runtime,client_factory=factory) as session:
            print('ATTACHMENT_ACCEPTANCE_READY',flush=True)
            try:
                while not session.wait_closed(.25):pass
            except KeyboardInterrupt:pass
        require(runtime.wait_closed(5),'ATTACHMENT_ACCEPTANCE_SHUTDOWN_PENDING')
        require(session.status['state']=='CLOSED' and runtime.status['state']=='CLOSED','ATTACHMENT_ACCEPTANCE_FAILED')
    finally:logger.disabled=previous
