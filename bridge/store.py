from __future__ import annotations
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import uuid
from .domain import BridgeError

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS principals (
 scope TEXT PRIMARY KEY, app_id TEXT NOT NULL, tenant_key TEXT NOT NULL,
 user_id TEXT NOT NULL, chat_id TEXT NOT NULL, bot TEXT NOT NULL,
 session_id TEXT NOT NULL, settings TEXT NOT NULL, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS inbound (
 app_id TEXT NOT NULL, message_id TEXT NOT NULL, scope TEXT NOT NULL,
 receipt TEXT NOT NULL, PRIMARY KEY(app_id, message_id));
CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, state TEXT NOT NULL,
 snapshot TEXT NOT NULL, result TEXT, lease TEXT, lease_until REAL,
 created REAL NOT NULL, finished REAL);
CREATE INDEX IF NOT EXISTS tasks_scope ON tasks(scope, created);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state, created);
CREATE TABLE IF NOT EXISTS outbox (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, chat_id TEXT NOT NULL,
 content TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING',
 created REAL NOT NULL, error_code TEXT);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO meta VALUES ('schema_version', '1');
CREATE TABLE IF NOT EXISTS review_audit (
 id INTEGER PRIMARY KEY, object_type TEXT NOT NULL, object_id TEXT NOT NULL,
 previous_state TEXT NOT NULL, decision TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runtime_health (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS poe_grants (
 id TEXT PRIMARY KEY, policy_hash TEXT NOT NULL, scope TEXT NOT NULL,
 used INTEGER NOT NULL DEFAULT 0, task_id TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS poe_execution (
 task_id TEXT PRIMARY KEY, phase TEXT NOT NULL, document_id TEXT, tab_id INTEGER,
 permit TEXT, chat_url TEXT, user_message_id TEXT, assistant_message_id TEXT,
 answer_hash TEXT, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS poe_text_grants (
 id TEXT PRIMARY KEY, policy_hash TEXT NOT NULL, scope TEXT NOT NULL,
 max_messages INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS poe_text_sessions (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, chat_url TEXT,
 history TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS poe_text_current (scope TEXT PRIMARY KEY, session_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS poe_text_jobs (
 task_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
 session_id TEXT NOT NULL, target_url TEXT, base_history TEXT,
 UNIQUE(grant_id,ordinal));
CREATE TABLE IF NOT EXISTS poe_text_settings (
 scope TEXT PRIMARY KEY, version INTEGER NOT NULL, settings TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS poe_text_parameter_checks (
 task_id TEXT PRIMARY KEY, config_version INTEGER NOT NULL, expected_hash TEXT NOT NULL,
 observed TEXT NOT NULL, document_id TEXT NOT NULL, tab_id INTEGER NOT NULL,
 checked_at REAL NOT NULL, before_submit_at REAL);
CREATE TABLE IF NOT EXISTS attachment_drafts (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, anchor_message_id TEXT NOT NULL,
 session_id TEXT NOT NULL, bot_id TEXT NOT NULL, parameter_version INTEGER NOT NULL,
 parameters TEXT NOT NULL, question TEXT NOT NULL, state TEXT NOT NULL,
 version INTEGER NOT NULL, created REAL NOT NULL, expires_at REAL NOT NULL,
 confirm_hash TEXT, confirm_expires REAL, manifest TEXT, confirmed_at REAL, error TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS attachment_one_active ON attachment_drafts(scope)
 WHERE state IN ('OPEN','BLOCKED','SEALED');
CREATE TABLE IF NOT EXISTS attachment_files (
 id TEXT PRIMARY KEY, draft_id TEXT NOT NULL REFERENCES attachment_drafts(id),
 app_id TEXT NOT NULL, source_message_id TEXT NOT NULL, file_key TEXT, name TEXT NOT NULL,
 expected_bytes INTEGER, state TEXT NOT NULL, size INTEGER, sha256 TEXT, mime TEXT,
 error TEXT, created REAL NOT NULL, completed REAL, UNIQUE(app_id,source_message_id));
"""

class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        c = self.connect()
        try:
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if not version or version[0] not in ('1', '2', '3', '4', '5', '6'):
                    raise BridgeError("SCHEMA_VERSION_MISMATCH")
            c.executescript(SCHEMA)
            # Additive migration, including Poe intent/grant tables; retain old rows.
            c.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
        finally:
            c.close()
    def connect(self):
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=10000")
        return c

    def require_transaction(self, c):
        if not isinstance(c, sqlite3.Connection) or not c.in_transaction:
            raise BridgeError('STORE_TRANSACTION_REQUIRED')
        databases = c.execute('PRAGMA database_list').fetchall()
        main = [row[2] for row in databases if row[1] == 'main']
        if (len(main) != 1 or Path(main[0]).resolve() != Path(self.path).resolve()
                or any(row[1] not in ('main','temp') for row in databases)
                or c.execute('PRAGMA foreign_keys').fetchone()[0] != 1
                or c.execute('SELECT 1 FROM sqlite_temp_master LIMIT 1').fetchone() is not None):
            raise BridgeError('STORE_TRANSACTION_DATABASE_MISMATCH')
    @contextmanager
    def transaction(self):
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()
    @staticmethod
    def emit(c, key: str, scope: str, chat_id: str, content: str):
        # A stable, short UUID is retained for Feishu send de-duplication.
        mid = hashlib.sha256(key.encode()).hexdigest()[:40]
        c.execute("INSERT OR IGNORE INTO outbox(id,scope,chat_id,content,created) VALUES(?,?,?,?,?)",
                  (mid, scope, chat_id, content, time.time()))
    def claim(self, seconds: int = 60, validator=None):
        now = time.time()
        with self.transaction() as c:
            if validator is not None:
                validator(c)
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE state='RUNNING' AND lease_until < ?", (now,))
            # A possibly submitted live task must be reconciled before more work.
            if c.execute("SELECT 1 FROM tasks WHERE state IN ('RUNNING','NEEDS_REVIEW') LIMIT 1").fetchone():
                return None
            row = c.execute("SELECT * FROM tasks WHERE state='QUEUED' ORDER BY created,id LIMIT 1").fetchone()
            if not row:
                return None
            token = uuid.uuid4().hex
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?",
                      (token, now + seconds, row['id']))
            return {**dict(row), 'state': 'RUNNING', 'lease': token, 'lease_until': now + seconds,
                    'snapshot': json.loads(row['snapshot'])}
    def finish(self, task_id: str, lease: str, result: str, validator=None):
        if not isinstance(result, str) or len(result) > 6000:
            raise BridgeError("INVALID_RESULT")
        with self.transaction() as c:
            if validator is not None:
                validator(c)
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row or row['state'] != 'RUNNING' or row['lease'] != lease:
                raise BridgeError("STALE_EXECUTOR")
            if row['lease_until'] < time.time():
                raise BridgeError("EXPIRED_EXECUTOR")
            snap = json.loads(row['snapshot'])
            c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?",
                      (result, time.time(), task_id))
            self.emit(c, 'result:'+task_id, row['scope'], snap['reply_chat_id'], result)
    def hold_for_review(self, task_id: str, lease: str):
        # A disconnected browser executor must never put its task back in the queue.
        with self.transaction() as c:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=? AND lease=? AND state='RUNNING'",
                      (task_id, lease))
    def claim_delivery(self):
        with self.transaction() as c:
            r = c.execute("SELECT * FROM outbox WHERE state='PENDING' ORDER BY created,id LIMIT 1").fetchone()
            if not r:
                return None
            c.execute("UPDATE outbox SET state='SENDING' WHERE id=?", (r['id'],))
            return dict(r)
    def delivered(self, message_id: str, ok: bool, code: str = ''):
        # Unknown send outcomes are held for inspection, never rerun a Poe task.
        with self.transaction() as c:
            c.execute("UPDATE outbox SET state=?,error_code=? WHERE id=? AND state='SENDING'",
                      ('SENT' if ok else 'DELIVERY_UNKNOWN', code[:64], message_id))
    def recover_delivery(self):
        with self.transaction() as c:
            c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN',error_code='PROCESS_RESTART' WHERE state='SENDING'")
    def recover_execution(self):
        # Only called while the gateway process lock is held. A previous process
        # may have submitted its task, even when its lease has not yet expired.
        with self.transaction() as c:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE state='RUNNING'")
    def set_health(self, value: dict):
        with self.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('gateway',?)", (json.dumps(value),))
    def resolve_review(self, kind: str, object_id: str, decision: str):
        import re
        if kind == 'task':
            table, previous, state = 'tasks', 'NEEDS_REVIEW', 'CLOSED_UNCONFIRMED'
            valid = decision == 'close-without-retry' and re.fullmatch('[0-9a-f]{32}', object_id)
        elif kind == 'delivery':
            table, previous = 'outbox', 'DELIVERY_UNKNOWN'
            state = 'SENT' if decision == 'confirmed-sent' else 'CLOSED_UNCONFIRMED'
            valid = decision in ('confirmed-sent', 'close-without-resend') and re.fullmatch('[0-9a-f]{40}', object_id)
        else:
            raise BridgeError('INVALID_REVIEW_DECISION')
        if not valid:
            raise BridgeError('INVALID_REVIEW_DECISION')
        with self.transaction() as c:
            changed = c.execute(f"UPDATE {table} SET state=? WHERE id=? AND state=?",
                                (state, object_id, previous)).rowcount
            if not changed:
                raise BridgeError('REVIEW_STATE_CONFLICT')
            if kind == 'task':
                c.execute('UPDATE tasks SET finished=? WHERE id=?', (time.time(), object_id))
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      (kind, object_id, previous, decision, time.time()))
        return {'ok': True, 'state': state, 'resubmitted': False}
    def task(self, task_id: str):
        c = self.connect()
        try:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return dict(row) if row else None
        finally:
            c.close()

    def cancel_queued(self, c, task_id, scope):
        return c.execute("UPDATE tasks SET state='CANCELLED',finished=? WHERE id=? AND scope=? AND state='QUEUED'",
                         (time.time(), task_id, scope)).rowcount

    def check_attachment_clear(self, c, draft_id):
        pass  # Schema6 has no consumed attachment-task grants.
