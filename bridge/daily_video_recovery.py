"""One explicit reread of an already generated video; never queue generation.

The existing review audit retains the original failure and complete binding.
Scheduling requires both process locks and a backup. The Native owner consumes
the schedule before touching the page; a failed/interrupted attempt is terminal.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .daily_execution import CHAT, DOCUMENT, MESSAGE, TOKEN, matches
from .daily_store import encoded, require
from .domain import Scope
from .lock import ProcessLock

CAPABILITY = 'omni-result-recovery-v1'
DECISION = 'read-generated-video-once'


def context(store, c, task_id):
    from .daily_video_results import has_video_profile, require_video_inputs
    from .daily_seedance_drafts import configuration_matches
    row = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.document_id,j.tab_id,'
        'j.parameters_readback,j.submission_id,j.question_id,j.answer_id,j.error_code AS job_error '
        'FROM tasks t JOIN daily_jobs j ON t.id=j.task_id WHERE t.id=?', (task_id,)).fetchone()
    require(row and row['state'] == row['phase'] == 'NEEDS_REVIEW'
        and row['job_error'] == 'DAILY_PAGE_USER_INTERVENTION'
        and matches(TOKEN, row['lease']) and matches(TOKEN, row['submission_id'])
        and matches(DOCUMENT, row['document_id']) and type(row['tab_id']) is int
        and matches(MESSAGE, row['question_id']) and matches(MESSAGE, row['answer_id'])
        and row['question_id'] != row['answer_id'], 'DAILY_VIDEO_RECOVERY_GENERATION_UNVERIFIED')
    job = dict(row)
    topic = store.topic(c, job['session_id'], job['scope'])
    snap = json.loads(job['snapshot'])
    require(has_video_profile(snap['model']) and snap['model']['url'] == 'https://poe.com/' + snap['model']['id']
        and configuration_matches(c,job,topic,snap)
        and encoded(snap['parameters']) == encoded(json.loads(job['parameters_readback']))
        and topic['state'] == 'REVIEW' and matches(CHAT, topic['poe_url'])
        and topic['thread_id'] and topic['root_id']
        and Scope(topic['app_id'], topic['tenant_key'], topic['user_id'], topic['chat_id']).key() == job['scope']
        and all(snap.get(k) == topic[k] for k in ('app_id','tenant_key','user_id','thread_id','root_id'))
        and snap.get('session_id') == topic['id'] and snap.get('reply_chat_id') == topic['chat_id']
        and snap.get('batch_id') == job['batch_id']
        and job['question_id'] not in (topic['last_question_id'], topic['last_answer_id'])
        and job['answer_id'] not in (topic['last_question_id'], topic['last_answer_id']),
        'DAILY_VIDEO_RECOVERY_BINDING_CHANGED')
    require_video_inputs(snap['model'], snap['parameters'], snap['files'])
    batch = c.execute('SELECT * FROM daily_batches WHERE id=?', (job['batch_id'],)).fetchone()
    files = c.execute("SELECT * FROM daily_files WHERE batch_id=? AND state!='REMOVED' ORDER BY rowid",
                      (job['batch_id'],)).fetchall()
    require(batch and batch['state'] == 'NEEDS_REVIEW' and batch['task_id'] == task_id
        and batch['session_id'] == topic['id'] and batch['scope'] == job['scope']
        and all(f['state'] == 'READY' for f in files)
        and snap['files'] == [{k:f[k] for k in ('id','name','size','mime','local_ref')} for f in files],
        'DAILY_VIDEO_RECOVERY_INPUT_CHANGED')
    executor = c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone()
    require(executor and executor['clean'] == 0 and executor['task_id'] == task_id
        and executor['document_id'] == job['document_id'] and executor['tab_id'] == job['tab_id'],
        'DAILY_VIDEO_RECOVERY_EXECUTOR_CHANGED')
    # No file receipt may already exist, including one not referenced by the
    # interrupted row. The deterministic answer key cannot be reused blindly.
    answer = uuid.uuid5(uuid.NAMESPACE_URL, 'poe-bridge-daily:answer:' + task_id + ':0').hex
    require(not c.execute('SELECT 1 FROM outbox WHERE id=?', (answer,)).fetchone()
        and not c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
            "WHERE j.session_id=? AND t.id!=? AND t.state IN ('RUNNING','NEEDS_REVIEW','CLOSED_UNCONFIRMED')",
            (topic['id'], task_id)).fetchone()
        and not c.execute("SELECT 1 FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE d.session_id=? "
            "AND (o.state='UNKNOWN' OR (d.msg_type='file' AND o.state!='SENT'))", (topic['id'],)).fetchone(),
        'DAILY_VIDEO_RECOVERY_DELIVERY_UNRESOLVED')
    fixed_topic = {k:topic[k] for k in ('id','scope','app_id','tenant_key','user_id','chat_id',
        'thread_id','root_id','model','parameters','poe_url','last_question_id','last_answer_id','state')}
    return {'job':job, 'topic':fixed_topic, 'batch':dict(batch), 'files':[dict(f) for f in files]}


def scheduled(store, c, task_id, states=('RECOVERY_SCHEDULED',)):
    row = c.execute('SELECT * FROM daily_video_results WHERE task_id=?', (task_id,)).fetchone()
    if not row or row['state'] not in states:
        return None
    audit = c.execute("SELECT previous_state FROM review_audit WHERE object_type='video_read' "
        'AND object_id=? AND decision=?', (task_id, DECISION)).fetchall()
    require(len(audit) == 1, 'DAILY_VIDEO_RECOVERY_AUDIT_REQUIRED')
    saved = json.loads(audit[0][0])
    if row['state'] == 'RECOVERY_RECEIVING':
        require(c.execute("SELECT COUNT(*) FROM review_audit WHERE object_type='video_read' AND object_id=? "
            "AND decision='read-started'", (task_id,)).fetchone()[0] == 1,
            'DAILY_VIDEO_RECOVERY_AUDIT_REQUIRED')
    current = context(store, c, task_id)
    require(encoded(current) == encoded(saved['binding']) and row['transfer_id'] == saved['transfer_id']
        and row['file_key'] is None and row['outbox_id'] is None, 'DAILY_VIDEO_RECOVERY_BINDING_CHANGED')
    return current, dict(row)


def schedule_read(store, task_id, *, apply=False):
    require(matches(TOKEN, task_id) and type(apply) is bool, 'DAILY_VIDEO_RECOVERY_ARGUMENT_INVALID')
    directory = Path(store.path).resolve().parent
    with ProcessLock(directory/'gateway.lock'), ProcessLock(directory/'browser-executor.lock'):
        def check(c):
            require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()
                and not c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','WAITING_FILE')").fetchone()
                and not c.execute("SELECT 1 FROM daily_video_results WHERE state IN "
                    "('RECEIVING','UPLOADING','CLEANING','RECOVERY_SCHEDULED','RECOVERY_RECEIVING')").fetchone(),
                'DAILY_VIDEO_RECOVERY_REQUIRES_IDLE')
            require(not c.execute("SELECT 1 FROM review_audit WHERE object_type='video_read' AND object_id=?",
                                  (task_id,)).fetchone(), 'DAILY_VIDEO_RECOVERY_ALREADY_USED')
            bound = context(store, c, task_id)
            old = c.execute('SELECT * FROM daily_video_results WHERE task_id=?', (task_id,)).fetchone()
            require(old and old['state'] == 'CLEANED' and old['error_code'] == 'DAILY_VIDEO_DOWNLOAD_INTERRUPTED'
                and old['local_ref'] is None and old['file_key'] is None and old['outbox_id'] is None,
                'DAILY_VIDEO_RECOVERY_INTERRUPTED_RESULT_REQUIRED')
            return bound, dict(old)
        with closing(store.connect()) as c:
            binding, previous = check(c)
            response = {'ok':True, 'code':'DAILY_VIDEO_RECOVERY_ELIGIBLE', 'task_id':task_id,
                        'applied':False, 'poe_submission':False, 'offset':0}
            if not apply:
                return response
            backups = directory/'backups'
            backups.mkdir(exist_ok=True)
            backup = backups/('before-video-read-recovery-'+uuid.uuid4().hex+'.sqlite3')
            with closing(sqlite3.connect(backup)) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
        with store.transaction() as c:
            require(check(c) == (binding, previous), 'DAILY_VIDEO_RECOVERY_STATE_CHANGED')
            transfer = uuid.uuid4().hex
            saved = {'binding':binding, 'result':previous, 'transfer_id':transfer}
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('video_read', task_id, encoded(saved), DECISION, time.time()))
            c.execute("UPDATE daily_video_results SET state='RECOVERY_SCHEDULED',transfer_id=?,size=0,"
                      'declared_size=NULL,delivery_paused=1 WHERE task_id=?', (transfer, task_id))
        return {**response, 'code':'DAILY_VIDEO_RECOVERY_SCHEDULED', 'applied':True, 'backup':str(backup)}


def begin_read(results, task_id, document_id, tab_id):
    with results.store.transaction() as c:
        found = scheduled(results.store, c, task_id)
        require(found, 'DAILY_VIDEO_RECOVERY_NOT_SCHEDULED')
        binding, row = found
        job = binding['job']
        require(job['document_id'] == document_id and job['tab_id'] == tab_id, 'DAILY_DOCUMENT_CHANGED')
        # Consume before page initialization/fetch, including failures there.
        c.execute("UPDATE daily_video_results SET state='RECOVERY_RECEIVING',local_ref=transfer_id WHERE task_id=?", (task_id,))
        c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                  ('video_read', task_id, 'RECOVERY_SCHEDULED', 'read-started', time.time()))
    path = results._path(row['transfer_id'], create=True)
    with path.open('xb') as output:
        import os
        output.flush(); os.fsync(output.fileno())
    return job, row['transfer_id']


def fail_read(store, task_id, code):
    with store.transaction() as c:
        row = c.execute("SELECT state FROM daily_video_results WHERE task_id=? AND state='RECOVERY_RECEIVING'", (task_id,)).fetchone()
        if row:
            c.execute("UPDATE daily_video_results SET state='RECOVERY_FAILED' WHERE task_id=?", (task_id,))
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('video_read', task_id, encoded({'state':row['state'],'code':code}), 'read-failed', time.time()))
