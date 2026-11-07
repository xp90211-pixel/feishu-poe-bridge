"""Daily private topics on the existing SQLite queue/outbox.

The opt-in migration adds tables; it never guesses ownership for old records.
Every topic's model/settings and every task's requester/reply route are frozen.
"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .domain import BridgeError, Scope
from .store import Store
from .lock import ProcessLock


FILE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS daily_files (
 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES daily_batches(id),
 app_id TEXT NOT NULL, source_message_id TEXT NOT NULL, resource_key TEXT NOT NULL,
 resource_type TEXT NOT NULL, name TEXT NOT NULL, mime TEXT NOT NULL,
 declared_size INTEGER, size INTEGER, state TEXT NOT NULL, local_ref TEXT,
 error_code TEXT, created REAL NOT NULL,
 source_index INTEGER NOT NULL DEFAULT 0 CHECK(source_index>=0),
 UNIQUE(app_id,source_message_id,source_index));
'''

# Additive, opt-in migration; no runtime constructor creates indexes on the
# live database. These match measured equality probes and preserve rowid FIFO.
HOT_INDEXES = {
    'daily_outbox_state': ('outbox', 'state'),
    'daily_jobs_session': ('daily_jobs', 'session_id'),
    'daily_files_batch_state': ('daily_files', 'batch_id,state'),
}


def _hot_indexes_present(c):
    return all(c.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone()
               for name in HOT_INDEXES)


def _create_hot_indexes(c):
    for name, (table, columns) in HOT_INDEXES.items():
        c.execute(f'CREATE INDEX IF NOT EXISTS {name} ON {table}({columns})')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS daily_sessions (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, app_id TEXT NOT NULL, tenant_key TEXT NOT NULL,
 user_id TEXT NOT NULL, chat_id TEXT NOT NULL, anchor_id TEXT NOT NULL,
 thread_id TEXT, root_id TEXT, state TEXT NOT NULL, model TEXT NOT NULL,
 parameters TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 poe_url TEXT, last_question_id TEXT, last_answer_id TEXT,
 created REAL NOT NULL, UNIQUE(app_id,tenant_key,thread_id));
CREATE UNIQUE INDEX IF NOT EXISTS daily_poe_conversation ON daily_sessions(poe_url) WHERE poe_url IS NOT NULL;
CREATE TABLE IF NOT EXISTS daily_pending_drafts (
 scope TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES daily_sessions(id));
CREATE TABLE IF NOT EXISTS daily_messages (
 app_id TEXT NOT NULL, message_id TEXT NOT NULL, scope TEXT NOT NULL,
 session_id TEXT REFERENCES daily_sessions(id), direction TEXT NOT NULL,
 receipt TEXT NOT NULL, PRIMARY KEY(app_id,message_id));
CREATE TABLE IF NOT EXISTS daily_defaults (
 scope TEXT PRIMARY KEY, model TEXT NOT NULL, parameters TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS daily_batches (
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES daily_sessions(id),
 scope TEXT NOT NULL, state TEXT NOT NULL, question TEXT NOT NULL DEFAULT '',
 source_message_id TEXT NOT NULL, task_id TEXT UNIQUE, created REAL NOT NULL, spool_ref TEXT,
 requires_confirmation INTEGER NOT NULL DEFAULT 0,
 intake_errors TEXT NOT NULL DEFAULT '[]');
CREATE UNIQUE INDEX IF NOT EXISTS daily_open_batch ON daily_batches(session_id) WHERE state='OPEN';
''' + FILE_SCHEMA + '''
CREATE TABLE IF NOT EXISTS daily_jobs (
 task_id TEXT PRIMARY KEY REFERENCES tasks(id), session_id TEXT NOT NULL REFERENCES daily_sessions(id),
 batch_id TEXT NOT NULL REFERENCES daily_batches(id), phase TEXT NOT NULL,
 document_id TEXT, tab_id INTEGER, parameters_readback TEXT,
 submission_id TEXT, question_id TEXT, answer_id TEXT, error_code TEXT);
CREATE TABLE IF NOT EXISTS daily_outbox (
 id TEXT PRIMARY KEY REFERENCES outbox(id), session_id TEXT REFERENCES daily_sessions(id),
 reply_to TEXT NOT NULL, thread_id TEXT, reply_in_thread INTEGER NOT NULL,
 msg_type TEXT NOT NULL, purpose TEXT NOT NULL, platform_message_id TEXT);
CREATE TABLE IF NOT EXISTS daily_cards (
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES daily_sessions(id),
 scope TEXT NOT NULL, revision INTEGER NOT NULL, nonce TEXT NOT NULL,
 message_id TEXT, state TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS daily_executor (
 id INTEGER PRIMARY KEY CHECK(id=1), task_id TEXT REFERENCES tasks(id),
 tab_id INTEGER, document_id TEXT, clean INTEGER NOT NULL, code TEXT);
INSERT OR IGNORE INTO daily_executor(id,clean) VALUES(1,1);
'''


def require(ok, code):
    if not ok:
        raise BridgeError(code)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


# Poe's @bot syntax can override the topic's frozen model. Ordinary email
# addresses are data; bare @ and full-width ＠ are not bot-route tokens.
_EMAIL = re.compile(r"(?<![A-Za-z0-9.!#$%&'*+/=?^_`{|}~@-])[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?![A-Za-z0-9_@-])")


def has_bot_route(question):
    return re.search(r'@[A-Za-z0-9_.-]', _EMAIL.sub(' ', question)) is not None


def migrate(path, *, backup_directory=None):
    """Caller must hold gateway + browser locks for a live database.

    SQLite backup is completed before the transaction. No legacy rows are
    rewritten, schema6/7 records keep their original owners and audit status.
    """
    path = Path(path)
    require(path.is_file(), 'DAILY_EXISTING_DATABASE_REQUIRED')
    with closing(sqlite3.connect(path)) as db:
        version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        require(version is not None and version[0] in ('6', '7', '8'), 'DAILY_SCHEMA_UNSUPPORTED')
        marker = db.execute("SELECT value FROM meta WHERE key='daily_schema'").fetchone()
        if marker:
            require(marker[0] in ('1', '2') and version[0] == '8', 'DAILY_SCHEMA_UNSUPPORTED')
        if marker and marker[0] == '2' and _hot_indexes_present(db):
            return None
        require(marker is not None or version[0] != '8', 'DAILY_SCHEMA_UNSUPPORTED')
        require(db.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_DATABASE_INVALID')
        directory = Path(backup_directory) if backup_directory else path.parent / 'backups'
        directory.mkdir(parents=True, exist_ok=True)
        backup = directory / ('before-daily-' + uuid.uuid4().hex + '.sqlite3')
        with closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)
            require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
        try:
            if marker and marker[0] == '2':
                db.execute('BEGIN IMMEDIATE')
            elif marker:
                db.execute('BEGIN IMMEDIATE')
                db.execute('ALTER TABLE daily_files RENAME TO daily_files_v1')
                db.execute(FILE_SCHEMA)
                columns = 'id,batch_id,app_id,source_message_id,resource_key,resource_type,name,mime,declared_size,size,state,local_ref,error_code,created'
                # Preserve the previous per-batch order; future inserts use rowid.
                db.execute(f'INSERT INTO daily_files({columns},source_index) SELECT {columns},0 FROM daily_files_v1 ORDER BY created,id')
                require(db.execute(f'SELECT {columns} FROM daily_files_v1 EXCEPT SELECT {columns} FROM daily_files').fetchone() is None,
                        'DAILY_MIGRATION_COPY_FAILED')
                db.execute('ALTER TABLE daily_batches ADD COLUMN requires_confirmation INTEGER NOT NULL DEFAULT 0')
                db.execute("ALTER TABLE daily_batches ADD COLUMN intake_errors TEXT NOT NULL DEFAULT '[]'")
                db.execute('UPDATE daily_batches SET requires_confirmation=1 WHERE EXISTS(SELECT 1 FROM daily_files f WHERE f.batch_id=daily_batches.id)')
                db.execute('DROP TABLE daily_files_v1')
                db.execute("UPDATE meta SET value='2' WHERE key='daily_schema'")
            else:
                db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA)
                db.execute("INSERT INTO meta(key,value) VALUES('daily_schema','2')")
            _create_hot_indexes(db)
            # Prevent an older gateway from claiming the new task format.
            db.execute("UPDATE meta SET value='8' WHERE key='schema_version'")
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return backup


def migrate_live(root):
    root = Path(root)
    require((root / '.local/state.sqlite3').is_file(), 'DAILY_MIGRATION_SOURCE_MISSING')
    with ProcessLock(root / '.local/gateway.lock'), ProcessLock(root / '.local/browser-executor.lock'):
        with closing(sqlite3.connect(root / '.local/state.sqlite3')) as c:
            marker=c.execute("SELECT value FROM meta WHERE key='daily_schema'").fetchone()
            require(c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING') LIMIT 1").fetchone() is None,
                    'DAILY_LEGACY_TASKS_PENDING')
            require(c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING') LIMIT 1").fetchone() is None,
                    'DAILY_LEGACY_DELIVERY_PENDING')
            if marker:
                require(c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING' LIMIT 1").fetchone() is None,
                        'FILE_DOWNLOAD_IN_PROGRESS')
                require(c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1,
                        'DAILY_EXECUTOR_CLEANUP_REQUIRED')
        return migrate(root / '.local/state.sqlite3')


class DailyMaintenanceStore:
    """Only status/stop access during daily1 -> daily2 upgrades, no job API."""
    connect = Store.connect

    def __init__(self, path):
        self.path = str(path)
        require(Path(path).is_file(), 'DAILY_MIGRATION_REQUIRED')
        with closing(self.connect()) as c:
            version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            marker = c.execute("SELECT value FROM meta WHERE key='daily_schema'").fetchone()
            require(version is not None and version[0] == '8' and marker is not None
                    and marker[0] in ('1', '2'), 'DAILY_SCHEMA_UNSUPPORTED')

    @contextmanager
    def transaction(self):
        c = self.connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()


class DailyStore(Store):
    def __init__(self, path):
        # Do not call legacy Store.__init__ (it rejects schema7 and alters meta).
        self.path = str(path)
        require(Path(path).is_file(), 'DAILY_MIGRATION_REQUIRED')
        with closing(self.connect()) as c:
            row = c.execute("SELECT value FROM meta WHERE key='daily_schema'").fetchone()
            require(row is not None and row[0] == '2', 'DAILY_MIGRATION_REQUIRED')
            require(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '8',
                    'DAILY_SCHEMA_UNSUPPORTED')

    @contextmanager
    def transaction(self, *, timeout_ms=10000):
        require(type(timeout_ms) is int and 0 <= timeout_ms <= 10000, 'DAILY_LOCK_TIMEOUT_INVALID')
        c = self.connect()
        try:
            c.execute('PRAGMA busy_timeout=' + str(timeout_ms))
            c.execute('BEGIN IMMEDIATE')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    @staticmethod
    def topic(c, session_id, scope):
        row = c.execute('SELECT * FROM daily_sessions WHERE id=? AND scope=?', (session_id, scope)).fetchone()
        require(row is not None, 'TOPIC_ACCESS_DENIED')
        return dict(row)

    @staticmethod
    def route(c, msg):
        scope = msg.scope.key()
        thread = None
        if msg.thread_id:
            thread = c.execute('SELECT * FROM daily_sessions WHERE app_id=? AND tenant_key=? AND thread_id=?',
                (msg.scope.app_id, msg.scope.tenant_key, msg.thread_id)).fetchone()
            require(thread is not None and thread['scope'] == scope, 'TOPIC_NOT_BOUND')
            require(not msg.root_id or msg.root_id == thread['root_id'], 'TOPIC_ROOT_MISMATCH')
        parent = None
        explicit_ref = msg.parent_id or (msg.root_id if not msg.thread_id else None)
        if explicit_ref:
            link = c.execute('SELECT scope,session_id FROM daily_messages WHERE app_id=? AND message_id=?',
                             (msg.scope.app_id, explicit_ref)).fetchone()
            if link:
                require(link['scope'] == scope, 'TOPIC_ACCESS_DENIED')
                parent = c.execute('SELECT * FROM daily_sessions WHERE id=?', (link['session_id'],)).fetchone()
            # An unknown explicit reference must never fall through to a draft.
            require(thread is not None or parent is not None, 'TOPIC_REFERENCE_UNKNOWN')
        if thread is not None and parent is not None:
            require(thread['id'] == parent['id'], 'TOPIC_REFERENCE_MISMATCH')
        resolved = thread if thread is not None else parent
        if resolved is not None:
            return dict(resolved)
        pending = c.execute('SELECT session_id FROM daily_pending_drafts WHERE scope=?', (scope,)).fetchone()
        return DailyStore.topic(c, pending['session_id'], scope) if pending else None

    @staticmethod
    def create_draft(c, msg, model, parameters):
        scope, sid = msg.scope.key(), uuid.uuid4().hex
        c.execute('INSERT INTO daily_sessions(id,scope,app_id,tenant_key,user_id,chat_id,anchor_id,state,model,parameters,created) '
                  "VALUES(?,?,?,?,?,?,?,'DRAFT',?,?,?)", (sid, scope, msg.scope.app_id, msg.scope.tenant_key,
                    msg.scope.user_id, msg.scope.chat_id, msg.message_id, encoded(model), encoded(parameters), time.time()))
        c.execute('INSERT INTO daily_pending_drafts VALUES(?,?)', (scope, sid))
        return DailyStore.topic(c, sid, scope)

    @staticmethod
    def batch(c, topic, source_message_id):
        row = c.execute("SELECT * FROM daily_batches WHERE session_id=? AND state='OPEN'", (topic['id'],)).fetchone()
        if row is not None:
            return dict(row)
        bid = uuid.uuid4().hex
        c.execute("INSERT INTO daily_batches(id,session_id,scope,state,source_message_id,created) VALUES(?,?,?,'OPEN',?,?)",
                  (bid, topic['id'], topic['scope'], source_message_id, time.time()))
        return dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (bid,)).fetchone())

    @staticmethod
    def emit_daily(c, key, topic, content, *, purpose='notice', msg_type='text', in_thread=None, reply_to=None):
        if msg_type == 'text':
            content = encoded({'text': content})
        else:
            content = encoded(content)
        mid = uuid.uuid5(uuid.NAMESPACE_URL, 'poe-bridge-daily:' + key).hex
        c.execute('INSERT OR IGNORE INTO outbox(id,scope,chat_id,content,created) VALUES(?,?,?,?,?)',
                  (mid, topic['scope'], topic['chat_id'], content, time.time()))
        if in_thread is None:
            in_thread = bool(topic['thread_id'])
        create_root_card = purpose.startswith('card:') and topic.get('state') == 'DRAFT'
        c.execute('INSERT OR IGNORE INTO daily_outbox VALUES(?,?,?,?,?,?,?,NULL)',
                  (mid, topic['id'], '' if create_root_card else reply_to or topic['root_id'] or topic['anchor_id'], topic['thread_id'],
                   int(in_thread), msg_type, purpose))
        return mid

    def queue(self, c, topic, batch, *, seedance_draft=None):
        require(topic['state'] == 'ACTIVE' and topic['thread_id'] and topic['root_id'], 'TOPIC_NOT_STARTED')
        require(batch['state'] == 'OPEN' and batch['question'].strip(), 'QUESTION_REQUIRED')
        from .daily_question import normalize_question
        question=normalize_question(batch['question'])
        if question!=batch['question']:
            batch={**batch,'question':question}
            c.execute('UPDATE daily_batches SET question=? WHERE id=?',(question,batch['id']))
        require(not has_bot_route(batch['question']), 'POE_BOT_MENTION_UNSUPPORTED')
        files = c.execute("SELECT * FROM daily_files WHERE batch_id=? AND state!='REMOVED' ORDER BY rowid",
                          (batch['id'],)).fetchall()
        model, parameters = json.loads(topic['model']), json.loads(topic['parameters'])
        overrides = {}
        if seedance_draft is not None:
            from .daily_seedance_drafts import queue_overrides
            overrides = queue_overrides(c,topic,batch,seedance_draft,list(files))
            parameters = overrides['parameters']
        else:
            require(parameters.get('draft')!='final', 'DAILY_VIDEO_DRAFT_BINDING_INVALID')
        if model.get('profile')=='seedance-25-el-video-v2' and parameters.get('draft') in ('draft','final'):
            from .daily_seedance_drafts import available
            require(available(c), 'DAILY_VIDEO_DRAFT_MIGRATION_REQUIRED')
        from .daily_model_support import require_ready, is_image
        require_ready(c, model)
        from .daily_video_results import is_video, require_generation_ready, require_video_inputs
        if is_video({'model':model}):
            require_video_inputs(model, parameters, list(files))
            require_generation_ready(c, model)
        require(len(files) <= 5, 'FILE_COUNT_REJECTED')
        require(all(f['state'] == 'READY' for f in files), 'FILES_NOT_READY')
        require(all(type(f['size']) is int and 0 <= f['size'] <= 30_000_000 for f in files), 'FILE_SIZE_REJECTED')
        tid = uuid.uuid4().hex
        if files:
            from .daily_files import freeze_batch
            freeze_batch(self, c, topic, batch, tid)
        snap = {'mode':'daily', 'app_id':topic['app_id'], 'tenant_key':topic['tenant_key'], 'user_id':topic['user_id'],
                'reply_chat_id':topic['chat_id'], 'thread_id':topic['thread_id'], 'root_id':topic['root_id'],
                'session_id':topic['id'], 'model':model, 'parameters':parameters,
                'question':batch['question'], 'source_message_id':batch['source_message_id'], 'batch_id':batch['id'],
                'files':[{'id':f['id'], 'name':f['name'], 'size':f['size'], 'mime':f['mime'], 'local_ref':f['local_ref']} for f in files]}
        snap.update(overrides)
        if is_image(snap):
            from .daily_image_results import batch_delivery
            snap['image_delivery'] = batch_delivery(batch)
        c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'QUEUED',?,?)",
                  (tid, topic['scope'], encoded(snap), time.time()))
        c.execute("INSERT INTO daily_jobs(task_id,session_id,batch_id,phase) VALUES(?,?,?,'QUEUED')", (tid, topic['id'], batch['id']))
        c.execute("UPDATE daily_batches SET state='FROZEN',task_id=? WHERE id=? AND state='OPEN'", (tid, batch['id']))
        if seedance_draft is not None:
            from .daily_seedance_drafts import reserve_final
            reserve_final(c,seedance_draft,tid)
        DailyStore.emit_daily(c, 'queued:' + tid, topic, '已排队，完成后会回复到本话题。')
        return tid

    @staticmethod
    def next_eligible(c, *, allow_video=True, allow_video_references=True, allow_new_models=True, allow_images=True):
        """Read-only queue eligibility shared by claim and the browser wake worker."""
        from .daily_model_support import MODELS, IMAGE_MODELS
        from .daily_video_results import VIDEO_MODELS, REFERENCE_PROFILES
        model_placeholders = ','.join('?' for _ in MODELS)
        image_placeholders = ','.join('?' for _ in IMAGE_MODELS)
        video_placeholders = ','.join('?' for _ in VIDEO_MODELS)
        reference_placeholders = ','.join('?' for _ in REFERENCE_PROFILES)
        if c.execute("SELECT 1 FROM meta WHERE key='daily_image_browser_schema' AND value='1'").fetchone():
            if c.execute("SELECT 1 FROM daily_image_reads WHERE state NOT IN ('CLOSED','WAIT_RETRY')").fetchone():
                return None
        if c.execute("SELECT 1 FROM tasks WHERE state='RUNNING'").fetchone():
            return None
        rows=c.execute("SELECT t.*,j.session_id AS daily_topic_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
                "JOIN daily_sessions s ON s.id=j.session_id WHERE t.state='QUEUED' AND s.state='ACTIVE' "
                "AND NOT EXISTS(SELECT 1 FROM daily_jobs earlier JOIN tasks et ON et.id=earlier.task_id "
                "WHERE earlier.session_id=j.session_id AND (et.state IN ('RUNNING','NEEDS_REVIEW') "
                "OR (et.state='QUEUED' AND et.rowid<t.rowid))) "
                "AND NOT EXISTS(SELECT 1 FROM daily_outbox d JOIN outbox o ON o.id=d.id "
                "WHERE d.session_id=j.session_id AND (d.msg_type='file' AND d.purpose='answer' OR d.purpose IN ('video_link','image_link','image_file')) AND o.state!='SENT') "
                f"AND (? OR json_extract(t.snapshot,'$.model.id') NOT IN ({model_placeholders})) "
                f"AND (? OR json_extract(t.snapshot,'$.model.id') NOT IN ({image_placeholders})) "
                f"AND (? OR json_extract(t.snapshot,'$.model.id') NOT IN ({video_placeholders})) "
                f"AND (? OR json_extract(t.snapshot,'$.model.id') NOT IN ({video_placeholders}) "
                f"OR (json_extract(t.snapshot,'$.model.profile') NOT IN ({reference_placeholders}) "
                "AND json_array_length(t.snapshot,'$.files')=0)) "
                'ORDER BY t.rowid', (int(allow_new_models), *MODELS, int(allow_images), *IMAGE_MODELS,
                                    int(allow_video), *VIDEO_MODELS, int(allow_video_references),
                                    *VIDEO_MODELS, *REFERENCE_PROFILES))
        from .daily_delivery import topic_text_delivered
        checked={}
        for row in rows:
            sid=row['daily_topic_id']
            if sid not in checked:checked[sid]=topic_text_delivered(c,sid)
            if checked[sid]:return row
        return None

    def claim(self, seconds=300, validator=None, *, allow_video=True, allow_video_references=True, allow_new_models=True, allow_images=True):
        require(type(seconds) is int and 30 <= seconds <= 7200, 'DAILY_LEASE_INVALID')
        now = time.time()
        with self.transaction() as c:
            if validator is not None:
                validator(c)
            # A live browser holds browser-executor.lock. A stale lease is not
            # proof that the previous page is clean; recovery runs under that lock.
            if c.execute("SELECT 1 FROM tasks WHERE state='RUNNING'").fetchone():
                return None
            row = self.next_eligible(c, allow_video=allow_video, allow_video_references=allow_video_references,
                                     allow_new_models=allow_new_models,allow_images=allow_images)
            if row is None:
                return None
            lease = uuid.uuid4().hex
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?", (lease, now + seconds, row['id']))
            c.execute("UPDATE daily_jobs SET phase='PREPARING' WHERE task_id=?", (row['id'],))
            snap = json.loads(row['snapshot'])
            topic = self.topic(c, snap['session_id'], row['scope'])
            self.emit_daily(c, 'execution-started:' + row['id'], topic,
                            '网页执行端已接单，正在处理本题。')
            snap.update(target_url=topic['poe_url'] or snap['model']['url'],
                        last_question_id=topic['last_question_id'], last_answer_id=topic['last_answer_id'])
            return {**dict(row), 'snapshot':snap, 'state':'RUNNING', 'lease':lease, 'lease_until':now + seconds}

    def claim_delivery(self):
        # This is only an empty-queue optimization. The transaction below
        # reselects and claims atomically, including after competing readers.
        with closing(self.connect()) as c:
            if not c.execute("SELECT 1 FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                             "WHERE o.state='PENDING' LIMIT 1").fetchone():
                return None
        with self.transaction() as c:
            row = c.execute("SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.msg_type,d.purpose "
                "FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state='PENDING' ORDER BY o.rowid LIMIT 1").fetchone()
            if row is None:
                return None
            c.execute("UPDATE outbox SET state='SENDING' WHERE id=?", (row['id'],))
            result = dict(row)
            result['reply_in_thread'] = bool(result['reply_in_thread'])
            return result

    def abandon_start(self,c,topic):
        require(topic['state']=='STARTING' and topic['poe_url'] is None
                and not c.execute('SELECT 1 FROM daily_jobs WHERE session_id=?',(topic['id'],)).fetchone(),
                'DAILY_START_ALREADY_COMPLETED')
        pending=c.execute('SELECT session_id FROM daily_pending_drafts WHERE scope=?',(topic['scope'],)).fetchone()
        require(pending and pending['session_id']==topic['id'],'DAILY_START_PENDING_CHANGED')
        rows=c.execute("SELECT o.id,o.state,o.error_code FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                       "WHERE d.session_id=? AND d.purpose='start_topic' AND o.scope=?",(topic['id'],topic['scope'])).fetchall()
        require(len(rows)==1 and rows[0]['state'] in ('PENDING','SENDING','UNKNOWN','FAILED'), 'DAILY_START_RECEIPT_CHANGED')
        require(not c.execute("SELECT 1 FROM daily_files f JOIN daily_batches b ON b.id=f.batch_id "
                              "WHERE b.session_id=? AND f.state='DOWNLOADING'",(topic['id'],)).fetchone(), 'FILE_DOWNLOAD_IN_PROGRESS')
        before=dict(rows[0])
        if before['state']=='PENDING':
            # Transactionally cancel only a message never claimed by transport.
            c.execute("UPDATE outbox SET state='CANCELLED',error_code='DAILY_START_CANCELLED_BEFORE_SEND' WHERE id=?",(before['id'],))
        c.execute("UPDATE daily_sessions SET state='START_CANCELLED',revision=revision+1 WHERE id=?",(topic['id'],))
        # Retained drafts are deliberately outside automatic terminal cleanup.
        c.execute("UPDATE daily_batches SET state='RETAINED' WHERE session_id=? AND state='OPEN'",(topic['id'],))
        c.execute('DELETE FROM daily_pending_drafts WHERE scope=? AND session_id=?',(topic['scope'],topic['id']))
        c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                  ('topic_start',topic['id'],encoded(before),'abandon-without-retry',time.time()))

    def delivered_receipt(self, item, receipt, *, on_started=None,on_card=None,on_notice=None):
        if item['purpose'] == 'start_topic':
            require(callable(on_started), 'DAILY_START_RECEIPT_HANDLER_REQUIRED')
        with self.transaction() as c:
            row = c.execute("SELECT * FROM outbox WHERE id=? AND state='SENDING'", (item['id'],)).fetchone()
            require(row is not None and receipt.chat_id == row['chat_id'], 'DAILY_DELIVERY_STATE_INVALID')
            if item['session_id'] is None:
                require(item['thread_id'] is None or item['thread_id'] == receipt.thread_id, 'FEISHU_REPLY_THREAD_MISMATCH')
                c.execute("UPDATE outbox SET state='SENT',error_code=NULL WHERE id=?", (item['id'],))
                c.execute('UPDATE daily_outbox SET platform_message_id=? WHERE id=?', (receipt.message_id, item['id']))
                return
            topic = self.topic(c, item['session_id'], row['scope'])
            require(item['thread_id'] is None or item['thread_id'] == receipt.thread_id, 'FEISHU_REPLY_THREAD_MISMATCH')
            if item['purpose'] == 'start_topic':
                require(topic['state'] in ('STARTING','START_CANCELLED') and receipt.thread_id and receipt.root_id,
                        'FEISHU_PRIVATE_THREAD_UNAVAILABLE')
                require(receipt.root_id == topic['root_id'] == item['reply_to'], 'FEISHU_REPLY_ROOT_MISMATCH')
                if topic['state']=='START_CANCELLED':
                    # An in-flight notice may succeed after explicit abandonment.
                    # Record its real route, without activating or moving a draft.
                    c.execute('UPDATE daily_sessions SET thread_id=? WHERE id=?',(receipt.thread_id,topic['id']))
                    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                              ('topic_start',topic['id'],'START_CANCELLED','late-receipt-no-queue',time.time()))
                    topic=self.topic(c,topic['id'],topic['scope'])
                else:
                    c.execute("UPDATE daily_sessions SET state='ACTIVE',thread_id=?,root_id=? WHERE id=?",
                              (receipt.thread_id, receipt.root_id, topic['id']))
                    c.execute('DELETE FROM daily_pending_drafts WHERE session_id=?', (topic['id'],))
                    topic = self.topic(c, topic['id'], topic['scope'])
                    # Binding, first-question queue and receipt commit together.
                    on_started(c, topic)
            c.execute("UPDATE outbox SET state='SENT',error_code=NULL WHERE id=?", (item['id'],))
            c.execute('UPDATE daily_outbox SET platform_message_id=? WHERE id=?', (receipt.message_id, item['id']))
            if item['msg_type']=='file' and item['purpose']=='answer' or item['purpose']=='video_link':
                from .daily_video_results import resume_confirmed_delivery
                resume_confirmed_delivery(c,topic,item['id'])
                topic=self.topic(c,topic['id'],topic['scope'])
            if item['purpose'] in ('image_link','image_file'):
                from .daily_image_results import resume_confirmed_delivery
                resume_confirmed_delivery(c,topic,item['id'])
                topic=self.topic(c,topic['id'],topic['scope'])
            if item['purpose'].startswith('update_card:'):
                require(receipt.message_id == item['reply_to'],'FEISHU_CARD_UPDATE_TARGET_CHANGED')
                if on_card:on_card(c,topic,item,receipt)
                return
            c.execute('INSERT INTO daily_messages VALUES(?,?,?,?,?,?)',
                (topic['app_id'], receipt.message_id, topic['scope'], topic['id'], 'OUT', '{}'))
            if item['purpose'].startswith('card:'):
                c.execute("UPDATE daily_cards SET message_id=? WHERE id=?",
                          (receipt.message_id, item['purpose'][5:]))
                card=c.execute('SELECT state FROM daily_cards WHERE id=?',(item['purpose'][5:],)).fetchone()
                if topic['state'] == 'DRAFT' and topic['root_id'] is None and card['state']=='OPEN':
                    # A new configuration card is posted in the main private
                    # chat. Starting from this root creates a distinct native
                    # thread even when /new was sent inside an older thread.
                    c.execute('UPDATE daily_sessions SET anchor_id=?,root_id=? WHERE id=?',
                              (receipt.message_id, receipt.message_id, topic['id']))
                if on_card:on_card(c,self.topic(c,topic['id'],topic['scope']),item,receipt)
            elif on_notice and item['purpose'] in ('answer','video_link','image_link','image_file','execution_error','notice'):
                # The receipt and its current status card commit together.
                # A restart cannot leave a delivered answer permanently queued
                # in the card or replay the answer to repair its display.
                on_notice(c,topic)

    def recover_execution(self):
        """Called only after acquiring both gateway and browser executor locks."""
        with self.transaction() as c:
            for row in c.execute("SELECT t.id,t.scope,j.phase,j.session_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
                                 "WHERE t.state='RUNNING'").fetchall():
                from .daily_answer_wait import suspend
                if suspend(c,row['id'],'PAUSED_CONNECTION',time.time()):
                    continue
                if row['phase'] in ('INTENT', 'SUBMITTED', 'GENERATED'):
                    c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (row['id'],))
                    c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?", (row['session_id'],))
                    c.execute("UPDATE daily_jobs SET error_code='DAILY_EXECUTION_INTERRUPTED' WHERE task_id=?",(row['id'],))
                    topic=self.topic(c,row['session_id'],row['scope'])
                    self.emit_daily(c,'execution-failed:'+row['id'],topic,
                        ('视频已生成，但文件接收中断，已暂停本话题供核对；不会重新生成。'
                         if row['phase']=='GENERATED' else '本题执行中断且可能已提交，已暂停本话题供核对，不会自动重发。')
                        +'\nDAILY_EXECUTION_INTERRUPTED',
                        purpose='execution_error')
                else:
                    # No submit permit was persisted. The next browser claim
                    # must still perform normal draft/attachment cleanup checks.
                    c.execute("UPDATE tasks SET state='QUEUED',lease=NULL,lease_until=NULL WHERE id=?", (row['id'],))
                    c.execute("UPDATE daily_jobs SET phase='QUEUED',document_id=NULL,tab_id=NULL WHERE task_id=?", (row['id'],))

    def recover_delivery(self):
        # Do not reinterpret historical replies or blindly repeat an uncertain
        # send. An interrupted daily delivery must be reconciled separately.
        with self.transaction() as c:
            c.execute("UPDATE outbox SET state='UNKNOWN',error_code='DELIVERY_INTERRUPTED' WHERE state='SENDING' "
                      'AND id IN (SELECT id FROM daily_outbox)')
            from .daily_video_results import mark_delivery_uncertain
            for row in c.execute("SELECT d.id FROM daily_outbox d JOIN outbox o ON o.id=d.id "
                                 "WHERE (d.msg_type='file' AND d.purpose='answer' OR d.purpose='video_link') AND o.state='UNKNOWN'").fetchall():
                mark_delivery_uncertain(c,row['id'])
            from .daily_image_results import mark_delivery_uncertain as mark_image_uncertain
            for row in c.execute("SELECT d.id FROM daily_outbox d JOIN outbox o ON o.id=d.id "
                                 "WHERE d.purpose IN ('image_link','image_file') AND o.state='UNKNOWN'").fetchall():
                mark_image_uncertain(c,row['id'])

    def delivery_failed(self, item, code):
        require(isinstance(code,str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,95}',code), 'DAILY_ERROR_CODE_INVALID')
        with self.transaction() as c:
            c.execute("UPDATE outbox SET state='UNKNOWN',error_code=? WHERE id=? AND state='SENDING' "
                      'AND id IN (SELECT id FROM daily_outbox)', (code,item['id']))
            if item.get('msg_type')=='file' and item.get('purpose')=='answer' or item.get('purpose')=='video_link':
                from .daily_video_results import mark_delivery_uncertain
                mark_delivery_uncertain(c,item['id'])
            if item.get('purpose') in ('image_link','image_file'):
                from .daily_image_results import mark_delivery_uncertain
                mark_delivery_uncertain(c,item['id'])

    def cancel(self, scope, task_id):
        with self.transaction() as c:
            row = c.execute('SELECT t.*,j.session_id,j.batch_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id '
                            'WHERE t.id=? AND t.scope=?', (task_id, scope.key())).fetchone()
            require(row is not None, 'TASK_ACCESS_DENIED')
            require(row['state'] == 'QUEUED', 'TASK_ALREADY_STARTED_REVIEW_REQUIRED')
            self.cancel_queued(c, task_id, scope.key())
            c.execute("UPDATE daily_batches SET state='CANCELLED' WHERE id=?", (row['batch_id'],))
            return {'ok':True, 'state':'CANCELLED'}
