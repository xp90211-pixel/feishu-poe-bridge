"""Read-only prerequisites for a future idle attachment document binding.

A successful review is a point-in-time local observation, never permission to
replace a document ID or resume a task. No browser/Native operation is exposed.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time

from . import attachment_followup as followup
from .attachment_repository import require
from .attachment_store import AttachmentStore7
from .attachment_transfer import canonical, sha256
from .domain import BridgeError
from .owner_text_gateway7 import OwnerTextGatewayStore7, existing_text_context
from .poe_text import history_hash

FORMAT = 'attachment_idle_refresh_local_review_v1'
CONFIG_FILES = ('access.json', 'poe-text-policy.json',
                'attachment-acceptance.json', 'attachment-followup.json')


def _config_hashes(root):
    root = Path(root)
    result = {}
    for name in CONFIG_FILES:
        path = root / '.local' / name
        identity = AttachmentStore7._path_signature(path)
        with path.open('rb') as stream:
            raw = stream.read(65537)
        require(len(raw) <= 65536 and AttachmentStore7._path_signature(path) == identity,
                'ATTACHMENT_REFRESH_CONFIG_CHANGED')
        result[name] = sha256(raw)
    return result


def _review(store, c, root, task_id, *, pending_refresh_id=None):
    store.require_transaction(c)
    policy, _, grant = existing_text_context(store, c)
    gate, origin, history = followup.context(c, root, policy, pending_refresh_id=pending_refresh_id)
    require(origin.get('refresh_binding') is None, 'ATTACHMENT_REFRESH_ALREADY_ACTIVE')
    require(len(history) < 10, 'ATTACHMENT_REFRESH_HISTORY_LIMIT')
    require(task_id == origin['origin_task_id'], 'ATTACHMENT_REFRESH_ORIGIN_MISMATCH')
    current = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?', (origin['scope'],)).fetchone()
    require(current is not None and current['session_id'] == origin['session_id'],
            'ATTACHMENT_REFRESH_CURRENT_TOPIC_CHANGED')
    require(grant['used'] < grant['max_messages'], 'POE_TEXT_MESSAGE_LIMIT_REACHED')
    # An in-flight or unresolved task must never be rebound, even in another
    # topic. The future binding transaction must repeat these admission checks.
    require(c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW') LIMIT 1").fetchone() is None,
            'ATTACHMENT_REFRESH_WORK_PENDING')
    require(c.execute("SELECT 1 FROM attachment_drafts WHERE state IN ('OPEN','BLOCKED','SEALED') LIMIT 1").fetchone() is None,
            'ATTACHMENT_REFRESH_DRAFT_PENDING')
    require(c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','DELIVERY_UNKNOWN') LIMIT 1").fetchone() is None,
            'ATTACHMENT_REFRESH_RECEIPT_PENDING')
    # A locally completed answer can have a missing or unconfirmed Feishu
    # receipt. Require the exact result row for every retained completed turn.
    completed = c.execute("SELECT t.* FROM tasks t JOIN poe_text_jobs j ON j.task_id=t.id "
                          "WHERE j.session_id=? AND t.state='SUCCEEDED' ORDER BY j.ordinal",
                          (origin['session_id'],)).fetchall()
    require(len(completed) == len(history), 'ATTACHMENT_REFRESH_HISTORY_CHANGED')
    for task in completed:
        receipt = c.execute('SELECT * FROM outbox WHERE id=?', (sha256(('result:' + task['id']).encode())[:40],)).fetchone()
        require(receipt is not None and receipt['state'] == 'SENT' and receipt['content'] == task['result']
                and receipt['scope'] == origin['scope']
                and receipt['chat_id'] == origin['snapshot']['reply_chat_id'],
                'ATTACHMENT_REFRESH_RECEIPT_UNCONFIRMED')
    # A PNG must retain the source identifier from its original completion.
    # Never backfill old completion evidence or infer identity from dimensions.
    files = origin['manifest']['files']
    require(len(files) == 1 and files[0]['mime'] in ('text/plain', 'application/pdf', 'image/png'),
            'ATTACHMENT_REFRESH_PROFILE_UNSUPPORTED')
    if files[0]['mime'] == 'image/png':
        require('png_source' in origin['ui'], 'ATTACHMENT_REFRESH_PNG_SOURCE_REQUIRED')
    return {
        'origin_task_id': origin['origin_task_id'], 'origin_sha256': origin['origin_sha256'],
        'scope': origin['scope'], 'session_id': origin['session_id'],
        'grant_id': origin['grant_id'], 'policy_hash': origin['policy_hash'],
        'case_id': gate['case_id'], 'case_sha256': gate['case_sha256'],
        'opt_in_sha256': sha256(canonical(gate)),
        'target': {'tab_id': origin['tab_id'], 'original_document_id': origin['document_id'],
                   'chat_url': origin['chat_url']},
        'history_hash': history_hash(history), 'completed_turns': len(history),
        'manifest_sha256': sha256(canonical(origin['manifest'])), 'file_count': len(files),
        'origin_ui_sha256': sha256(canonical(origin['ui'])),
        'parameter_version': origin['snapshot']['config_version'],
        'parameters_sha256': sha256(canonical(origin['snapshot']['settings'])),
        'expires_at': gate['expires_at'], 'used_messages': grant['used'],
        'max_messages': grant['max_messages'], 'remaining_messages': grant['max_messages'] - grant['used'],
    }


def inspect(root, task_id):
    result = {'ok': False, 'format': FORMAT, 'read_only': True,
              'local_review_passed': False, 'refresh_resume_enabled': False,
              'browser_verified': False, 'runtime_idle_verified': False,
              'document_binding_changed': False, 'poe_send_enabled': False,
              'file_selection_enabled': False, 'quota_changed': False,
              'automatic_retry': False}
    try:
        require(type(task_id) is str and re.fullmatch('[0-9a-f]{32}', task_id),
                'ATTACHMENT_REFRESH_TASK_ID_INVALID')
        root = Path(root).absolute()
        store = OwnerTextGatewayStore7(root / '.local/state.sqlite3')
        before = _config_hashes(root)
        with closing(store._open('ro')) as c:
            c.execute('PRAGMA query_only=ON')
            c.execute('BEGIN')
            review = _review(store, c, root, task_id)
            require(_config_hashes(root) == before, 'ATTACHMENT_REFRESH_CONFIG_CHANGED')
            require(time.time() < review['expires_at'], 'ATTACHMENT_FOLLOWUP_EXPIRED')
            store.require_transaction(c)
        review['config_sha256'] = before
        result.update(ok=True, code='ATTACHMENT_REFRESH_LOCAL_REVIEW_PASSED', local_review_passed=True,
                      review=review, review_sha256=sha256(canonical(review)),
                      checked_at=time.time(), next_step='NEW_DOCUMENT_PAGE_PROOF_AND_BINDING_REQUIRED')
    except BridgeError as exc:
        result['code'] = exc.code
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, sqlite3.Error):
        result['code'] = 'ATTACHMENT_REFRESH_REVIEW_UNAVAILABLE'
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Inspect local prerequisites only; never resume or replace a document binding.')
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--task-id', required=True)
    args = parser.parse_args(argv)
    result = inspect(args.root, args.task_id)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
