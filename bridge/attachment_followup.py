"""Opt-in continuation of one proved attachment result; no upload or renewal.

All reads and admission join the existing schema7 transaction. The opt-in file
is a capability restriction, not a new grant. Cache eviction is allowed only
because the retained byte manifest and completion journals remain mandatory.
"""
import json
from pathlib import Path
import time

from .attachment_acceptance import load_case, case_profile, AUDIT_TYPE as CASE_AUDIT
from .attachment_completion import _valid_ui
from .attachment_file_selection import observed_result
from .attachment_notices import load_task, DELIVERY_STATES
from .attachment_repository import require, object_json, submission_savepoint
from .attachment_transfer import canonical, sha256
from .domain import BridgeError
from .poe_test import BOT, ENTRY, fingerprint
from .poe_text import OwnerTextService, history_hash, history_valid, text_hash, question_display

FORMAT = 'attachment_text_followup_v1'
CAPABILITY = 'poe_attachment_followup_v1'
PATH = '.local/attachment-followup.json'
CODE = 'ATTACHMENT_FOLLOWUP_BINDING_CHANGED'
JOURNALS = ('attachment_upload_intent', 'attachment_file_selection_intent',
            'attachment_file_selection_result', 'attachment_question_submit_intent',
            'attachment_answer_complete', 'attachment_batch_completed')


def audit(c, task_id, kind):
    rows = c.execute('SELECT * FROM review_audit WHERE object_type=? AND object_id=?',
                     (kind, task_id)).fetchall()
    require(len(rows) == 1, 'ATTACHMENT_FOLLOWUP_EVIDENCE_MISSING')
    return object_json(rows[0]['decision'], CODE)


def result_turn(snapshot, proof, result):
    prefix = '[Poe / ' + BOT + ']\n'
    require(type(result) is str and result.startswith(prefix), CODE)
    require(proof['answer_hash'] == text_hash(result[len(prefix):]), CODE)
    return {'user_message_id': proof['user_message_id'], 'assistant_message_id': proof['assistant_message_id'],
            'question_hash': text_hash(question_display(snapshot['question'])), 'answer_hash': proof['answer_hash']}


