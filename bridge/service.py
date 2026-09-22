from __future__ import annotations
import json
import time
import uuid
from .domain import BridgeError, Catalog, Incoming
from .store import Store
from .feishu_post import ERROR_HINTS

HELP = ("开发验证版：/bots 列表；/bot ID 切换并新建会话；/new 新会话；"
        "/settings 配置；/set 参数 JSON值；/status 任务；/cancel 任务ID。"
        "普通文本进入模拟问答；不会发送到 Poe。附件和交互卡片尚未启用。")

class Service:
    def __init__(self, store: Store, catalog: Catalog, allowed: list[dict], max_pending=3, max_daily=50):
        self.store, self.catalog = store, catalog
        self.allowed = {(x['app_id'], x['tenant_key'], x['user_id']) for x in allowed}
        self.max_pending, self.max_daily = max_pending, max_daily
    def handle(self, msg: Incoming) -> dict:
        with self.store.transaction() as c:
            return self.handle_in_transaction(c, msg)

    def handle_in_transaction(self, c, msg):
        self.store.require_transaction(c)
        s = msg.scope
        scope = s.key()
        if (s.app_id, s.tenant_key, s.user_id) not in self.allowed:
            raise BridgeError("ACCESS_DENIED")
        if not isinstance(msg.message_id, str) or not 0 < len(msg.message_id) <= 256:
            raise BridgeError("INVALID_MESSAGE_ID")
        if not isinstance(msg.text, str) or len(msg.text) > 8000:
            raise BridgeError("MESSAGE_TOO_LONG")
        old = c.execute("SELECT * FROM inbound WHERE app_id=? AND message_id=?", (s.app_id, msg.message_id)).fetchone()
        if old:
            if old['scope'] != scope:
                raise BridgeError("MESSAGE_SCOPE_CONFLICT")
            return {**json.loads(old['receipt']), 'duplicate': True}
        p = c.execute("SELECT * FROM principals WHERE scope=?", (scope,)).fetchone()
        if p is None:
            c.execute("INSERT INTO principals VALUES(?,?,?,?,?,?,?,?,?)",
                      (scope, s.app_id, s.tenant_key, s.user_id, s.chat_id,
                       self.catalog.default(), uuid.uuid4().hex, '{}', 1))
            p = c.execute("SELECT * FROM principals WHERE scope=?", (scope,)).fetchone()
        try:
            if msg.input_error:
                self._on_input_error(c, msg, p)
                raise BridgeError(msg.input_error)
            result = self._act(c, msg, p)
        except BridgeError as e:
            hint = ERROR_HINTS.get(e.code)
            if hint is None and e.code.startswith(('FILE_', 'FEISHU_FILE_')):
                hint = '文件未转发到 Poe。/files 查看草稿；/files help 查看操作。活动草稿须先 /files clear，才可继续普通问答。'
            result = {'ok': False, 'code': e.code, 'text': '未执行：'+e.code+('。'+hint if hint else '')}
        if msg.source_kind == 'post':
            result['source_message_type'] = 'post'
        c.execute("INSERT INTO inbound VALUES(?,?,?,?)", (s.app_id, msg.message_id, scope, json.dumps(result, ensure_ascii=False)))
        self.store.emit(c, s.app_id+':'+msg.message_id, scope, s.chat_id, result['text'])
        return {**result, 'duplicate': False}
    def _on_input_error(self, c, msg, p):
        pass

    def _act(self, c, msg, p):
        scope, s, t = p['scope'], msg.scope, msg.text.strip()
        settings = json.loads(p['settings'])
        if msg.kind != 'text':
            return {'ok': False, 'code': 'ATTACHMENTS_NOT_IMPLEMENTED',
                    'text': '本开发版尚未接入附件下载或处理。该附件未转发到 Poe；它已发送至飞书。'}
        if not t:
            raise BridgeError('EMPTY_MESSAGE')
        if t in ('/poe', '/help', '设置'):
            return {'ok': True, 'text': HELP}
        if t == '/bots':
            names = []
            for key in self.catalog.entries:
                try:
                    b = self.catalog.get(key)
                    names.append(key+' — '+b['label'])
                except BridgeError:
                    pass
            return {'ok': True, 'text': '\n'.join(names)}
        if t.startswith('/bot '):
            key = t[5:].strip()
            self.catalog.get(key)
            c.execute("UPDATE principals SET bot=?,session_id=?,settings='{}',version=version+1 WHERE scope=?",
                      (key, uuid.uuid4().hex, scope))
            return {'ok': True, 'text': '已切换至 '+key+'，已新建独立会话。未迁移历史。'}
        if t == '/new':
            c.execute("UPDATE principals SET session_id=?,version=version+1 WHERE scope=?", (uuid.uuid4().hex, scope))
            return {'ok': True, 'text': '已新建独立会话。'}
        if t == '/settings':
            return {'ok': True, 'text': json.dumps({'bot':p['bot'], 'version':p['version'], 'saved':settings,
                     'applied_on_poe':False, 'mode':'MOCK_ONLY'}, ensure_ascii=False)}
        if t.startswith('/set '):
            parts = t.split(' ', 2)
            if len(parts) != 3:
                raise BridgeError('SET_REQUIRES_JSON_VALUE')
            try:
                value = json.loads(parts[2], parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            except (ValueError, TypeError):
                raise BridgeError('INVALID_JSON_VALUE') from None
            settings[parts[1]] = self.catalog.parameter(p['bot'], parts[1], value)
            c.execute("UPDATE principals SET settings=?,version=version+1 WHERE scope=?", (json.dumps(settings),scope))
            return {'ok': True, 'text': '配置已保存；仅用于模拟任务，不代表已在 Poe 页面应用。'}
        if t == '/status':
            rows = c.execute("SELECT id,state FROM tasks WHERE scope=? ORDER BY created DESC LIMIT 10", (scope,)).fetchall()
            return {'ok': True, 'text': '\n'.join(x['id']+' '+x['state'] for x in rows) or '暂无任务。'}
        if t.startswith('/cancel '):
            task_id = t[8:].strip()
            changed = self.store.cancel_queued(c, task_id, scope)
            if not changed:
                raise BridgeError('TASK_NOT_CANCELLABLE')
            return {'ok': True, 'text': '已取消尚未执行的任务。'}
        if t.startswith('/'):
            raise BridgeError('UNKNOWN_COMMAND')
        # User-wide quotas include all this user's chats, not just the current scope.
        user_where = (s.app_id, s.tenant_key, s.user_id)
        base = "SELECT COUNT(*) FROM tasks t JOIN principals p ON p.scope=t.scope WHERE p.app_id=? AND p.tenant_key=? AND p.user_id=? "
        pending = c.execute(base+"AND t.state IN ('QUEUED','RUNNING','NEEDS_REVIEW')", user_where).fetchone()[0]
        daily = c.execute(base+"AND t.created>?", (*user_where,time.time()-86400)).fetchone()[0]
        if pending >= self.max_pending or daily >= self.max_daily:
            raise BridgeError('USER_QUOTA_EXCEEDED')
        bot = self.catalog.get(p['bot'])
        snapshot = {'app_id':s.app_id, 'tenant_key':s.tenant_key, 'user_id':s.user_id,
                    'reply_chat_id':s.chat_id, 'source_message_id':msg.message_id,
                    'session_id':p['session_id'], 'bot':bot, 'settings':settings,
                    'config_version':p['version'], 'question':t, 'attachments':[], 'mode':'mock'}
        task_id = uuid.uuid4().hex
        c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)",
                  (task_id, scope, 'QUEUED', json.dumps(snapshot, ensure_ascii=False), time.time()))
        return {'ok':True, 'task_id':task_id, 'text':'已排队（模拟，不访问 Poe）：'+task_id}

def work_once(store: Store) -> bool:
    task = store.claim()
    if not task:
        return False
    snap = task['snapshot']
    if snap['mode'] != 'mock' or snap['bot']['adapter'] != 'mock':
        raise BridgeError('LIVE_ADAPTER_NOT_IMPLEMENTED')
    result = (f"[MOCK / 非 Poe 回答] {snap['bot']['label']}\n"
              f"会话 {snap['session_id'][:8]}；配置 V{snap['config_version']}\n"
              f"已收到：{snap['question'][:500]}")
    store.finish(task['id'], task['lease'], result)
    return True
