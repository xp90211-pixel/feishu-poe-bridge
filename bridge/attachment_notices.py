"""Frozen-route attachment review notices; caller owns the transaction.

Stopping already consumed work does not need fresh upload permission. Only the
original durable owner/route is used, even when live policy or access is revoked.
No files, new grants, browser actions or network delivery are performed here.
"""
import json
import re
import time

from .attachment_transfer import canonical, sha256
from .domain import BridgeError, Scope

RUNNING_PHASES = {'BOUND', 'TRANSFERRING', 'BYTES_TRANSFERRED', 'UPLOAD_INTENT',
                  'FILE_SELECTION_INTENT', 'FILE_CARDS_OBSERVED', 'QUESTION_SUBMIT_INTENT'}
DELIVERY_STATES = {'PENDING', 'SENDING', 'SENT', 'DELIVERY_UNKNOWN', 'CLOSED_UNCONFIRMED'}


def require(value, code):
    if not value: raise BridgeError(code)


def _object(value, code):
    try:
        require(type(value) is str and len(value) <= 16000, code)
        result = json.loads(value)
        require(type(result) is dict, code)
        canonical(result)
        return result
    except (ValueError, TypeError, UnicodeError):
        raise BridgeError(code) from None


def load_task(c, task_id):
    """Validate persisted ownership without reading a possibly expired policy."""
    require(type(task_id) is str and re.fullmatch('[0-9a-f]{32}', task_id), 'ATTACHMENT_LIFECYCLE_TASK_INVALID')
    task = c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
    job = c.execute('SELECT * FROM attachment_upload_jobs WHERE task_id=?', (task_id,)).fetchone()
    require(task is not None and job is not None, 'ATTACHMENT_LIFECYCLE_TASK_INVALID')
    snap = _object(task['snapshot'], 'ATTACHMENT_LIFECYCLE_TASK_INVALID')
    require(sha256(canonical(snap)) == job['snapshot_sha256'] and snap.get('mode') == 'poe_owner_attachment_preview',
            'ATTACHMENT_LIFECYCLE_TASK_INVALID')
    principal = c.execute('SELECT * FROM principals WHERE scope=?', (task['scope'],)).fetchone()
    require(principal is not None and all(snap.get(k) == principal[k] for k in ('app_id', 'tenant_key', 'user_id'))
            and snap.get('reply_chat_id') == principal['chat_id'], 'ATTACHMENT_LIFECYCLE_OWNER_CHANGED')
    scope = Scope(principal['app_id'], principal['tenant_key'], principal['user_id'], principal['chat_id'])
    require(scope.key() == task['scope'], 'ATTACHMENT_LIFECYCLE_OWNER_CHANGED')
    grant = c.execute('SELECT * FROM attachment_upload_grants WHERE id=?', (job['upload_grant_id'],)).fetchone()
    ordinal = c.execute('SELECT * FROM poe_text_jobs WHERE task_id=?', (task_id,)).fetchone()
    text_grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (snap.get('grant_id'),)).fetchone()
    draft = c.execute('SELECT * FROM attachment_drafts WHERE id=?', (snap.get('draft_id'),)).fetchone()
    require(grant is not None and ordinal is not None and text_grant is not None and draft is not None,
            'ATTACHMENT_LIFECYCLE_BINDING_CHANGED')
    require(grant['consumed_task_id'] == task_id and grant['id'] == snap.get('upload_grant_id')
            and grant['draft_id'] == draft['id'] and grant['manifest_sha256'] == snap.get('manifest_sha256')
            and grant['text_grant_id'] == ordinal['grant_id'] == text_grant['id'] == snap.get('grant_id')
            and grant['scope'] == text_grant['scope'] == draft['scope'] == task['scope']
            and grant['policy_hash'] == text_grant['policy_hash'] == snap.get('policy_hash')
            and ordinal['session_id'] == draft['session_id'] == snap.get('session_id')
            and 1 <= ordinal['ordinal'] <= text_grant['used'] <= text_grant['max_messages'],
            'ATTACHMENT_LIFECYCLE_BINDING_CHANGED')
    return task, job, grant, draft, scope


def message(state):
    return {'CANCELLED': '附件任务已取消；次数不恢复，本机缓存等待后台清理。',
            'NEEDS_REVIEW': '附件任务已暂停并进入核对；不会自动重试，次数不恢复。',
            'CLOSED_UNCONFIRMED': '附件任务已关闭为未确认；不会自动重试，次数不恢复，本机缓存等待后台清理。'}[state]