def confirmed_origin(c, task_id):
    """Validate retained terminal evidence, including the original byte records."""
    try:
        task, job, grant, draft, scope = load_task(c, task_id)
        require(task['state'] == job['phase'] == 'SUCCEEDED' and draft['state'] == 'COMPLETED'
                and grant['revoked'] == 1, 'ATTACHMENT_FOLLOWUP_ORIGIN_UNCONFIRMED')
        snapshot = object_json(task['snapshot'], CODE)
        proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone()
        require(proof is not None and proof['phase'] == 'ATTACHMENT_COMPLETED',
                'ATTACHMENT_FOLLOWUP_ORIGIN_UNCONFIRMED')
        binding = object_json(job['binding'], CODE)
        journals = {kind: audit(c, task_id, kind) for kind in JOURNALS}
        upload, selected, observed, submitted, completed, finalized = (journals[k] for k in JOURNALS)
        files = [dict(row) for row in c.execute('SELECT * FROM attachment_files WHERE draft_id=? ORDER BY created,id',
                                               (draft['id'],))]
        manifest = object_json(draft['manifest'], CODE)
        byte_manifest = upload['byte_manifest']
        require(snapshot['bot'] == {'id': BOT, 'label': BOT, 'adapter': 'poe_attachment_preview_v1', 'url': ENTRY}
                and snapshot['parameters_schema'] == 1 and manifest['files'] == snapshot['attachments']
                and manifest['question'] == snapshot['question'] and manifest['parameters'] == snapshot['settings']
                and manifest['parameter_version'] == snapshot['config_version']
                and manifest['session_id'] == snapshot['session_id']
                and sha256(canonical(manifest)) == snapshot['manifest_sha256'], CODE)
        require(finalized['snapshot_sha256'] == sha256(canonical(snapshot))
                and finalized['after_draft_sha256'] == sha256(canonical(dict(draft)))
                and finalized['after_files_sha256'] == sha256(canonical(files))
                and finalized['task_id'] == task_id and finalized['draft_id'] == draft['id']
                and finalized['upload_grant_id'] == grant['id']
                and finalized['file_ids'] == [f['id'] for f in snapshot['attachments']], CODE)
        require(len(byte_manifest['files']) == len(snapshot['attachments'])
                and all({k: f[k] for k in ('name', 'size', 'sha256', 'mime')} ==
                        {k: s[k] for k in ('name', 'size', 'sha256', 'mime')}
                        for f, s in zip(byte_manifest['files'], snapshot['attachments']))
                and upload['offer']['manifest_sha256'] == sha256(canonical(byte_manifest))
                and upload['binding_sha256'] == sha256(canonical(binding))
                and upload['request_sha256'] == sha256(canonical(upload['request']))
                and selected['intent_sha256'] == sha256(canonical(upload))
                and observed['selection_sha256'] == sha256(canonical(selected))
                and canonical(observed['request']['result']) == canonical(observed_result())
                and submitted['selection_sha256'] == sha256(canonical(selected))
                and submitted['observation_sha256'] == sha256(canonical(observed))
                and completed['submit_record_sha256'] == sha256(canonical(submitted))
                and finalized['completion_sha256'] == sha256(canonical(completed))
                and finalized['completion_id'] == completed['completion_id'], CODE)
        ui = _valid_ui(completed['request']['ui'], byte_manifest['files'])
        turn = result_turn(snapshot, proof, task['result'])
        require(history_valid([turn]) and completed['history'] == [turn]
                and completed['result'] == task['result'] and proof['chat_url'] == ui['chat_url']
                and proof['user_message_id'] == ui['user_message_id']
                and proof['assistant_message_id'] == ui['assistant_message_id']
                and proof['answer_hash'] == text_hash(ui['answer'])
                and proof['document_id'] == binding['document_id'] == completed['request']['document_id']
                and proof['tab_id'] == binding['tab_id'] == completed['request']['tab_id']
                and binding['scope'] == scope.key() and binding['task_id'] == task_id
                and binding['sealed_manifest_sha256'] == snapshot['manifest_sha256']
                and completed['request']['submit_id'] == submitted['permit']['submit_id']
                and completed['request']['first_observation_sha256'] == sha256(canonical(ui)), CODE)
        parameter = c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?', (task_id,)).fetchone()
        require(parameter is not None and parameter['config_version'] == snapshot['config_version']
                and parameter['expected_hash'] == fingerprint(snapshot['settings'])
                and json.loads(parameter['observed']) == snapshot['settings']
                and parameter['document_id'] == proof['document_id'] and parameter['tab_id'] == proof['tab_id']
                and parameter['before_submit_at'] == submitted['created_ms'] / 1000, CODE)
        outbox = c.execute('SELECT * FROM outbox WHERE id=?', (completed['outbox_id'],)).fetchone()
        require(outbox is not None and outbox['content'] == task['result'] and outbox['scope'] == task['scope']
                and outbox['chat_id'] == snapshot['reply_chat_id'] and outbox['state'] in DELIVERY_STATES, CODE)
        ordinal = dict(c.execute('SELECT * FROM poe_text_jobs WHERE task_id=?', (task_id,)).fetchone())
        require(json.loads(ordinal['base_history']) == [] and ordinal['target_url'] == ENTRY, CODE)
        # Mutable delivery state is intentionally excluded; no delivery retry can
        # change this committed result or invoke Poe again.
        digest = sha256(canonical({'task': dict(task), 'job': dict(job), 'draft': dict(draft),
            'grant': dict(grant), 'files': files, 'proof': dict(proof), 'ordinal': ordinal,
            'parameter': dict(parameter), 'journals': journals}))
        return {'origin_task_id': task_id, 'origin_sha256': digest, 'scope': task['scope'],
            'session_id': snapshot['session_id'], 'grant_id': snapshot['grant_id'],
            'policy_hash': snapshot['policy_hash'], 'snapshot': snapshot,
            'chat_url': proof['chat_url'], 'tab_id': proof['tab_id'], 'document_id': proof['document_id'],
            'manifest': byte_manifest, 'ui': ui, 'history': [turn]}
    except BridgeError:
        raise
    except (KeyError, TypeError, ValueError, IndexError):
        raise BridgeError(CODE) from None


