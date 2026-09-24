"""Explicit release of a lost, reviewed video document; never replay a task.

This maintenance path requires an already audited original-link delivery,
Normal profile exit and no dedicated process or child. It records loss of the
document, not successful page cleanup. The old task/topic stay paused forever
unless separately reviewed; only the shared executor and one browser start
are released. An interrupted start cannot consume the permit again.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .daily_execution import TOKEN, DOCUMENT, MESSAGE, CHAT, matches
from .daily_headless import read_health
from .daily_store import encoded, require
from .daily_video_links import SOURCE, link_text
from .lock import ProcessLock

ERROR = 'DAILY_VIDEO_LAYOUT_PLAYER_A1_P0_V0_C0_S1_R0'
RELEASED = 'DAILY_HEADLESS_LOST_DOCUMENT_RELEASED'
KEY = 'daily_headless_review_restart'
OBJECT = 'headless_lost_document'
DECISION = 'release-lost-document-without-retry'


def binding(store, c, task_id, *, released=False):
    require(matches(TOKEN, task_id), 'DAILY_HEADLESS_REVIEW_TASK_INVALID')
    task = c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
    job = c.execute('SELECT * FROM daily_jobs WHERE task_id=?', (task_id,)).fetchone()
    require(task and job and task['state'] == job['phase'] == 'NEEDS_REVIEW'
            and job['error_code'] == ERROR and matches(TOKEN, job['submission_id'])
            and matches(DOCUMENT, job['document_id']) and type(job['tab_id']) is int
            and job['question_id'] is None and job['answer_id'] is None,
            'DAILY_HEADLESS_REVIEW_CHECKPOINT_CHANGED')
    topic = store.topic(c, job['session_id'], task['scope'])
    batch = c.execute('SELECT * FROM daily_batches WHERE id=?', (job['batch_id'],)).fetchone()
    executor = c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone()
    snap = json.loads(task['snapshot'])
    require(topic['state'] == 'REVIEW' and batch and batch['state'] == 'NEEDS_REVIEW'
            and snap['model']['id'] == 'Gemini-Omni-1.1-Flash' and snap['files'] == []
            and not c.execute('SELECT 1 FROM daily_files WHERE batch_id=?', (job['batch_id'],)).fetchone()
            and not c.execute('SELECT 1 FROM daily_video_results WHERE task_id=?', (task_id,)).fetchone(),
            'DAILY_HEADLESS_REVIEW_RESULT_CHANGED')
    require(executor and executor['task_id'] == task_id and executor['tab_id'] == job['tab_id']
            and executor['document_id'] == job['document_id'] and executor['clean'] == int(released)
            and (not released or executor['code'] == RELEASED), 'DAILY_HEADLESS_REVIEW_EXECUTOR_CHANGED')
    current = {'task': dict(task), 'job': dict(job), 'topic': topic,
               'batch': dict(batch), 'executor': dict(executor)}
    audits = c.execute("SELECT id,previous_state FROM review_audit WHERE object_type='video_observed_link' "
        "AND object_id=? AND decision='operator-observed-original-link-once'", (task_id,)).fetchall()
    require(len(audits) == 1, 'DAILY_HEADLESS_REVIEW_LINK_AUDIT_REQUIRED')
    saved = json.loads(audits[0]['previous_state'])
    before = saved.get('binding', {})
    expected = {**before, 'executor': {**before.get('executor', {}), 'clean': 1, 'code': RELEASED}} if released else before
    require(current == expected, 'DAILY_HEADLESS_REVIEW_BINDING_CHANGED')
    proof = saved.get('observation', {})
    require(saved.get('observation_is_new_document') is True and proof.get('ok') is True
            and matches(CHAT, proof.get('page_url')) and matches(MESSAGE, proof.get('question_id'))
            and matches(MESSAGE, proof.get('answer_id')) and proof['question_id'] != proof['answer_id']
            and proof.get('question') == snap['question'] and matches(SOURCE, proof.get('source'))
            and proof.get('credentials') == 'omit' and proof.get('redirect') == 'error'
            and proof.get('status') == 200 and proof.get('mime') == 'video/mp4'
            and proof.get('same_binding_after') is True, 'DAILY_HEADLESS_REVIEW_LINK_AUDIT_REQUIRED')
    mid = uuid.uuid5(uuid.NAMESPACE_URL, 'poe-bridge-daily:observed-original-video-link:' + task_id).hex
    receipt = c.execute('SELECT o.*,d.session_id,d.thread_id,d.reply_to,d.reply_in_thread,d.msg_type,d.purpose,'
        'd.platform_message_id FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.id=?', (mid,)).fetchone()
    require(receipt and receipt['state'] == 'SENT' and receipt['platform_message_id']
            and receipt['scope'] == topic['scope'] and receipt['chat_id'] == topic['chat_id']
            and receipt['session_id'] == topic['id'] and receipt['thread_id'] == topic['thread_id']
            and receipt['reply_to'] == topic['root_id'] and receipt['reply_in_thread'] == 1
            and receipt['msg_type'] == 'text' and receipt['purpose'] == 'video_observed_link'
            and json.loads(receipt['content']) == {'text': link_text(proof['source'])},
            'DAILY_HEADLESS_REVIEW_DELIVERY_UNCONFIRMED')
    return current


def idle(c):
    require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()
            and not c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','WAITING_FILE')").fetchone()
            and not c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone()
            and not c.execute("SELECT 1 FROM daily_video_results WHERE state IN "
                "('RECEIVING','UPLOADING','CLEANING','RECOVERY_SCHEDULED','RECOVERY_RECEIVING')").fetchone(),
            'DAILY_HEADLESS_REVIEW_REQUIRES_IDLE')


def configuration(config):
    # Maintenance pauses the launcher, then background resumes it. All actual
    # browser/profile/extension identity fields must remain identical.
    return {k: v for k, v in config.items() if k != 'paused'}


def context(store, c, task_id):
    from .daily_startup import settings, read_json
    from .headless_chrome import owned_processes, validate_metadata
    root = Path(store.path).resolve().parent.parent
    config = settings(root)
    require(config and config.get('mode') == 'headless' and config['enabled'], 'DAILY_HEADLESS_REVIEW_CONFIG_REQUIRED')
    launch = read_json(root / '.local/daily-headless-launch.json')
    browser = read_health(c)
    require(launch.get('binding_id') == config['binding_id'] and launch.get('mode') == 'headless'
            and launch.get('state') == 'STARTED' and matches(TOKEN, launch.get('launch_id'))
            and type(launch.get('pid')) is int and launch['pid'] > 0
            and browser.get('binding_id') == config['binding_id'] and browser.get('launch_id') == launch['launch_id']
            and browser.get('browser_pid') == launch['pid'] and browser.get('state') == 'DISCONNECTED',
            'DAILY_HEADLESS_REVIEW_INSTANCE_CHANGED')
    native = c.execute("SELECT value FROM runtime_health WHERE key='daily_native'").fetchone()
    require(native and json.loads(native[0]).get('state') == 'CLOSED', 'DAILY_HEADLESS_REVIEW_NATIVE_CONNECTED')
    idle(c)
    current = binding(store, c, task_id)
    require(not owned_processes(config, prior_pid=launch['pid']), 'DAILY_HEADLESS_PROFILE_BUSY')
    validate_metadata(root, config)
    require(not owned_processes(config, prior_pid=launch['pid']), 'DAILY_HEADLESS_PROFILE_BUSY')
    return {'configuration': configuration(config), 'launch': launch, 'headless': browser, 'binding': current}


def release(store, task_id, *, apply=False):
    """Idle maintenance only. Preview is read-only; apply backs up before release."""
    require(type(apply) is bool, 'DAILY_HEADLESS_REVIEW_ARGUMENT_INVALID')
    root = Path(store.path).resolve().parent.parent
    with ProcessLock(root/'.local/gateway.lock'), ProcessLock(root/'.local/browser-executor.lock'), \
            ProcessLock(root/'.local/daily-headless-lifecycle.lock'), ProcessLock(root/'.local/daily-startup-config.lock'):
        def check(c):
            require(not c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
                                  (OBJECT, task_id)).fetchone(), 'DAILY_HEADLESS_REVIEW_ALREADY_USED')
            permit = c.execute('SELECT value FROM runtime_health WHERE key=?', (KEY,)).fetchone()
            require(not permit or json.loads(permit[0]).get('state') == 'CONSUMED', 'DAILY_HEADLESS_REVIEW_RESTART_PENDING')
            return context(store, c, task_id)
        with closing(store.connect()) as c:
            before = check(c)
            if not apply:
                return {'ok': True, 'code': 'DAILY_HEADLESS_REVIEW_RELEASE_READY', 'applied': False}
            backup = root/'.local/backups'/('before-lost-document-release-'+uuid.uuid4().hex+'.sqlite3')
            backup.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(backup)) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_HEADLESS_REVIEW_BACKUP_FAILED')
        with store.transaction() as c:
            require(check(c) == before, 'DAILY_HEADLESS_REVIEW_STATE_CHANGED')
            audit = c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                (OBJECT, task_id, encoded({**before, 'backup': str(backup), 'page_cleanup_verified': False}), DECISION, time.time()))
            c.execute('UPDATE daily_executor SET clean=1,code=? WHERE id=1', (RELEASED,))
            c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)',
                (KEY, encoded({'state': 'PREPARED', 'task_id': task_id, 'audit_id': audit.lastrowid})))
        return {'ok': True, 'code': RELEASED, 'applied': True, 'task_id': task_id,
                'task_state': 'NEEDS_REVIEW', 'page_cleanup_verified': False, 'will_resubmit': False}


def consume_restart(store, config, launch, browser):
    """Called under the lifecycle lock after zero-process and Normal checks."""
    with store.transaction() as c:
        row = c.execute('SELECT value FROM runtime_health WHERE key=?', (KEY,)).fetchone()
        permit = json.loads(row[0]) if row else {}
        if permit.get('state') != 'PREPARED':
            return False
        audit = c.execute('SELECT * FROM review_audit WHERE id=? AND object_type=? AND object_id=? AND decision=?',
            (permit.get('audit_id'), OBJECT, permit.get('task_id'), DECISION)).fetchone()
        require(audit is not None, 'DAILY_HEADLESS_REVIEW_RESTART_AUDIT_REQUIRED')
        saved = json.loads(audit['previous_state'])
        require(configuration(config) == saved['configuration'] and launch == saved['launch']
                and browser == saved['headless'], 'DAILY_HEADLESS_REVIEW_INSTANCE_CHANGED')
        current = binding(store, c, permit['task_id'], released=True)
        expected = {**saved['binding'], 'executor': {**saved['binding']['executor'], 'clean': 1, 'code': RELEASED}}
        require(current == expected and not c.execute("SELECT 1 FROM tasks WHERE state='RUNNING'").fetchone(),
                'DAILY_HEADLESS_REVIEW_STATE_CHANGED')
        permit.update(state='CONSUMED', at=time.time())
        c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (KEY, encoded(permit)))
        c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
            (OBJECT, permit['task_id'], encoded(permit), 'restart-consumed-before-launch', time.time()))
        return True
