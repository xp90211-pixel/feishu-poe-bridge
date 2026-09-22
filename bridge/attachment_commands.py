"""Inactive attachment command router; no Gateway/CLI registration or upload.

Special commands share one caller-owned transaction with their existing
services. Ordinary text and file events retain the supplied owner service.
"""
import json
import re

from .attachment_lifecycle import AttachmentLifecycle, FORMAT as CANCEL_FORMAT
from .attachment_notices import RUNNING_PHASES
from .attachment_repository import object_json, require, submission_savepoint
from .attachment_store import AttachmentStore7
from .attachment_submission import AttachmentSubmissionService, FORMAT as SUBMIT_FORMAT, PUBLIC_CODES
from .attachment_transfer import canonical, sha256
from .domain import BridgeError, Incoming, Scope
from .poe_text import OwnerTextService, load_text_policy

FORMAT = 'attachment_command_router_v1'
STATES = frozenset({'QUEUED','RUNNING','SUCCEEDED','NEEDS_REVIEW','CANCELLED','CLOSED_UNCONFIRMED'})
PHASES = STATES | RUNNING_PHASES
SAFE_CODES = PUBLIC_CODES | {'ATTACHMENT_TASK_NOT_CANCELLABLE','ATTACHMENT_ACTIVE_TASK_USE_CANCEL_OR_REVIEW',
    'ATTACHMENT_COMMAND_SYNTAX','ATTACHMENT_COMMAND_PLAIN_TEXT_REQUIRED','ATTACHMENT_TASK_NOT_FOUND',
    'ATTACHMENT_COMMAND_REJECTED'}