def checked_history(c, origin):
    session = c.execute('SELECT * FROM poe_text_sessions WHERE id=?', (origin['session_id'],)).fetchone()
    require(session is not None and session['scope'] == origin['scope']
            and session['chat_url'] == origin['chat_url'], CODE)
    require(c.execute('SELECT 1 FROM poe_text_sessions WHERE chat_url=? AND id<>?',
                      (origin['chat_url'], origin['session_id'])).fetchone() is None, CODE)
    history = json.loads(session['history'])
    require(history_valid(history) and history[:1] == origin['history'], 'ATTACHMENT_FOLLOWUP_HISTORY_CHANGED')
    unresolved = c.execute("SELECT t.state,p.phase FROM tasks t JOIN poe_text_jobs j ON j.task_id=t.id "
        "LEFT JOIN poe_execution p ON p.task_id=t.id WHERE j.session_id=? AND t.state NOT IN ('SUCCEEDED','QUEUED','RUNNING')",
        (origin['session_id'],)).fetchall()
    require(all(r['state'] == 'CANCELLED' and r['phase'] is None for r in unresolved),
            'ATTACHMENT_FOLLOWUP_HISTORY_UNCONFIRMED')
    completed = c.execute("SELECT t.*,j.base_history FROM tasks t JOIN poe_text_jobs j ON j.task_id=t.id "
        "WHERE j.session_id=? AND t.state='SUCCEEDED' AND t.id<>? ORDER BY j.ordinal",
        (origin['session_id'], origin['origin_task_id'])).fetchall()
    require(len(completed) == len(history) - 1, 'ATTACHMENT_FOLLOWUP_HISTORY_CHANGED')
    from . import attachment_refresh_records as refresh
    records = refresh.read(c, origin['origin_task_id'])
    for index, task in enumerate(completed, 1):
        snap = object_json(task['snapshot'], CODE)
        link = snap.get('attachment_followup', {})
        expected_document = origin['document_id']
        if link.get('format') == refresh.FOLLOWUP_FORMAT:
            binding = refresh.binding(c, origin, history[:index])
            require(binding is not None and link.get('capability') == refresh.FOLLOWUP_CAPABILITY and
                    link.get('binding_id') == binding['id'] and link.get('binding_sha256') == binding['sha256'] and
                    type(link.get('binding_generation')) is int and link['binding_generation'] == 1 and
                    link.get('opt_in_sha256') == binding['review']['opt_in_sha256'], CODE)
            expected_document = binding['document_id']
        else:
            require(link.get('format') == FORMAT and link.get('capability') == CAPABILITY and
                    not any(k in link for k in ('binding_id', 'binding_sha256', 'binding_generation')), CODE)
            require(records is None or 'ACTIVE' not in records or
                    index < records['INTENT']['review']['completed_turns'], CODE)
        proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task['id'],)).fetchone()
        require(link.get('origin_sha256') == origin['origin_sha256'] and link.get('origin_task_id') == origin['origin_task_id']
                and link.get('history') == history[:index] and json.loads(task['base_history']) == history[:index]
                and task['scope'] == origin['scope'] and snap['session_id'] == origin['session_id']
                and snap['settings'] == origin['snapshot']['settings']
                and snap['config_version'] == origin['snapshot']['config_version']
                and proof is not None and proof['phase'] == 'COMPLETED' and proof['chat_url'] == origin['chat_url']
                and link.get('document_id') == expected_document and proof['document_id'] == expected_document
                and proof['tab_id'] == origin['tab_id']
                and history[index] == result_turn(snap, proof, task['result']), 'ATTACHMENT_FOLLOWUP_HISTORY_CHANGED')
        for stage in ('prepare', 'submit_intent'):
            record = audit(c, task['id'], 'attachment_followup_' + stage)
            require(record['evidence'] == page_evidence({**link, 'ui': origin['ui']}) and
                    record['document_id'] == expected_document and record['tab_id'] == origin['tab_id'], CODE)
    return history


def load_opt_in(root):
    path = Path(root) / PATH
    if not path.exists():
        return None
    try:
        require(not path.is_symlink() and path.stat().st_size <= 4096, 'ATTACHMENT_FOLLOWUP_OPT_IN_INVALID')
        value = json.loads(path.read_text(encoding='utf-8'))
        require(type(value) is dict and set(value) == {'format', 'enabled', 'origin_task_id', 'origin_sha256',
            'case_id', 'case_sha256', 'scope', 'session_id', 'grant_id', 'policy_hash', 'expires_at'}
            and value['format'] == FORMAT and value['enabled'] is True, 'ATTACHMENT_FOLLOWUP_OPT_IN_INVALID')
        return value
    except (OSError, ValueError, TypeError):
        raise BridgeError('ATTACHMENT_FOLLOWUP_OPT_IN_INVALID') from None


