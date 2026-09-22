"""Bounded owner-only text conversations. No network, credentials or page APIs."""
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .config import load_access
from .domain import BridgeError
from .lock import ProcessLock
from .poe_test import BOT, ENTRY, CHAT, MESSAGE, DOCUMENT, PoeTextHost, fingerprint
from .browser_mock import HEX, NONCE
from .service import Service
from . import poe_parameters as parameters
from . import poe_channels as channels

MODE = 'POE_OWNER_TEXT'
QUESTION_LIMIT = 2000
ANSWER_LIMIT = 4500
TURN_LIMIT = 10
FIELDS = {'v','grant_id','scope','bot_id','entry_url','max_messages','created_at','expires_at',
          'access_sha256','max_question_chars','max_answer_chars','max_chat_turns'}

def text_valid(value, limit):
    return (isinstance(value,str) and 0 < len(value) <= limit and bool(value.strip())
            and all(ord(ch) >= 32 or ch in '\n\t' for ch in value)
            and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value))

def text_hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()

def question_display(value):
    return re.sub(r'[ \t\n\r\f\v\u00a0]+',' ',value).strip(' ')

def history_hash(value):
    return text_hash(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')))

def history_valid(history):
    if not isinstance(history,list) or len(history) > TURN_LIMIT:
        return False
    ids = set()
    for turn in history:
        if not isinstance(turn,dict) or set(turn) != {'user_message_id','assistant_message_id','question_hash','answer_hash'}:
            return False
        for key in ('user_message_id','assistant_message_id'):
            value = turn[key]
            if not isinstance(value,str) or not MESSAGE.fullmatch(value) or value in ids:
                return False
            ids.add(value)
        if any(not isinstance(turn[key],str) or not re.fullmatch('[0-9a-f]{64}',turn[key]) for key in ('question_hash','answer_hash')):
            return False
    return True

def load_text_policy(root, app_id, *, allow_expired=False):
    try:
        path = Path(root)/'.local/poe-text-policy.json'
        if path.stat().st_size > 8192:
            raise ValueError()
        p = json.loads(path.read_text(encoding='utf-8'))
        allowed = load_access(Path(root)/'.local/access.json',app_id)
        now = time.time()
        if isinstance(p, dict) and p.get('v') == 2:
            channels.candidate_ids(p.get('candidate_bot_ids'))
        if (not isinstance(p,dict) or set(p) != FIELDS | ({'candidate_bot_ids'} if p.get('v') == 2 else set())
            or type(p['v']) is not int or p['v'] not in (1,2)
            or len(allowed) != 1 or not isinstance(p['grant_id'],str) or not HEX.fullmatch(p['grant_id'])
            or not isinstance(p['scope'],str) or not re.fullmatch('[0-9a-f]{64}',p['scope'])
            or p['bot_id'] != BOT or p['entry_url'] != ENTRY
            or type(p['max_messages']) is not int or not 1 <= p['max_messages'] <= 50
            or any(type(p[k]) not in (int,float) or not math.isfinite(p[k]) for k in ('created_at','expires_at'))
            or not 0 < p['created_at'] <= now+5 or not p['created_at'] < p['expires_at'] <= p['created_at']+86400
            or (not allow_expired and now >= p['expires_at'])
            or any(type(p[k]) is not int or p[k] != v for k,v in
                   (('max_question_chars',QUESTION_LIMIT),('max_answer_chars',ANSWER_LIMIT),('max_chat_turns',TURN_LIMIT)))
            or p['access_sha256'] != hashlib.sha256((Path(root)/'.local/access.json').read_bytes()).hexdigest()):
            raise ValueError()
        return p, allowed[0]
    except (OSError,ValueError,KeyError,TypeError,OverflowError):
        raise BridgeError('POE_TEXT_POLICY_INVALID_OR_EXPIRED') from None

def _authorization_duration(hours=None, minutes=None):
    if minutes is not None:
        if hours is not None or type(minutes) is not int or not 5 <= minutes <= 60:
            raise BridgeError('POE_TEXT_INVALID_BUDGET')
        return minutes * 60, {'valid_minutes': minutes}
    hours = 24 if hours is None else hours
    if type(hours) is not int or not 1 <= hours <= 24:
        raise BridgeError('POE_TEXT_INVALID_BUDGET')
    return hours * 3600, {'valid_hours': hours}


def _authorization_path(root, max_messages, hours=None, minutes=None):
    _authorization_duration(hours, minutes)
    if type(max_messages) is not int or not 1 <= max_messages <= 50:
        raise BridgeError('POE_TEXT_INVALID_BUDGET')
    root = Path(root).resolve()
    path = root/'.local/poe-text-policy.json'
    if not path.resolve().is_relative_to(root):
        raise BridgeError('POE_TEXT_POLICY_PATH_REJECTED')
    return root, path


def _authorization_context(c, root, path, renew):
    """Shared read-only eligibility checks; callers never replace this with a cached result."""
    principals = c.execute('SELECT * FROM principals').fetchall()
    if len(principals) != 1:
        raise BridgeError('POE_TEXT_OWNER_NOT_PAIRED')
    owner = principals[0]
    allowed = load_access(root/'.local/access.json',owner['app_id'])
    if len(allowed) != 1 or any(owner[k] != allowed[0][k] for k in ('app_id','tenant_key','user_id')):
        raise BridgeError('POE_TEXT_OWNER_NOT_PAIRED')
    if c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchone():
        raise BridgeError('POE_TEXT_PENDING_WORK')
    current = None
    if path.exists():
        if not renew:
            raise BridgeError('POE_TEXT_ALREADY_CONFIGURED')
        old, _ = load_text_policy(root,owner['app_id'],allow_expired=True)
        if old['scope'] != owner['scope']:
            raise BridgeError('POE_TEXT_OWNER_NOT_PAIRED')
        used = 0
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='poe_text_grants'").fetchone():
            row = c.execute('SELECT * FROM poe_text_grants WHERE id=?',(old['grant_id'],)).fetchone()
            if row:
                if (row['policy_hash'] != fingerprint(old) or row['scope'] != old['scope']
                    or row['max_messages'] != old['max_messages'] or type(row['used']) is not int
                    or not 0 <= row['used'] <= old['max_messages']):
                    raise BridgeError('POE_TEXT_GRANT_CHANGED')
                used = row['used']
        current = {'max_messages':old['max_messages'],'used_messages':used,
                   'remaining_messages':old['max_messages']-used,'expires_at':old['expires_at']}
    return owner, current


def _authorization_active(current):
    return current is not None and time.time() < current['expires_at'] and current['remaining_messages'] > 0


def text_authorization_preflight(root, max_messages=20, hours=None, *, minutes=None, renew=False, candidate_bot_ids=None):
    """Check eligibility without credentials, an executor lock, or a new authorization.

    SQLite may use WAL sidecars; business rows and configuration are not modified.
    This is an observation, not a reservation. authorize_text rechecks under its lock.
    """
    result = {'ok':False,'mode':'authorization_preflight','authorization_created':False,'poe_submitted':False}
    try:
        if candidate_bot_ids is not None:
            channels.candidate_ids(candidate_bot_ids)
        root, path = _authorization_path(root,max_messages,hours,minutes)
        _, duration = _authorization_duration(hours,minutes)
        result['requested'] = {'max_messages':max_messages,**duration}
        if candidate_bot_ids is not None:
            result['requested']['candidate_bot_ids'] = candidate_bot_ids
        with closing(sqlite3.connect((root/'.local/state.sqlite3').as_uri()+'?mode=ro',uri=True)) as c:
            c.row_factory = sqlite3.Row
            c.execute('BEGIN')
            _, current = _authorization_context(c,root,path,renew)
            result['current'] = current
        active = _authorization_active(current)
        result.update(ok=not active,code='POE_TEXT_AUTHORIZATION_STILL_ACTIVE' if active else 'POE_TEXT_AUTHORIZATION_READY')
    except BridgeError as exc:
        result['code'] = exc.code
    except (OSError,ValueError,TypeError,sqlite3.Error):
        result['code'] = 'POE_TEXT_AUTHORIZATION_PREFLIGHT_UNAVAILABLE'
    return result


def authorize_text(root, max_messages=20, hours=None, *, minutes=None, confirmed=False, renew=False, candidate_bot_ids=None):
    """Call only after explicit owner approval; renewal cannot reset active budgets."""
    if confirmed is not True:
        raise BridgeError('POE_TEXT_SPEND_CONFIRMATION_REQUIRED')
    if candidate_bot_ids is not None:
        channels.candidate_ids(candidate_bot_ids)
    root, path = _authorization_path(root,max_messages,hours,minutes)
    seconds, duration = _authorization_duration(hours,minutes)
    with ProcessLock(root/'.local/browser-executor.lock'):
        try:
            with closing(sqlite3.connect((root/'.local/state.sqlite3').as_uri()+'?mode=ro',uri=True)) as c:
                c.row_factory = sqlite3.Row
                c.execute('BEGIN')
                owner, current = _authorization_context(c,root,path,renew)
                if _authorization_active(current):
                    raise BridgeError('POE_TEXT_AUTHORIZATION_STILL_ACTIVE')
                now = time.time()
                policy = {'v':1,'grant_id':uuid.uuid4().hex,'scope':owner['scope'],'bot_id':BOT,'entry_url':ENTRY,
                          'max_messages':max_messages,'created_at':now,'expires_at':now+seconds,
                          'access_sha256':hashlib.sha256((root/'.local/access.json').read_bytes()).hexdigest(),
                          'max_question_chars':QUESTION_LIMIT,'max_answer_chars':ANSWER_LIMIT,'max_chat_turns':TURN_LIMIT}
                if candidate_bot_ids is not None:
                    policy.update(v=2, candidate_bot_ids=list(candidate_bot_ids))
            temporary = path.with_name('poe-text-policy-'+uuid.uuid4().hex+'.tmp')
            try:
                temporary.write_text(json.dumps(policy,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        except (OSError,sqlite3.Error):
            raise BridgeError('POE_TEXT_AUTHORIZATION_FAILED') from None
    return {'ok':True,'mode':MODE,'bot':BOT,'max_messages':max_messages,**duration,
            **({'candidate_bot_ids':list(candidate_bot_ids), 'candidates_verified':True,
                'candidate_verification_scope':channels.CANDIDATE_TEXT_EVIDENCE} if candidate_bot_ids is not None else {}),
            'gateway_restart_required':True,'poe_submitted':False}

def text_status(root):
    """Read-only policy/usage preflight; never creates a database or reports identity."""
    root = Path(root)
    try:
        access = json.loads((root/'.local/access.json').read_text(encoding='utf-8'))
        if not isinstance(access,list) or len(access) != 1 or not isinstance(access[0],dict):
            raise BridgeError('POE_TEXT_OWNER_NOT_PAIRED')
        policy,owner = load_text_policy(root,access[0].get('app_id'))
        with closing(sqlite3.connect((root/'.local/state.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)) as c:
            c.row_factory = sqlite3.Row
            principal = c.execute('SELECT * FROM principals WHERE scope=?',(policy['scope'],)).fetchone()
            if principal is None or any(principal[k] != owner[k] for k in ('app_id','tenant_key','user_id')):
                raise BridgeError('POE_TEXT_OWNER_NOT_PAIRED')
            used = 0
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='poe_text_grants'").fetchone():
                row = c.execute('SELECT used,policy_hash FROM poe_text_grants WHERE id=?',(policy['grant_id'],)).fetchone()
                if row:
                    if row['policy_hash'] != fingerprint(policy):
                        raise BridgeError('POE_TEXT_GRANT_CHANGED')
                    used = row['used']
            return {'ok':True,'mode':MODE,'bot':BOT,'max_messages':policy['max_messages'],'used_messages':used,
                    **({'text_bot_ids':channels.enabled_ids(policy), 'candidates_verified':True,
                        'candidate_verification_scope':channels.CANDIDATE_TEXT_EVIDENCE} if policy['v'] == 2 else {}),
                    'remaining_messages':max(0,policy['max_messages']-used),'expires_at':policy['expires_at'],
                    'max_question_chars':QUESTION_LIMIT,'max_answer_chars':ANSWER_LIMIT,'max_topic_turns':TURN_LIMIT}
    except BridgeError as exc:
        return {'ok':False,'code':exc.code}
    except (OSError,ValueError,TypeError,sqlite3.Error):
        return {'ok':False,'code':'POE_TEXT_STATUS_UNAVAILABLE'}

class OwnerTextService(Service):
    def __init__(self, store, catalog, allowed, policy, *, parameters_enabled=False, attachment_drafts=None):
        if policy.get('v') == 2 and attachment_drafts is not None:
            raise BridgeError('POE_MULTI_TEXT_PLAIN_GATEWAY_REQUIRED')
        super().__init__(store,catalog,allowed)
        self.policy = policy
        if type(parameters_enabled) is not bool:
            raise BridgeError('POE_PARAMETERS_MODE_INVALID')
        self.parameters_enabled = parameters_enabled
        self.attachment_drafts = attachment_drafts
        with store.transaction() as c:
            owner = c.execute('SELECT * FROM principals WHERE scope=?',(policy['scope'],)).fetchone()
            if owner is None or len(allowed) != 1 or any(owner[k] != allowed[0][k] for k in ('app_id','tenant_key','user_id')):
                raise BridgeError('POE_TEXT_OWNER_NOT_PAIRED')
            c.execute('INSERT OR IGNORE INTO poe_text_grants(id,policy_hash,scope,max_messages) VALUES(?,?,?,?)',
                      (policy['grant_id'],fingerprint(policy),policy['scope'],policy['max_messages']))
            grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?',(policy['grant_id'],)).fetchone()
            if grant['policy_hash'] != fingerprint(policy) or grant['scope'] != policy['scope'] or grant['max_messages'] != policy['max_messages']:
                raise BridgeError('POE_TEXT_GRANT_CHANGED')
            if policy.get('v') == 2:
                channels.initialize_scope(c, policy['scope'])
            if c.execute('SELECT 1 FROM poe_text_current WHERE scope=?',(policy['scope'],)).fetchone() is None:
                self._new(c,policy['scope'])
            if parameters_enabled:
                parameters.initialize(c, policy['scope'])

    @staticmethod
    def _new(c, scope, bot_id=BOT):
        session_id = uuid.uuid4().hex
        c.execute('INSERT INTO poe_text_sessions(id,scope,created) VALUES(?,?,?)',(session_id,scope,time.time()))
        channels.bind_session(c, session_id, scope, bot_id)
        c.execute('INSERT INTO poe_text_current(scope,session_id) VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET session_id=excluded.session_id',
                  (scope,session_id))
        return session_id

    def handle(self, msg):
        if msg.scope.key() != self.policy['scope']:
            raise BridgeError('POE_TEXT_OWNER_CHAT_REQUIRED')
        return super().handle(msg)

    def handle_in_transaction(self, c, msg):
        if msg.scope.key() != self.policy['scope']:
            raise BridgeError('POE_TEXT_OWNER_CHAT_REQUIRED')
        return super().handle_in_transaction(c, msg)

    def _on_input_error(self, c, msg, p):
        if self.attachment_drafts is not None:
            self.attachment_drafts.input_rejected(c, msg)

    def _act(self, c, msg, p):
        text = msg.text.replace('\r\n','\n').replace('\r','\n').strip()
        if msg.kind != 'text':
            if self.attachment_drafts is not None:
                return self.attachment_drafts.receive(c, msg)
            raise BridgeError('POE_TEXT_ATTACHMENTS_UNAVAILABLE')
        if msg.source_kind == 'post' and text.startswith('/'):
            raise BridgeError('POE_TEXT_FORMATTED_COMMAND_UNAVAILABLE')
        if text == '/status' or text.startswith('/cancel '):
            return super()._act(c,msg,p)
        if self.attachment_drafts is not None:
            if text == '/files' or text.startswith('/files '):
                return self.attachment_drafts.command(c, msg)
            if self.attachment_drafts.active(c) is not None and text not in ('/help','/poe','设置','/bots','/settings','/params'):
                raise BridgeError('FILE_DRAFT_ACTIVE')
        grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?',(self.policy['grant_id'],)).fetchone()
        current = c.execute('SELECT s.* FROM poe_text_current k JOIN poe_text_sessions s ON s.id=k.session_id WHERE k.scope=?',
                            (p['scope'],)).fetchone()
        selected = channels.session_channel(c, current)
        if text in ('/help','/poe','设置'):
            extra = (' /params 网页参数；/set 参数 JSON值 保存到下一条问题。'
                     if self.parameters_enabled and selected.parameter_profile else
                     ' 此入口的网页参数尚未验证，暂不可用。' if not selected.parameter_profile else ' 参数未启用。')
            files = ' /files help 查看本机附件草稿；尚未接入 Poe 上传。' if self.attachment_drafts is not None else ' 附件未启用。'
            return {'ok':True,'text':f'本人文本问答：{selected.display_name}。普通文字及仅含文字、代码块的富文本会发到 Poe，可能使用点数；继续发送可追问。/bots 目录及验证状态；/bot ID 切换并新建独立话题；/new 新话题；/settings 剩余次数；/status 任务；/cancel 任务ID。命令请单独发普通文字。每个话题最多 {TURN_LIMIT} 轮。'+files+extra}
        if text == '/bots':
            return {'ok':True,'text':json.dumps({'current':selected.bot_id, 'bots':channels.describe(self.policy)}, ensure_ascii=False)}
        if text.startswith('/bot '):
            target = channels.enabled_channel(self.policy, text[5:])
            self._new(c, p['scope'], target.bot_id)
            return {'ok':True,'text':f'已选择 {target.display_name}（ID: {target.bot_id}），并新建独立话题。不会迁移历史；已排队问题和已用次数保持。'
                    + ('已通过本人环境的最小合成文字验收；网页参数、附件和卡片暂不可用。' if target.bot_id != BOT else '')}
        if text == '/settings':
            return {'ok':True,'text':json.dumps({'mode':MODE,'bot':selected.bot_id,'entry_url':selected.entry_url,
                'display_name':selected.display_name,'verification':selected.verification,
                'remaining_messages':max(0,grant['max_messages']-grant['used']),
                'max_messages':grant['max_messages'],'expires_at':self.policy['expires_at'],'current_topic_turns':len(json.loads(current['history'])),
                'max_topic_turns':TURN_LIMIT,'max_question_chars':QUESTION_LIMIT,'max_answer_chars':ANSWER_LIMIT,
                'saved_mock_settings_applied':False,
                **({'attachment_drafts_local_only':True,'poe_attachment_upload_enabled':False} if self.attachment_drafts is not None else {}),
                **({'web_parameters':parameters.report(c,p['scope'])} if self.parameters_enabled and selected.parameter_profile else
                   {'web_parameters':{'available':False,'reason':'尚无本账号参数控件及回读证据。'}} if not selected.parameter_profile else {})},ensure_ascii=False)}
        if (text in ('/params','/set') or text.startswith('/set ')) and not selected.parameter_profile:
            raise BridgeError('POE_TEXT_BOT_PARAMETERS_UNVERIFIED')
        if self.parameters_enabled and text == '/params':
            return {'ok':True,'text':parameters.HELP}
        if self.parameters_enabled and (text == '/set' or text.startswith('/set ')):
            return parameters.configure(c,p['scope'],text)
        if text == '/new':
            self._new(c,p['scope'],selected.bot_id)
            return {'ok':True,'text':'已开始新话题。后续问题将进入新的 Poe 会话；已排队的问题保留原话题。'}
        if text.startswith('/'):
            raise BridgeError('POE_TEXT_COMMAND_UNAVAILABLE')
        channels.enabled_channel(self.policy, selected.bot_id)
        if not text_valid(text,QUESTION_LIMIT):
            raise BridgeError('POE_TEXT_QUESTION_INVALID_OR_TOO_LONG')
        if time.time() >= self.policy['expires_at']:
            raise BridgeError('POE_TEXT_AUTHORIZATION_EXPIRED')
        if grant['used'] >= grant['max_messages']:
            raise BridgeError('POE_TEXT_MESSAGE_LIMIT_REACHED')
        if c.execute("SELECT 1 FROM tasks WHERE state='NEEDS_REVIEW'").fetchone():
            raise BridgeError('POE_TEXT_REVIEW_REQUIRED')
        if c.execute("SELECT COUNT(*) FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()[0] >= 3:
            raise BridgeError('POE_TEXT_QUEUE_FULL')
        pending_turns = c.execute("SELECT COUNT(*) FROM poe_text_jobs j JOIN tasks t ON t.id=j.task_id WHERE j.session_id=? AND t.state IN ('QUEUED','RUNNING','NEEDS_REVIEW')",(current['id'],)).fetchone()[0]
        if len(json.loads(current['history']))+pending_turns >= TURN_LIMIT:
            raise BridgeError('POE_TEXT_TOPIC_LIMIT_USE_NEW')
        task_id = uuid.uuid4().hex
        snap = {'app_id':msg.scope.app_id,'tenant_key':msg.scope.tenant_key,'user_id':msg.scope.user_id,
                'reply_chat_id':msg.scope.chat_id,'source_message_id':msg.message_id,'session_id':current['id'],
                'bot':selected.snapshot(),'settings':{},'config_version':1,
                'question':text,'attachments':[],'mode':'poe_owner_text','grant_id':self.policy['grant_id'],'policy_hash':fingerprint(self.policy)}
        if msg.source_kind == 'post':
            snap['source_message_type'] = 'post'
        if self.parameters_enabled and selected.parameter_profile:
            version, saved = parameters.load_saved(c,p['scope'])
            snap.update(settings=saved, config_version=version, parameters_schema=1)
        c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                  (task_id,p['scope'],'QUEUED',json.dumps(snap,ensure_ascii=False),time.time()))
        c.execute('INSERT INTO poe_text_jobs(task_id,grant_id,ordinal,session_id) VALUES(?,?,?,?)',
                  (task_id,self.policy['grant_id'],grant['used']+1,current['id']))
        c.execute('UPDATE poe_text_grants SET used=used+1 WHERE id=?',(self.policy['grant_id'],))
        return {'ok':True,'task_id':task_id,'text':f'已排队（Poe / {selected.display_name}）：{task_id}'}

class OwnerTextHost(PoeTextHost):
    attachment_refresh_supported = False
    @staticmethod
    def _runtime_compatible(health):
        return health.get('executor') == 'browser_text' and health.get('mode') == MODE

    def _context(self, c):
        row = c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
        health = json.loads(row[0]) if row else {}
        if (type(health.get('heartbeat')) not in (int,float) or not 0 <= time.time()-health['heartbeat'] < 15
            or health.get('gateway') != 'running' or health.get('worker') != 'running'
            or not self._runtime_compatible(health)
            or not isinstance(health.get('run_id'),str) or not HEX.fullmatch(health['run_id'])):
            raise BridgeError('POE_TEXT_GATEWAY_NOT_READY')
        if self.run_id is not None and health['run_id'] != self.run_id:
            raise BridgeError('POE_GATEWAY_CHANGED')
        self.parameters_enabled = health.get('parameter_support') is True
        if self.parameters_enabled and not getattr(self,'parameters_capable',False):
            raise BridgeError('POE_TEXT_EXTENSION_UPDATE_REQUIRED')
        policy, owner = load_text_policy(self.root,health.get('app_id'))
        if policy['v'] == 2 and not getattr(self, 'multi_model_capable', False):
            raise BridgeError('POE_TEXT_EXTENSION_UPDATE_REQUIRED')
        if policy['v'] == 2 and (health.get('executor') != 'browser_text' or
                                health.get('poe_attachment_upload_support') is True):
            raise BridgeError('POE_MULTI_TEXT_PLAIN_GATEWAY_REQUIRED')
        grant = c.execute('SELECT policy_hash,scope,max_messages,used FROM poe_text_grants WHERE id=?',(policy['grant_id'],)).fetchone()
        if (health.get('poe_policy_hash') != fingerprint(policy) or grant is None or grant[0] != fingerprint(policy)
            or grant[1] != policy['scope'] or grant[2] != policy['max_messages'] or not 0 <= grant[3] <= grant[2]):
            raise BridgeError('POE_TEXT_GRANT_CHANGED')
        self.policy = policy
        return health['run_id'],owner

    def _hello(self, *, capable=False):
        if self.session is not None:
            raise BridgeError('BROWSER_MOCK_ALREADY_CONNECTED')
        self.parameters_capable = capable
        reply = super()._hello()
        return {**reply,'max_messages':self.policy['max_messages'],'expires_at':self.policy['expires_at'],
                **({'text_bot_ids':channels.enabled_ids(self.policy)} if getattr(self,'multi_model_capable',False) else {}),
                **({'parameter_support':self.parameters_enabled} if capable else {}),
                **({'attachment_refresh_support':self.attachment_refresh_supported}
                   if getattr(self,'attachment_refresh_capable',False) else {})}

    def _validate_task(self,c,task):
        _,owner = self._context(c)
        snap = task['snapshot']
        p = c.execute('SELECT * FROM principals WHERE scope=?',(task['scope'],)).fetchone()
        job = c.execute('SELECT * FROM poe_text_jobs WHERE task_id=?',(task['id'],)).fetchone()
        session = c.execute('SELECT * FROM poe_text_sessions WHERE id=?',(snap.get('session_id'),)).fetchone()
        selected = channels.session_channel(c, session) if session is not None else channels.channel(BOT)
        grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?',(self.policy['grant_id'],)).fetchone()
        if (task['scope'] != self.policy['scope'] or p is None or job is None or session is None
            or session['scope'] != task['scope'] or snap.get('mode') != 'poe_owner_text'
            or snap.get('grant_id') != self.policy['grant_id'] or snap.get('policy_hash') != fingerprint(self.policy)
            or job['grant_id'] != self.policy['grant_id'] or not 1 <= job['ordinal'] <= grant['used']
            or job['session_id'] != session['id'] or not HEX.fullmatch(session['id'])
            or selected.bot_id not in channels.enabled_ids(self.policy) or snap.get('bot') != selected.snapshot()
            or snap.get('attachments') != [] or not text_valid(snap.get('question'),QUESTION_LIMIT)
            or p['chat_id'] != snap.get('reply_chat_id')
            or any(p[k] != owner[k] or snap.get(k) != owner[k] for k in ('app_id','tenant_key','user_id'))):
            raise BridgeError('POE_TEXT_TASK_REJECTED')
        if 'parameters_schema' in snap:
            if (type(snap['parameters_schema']) is not int or snap['parameters_schema'] != 1
                    or not selected.parameter_profile or not self.parameters_enabled or not getattr(self,'parameters_capable',False)
                    or not parameters.values_valid(snap.get('settings')) or not parameters.version_valid(snap.get('config_version'))):
                raise BridgeError('POE_PARAMETERS_TASK_REJECTED')
            check = c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?',(task['id'],)).fetchone()
            if check and (check['config_version'] != snap['config_version'] or check['expected_hash'] != fingerprint(snap['settings'])
                          or json.loads(check['observed']) != snap['settings']):
                raise BridgeError('POE_PARAMETERS_TASK_CHANGED')
        elif snap.get('settings') != {} or not selected.parameter_profile and snap.get('config_version') != 1:
            raise BridgeError('POE_TEXT_TASK_REJECTED')
        history = json.loads(session['history'])
        if (not history_valid(history) or len(history) >= TURN_LIMIT
            or (history and (not isinstance(session['chat_url'],str) or not CHAT.fullmatch(session['chat_url'])))
            or (not history and session['chat_url'] is not None)):
            raise BridgeError('POE_TEXT_SESSION_REJECTED')
        if job['base_history'] is not None and (job['base_history'] != session['history'] or job['target_url'] != (session['chat_url'] or selected.entry_url)):
            raise BridgeError('POE_TEXT_HISTORY_CHANGED')
        return job,session

    def _claim(self):
        if self.active is not None:
            raise BridgeError('POE_TASK_IN_PROGRESS')
        task = self.store.claim(seconds=180,validator=self._check_context)
        if task is None:
            with self.store.transaction() as c:
                self._context(c)
                grant = c.execute('SELECT used,max_messages FROM poe_text_grants WHERE id=?',(self.policy['grant_id'],)).fetchone()
                blocked = c.execute("SELECT 1 FROM tasks WHERE state='NEEDS_REVIEW'").fetchone() is not None
                # Admission can consume the last slot after the empty claim
                # transaction. Keep polling for that paid queued task; the next
                # normal claim still validates its owner, grant and task type.
                queued = c.execute("SELECT 1 FROM tasks WHERE state='QUEUED' LIMIT 1").fetchone() is not None
            return {'job':None,'available':grant['used'] < grant['max_messages'] or queued,'blocked':blocked}
        self.active = {'id':task['id'],'lease':task['lease']}
        with self.store.transaction() as c:
            _,session = self._validate_task(c,task)
            c.execute('UPDATE poe_text_jobs SET target_url=?,base_history=? WHERE task_id=?',
                      (session['chat_url'] or task['snapshot']['bot']['url'],session['history'],task['id']))
            c.execute('INSERT INTO poe_execution(task_id,phase,updated) VALUES(?,?,?)',(task['id'],'CLAIMED',time.time()))
        return self._job(task)

    def _job(self,task):
        with closing(self.store.connect()) as c:
            job, _ = self._validate_task(c,task)
            history = json.loads(job['base_history'])
            return {'job':{'mode':'poe_owner_text','task_id':task['id'],'lease':task['lease'],
                    'deadline_ms':int(task['lease_until']*1000),'bot_id':task['snapshot']['bot']['id'],
                    'entry_url':task['snapshot']['bot']['url'],'target_url':job['target_url'],
                    'question':task['snapshot']['question'],'history':history,
                    **({'parameters':task['snapshot']['settings'],'parameter_version':task['snapshot']['config_version']}
                       if task['snapshot'].get('parameters_schema') == 1 else {})},'available':True,'blocked':False}

    def _bound(self,c,obj,phase):
        proof = self._check_task(c,obj,phase)
        row = dict(c.execute('SELECT * FROM tasks WHERE id=?',(obj['task_id'],)).fetchone())
        row['snapshot'] = json.loads(row['snapshot'])
        job,session = self._validate_task(c,row)
        return proof,row,job,session

    def _prepare(self,obj):
        if (type(obj['tab_id']) is not int or obj['tab_id'] < 1 or not isinstance(obj['document_id'],str)
            or not DOCUMENT.fullmatch(obj['document_id']) or obj['empty_draft'] is not True):
            raise BridgeError('POE_PREPARE_REJECTED')
        with self.store.transaction() as c:
            _,_,job,_ = self._bound(c,obj,'CLAIMED')
            if obj['target_url'] != job['target_url'] or obj['history_hash'] != history_hash(json.loads(job['base_history'])):
                raise BridgeError('POE_TEXT_HISTORY_CHANGED')
            c.execute("UPDATE poe_execution SET phase='PREPARED',document_id=?,tab_id=?,updated=? WHERE task_id=?",
                      (obj['document_id'],obj['tab_id'],time.time(),obj['task_id']))
        return {'prepared':True}

    def _intent(self,obj):
        with self.store.transaction() as c:
            _,task,job,_ = self._bound(c,obj,'PREPARED')
            if obj['target_url'] != job['target_url'] or obj['question'] != task['snapshot']['question']:
                raise BridgeError('POE_SUBMIT_REJECTED')
            if task['snapshot'].get('parameters_schema') == 1:
                self._readback_matches(task,obj)
                check = c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?',(obj['task_id'],)).fetchone()
                if (check is None or check['document_id'] != obj['document_id']
                        or not 0 <= time.time()-check['checked_at'] < 150):
                    raise BridgeError('POE_PARAMETERS_NOT_VERIFIED')
                c.execute('UPDATE poe_text_parameter_checks SET before_submit_at=? WHERE task_id=?',(time.time(),obj['task_id']))
            elif 'parameters' in obj or 'parameter_version' in obj:
                raise BridgeError('POE_PARAMETERS_TASK_REJECTED')
            permit = uuid.uuid4().hex
            c.execute("UPDATE poe_execution SET phase='SUBMIT_INTENT',permit=?,updated=? WHERE task_id=?",
                      (permit,time.time(),obj['task_id']))
        return {'permit':permit}

    @staticmethod
    def _readback_matches(task,obj):
        snap = task['snapshot']
        if (snap.get('parameters_schema') != 1 or not parameters.values_valid(obj.get('parameters'))
                or not parameters.version_valid(obj.get('parameter_version'))
                or obj['parameters'] != snap['settings'] or obj['parameter_version'] != snap['config_version']):
            raise BridgeError('POE_PARAMETERS_READBACK_MISMATCH')

    def _parameters_checked(self,obj):
        with self.store.transaction() as c:
            proof,task,_,_ = self._bound(c,obj,'PREPARED')
            self._readback_matches(task,obj)
            if c.execute('SELECT 1 FROM poe_text_parameter_checks WHERE task_id=?',(obj['task_id'],)).fetchone():
                raise BridgeError('POE_PARAMETERS_ALREADY_VERIFIED')
            c.execute('INSERT INTO poe_text_parameter_checks(task_id,config_version,expected_hash,observed,document_id,tab_id,checked_at) '
                      'VALUES(?,?,?,?,?,?,?)',(obj['task_id'],obj['parameter_version'],fingerprint(obj['parameters']),
                                              json.dumps(obj['parameters']),obj['document_id'],proof['tab_id'],time.time()))
        return {'parameters_verified':True}

    def _submitted(self,obj):
        if (not isinstance(obj['chat_url'],str) or not CHAT.fullmatch(obj['chat_url'])
            or not isinstance(obj['user_message_id'],str) or not MESSAGE.fullmatch(obj['user_message_id'])):
            raise BridgeError('POE_SUBMISSION_EVIDENCE_INVALID')
        with self.store.transaction() as c:
            _,_,job,session = self._bound(c,obj,'SUBMIT_INTENT')
            old_ids = {t[k] for t in json.loads(job['base_history']) for k in ('user_message_id','assistant_message_id')}
            if obj['user_message_id'] in old_ids or session['chat_url'] is not None and obj['chat_url'] != session['chat_url']:
                raise BridgeError('POE_ANSWER_ASSOCIATION_REJECTED')
            if session['chat_url'] is None and c.execute('SELECT 1 FROM poe_text_sessions WHERE chat_url=? AND id<>?',(obj['chat_url'],session['id'])).fetchone():
                raise BridgeError('POE_TEXT_CHAT_ALREADY_BOUND')
            if session['chat_url'] is None and c.execute('SELECT 1 FROM poe_execution WHERE chat_url=? AND task_id<>?',(obj['chat_url'],obj['task_id'])).fetchone():
                raise BridgeError('POE_TEXT_CHAT_ALREADY_BOUND')
            c.execute("UPDATE poe_execution SET phase='SUBMITTED',chat_url=?,user_message_id=?,updated=? WHERE task_id=?",
                      (obj['chat_url'],obj['user_message_id'],time.time(),obj['task_id']))
        return {'submitted':True}

    def _complete(self,obj):
        if (not text_valid(obj['answer'],ANSWER_LIMIT) or not isinstance(obj['assistant_message_id'],str)
            or not MESSAGE.fullmatch(obj['assistant_message_id']) or obj['data_complete'] is not True
            or obj['assistant_message_id'] == obj['user_message_id']):
            raise BridgeError('POE_ANSWER_REJECTED')
        def validate(c):
            proof,task,job,session = self._bound(c,obj,'SUBMITTED')
            if task['snapshot']['bot']['label'] != label:
                raise BridgeError('POE_TEXT_TASK_REJECTED')
            history = json.loads(job['base_history'])
            old_ids = {t[k] for t in history for k in ('user_message_id','assistant_message_id')}
            if (proof['chat_url'] != obj['chat_url'] or proof['user_message_id'] != obj['user_message_id']
                or obj['assistant_message_id'] in old_ids):
                raise BridgeError('POE_ANSWER_ASSOCIATION_REJECTED')
            answer_hash = text_hash(obj['answer'])
            history.append({'user_message_id':obj['user_message_id'],'assistant_message_id':obj['assistant_message_id'],
                            'question_hash':text_hash(question_display(task['snapshot']['question'])),'answer_hash':answer_hash})
            c.execute('UPDATE poe_text_sessions SET chat_url=?,history=? WHERE id=?',
                      (obj['chat_url'],json.dumps(history,ensure_ascii=False),session['id']))
            c.execute("UPDATE poe_execution SET phase='COMPLETED',assistant_message_id=?,answer_hash=?,updated=? WHERE task_id=?",
                      (obj['assistant_message_id'],answer_hash,time.time(),obj['task_id']))
        with closing(self.store.connect()) as c:
            _, task, _, _ = self._bound(c, obj, 'SUBMITTED')
            label = task['snapshot']['bot']['label']
        self.store.finish(obj['task_id'],obj['lease'],f'[Poe / {label}]\n'+obj['answer'],validator=validate)
        self.active = None
        return {'completed':True}

    def _disconnect_code(self, c, row):
        return 'HOST_DISCONNECTED'

    def _hold(self,code):
        if not self.active or not self.store:
            return
        with self.store.transaction() as c:
            row = c.execute("SELECT * FROM tasks WHERE id=? AND lease=? AND state='RUNNING'",(self.active['id'],self.active['lease'])).fetchone()
            if row is None:
                return
            snap = json.loads(row['snapshot'])
            if code == 'HOST_DISCONNECTED':
                code = self._disconnect_code(c, row)
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?",(row['id'],))
            guidance = ('网页显示发送失败，但不能确认问题未提交。请先核对原对话和 /status；不要点击 Retry 或重新发题。'
                        if code == 'POE_SEND_FAILURE_VISIBLE' else '请查看网页和 /status 核对；不会自动重发。')
            if code == 'POE_TEXT_AUTHORIZATION_EXPIRED':
                guidance = '本次授权已到期，任务保留待核对。请查看原对话和 /status；不会自动重发或退回已用次数。'
            self.store.emit(c,'poe-text-paused:'+row['id']+':'+row['lease'],row['scope'],snap['reply_chat_id'],
                'Poe 问答已暂停：'+code+'。'+guidance)

    def _fail(self,obj):
        if not self.active or obj['task_id'] != self.active['id'] or obj['lease'] != self.active['lease']:
            raise BridgeError('POE_STALE_TASK')
        code = obj['code']
        if not isinstance(code,str) or not re.fullmatch('[A-Z][A-Z0-9_]{0,63}',code):
            code = 'POE_EXECUTION_FAILED'
        self._hold(code)
        self.active = None
        return {'held':True}

    def close(self):
        try:
            if not self.closed:
                self._hold('HOST_DISCONNECTED')
        finally:
            super().close()

    def respond(self,obj):
        if self.closed or not isinstance(obj,dict):
            raise BridgeError('INVALID_POE_MESSAGE')
        action = obj.get('action')
        extra = {'hello':set(),'claim':set(),'resume_unsubmitted':set(),
            'prepare':{'task_id','lease','document_id','tab_id','target_url','history_hash','empty_draft'},
            'parameters_checked':{'task_id','lease','document_id','parameters','parameter_version'},
            'submit_intent':{'task_id','lease','document_id','target_url','question'},
            'submitted':{'task_id','lease','document_id','chat_url','user_message_id'},
            'complete':{'task_id','lease','document_id','chat_url','user_message_id','assistant_message_id','answer','data_complete'},
            'fail':{'task_id','lease','code'}}
        if action == 'hello' and 'capabilities' in obj:
            from .attachment_refresh_records import FOLLOWUP_CAPABILITY
            if obj['capabilities'] not in ([parameters.CAPABILITY], [parameters.CAPABILITY, channels.CAPABILITY], [channels.CAPABILITY],
                    [parameters.CAPABILITY, FOLLOWUP_CAPABILITY],
                    [parameters.CAPABILITY, channels.CAPABILITY, FOLLOWUP_CAPABILITY]):
                raise BridgeError('POE_PARAMETERS_CAPABILITY_INVALID')
            extra['hello'] = {'capabilities'}
        if action == 'submit_intent' and ('parameters' in obj or 'parameter_version' in obj):
            extra['submit_intent'] |= {'parameters','parameter_version'}
        fields = {'v','action','nonce','seq'} | (set() if action == 'hello' else {'session','run_id'}) | extra.get(action,set())
        if (action not in extra or set(obj) != fields or type(obj.get('v')) is not int or obj['v'] != 4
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
        if action == 'hello':
            self.multi_model_capable = channels.CAPABILITY in obj.get('capabilities', [])
            self.attachment_refresh_capable = 'poe_attachment_followup_v2' in obj.get('capabilities', [])
        method = {'hello':lambda:self._hello(capable=parameters.CAPABILITY in obj.get('capabilities', [])),'claim':self._claim,'resume_unsubmitted':self._resume_unsubmitted}.get(action)
        value = method() if method else {'prepare':self._prepare,'submit_intent':self._intent,'submitted':self._submitted,
                                        'parameters_checked':self._parameters_checked,'complete':self._complete,'fail':self._fail}[action](obj)
        reply = {'v':4,'ok':True,'nonce':obj['nonce'],'seq':obj['seq'],'mode':'poe_owner_text','poe_send_enabled':True,**value}
        self.sequence = obj['seq']; self.last = (obj['nonce'],digest,reply)
        return reply