class AttachmentCommandRouter:
    def __init__(self, repository, owner_service):
        self.store, self.repo = repository.store, repository
        require(isinstance(self.store,AttachmentStore7) and isinstance(owner_service,OwnerTextService)
                and owner_service.store is self.store and owner_service.attachment_drafts is repository.drafts,
                'ATTACHMENT_ROUTER_CONFIGURATION_INVALID')
        self.owner = owner_service
        self.submission = AttachmentSubmissionService(repository)
        self.lifecycle = AttachmentLifecycle(self.store)

    def _owner(self, c, msg):
        require(type(msg) is Incoming and type(msg.scope) is Scope and type(msg.text) is str
                and len(msg.text) <= 8000 and type(msg.message_id) is str
                and re.fullmatch('[A-Za-z0-9_-]{1,256}',msg.message_id), 'ATTACHMENT_ROUTER_MESSAGE_INVALID')
        policy, allowed = load_text_policy(self.repo.root,msg.scope.app_id,allow_expired=True)
        principal = c.execute('SELECT * FROM principals WHERE scope=?',(msg.scope.key(),)).fetchone()
        require(msg.scope.key() == policy['scope'] == self.owner.policy['scope'] and principal is not None
                and principal['chat_id'] == msg.scope.chat_id
                and all(principal[k] == getattr(msg.scope,k) == allowed[k] for k in ('app_id','tenant_key','user_id')),
                'ATTACHMENT_ROUTER_OWNER_REQUIRED')
        return principal

    @staticmethod
    def _special(msg):
        if msg.kind != 'text': return False
        text = msg.text.strip()
        return text in ('/files','/files clear','/status') or text.startswith(('/files send','/files task','/cancel'))

    @staticmethod
    def _request_hash(msg):
        require(msg.kind == 'text' and msg.file_reference is None, 'ATTACHMENT_COMMAND_PLAIN_TEXT_REQUIRED')
        return sha256(canonical({'scope':msg.scope.key(),'message_id':msg.message_id,'text':msg.text,
                                'source_kind':msg.source_kind,'input_error':msg.input_error,'reply_to':msg.reply_to}))

    @staticmethod
    def _outbox_id(msg): return sha256((msg.scope.app_id+':'+msg.message_id).encode())[:40]

    def _check_notice(self, c, msg, text):
        row = c.execute('SELECT * FROM outbox WHERE id=?',(self._outbox_id(msg),)).fetchone()
        require(row is not None and row['scope'] == msg.scope.key() and row['chat_id'] == msg.scope.chat_id
                and row['content'] == text,'ATTACHMENT_ROUTER_RECEIPT_CHANGED')

    def _duplicate(self, c, old, msg, request_hash):
        saved = object_json(old['receipt'],'ATTACHMENT_ROUTER_RECEIPT_CHANGED')
        require(old['scope'] == msg.scope.key() and set(saved) == {'format','request_sha256','public','public_sha256'}
                and saved['format'] == FORMAT and saved['request_sha256'] == request_hash,
                'ATTACHMENT_ROUTER_RECEIPT_CHANGED')
        public = saved['public']
        require(type(public) is dict and type(public.get('ok')) is bool and type(public.get('text')) is str
                and public.get('preview') is True and sha256(canonical(public)) == saved['public_sha256']
                and set(public) == ({'ok','text','preview'} if public['ok'] else {'ok','text','preview','code'}),
                'ATTACHMENT_ROUTER_RECEIPT_CHANGED')
        if not public['ok']:
            require(public['code'] in SAFE_CODES and public['text'] == self._error_text(public['code']),
                    'ATTACHMENT_ROUTER_RECEIPT_CHANGED')
        self._check_notice(c,msg,public['text'])
        return {**public,'duplicate':True}

    @staticmethod
    def _error_text(code): return '[附件桥接预览] 未执行：'+code+'。任务不会自动重试，已消费次数不恢复。'

    def _save(self, c, msg, request_hash, public):
        require(c.execute('SELECT 1 FROM outbox WHERE id=?',(self._outbox_id(msg),)).fetchone() is None,
                'ATTACHMENT_ROUTER_SOURCE_CONFLICT')
        public = {**public,'preview':True}
        saved = {'format':FORMAT,'request_sha256':request_hash,'public':public,'public_sha256':sha256(canonical(public))}
        c.execute('INSERT INTO inbound VALUES(?,?,?,?)',(msg.scope.app_id,msg.message_id,msg.scope.key(),json.dumps(saved,ensure_ascii=False)))
        self.store.emit(c,msg.scope.app_id+':'+msg.message_id,msg.scope.key(),msg.scope.chat_id,public['text'])
        self._check_notice(c,msg,public['text'])
        return {**public,'duplicate':False}

    def _status(self, c, msg, task_id=None):
        rows = c.execute('SELECT t.id,t.state,j.phase FROM tasks t LEFT JOIN attachment_upload_jobs j ON j.task_id=t.id '
            'WHERE t.scope=?'+(' AND t.id=?' if task_id else '')+' ORDER BY t.created DESC,t.id LIMIT 10',
            (msg.scope.key(),task_id) if task_id else (msg.scope.key(),)).fetchall()
        if task_id: require(len(rows) == 1 and rows[0]['phase'] is not None,'ATTACHMENT_TASK_NOT_FOUND')
        require(all(row['state'] in STATES and (row['phase'] is None or row['phase'] in PHASES) for row in rows),
                'ATTACHMENT_COMMAND_REJECTED')
        text = '\n'.join(row['id']+' '+row['state']+(' / '+row['phase'] if row['phase'] else '') for row in rows)
        return {'ok':True,'text':text or '暂无任务。'}

    def _files(self, c, msg):
        result = self.repo.drafts.command(c,msg)
        draft = self.repo.drafts.active(c)
        if draft is not None:
            value = json.loads(result['text'])
            grant = c.execute('SELECT consumed_task_id FROM attachment_upload_grants WHERE draft_id=?',(draft['id'],)).fetchone()
            charged = int(grant is not None and grant['consumed_task_id'] is not None)
            value.update(poe_questions_charged=charged,preview=True)
            if charged:
                row = c.execute('SELECT t.state,j.phase FROM tasks t JOIN attachment_upload_jobs j ON j.task_id=t.id WHERE t.id=?',
                                (grant['consumed_task_id'],)).fetchone()
                require(row is not None and row['state'] in STATES and row['phase'] in PHASES,'ATTACHMENT_COMMAND_REJECTED')
                value['task'] = {'id':grant['consumed_task_id'],'state':row['state'],'phase':row['phase']}
            result = {'ok':True,'text':json.dumps(value,ensure_ascii=False)}
        return result

    def handle(self, msg):
        with self.store.transaction() as c:
            self._owner(c,msg)
            old = c.execute('SELECT * FROM inbound WHERE app_id=? AND message_id=?',(msg.scope.app_id,msg.message_id)).fetchone()
            saved = object_json(old['receipt'],'ATTACHMENT_ROUTER_RECEIPT_CHANGED') if old else {}
            old_format = saved.get('format',saved.get('receipt_format'))
            special = self._special(msg)
            if not special:
                require(old_format not in (FORMAT,SUBMIT_FORMAT,CANCEL_FORMAT),'ATTACHMENT_ROUTER_SOURCE_CONFLICT')
                return self.owner.handle_in_transaction(c,msg)
            request_hash = self._request_hash(msg)
            if old_format == FORMAT: return self._duplicate(c,old,msg,request_hash)
            if old:
                if old_format == SUBMIT_FORMAT and re.fullmatch(r'/files send [0-9a-f]{32}',msg.text):
                    return self.submission.handle_in_transaction(c,msg)
                if old_format == CANCEL_FORMAT and re.fullmatch(r'/cancel [0-9a-f]{32}',msg.text):
                    return self.lifecycle.handle_in_transaction(c,msg)
                # Old ordinary status/draft receipts retain their existing
                # duplicate behavior; do not reinterpret them as new actions.
                require(old_format is None and saved.get('ok') in (True,False) and type(saved.get('text')) is str,
                        'ATTACHMENT_ROUTER_SOURCE_CONFLICT')
                return self.owner.handle_in_transaction(c,msg)
            try:
                with submission_savepoint(c):
                    require(msg.source_kind in (None,'text') and msg.input_error is None and msg.reply_to is None,
                            'ATTACHMENT_COMMAND_PLAIN_TEXT_REQUIRED')
                    text = msg.text
                    if re.fullmatch(r'/files send [0-9a-f]{32}',text):
                        return self.submission.handle_in_transaction(c,msg)
                    if re.fullmatch(r'/cancel [0-9a-f]{32}',text):
                        task_id = text[8:]
                        if c.execute('SELECT 1 FROM attachment_upload_jobs WHERE task_id=?',(task_id,)).fetchone():
                            return self.lifecycle.handle_in_transaction(c,msg)
                        return self.owner.handle_in_transaction(c,msg)
                    if text == '/status': result = self._status(c,msg)
                    elif re.fullmatch(r'/files task [0-9a-f]{32}',text): result = self._status(c,msg,text[12:])
                    elif text == '/files': result = self._files(c,msg)
                    elif text == '/files clear':
                        result = self.repo.drafts.command(c,msg)
                        result['text'] = '附件草稿已取消；缓存等待后台清理。已消费的任务次数不恢复。'
                    else: raise BridgeError('ATTACHMENT_COMMAND_SYNTAX')
            except BridgeError as exc:
                code = exc.code if exc.code in SAFE_CODES else 'ATTACHMENT_COMMAND_REJECTED'
                result = {'ok':False,'code':code,'text':self._error_text(code)}
            return self._save(c,msg,request_hash,result)