def notice(store, c, task_id, scope, state, *, create=False):
    store.require_transaction(c)
    key = 'attachment-lifecycle:' + task_id + ':' + state
    mid = sha256(key.encode())[:40]
    text = message(state)
    row = c.execute('SELECT * FROM outbox WHERE id=?', (mid,)).fetchone()
    if create:
        # A transition is never a repair/re-send of an earlier receipt. Its
        # state and first notice must be committed together, or not at all.
        require(row is None, 'ATTACHMENT_LIFECYCLE_RECEIPT_CHANGED')
        store.emit(c, key, scope.key(), scope.chat_id, text)
        row = c.execute('SELECT * FROM outbox WHERE id=?', (mid,)).fetchone()
    require(row is not None and row['scope'] == scope.key() and row['chat_id'] == scope.chat_id
            and row['content'] == text and row['state'] in DELIVERY_STATES, 'ATTACHMENT_LIFECYCLE_RECEIPT_CHANGED')
    return mid


def check_review(store, c, rows):
    task, job, grant, _, scope = rows
    require(task['state'] == job['phase'] == 'NEEDS_REVIEW' and grant['revoked'] == 1,
            'ATTACHMENT_LIFECYCLE_STATE_CONFLICT')
    audit = c.execute("SELECT * FROM review_audit WHERE object_id=? AND object_type IN "
                      "('attachment_transfer','attachment_lifecycle') ORDER BY id DESC LIMIT 1", (task['id'],)).fetchone()
    require(audit is not None and audit['previous_state'] == 'RUNNING', 'ATTACHMENT_LIFECYCLE_AUDIT_CHANGED')
    decision = audit['decision']
    if audit['object_type'] == 'attachment_lifecycle':
        detail = _object(decision, 'ATTACHMENT_LIFECYCLE_AUDIT_CHANGED')
        require(set(detail) == {'action', 'previous_phase', 'state', 'quota_restored', 'poe_resubmitted'}
                and detail['previous_phase'] in RUNNING_PHASES and detail['state'] == 'NEEDS_REVIEW'
                and detail['quota_restored'] is False and detail['poe_resubmitted'] is False,
                'ATTACHMENT_LIFECYCLE_AUDIT_CHANGED')
        decision = detail['action']
    require(decision == job['error'] and type(decision) is str
            and re.fullmatch('[A-Z][A-Z0-9_]{0,63}', decision), 'ATTACHMENT_LIFECYCLE_AUDIT_CHANGED')
    notice(store, c, task['id'], scope, 'NEEDS_REVIEW')


def check_pending_reviews(store, c, scope=None):
    query = ("SELECT t.id FROM tasks t JOIN attachment_upload_jobs j ON j.task_id=t.id "
             "WHERE t.state='NEEDS_REVIEW'")
    params = ()
    if scope is not None: query += ' AND t.scope=?'; params = (scope,)
    for row in c.execute(query, params).fetchall(): check_review(store, c, load_task(c, row['id']))


def hold(store, c, rows, code, *, source='attachment_transfer'):
    store.require_transaction(c)
    require(source in ('attachment_transfer', 'attachment_lifecycle') and type(code) is str
            and re.fullmatch('[A-Z][A-Z0-9_]{0,63}', code), 'ATTACHMENT_ERROR_CODE_INVALID')
    task, job, grant, _, scope = rows
    if task['state'] == 'NEEDS_REVIEW':
        check_review(store, c, rows)
        return False
    require(task['state'] == 'RUNNING' and job['phase'] in RUNNING_PHASES, 'ATTACHMENT_RECOVERY_STATE_CONFLICT')
    c.execute("UPDATE tasks SET state='NEEDS_REVIEW',finished=NULL WHERE id=?", (task['id'],))
    c.execute("UPDATE attachment_upload_jobs SET phase='NEEDS_REVIEW',error=?,updated=? WHERE task_id=?",
              (code, time.time(), task['id']))
    c.execute('UPDATE attachment_upload_grants SET revoked=1 WHERE id=?', (grant['id'],))
    decision = code if source == 'attachment_transfer' else canonical({
        'action': code, 'previous_phase': job['phase'], 'state': 'NEEDS_REVIEW',
        'quota_restored': False, 'poe_resubmitted': False}).decode()
    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
              (source, task['id'], task['state'], decision, time.time()))
    notice(store, c, task['id'], scope, 'NEEDS_REVIEW', create=True)
    return True
