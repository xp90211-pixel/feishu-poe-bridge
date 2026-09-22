"""One owner, one approved Poe question, durable intent, no retries or private APIs."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from .browser_mock import BrowserMockHost, HEX, NONCE
from .config import load_access
from .domain import BridgeError
from .service import Service

BOT = 'GPT-5.4-Nano'
ENTRY = 'https://poe.com/' + BOT
QUESTION = '3+5 等于几？只回复数字，不要联网搜索。'
MODE = 'POE_TEXT_TEST_ONLY'
CHAT = re.compile(r'https://poe\.com/chat/[a-zA-Z0-9]{8,64}\Z')
MESSAGE = re.compile(r'message-[1-9][0-9]{0,23}\Z')
DOCUMENT = re.compile(r'[a-zA-Z0-9-]{1,80}\Z')
POLICY_FIELDS = {'v','grant_id','scope','bot_id','entry_url','question','max_tasks','expires_at','access_sha256'}

def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def load_policy(root: Path, app_id: str):
    try:
        path = root / '.local/poe-test-policy.json'
        if path.stat().st_size > 8192:
            raise ValueError()
        policy = json.loads(path.read_text(encoding='utf-8'))
        allowed = load_access(root / '.local/access.json', app_id)
        if (not isinstance(policy, dict) or set(policy) != POLICY_FIELDS or type(policy['v']) is not int or policy['v'] != 1
            or len(allowed) != 1 or not isinstance(policy['grant_id'], str) or not HEX.fullmatch(policy['grant_id'])
            or not isinstance(policy['scope'], str) or not re.fullmatch(r'[0-9a-f]{64}', policy['scope'])
            or policy['bot_id'] != BOT or policy['entry_url'] != ENTRY or policy['question'] != QUESTION
            or type(policy['max_tasks']) is not int or policy['max_tasks'] != 1
            or type(policy['expires_at']) not in (int, float) or not time.time() < policy['expires_at'] <= time.time()+21600
            or policy['access_sha256'] != hashlib.sha256((root / '.local/access.json').read_bytes()).hexdigest()):
            raise ValueError()
        return policy, allowed[0]
    except (OSError, ValueError, KeyError, TypeError):
        raise BridgeError('POE_TEST_POLICY_INVALID_OR_EXPIRED') from None

class PoeTestService(Service):
    def __init__(self, store, catalog, allowed, policy):
        super().__init__(store, catalog, allowed)
        self.policy = policy
        with store.transaction() as c:
            p = c.execute('SELECT * FROM principals WHERE scope=?', (policy['scope'],)).fetchone()
            if p is None or len(allowed) != 1 or any(p[k] != allowed[0][k] for k in ('app_id','tenant_key','user_id')):
                raise BridgeError('POE_TEST_OWNER_NOT_PAIRED')
            c.execute('INSERT OR IGNORE INTO poe_grants(id,policy_hash,scope) VALUES(?,?,?)',
                      (policy['grant_id'], fingerprint(policy), policy['scope']))
            grant = c.execute('SELECT * FROM poe_grants WHERE id=?', (policy['grant_id'],)).fetchone()
            if grant['policy_hash'] != fingerprint(policy) or grant['scope'] != policy['scope']:
                raise BridgeError('POE_TEST_GRANT_CHANGED')

    def handle(self, msg):
        if msg.scope.key() != self.policy['scope']:
            raise BridgeError('POE_TEST_OWNER_CHAT_REQUIRED')
        return super().handle(msg)

    def _act(self, c, msg, p):
        text = msg.text.strip()
        if msg.kind != 'text':
            raise BridgeError('POE_TEST_TEXT_ONLY')
        if text == '/status' or text.startswith('/cancel '):
            return super()._act(c, msg, p)
        grant = c.execute('SELECT * FROM poe_grants WHERE id=?', (self.policy['grant_id'],)).fetchone()
        if text == '/settings':
            return {'ok':True,'text':json.dumps({'mode':MODE,'bot':BOT,'remaining_test_tasks':1-grant['used'],
                'approved_question':QUESTION,'saved_mock_settings_applied':False}, ensure_ascii=False)}
        if text in ('/help','/poe','设置','/bots'):
            return {'ok':True,'text':f'本人真实 Poe 测试：{BOT}。仅允许一次已确认的问题：{QUESTION} 使用 /status 查看任务。'}
        if text != QUESTION:
            raise BridgeError('POE_TEST_QUESTION_NOT_APPROVED')
        if self.policy['expires_at'] <= time.time():
            raise BridgeError('POE_TEST_POLICY_EXPIRED')
        if grant['used'] != 0:
            raise BridgeError('POE_TEST_GRANT_ALREADY_USED')
        if c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW') LIMIT 1").fetchone():
            raise BridgeError('POE_TEST_OTHER_WORK_PENDING')
        task_id = uuid.uuid4().hex
        snap = {'app_id':msg.scope.app_id,'tenant_key':msg.scope.tenant_key,'user_id':msg.scope.user_id,
                'reply_chat_id':msg.scope.chat_id,'source_message_id':msg.message_id,'session_id':uuid.uuid4().hex,
                'bot':{'id':BOT,'label':BOT,'adapter':'poe_dom_v1','url':ENTRY},'settings':{},
                'config_version':p['version'],'question':text,'attachments':[],'mode':'poe_text_test',
                'grant_id':self.policy['grant_id'],'policy_hash':fingerprint(self.policy)}
        c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)",
                  (task_id,p['scope'],'QUEUED',json.dumps(snap,ensure_ascii=False),time.time()))
        changed = c.execute('UPDATE poe_grants SET used=1,task_id=? WHERE id=? AND used=0',
                            (task_id,self.policy['grant_id'])).rowcount
        if changed != 1:
            raise BridgeError('POE_TEST_GRANT_ALREADY_USED')
        return {'ok':True,'task_id':task_id,'text':'已排队（真实 Poe 测试，可能使用点数）：'+task_id}

class PoeTextHost(BrowserMockHost):
    def _context(self, c):
        row = c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
        health = json.loads(row[0]) if row else {}
        if (type(health.get('heartbeat')) not in (int,float) or not 0 <= time.time()-health['heartbeat'] < 15
            or health.get('gateway') != 'running' or health.get('worker') != 'running'
            or health.get('mode') != MODE or health.get('executor') != 'browser_poe'
            or not isinstance(health.get('run_id'),str) or not HEX.fullmatch(health['run_id'])):
            raise BridgeError('POE_GATEWAY_NOT_READY')
        if self.run_id is not None and health['run_id'] != self.run_id:
            raise BridgeError('POE_GATEWAY_CHANGED')
        policy, owner = load_policy(self.root, health.get('app_id'))
        if health.get('poe_policy_hash') != fingerprint(policy):
            raise BridgeError('POE_TEST_GRANT_CHANGED')
        grant = c.execute('SELECT policy_hash,scope FROM poe_grants WHERE id=?', (policy['grant_id'],)).fetchone()
        if grant is None or grant[0] != fingerprint(policy) or grant[1] != policy['scope']:
            raise BridgeError('POE_TEST_GRANT_CHANGED')
        self.policy = policy
        return health['run_id'], owner

    def _claim(self):
        if self.active is not None:
            raise BridgeError('POE_TASK_IN_PROGRESS')
        task = self.store.claim(seconds=180, validator=self._check_context)
        if task is None:
            return {'job':None}
        self.active = {'id':task['id'],'lease':task['lease']}
        with self.store.transaction() as c:
            self._validate_task(c, task)
            c.execute('INSERT INTO poe_execution(task_id,phase,updated) VALUES(?,?,?)', (task['id'],'CLAIMED',time.time()))
        return self._job(task)

    def _validate_task(self, c, task):
        _, owner = self._context(c)
        snap = task['snapshot']
        p = c.execute('SELECT * FROM principals WHERE scope=?', (task['scope'],)).fetchone()
        grant = c.execute('SELECT * FROM poe_grants WHERE id=?', (self.policy['grant_id'],)).fetchone()
        if (task['scope'] != self.policy['scope'] or grant is None or grant['used'] != 1 or grant['task_id'] != task['id']
            or snap.get('mode') != 'poe_text_test' or snap.get('grant_id') != self.policy['grant_id']
            or snap.get('policy_hash') != fingerprint(self.policy) or snap.get('question') != QUESTION
            or snap.get('bot') != {'id':BOT,'label':BOT,'adapter':'poe_dom_v1','url':ENTRY}
            or snap.get('attachments') != [] or snap.get('settings') != {} or p is None
            or p['chat_id'] != snap.get('reply_chat_id')
            or any(snap.get(k) != owner[k] or p[k] != owner[k] for k in ('app_id','tenant_key','user_id'))):
            raise BridgeError('POE_TASK_REJECTED')

    def _resume_unsubmitted(self):
        # Separate, explicitly requested action; ordinary claim never resumes.
        # CLAIMED precedes prepare and all DOM mutations. No later phase is safe.
        if self.active is not None:
            raise BridgeError('POE_TASK_IN_PROGRESS')
        with self.store.transaction() as c:
            self._context(c)
            pending = c.execute("SELECT * FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchall()
            if len(pending) != 1 or pending[0]['state'] != 'NEEDS_REVIEW':
                raise BridgeError('POE_RESUME_NOT_AVAILABLE')
            task = dict(pending[0]); task['snapshot'] = json.loads(task['snapshot'])
            self._validate_task(c, task)
            proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task['id'],)).fetchone()
            if (proof is None or proof['phase'] != 'CLAIMED' or task['result'] is not None or task['finished'] is not None
                or any(proof[k] is not None for k in ('document_id','tab_id','permit','chat_url',
                                                     'user_message_id','assistant_message_id','answer_hash'))):
                raise BridgeError('POE_RESUME_NOT_PROVEN_UNSUBMITTED')
            now = time.time()
            task.update(state='RUNNING', lease=uuid.uuid4().hex, lease_until=now+180)
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?",
                      (task['lease'],task['lease_until'],task['id']))
            c.execute('UPDATE poe_execution SET updated=? WHERE task_id=?', (now,task['id']))
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('task',task['id'],'NEEDS_REVIEW','resume_unsubmitted_before_prepare',now))
        self.active = {'id':task['id'],'lease':task['lease']}
        return self._job(task)

    @staticmethod
    def _job(task):
        return {'job':{'mode':'poe_text_test','task_id':task['id'],'lease':task['lease'],
                       'deadline_ms':int(task['lease_until']*1000),'bot_id':BOT,'entry_url':ENTRY,'question':QUESTION}}

    def _check_task(self, c, obj, phase):
        self._context(c)
        if not self.active or any(obj[k] != self.active[v] for k,v in (('task_id','id'),('lease','lease'))):
            raise BridgeError('POE_STALE_TASK')
        row = c.execute('SELECT * FROM tasks WHERE id=?', (obj['task_id'],)).fetchone()
        state = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (obj['task_id'],)).fetchone()
        if (row is None or row['state'] != 'RUNNING' or row['lease'] != obj['lease'] or row['lease_until'] <= time.time()
            or state is None or state['phase'] != phase):
            raise BridgeError('POE_STALE_PHASE_OR_LEASE')
        if phase != 'CLAIMED' and obj.get('document_id') != state['document_id']:
            raise BridgeError('POE_DOCUMENT_CHANGED')
        return state

    def _prepare(self, obj):
        if (obj['entry_url'] != ENTRY or type(obj['tab_id']) is not int or obj['tab_id'] < 1
            or not isinstance(obj['document_id'],str) or not DOCUMENT.fullmatch(obj['document_id'])
            or obj['empty_chat'] is not True or obj['empty_draft'] is not True):
            raise BridgeError('POE_PREPARE_REJECTED')
        with self.store.transaction() as c:
            self._check_task(c,obj,'CLAIMED')
            c.execute("UPDATE poe_execution SET phase='PREPARED',document_id=?,tab_id=?,updated=? WHERE task_id=?",
                      (obj['document_id'],obj['tab_id'],time.time(),obj['task_id']))
        return {'prepared':True}

    def _intent(self, obj):
        if obj['entry_url'] != ENTRY or obj['question'] != QUESTION:
            raise BridgeError('POE_SUBMIT_REJECTED')
        permit = uuid.uuid4().hex
        with self.store.transaction() as c:
            self._check_task(c,obj,'PREPARED')
            c.execute("UPDATE poe_execution SET phase='SUBMIT_INTENT',permit=?,updated=? WHERE task_id=?",
                      (permit,time.time(),obj['task_id']))
        return {'permit':permit}

    def _submitted(self, obj):
        if not isinstance(obj['chat_url'],str) or not CHAT.fullmatch(obj['chat_url']) or not isinstance(obj['user_message_id'],str) or not MESSAGE.fullmatch(obj['user_message_id']):
            raise BridgeError('POE_SUBMISSION_EVIDENCE_INVALID')
        with self.store.transaction() as c:
            self._check_task(c,obj,'SUBMIT_INTENT')
            c.execute("UPDATE poe_execution SET phase='SUBMITTED',chat_url=?,user_message_id=?,updated=? WHERE task_id=?",
                      (obj['chat_url'],obj['user_message_id'],time.time(),obj['task_id']))
        return {'submitted':True}

    def _complete(self, obj):
        if (not isinstance(obj['answer'],str) or not 0 < len(obj['answer']) <= 4500 or not obj['answer'].strip()
            or not isinstance(obj['assistant_message_id'],str) or not MESSAGE.fullmatch(obj['assistant_message_id'])
            or obj['assistant_message_id'] == obj['user_message_id'] or obj['data_complete'] is not True):
            raise BridgeError('POE_ANSWER_REJECTED')
        def validate(c):
            state = self._check_task(c,obj,'SUBMITTED')
            if state['chat_url'] != obj['chat_url'] or state['user_message_id'] != obj['user_message_id']:
                raise BridgeError('POE_ANSWER_ASSOCIATION_REJECTED')
            c.execute("UPDATE poe_execution SET phase='COMPLETED',assistant_message_id=?,answer_hash=?,updated=? WHERE task_id=?",
                      (obj['assistant_message_id'],hashlib.sha256(obj['answer'].encode()).hexdigest(),time.time(),obj['task_id']))
        self.store.finish(obj['task_id'],obj['lease'],f'[Poe / {BOT}]\n'+obj['answer'],validator=validate)
        self.active = None
        return {'completed':True}

    def respond(self, obj):
        if self.closed or not isinstance(obj,dict):
            raise BridgeError('INVALID_POE_MESSAGE')
        action = obj.get('action')
        extra = {'hello':set(),'claim':set(),'resume_unsubmitted':set(),
            'prepare':{'task_id','lease','document_id','tab_id','entry_url','empty_chat','empty_draft'},
            'submit_intent':{'task_id','lease','document_id','entry_url','question'},
            'submitted':{'task_id','lease','document_id','chat_url','user_message_id'},
            'complete':{'task_id','lease','document_id','chat_url','user_message_id','assistant_message_id','answer','data_complete'}}
        fields = {'v','action','nonce','seq'} | (set() if action == 'hello' else {'session','run_id'}) | extra.get(action,set())
        if (action not in extra or set(obj) != fields or type(obj.get('v')) is not int or obj['v'] != 3
            or type(obj.get('seq')) is not int or not 1 <= obj['seq'] <= 2147483647
            or not isinstance(obj.get('nonce'),str) or not NONCE.fullmatch(obj['nonce'])):
            raise BridgeError('INVALID_POE_MESSAGE')
        if action != 'hello' and (self.session is None or obj['session'] != self.session or obj['run_id'] != self.run_id):
            raise BridgeError('POE_SESSION_REJECTED')
        digest = fingerprint(obj)
        if obj['seq'] < self.sequence or obj['seq'] > self.sequence+1:
            raise BridgeError('POE_REQUEST_OUT_OF_ORDER')
        if obj['seq'] == self.sequence:
            if self.last is None or obj['nonce'] != self.last[0] or digest != self.last[1]:
                raise BridgeError('POE_NONCE_REUSED')
            with self.store.transaction() as c:
                self._context(c)
            return self.last[2]
        result = {'hello':self._hello,'claim':self._claim,'resume_unsubmitted':self._resume_unsubmitted}.get(action)
        response = result() if result else {'prepare':self._prepare,'submit_intent':self._intent,'submitted':self._submitted,'complete':self._complete}[action](obj)
        response = {'v':3,'ok':True,'nonce':obj['nonce'],'seq':obj['seq'],'mode':'poe_text_test','poe_send_enabled':True,**response}
        self.sequence = obj['seq']; self.last = (obj['nonce'],digest,response)
        return response
