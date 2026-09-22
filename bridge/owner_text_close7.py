"""Close one reviewed schema7 text task without executing or refunding it."""
import json
from pathlib import Path
import re
import sqlite3
import time

from .attachment_store import require
from .domain import BridgeError, Scope
from .lock import ProcessLock
from .owner_text_gateway7 import OwnerTextGatewayStore7, check_text_work, text_route
from .poe_text import load_text_policy, text_hash
from .poe_test import fingerprint


def close_text_review7(root, task_id, *, decision):
    require(isinstance(task_id, str) and re.fullmatch('[0-9a-f]{32}', task_id) and
            decision == 'close-without-retry', 'INVALID_REVIEW_DECISION')
    root = Path(root).resolve()
    require((root/'.local/state.sqlite3').is_file(), 'STATE_FILE_MISSING')
    try:
        # Closing never opens a Native session or renews an expired grant.
        # Both locks prevent admission and execution from racing the review.
        with ProcessLock(root/'.local/gateway.lock'), ProcessLock(root/'.local/browser-executor.lock'):
            store = OwnerTextGatewayStore7(root/'.local/state.sqlite3')
            with store.transaction() as c:
                check_text_work(c)
                task = text_route(c, c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
                require(task['state'] == 'NEEDS_REVIEW' and task['result'] is None,
                        'POE_TEXT_CLOSE_STATE_CONFLICT')
                require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone(),
                        'POE_TEXT_CLOSE_WORK_PENDING')
                principals = c.execute('SELECT * FROM principals').fetchall()
                require(len(principals) == 1, 'POE_TEXT_CLOSE_OWNER_CHANGED')
                principal = principals[0]
                policy, owner = load_text_policy(root, principal['app_id'], allow_expired=True)
                require(policy['scope'] == task['scope'] == principal['scope'] and
                        Scope(principal['app_id'], principal['tenant_key'], principal['user_id'], principal['chat_id']).key() == task['scope'] and
                        all(principal[k] == owner[k] for k in ('app_id', 'tenant_key', 'user_id')),
                        'POE_TEXT_CLOSE_OWNER_CHANGED')
                snap = task['snapshot']
                job = c.execute('SELECT * FROM poe_text_jobs WHERE task_id=?', (task_id,)).fetchone()
                session = c.execute('SELECT * FROM poe_text_sessions WHERE id=?', (job['session_id'],)).fetchone()
                grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (job['grant_id'],)).fetchone()
                require(session is not None and grant is not None and session['scope'] == grant['scope'] == task['scope'] and
                        snap.get('session_id') == job['session_id'] and snap.get('grant_id') == grant['id'] and
                        snap.get('policy_hash') == grant['policy_hash'] and
                        1 <= job['ordinal'] <= grant['used'] <= grant['max_messages'],
                        'POE_TEXT_CLOSE_BINDING_CHANGED')
                if policy['grant_id'] == grant['id']:
                    require(fingerprint(policy) == grant['policy_hash'] and
                            policy['max_messages'] == grant['max_messages'], 'POE_TEXT_CLOSE_POLICY_CHANGED')
                execution = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone()
                require(execution is not None and execution['phase'] in ('CLAIMED', 'PREPARED', 'SUBMIT_INTENT', 'SUBMITTED') and
                        execution['answer_hash'] is None and execution['assistant_message_id'] is None,
                        'POE_TEXT_CLOSE_EXECUTION_CONFLICT')
                require(not c.execute('SELECT 1 FROM outbox WHERE id=?', (text_hash('result:'+task_id)[:40],)).fetchone(),
                        'POE_TEXT_CLOSE_RESULT_CONFLICT')
                audit = json.dumps({'action': 'SCHEMA7_TEXT_CLOSED_WITHOUT_RETRY', 'decision': decision,
                    'phase': execution['phase'], 'snapshot_sha256': text_hash(json.dumps(snap, sort_keys=True)),
                    'execution_sha256': text_hash(json.dumps(dict(execution), sort_keys=True)),
                    'poe_resubmitted': False, 'quota_restored': False}, sort_keys=True)
                now = time.time()
                c.execute("UPDATE tasks SET state='CLOSED_UNCONFIRMED',finished=? WHERE id=? AND state='NEEDS_REVIEW'",
                          (now, task_id))
                c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                          ('task', task_id, 'NEEDS_REVIEW', audit, now))
        return {'ok': True, 'state': 'CLOSED_UNCONFIRMED', 'resubmitted': False,
                'quota_restored': False, 'result_queued': False}
    except BridgeError:
        raise
    except (OSError, TypeError, ValueError, KeyError, sqlite3.Error):
        raise BridgeError('POE_TEXT_CLOSE_INVALID') from None
