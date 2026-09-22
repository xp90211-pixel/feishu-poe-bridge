"""Explicit one-case synthetic Gateway; construction opens no network."""
import json
from pathlib import Path

from .attachment_acceptance import AttachmentAcceptanceRepository,load_case,case_profile
from .attachment_commands import AttachmentCommandRouter
from .attachment_gateway import AttachmentPreviewGateway,PreviewOwnerService
from .attachment_repository import require,submission_savepoint
from .poe_test import BOT
from .attachment_formats import TXT, PDF

HELP=('合成附件验收：仅执行本机预登记的一组TXT和问题，最多一题。先/new，再/files new；'
    '回复该草稿消息发送测试文件，用/files question 保存问题，/files review 查看后按提示确认、提交。'
    '在Chrome空白Nano页执行当前批次。普通文字问答在此验收模式暂停。')


class AcceptanceOwnerService(PreviewOwnerService):
    def _act(self,c,msg,p):
        # The surrounding Service persists a fixed error receipt. Roll back any
        # draft edits first if sealing and exact-case approval do not both pass.
        with submission_savepoint(c):
            text=msg.text.strip() if msg.kind=='text' else ''
            if text in ('/help','/poe','设置'):
                require(msg.source_kind in (None,'text'),'POE_TEXT_FORMATTED_COMMAND_UNAVAILABLE')
                help_text=HELP.replace('一组TXT','单份PDF' if self.repository.drafts.profile==PDF else '单张PNG') if self.repository.drafts.profile!=TXT else HELP
                return {'ok':True,'text':help_text}
            if text=='/files new':
                self.repository._context(c)
                session=c.execute('SELECT s.* FROM poe_text_current k JOIN poe_text_sessions s ON s.id=k.session_id WHERE k.scope=?',
                    (self.policy['scope'],)).fetchone()
                require(session is not None and session['chat_url'] is None and json.loads(session['history'])==[],
                    'ATTACHMENT_FIRST_TURN_REQUIRED')
                require(self.repository._case_record(c) is None,'ATTACHMENT_ACCEPTANCE_CASE_CONSUMED')
            result=super()._act(c,msg,p)
            if msg.kind!='text' or not result.get('ok'):return result
            if text.startswith('/files confirm '):
                grant=self.repository.approve_in_transaction(c,result['draft_id'],result['manifest_sha256'],confirmed=True)
                return {**result,'upload_grant_id':grant,'text':'合成文件、问题和参数已核对封存。提交这一批请发送：/files send '+grant+
                    '。入队会使用原授权的一次额度，随后在Chrome扩展执行；未知结果不会重试。'}
            if text=='/new':return {**result,'text':'已开始新的附件话题。请用/files new 创建本机预登记的合成批次。'}
            if text in ('/bots','/bot '+BOT):return {**result,'text':'本次合成附件验收仅使用'+BOT+'。'}
            if text=='/settings':
                value=json.loads(result['text'])
                value.update(attachment_acceptance_enabled=True,case_id=self.repository.case['case_id'],
                    poe_send_enabled=True,owner_text_enabled=False,max_case_questions=1,
                    attachment_file_profile=self.repository.drafts.profile)
                return {**result,'text':json.dumps(value,ensure_ascii=False)}
            return result


class AttachmentAcceptanceGateway(AttachmentPreviewGateway):
    def __init__(self,store,catalog,config,transport,**kwargs):
        self._case_root=Path(store.path).resolve().parent.parent
        self._case,self._case_sha256=load_case(self._case_root)
        super().__init__(store,catalog,config,transport,file_profile=case_profile(self._case),**kwargs)
        self.repository=AttachmentAcceptanceRepository(store,self.attachment_drafts)
        owner=AcceptanceOwnerService(store,catalog,config.allowed,self.service.owner.policy,
            parameters_enabled=True,attachment_drafts=self.attachment_drafts)
        owner.repository=self.repository
        self.service=AttachmentCommandRouter(self.repository,owner)

    def extra_health(self):
        running=self._health.get('gateway')=='running' and self._health.get('worker')=='running'
        if running:
            _,checksum=load_case(self._case_root)
            require(checksum==self._case_sha256,'ATTACHMENT_ACCEPTANCE_CASE_CHANGED')
        # Stopping must still withdraw health even after case expiry or change.
        return {'attachment_acceptance_case':self._case_sha256,'attachment_acceptance_enabled':running,
            'poe_send_enabled':running,'poe_attachment_upload_support':running,'owner_text_enabled':False}