def current_enabled(c, root, policy):
    gate = load_opt_in(root)
    current = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?', (policy['scope'],)).fetchone()
    if gate is None or current is None or current['session_id'] != gate['session_id']:
        return False
    try:
        context(c, root, policy, session_id=current['session_id'])
    except BridgeError as exc:
        # A gateway may start to report the pause or accept /new, but admission
        # still calls context directly and cannot use an unconfirmed binding.
        if exc.code in ('ATTACHMENT_REFRESH_CONFIRMATION_REQUIRED', 'ATTACHMENT_REFRESH_CLOSED_UNCONFIRMED'):
            return False
        raise
    return True


def context(c, root, policy, *, session_id=None, pending_refresh_id=None):
    gate = load_opt_in(root)
    require(gate is not None, 'POE_TEXT_ATTACHMENT_TOPIC_USE_NEW')
    case, checksum = load_case(root)
    origin = confirmed_origin(c, gate['origin_task_id'])
    require(all(gate[k] == origin[k] for k in ('origin_task_id', 'origin_sha256', 'scope', 'session_id', 'grant_id', 'policy_hash'))
            and gate['case_id'] == case['case_id'] and gate['case_sha256'] == checksum
            and gate['scope'] == case['scope'] == policy['scope']
            and gate['grant_id'] == case['grant_id'] == policy['grant_id']
            and gate['policy_hash'] == case['policy_sha256'] == fingerprint(policy)
            and gate['expires_at'] == min(case['expires_at'], policy['expires_at'])
            and (session_id is None or gate['session_id'] == session_id), CODE)
    require(time.time() < gate['expires_at'], 'ATTACHMENT_FOLLOWUP_EXPIRED')
    case_record = audit(c, case['case_id'], CASE_AUDIT)
    require(case_record['task_id'] == origin['origin_task_id'] and case_record['case_sha256'] == checksum
            and case_record['snapshot_sha256'] == sha256(canonical(origin['snapshot'])), CODE)
    history = checked_history(c, origin)
    from .attachment_refresh_records import binding
    refreshed = binding(c, origin, history, pending_id=pending_refresh_id)
    if refreshed is not None:
        from .attachment_refresh_review import _config_hashes
        require(_config_hashes(root) == refreshed['review']['config_sha256'], 'ATTACHMENT_REFRESH_CONFIG_CHANGED')
        origin = {**origin, 'refresh_binding': refreshed}
    return gate, origin, history


def configure(root, task_id):
    """Explicit local opt-in for an already completed case. Never overwrites."""
    from .owner_text_gateway7 import OwnerTextGatewayStore7, existing_text_context
    root = Path(root)
    store = OwnerTextGatewayStore7(root / '.local/state.sqlite3')
    with store.transaction() as c:
        policy, _, grant = existing_text_context(store, c)
        case, checksum = load_case(root)
        origin = confirmed_origin(c, task_id)
        from .attachment_refresh_records import read
        require(read(c, task_id) is None, 'ATTACHMENT_REFRESH_ALREADY_RECORDED')
        require(origin['scope'] == policy['scope'] and origin['grant_id'] == policy['grant_id']
                and origin['policy_hash'] == fingerprint(policy) and case['grant_id'] == policy['grant_id']
                and case['scope'] == policy['scope'] and case['policy_sha256'] == fingerprint(policy), CODE)
        require(grant['used'] < grant['max_messages'], 'POE_TEXT_MESSAGE_LIMIT_REACHED')
        require(c.execute("SELECT 1 FROM tasks WHERE state IN ('RUNNING','QUEUED','NEEDS_REVIEW')").fetchone() is None,
                'ATTACHMENT_FOLLOWUP_PENDING_WORK')
        current = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?', (policy['scope'],)).fetchone()
        require(current['session_id'] == origin['session_id'], CODE)
        require(audit(c, case['case_id'], CASE_AUDIT)['task_id'] == task_id, CODE)
        checked_history(c, origin)
        value = {'format': FORMAT, 'enabled': True, 'case_id': case['case_id'], 'case_sha256': checksum,
            'expires_at': min(case['expires_at'], policy['expires_at']),
            **{k: origin[k] for k in ('origin_task_id', 'origin_sha256', 'scope', 'session_id', 'grant_id', 'policy_hash')}}
        path = root / PATH
        require(not path.exists(), 'ATTACHMENT_FOLLOWUP_OPT_IN_EXISTS')
        with path.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(canonical(value).decode())
        return {'ok': True, 'format': FORMAT, 'origin_task_id': task_id, 'file_profile': case_profile(case),
                'poe_sent': False, 'quota_changed': False, 'expires_at': value['expires_at']}


def enqueue(service, c, msg, principal, session_id):
    with submission_savepoint(c):
        root = Path(service.store.path).resolve().parent.parent
        gate, origin, history = context(c, root, service.policy, session_id=session_id)
        require(msg.source_kind in (None, 'text'), 'ATTACHMENT_FOLLOWUP_PLAIN_TEXT_REQUIRED')
        require(c.execute("SELECT 1 FROM poe_text_jobs j JOIN tasks t ON t.id=j.task_id WHERE j.session_id=? "
            "AND t.state IN ('QUEUED','RUNNING','NEEDS_REVIEW')", (session_id,)).fetchone() is None,
            'ATTACHMENT_FOLLOWUP_PENDING_WORK')
        result = OwnerTextService._act(service, c, msg, principal)
        require(result.get('ok') and result.get('task_id'), CODE)
        row = c.execute('SELECT snapshot FROM tasks WHERE id=?', (result['task_id'],)).fetchone()
        snapshot = object_json(row[0], CODE)
        snapshot.update(settings=origin['snapshot']['settings'], config_version=origin['snapshot']['config_version'],
                        attachment_followup=make_link(gate, origin, history, session_id))
        c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (canonical(snapshot).decode(), result['task_id']))
        return result


def make_link(gate, origin, history, session_id):
    link = {'format': FORMAT, 'capability': CAPABILITY, 'opt_in_sha256': sha256(canonical(gate)),
        'origin_task_id': origin['origin_task_id'], 'origin_sha256': origin['origin_sha256'],
        'session_id': session_id, 'history': history, 'chat_url': origin['chat_url'],
        'document_id': origin['document_id'], 'tab_id': origin['tab_id'], 'manifest': origin['manifest'],
        'question': origin['snapshot']['question'], 'ui': origin['ui']}
    if origin.get('refresh_binding') is not None:
        from .attachment_refresh_records import FOLLOWUP_FORMAT, FOLLOWUP_CAPABILITY
        binding = origin['refresh_binding']
        link.update(format=FOLLOWUP_FORMAT, capability=FOLLOWUP_CAPABILITY, document_id=binding['document_id'],
                    binding_id=binding['id'], binding_sha256=binding['sha256'], binding_generation=1)
    return link


def validate_task(c, root, policy, task):
    snap = task['snapshot']
    gate, origin, history = context(c, root, policy, session_id=snap['session_id'])
    link = snap.get('attachment_followup')
    expected = make_link(gate, origin, history, snap['session_id'])
    require(canonical(link) == canonical(expected) and snap['settings'] == origin['snapshot']['settings']
            and snap['config_version'] == origin['snapshot']['config_version'], CODE)
    return link


def page_evidence(link):
    value = {'format': link['capability'], 'origin_task_id': link['origin_task_id'], 'origin_sha256': link['origin_sha256'],
            'manifest_sha256': sha256(canonical(link['manifest'])), 'history_hash': history_hash(link['history']),
            'ui': link['ui']}
    if link['format'] != FORMAT:
        from .attachment_refresh_records import FOLLOWUP_FORMAT, FOLLOWUP_CAPABILITY
        require(link['format'] == FOLLOWUP_FORMAT and link['capability'] == FOLLOWUP_CAPABILITY, CODE)
        value.update(binding_id=link['binding_id'], binding_sha256=link['binding_sha256'], binding_generation=1)
    return value


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Explicit opt-in for a proved attachment continuation; no browser actions.')
    parser.add_argument('--root', required=True)
    parser.add_argument('--task-id', required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(configure(args.root, args.task_id), ensure_ascii=False))
    except BridgeError as exc:
        print(json.dumps({'ok': False, 'code': exc.code})); return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
