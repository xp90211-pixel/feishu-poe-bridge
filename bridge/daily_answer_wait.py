"""Persistent, read-only result waiting. No elapsed-time generation deadline.

Records live in the existing runtime store and are bound to immutable task,
submission and document identities. They do not authorize another submission.
Legacy unknown tasks have no such record and are never adopted.
"""
from contextlib import closing
import json
import math
import time
import uuid

from .daily_execution import CHAT, MESSAGE, DOCUMENT, matches, answer_parts
from .daily_store import encoded, require
from .daily_video_links import link_text, validate_link
from .daily_video_results import is_video
from .daily_delivery import receipt_state

CAPABILITY = 'daily-result-wait-v1'
CLOSE_CAPABILITY = 'daily-result-close-v1'
PREFIX = 'daily_answer_wait:'
ACTIVE = {'GENERATING', 'VERIFYING', 'NETWORK', 'PAUSED_CONNECTION', 'PAUSED_SERVICE'}
ORIGINAL = ('snapshot', 'scope', 'session_id', 'batch_id', 'document_id', 'tab_id', 'submission_id')


def read(c, task):
    row = c.execute('SELECT value FROM runtime_health WHERE key=?', (PREFIX + task,)).fetchone()
    return json.loads(row[0]) if row else None


def save(c, task, value):
    c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (PREFIX + task, encoded(value)))


def original(c, task, lease=None):
    row = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.document_id,j.tab_id,j.submission_id,'
                    'j.question_id,j.answer_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?', (task,)).fetchone()
    executor = c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone()
    require(row and executor and executor['task_id'] == task and not executor['clean']
            and executor['document_id'] == row['document_id'] and executor['tab_id'] == row['tab_id']
            and (lease is None or row['lease'] == lease), 'DAILY_WAIT_OWNERSHIP_CHANGED')
    return dict(row)


def checked(c, task, lease=None, *, value=None):
    job = original(c, task, lease)
    if value is None:
        value = read(c, task)
    require(value and value.get('version') == 1 and value['original'] == {k: job[k] for k in ORIGINAL},
            'DAILY_WAIT_BINDING_CHANGED')
    return job, value


def start(store, task, lease, document, tab, permit, wire_job, now):
    with store.transaction() as c:
        job = original(c, task, lease)
        require(job['state'] == 'RUNNING' and job['phase'] == 'INTENT' and now < job['lease_until']
                and job['document_id'] == document and job['tab_id'] == tab and job['submission_id'] == permit
                and read(c, task) is None, 'DAILY_WAIT_START_INVALID')
        value = {'version': 1, 'original': {k: job[k] for k in ORIGINAL}, 'job': wire_job,
                 'state': 'VERIFYING', 'binding': None, 'reader': None, 'reader_phase': 'NONE',
                 'started': now, 'heartbeat': now, 'last_notice': now, 'checks': 0}
        save(c, task, value)
        c.execute('UPDATE tasks SET lease_until=? WHERE id=?', (now + 90, task))
        return value


def check_binding(binding):
    require(type(binding) is dict and set(binding) == {'url', 'question_id', 'answer_id'}
            and matches(CHAT, binding['url']) and matches(MESSAGE, binding['question_id'])
            and (binding['answer_id'] is None or matches(MESSAGE, binding['answer_id'])
                 and binding['answer_id'] != binding['question_id']), 'DAILY_WAIT_RESULT_UNVERIFIED')


def update(store, task, lease, state, binding, now):
    require(state in ('GENERATING', 'VERIFYING', 'NETWORK'), 'DAILY_WAIT_STATE_INVALID')
    with store.transaction() as c:
        job, value = checked(c, task, lease)
        require(job['state'] == 'RUNNING' and job['phase'] in ('INTENT', 'SUBMITTED')
                and value['state'] in ACTIVE and now < job['lease_until'], 'DAILY_WAIT_NOT_ACTIVE')
        topic = store.topic(c, job['session_id'], job['scope'])
        require(topic['state'] == 'ACTIVE', 'DAILY_WAIT_TOPIC_PAUSED')
        if binding is not None:
            check_binding(binding)
            before = value['binding']
            require(before is None or binding['url'] == before['url'] and binding['question_id'] == before['question_id']
                    and (before['answer_id'] is None or before['answer_id'] == binding['answer_id']), 'DAILY_WAIT_BINDING_CHANGED')
            require(topic['poe_url'] in (None, binding['url']) and binding['question_id'] not in
                    (topic['last_question_id'], topic['last_answer_id']) and (binding['answer_id'] is None or
                     binding['answer_id'] not in (topic['last_question_id'], topic['last_answer_id'])), 'DAILY_CONVERSATION_CHANGED')
            require(not c.execute('SELECT 1 FROM daily_sessions WHERE poe_url=? AND id!=?', (binding['url'], topic['id'])).fetchone(),
                    'DAILY_CONVERSATION_ALREADY_BOUND')
            if topic['poe_url'] is None:
                require(not c.execute('SELECT 1 FROM poe_text_sessions WHERE chat_url=?', (binding['url'],)).fetchone()
                        and not c.execute('SELECT 1 FROM poe_execution WHERE chat_url=?', (binding['url'],)).fetchone(),
                        'DAILY_LEGACY_CONVERSATION_REJECTED')
            value['binding'] = binding
            c.execute("UPDATE daily_jobs SET phase='SUBMITTED',question_id=? WHERE task_id=?", (binding['question_id'], task))
            c.execute('UPDATE daily_sessions SET poe_url=? WHERE id=?', (binding['url'], topic['id']))
        value.update(state=state, heartbeat=now, checks=value['checks'] + 1)
        if now - value['last_notice'] >= 60:
            label = {'GENERATING': '本题仍在生成，将继续检查原回答。', 'VERIFYING': '正在等待核对原请求的结果。',
                     'NETWORK': '网页暂时不可读，正在等待恢复后核对原回答。'}[state]
            store.emit_daily(c, 'answer-wait:' + task + ':' + state, topic, label + '不会重发问题。', purpose='notice')
            value['last_notice'] = now
        save(c, task, value)
        c.execute('UPDATE tasks SET lease_until=? WHERE id=?', (now + 90, task))
        return value


def renew(store, task, lease, now):
    """Validate each request, but persist a 90s lease only when 60s remain.

    The immutable snapshot is not rewritten for a heartbeat. Status/binding
    transitions still save immediately. Never reuse validation across calls.
    """
    def current(c):
        value = read(c, task)
        if value is None:
            return None, None
        job, value = checked(c, task, lease, value=value)
        if job['state'] == 'RUNNING':
            require(value['state'] in ACTIVE | {'DOWNLOADING'} and job['phase'] in ('INTENT', 'SUBMITTED', 'GENERATED'), 'DAILY_WAIT_PAUSED')
            require(now < job['lease_until'], 'DAILY_LEASE_EXPIRED')
        return job, value

    # A consistent read snapshot avoids a write lock on every chunk/ping.
    with closing(store.connect()) as c:
        c.execute('BEGIN')
        job, value = current(c)
        if job is None or job['state'] != 'RUNNING' or job['lease_until'] - now > 60:
            return value
    with store.transaction() as c:
        job, value = current(c)  # recheck after any racing cancellation/owner change
        if job is not None and job['state'] == 'RUNNING' and job['lease_until'] - now <= 60:
            c.execute('UPDATE tasks SET lease_until=? WHERE id=?', (now + 90, task))
        return value


def resumable(c, task):
    value = read(c, task)
    if not value:
        return False
    job, value = checked(c, task)
    if job['state'] == 'SUCCEEDED' and job['phase'] == 'DONE' and value['state'] == 'DELIVERING':
        # Generation is already durable for every output type. Only its
        # original outbox and close journal may resume, never wait_complete.
        return (value['reader_phase'] == 'BOUND'
                and value['reader'] is not None and value['binding'] is not None
                and job['question_id'] == value['binding']['question_id']
                and job['answer_id'] == value['binding']['answer_id']
                and receipt_state(c, value['outbox_ids']) != 'UNCONFIRMED')
    return (job['state'] == 'RUNNING' and job['phase'] == 'SUBMITTED' and value['state'] in ACTIVE
            and value['binding'] is not None and job['question_id'] == value['binding']['question_id']
            and value['reader_phase'] in ('NONE', 'LOADING', 'BOUND', 'REFRESHING'))


def suspend(c, task, reason, now):
    if not resumable(c, task):
        return False
    value = read(c, task)
    if value['state'] == 'PAUSED_SERVICE' and reason == 'PAUSED_CONNECTION':
        return True
    value.update(state=value['state'] if value['state'] == 'DELIVERING' else reason, heartbeat=now)
    save(c, task, value)
    return True


def resume(store, task, now):
    with store.transaction() as c:
        require(resumable(c, task), 'DAILY_WAIT_NOT_RESUMABLE')
        job, value = checked(c, task)
        topic = store.topic(c, job['session_id'], job['scope'])
        require(topic['state'] == 'ACTIVE' and topic['poe_url'] == value['binding']['url']
                and not c.execute("SELECT 1 FROM tasks WHERE state='RUNNING' AND id!=?", (task,)).fetchone(),
                'DAILY_WAIT_OWNERSHIP_CHANGED')
        # Caller holds the unique browser lock. Expiry is not a generation failure;
        # a new owner gets a new lease and can ONLY read this saved request.
        lease = uuid.uuid4().hex
        c.execute('UPDATE tasks SET lease=?,lease_until=? WHERE id=?', (lease, now + 90, task))
        value.update(state=value['state'] if value['state'] == 'DELIVERING' else 'VERIFYING', heartbeat=now)
        save(c, task, value)
        return value


def reader_event(store, task, lease, event, reader, now):
    with store.transaction() as c:
        job, value = checked(c, task, lease)
        require(job['state'] == 'RUNNING' and job['phase'] == 'SUBMITTED' and value['state'] in ACTIVE
                and value['binding'] and now < job['lease_until'], 'DAILY_WAIT_NOT_ACTIVE')
        phase = value['reader_phase']
        if event == 'create':
            require(phase == 'NONE' and reader is None, 'DAILY_WAIT_READER_ALREADY_CREATED')
            value['reader_phase'] = 'CREATING'
        elif event in ('created', 'bind', 'refreshed'):
            require(phase in ({'CREATING'} if event == 'created' else {'CREATING','LOADING'} if event == 'bind'
                              else {'REFRESHING'}), 'DAILY_WAIT_READER_STATE_CHANGED')
            require(type(reader) is dict and set(reader) == {'tab_id','document_id','window_id'}
                    and all(type(reader[k]) is int and 0 < reader[k] < 2147483648 for k in ('tab_id','window_id'))
                    and (reader['document_id'] is None if event == 'created' else matches(DOCUMENT, reader['document_id']))
                    and reader['tab_id'] != job['tab_id']
                    and reader['document_id'] != job['document_id'], 'DAILY_WAIT_READER_INVALID')
            if event == 'refreshed' or phase == 'LOADING':
                old = value['reader']
                require(reader['tab_id'] == old['tab_id'] and reader['window_id'] == old['window_id']
                        and reader['document_id'] != old['document_id'], 'DAILY_WAIT_READER_CHANGED')
                value['previous_reader_document'] = old['document_id']
            value.update(reader=reader, reader_phase='LOADING' if event == 'created' else 'BOUND')
        elif event == 'refresh':
            require(phase == 'BOUND' and reader == value['reader'], 'DAILY_WAIT_READER_CHANGED')
            value['reader_phase'] = 'REFRESHING'
        else:
            require(False, 'DAILY_WAIT_READER_EVENT_INVALID')
        value['heartbeat'] = now
        save(c, task, value)
        return value


def finish(store, task, lease, reader, proof, now):
    """Stage the unique original-thread answer from the separate reader."""
    with store.transaction() as c:
        job, value = checked(c, task, lease)
        binding = value['binding']
        require(job['state'] == 'RUNNING' and job['phase'] == 'SUBMITTED' and value['state'] in ACTIVE
                and now < job['lease_until'] and value['reader_phase'] == 'BOUND' and reader == value['reader']
                and binding and binding['answer_id'] is not None, 'DAILY_WAIT_RESULT_UNVERIFIED')
        require(type(proof) is dict and proof.get('binding') == binding, 'DAILY_WAIT_RESULT_UNVERIFIED')
        topic = store.topic(c, job['session_id'], job['scope'])
        require(topic['state'] == 'ACTIVE' and topic['poe_url'] == binding['url'], 'DAILY_WAIT_TOPIC_PAUSED')
        snap = json.loads(job['snapshot'])
        from .daily_model_support import is_image
        if is_image(snap):
            require(set(proof) == {'binding','images'}, 'DAILY_WAIT_RESULT_UNVERIFIED')
            from .daily_image_results import stage
            mids, result = stage(c, store, job, topic, binding['answer_id'], proof['images'], now)
        elif is_video(snap):
            require(set(proof) == {'binding','url','checked_at_ms','video'}, 'DAILY_WAIT_RESULT_UNVERIFIED')
            validate_link(proof['url'], proof['checked_at_ms'], now=now)
            media = proof['video']
            require(type(media) is dict and set(media) == {'mime','width','height','duration'} and media['mime'] == 'video/mp4'
                    and all(type(media[k]) is int and 0 < media[k] <= 32768 for k in ('width','height'))
                    and type(media['duration']) in (int,float) and math.isfinite(media['duration']) and media['duration'] > 0,
                    'DAILY_WAIT_RESULT_UNVERIFIED')
            require(not c.execute('SELECT 1 FROM daily_video_results WHERE task_id=?', (task,)).fetchone(), 'DAILY_WAIT_RESULT_EXISTS')
            parts, purpose, result = [link_text(proof['url'])], 'video_link', encoded({'kind':'video_download_link', **proof})
        else:
            answer = proof.get('answer')
            require(set(proof) == {'binding','answer'} and isinstance(answer, str) and answer.strip()
                    and len(answer) <= 120000 and '\x00' not in answer, 'DAILY_ANSWER_INVALID')
            chunks = list(answer_parts(answer))
            parts = ['[Poe / ' + snap['model']['id'] + ']' + (f' ({i+1}/{len(chunks)})' if len(chunks)>1 else '')
                     + '\n' + text for i, text in enumerate(chunks)]
            purpose, result = 'answer', answer
        if not is_image(snap):
            mids = [uuid.uuid5(uuid.NAMESPACE_URL, 'poe-bridge-daily:answer:' + task + ':' + str(i)).hex for i in range(len(parts))]
            require(not any(c.execute('SELECT 1 FROM outbox WHERE id=?', (mid,)).fetchone() for mid in mids), 'DAILY_WAIT_RESULT_EXISTS')
            for i, text in enumerate(parts):
                store.emit_daily(c, 'answer:' + task + ':' + str(i), topic, text, purpose=purpose)
        c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?", (result, now, task))
        c.execute("UPDATE daily_jobs SET phase='DONE',answer_id=? WHERE task_id=?", (binding['answer_id'], task))
        c.execute("UPDATE daily_batches SET state='DONE' WHERE id=?", (job['batch_id'],))
        c.execute('UPDATE daily_sessions SET last_question_id=?,last_answer_id=? WHERE id=?',
                  (binding['question_id'], binding['answer_id'], topic['id']))
        value.update(state='DELIVERING', outbox_ids=mids, proof=proof)
        save(c, task, value)


def video_context(store, task, lease, reader, *, starting=False, proof=None):
    """Reader downloads retain BOTH documents; Native storage stays on the
    original submission identity. This never adopts a reader as a sender."""
    with closing(store.connect()) as c:
        job, value = checked(c, task, lease)
        require(job['state'] == 'RUNNING' and job['phase'] == ('SUBMITTED' if starting else 'GENERATED')
                and value['reader_phase'] == 'BOUND' and reader == value['reader']
                and value['binding'] and value['binding']['answer_id'] is not None
                and is_video(json.loads(job['snapshot'])), 'DAILY_WAIT_RESULT_UNVERIFIED')
        if starting:
            require(value['state'] in ACTIVE and type(proof) is dict
                    and set(proof) == {'binding','video'} and proof['binding'] == value['binding'],
                    'DAILY_WAIT_RESULT_UNVERIFIED')
            media = proof['video']
            require(type(media) is dict and set(media) == {'mime','width','height','duration'} and media['mime'] == 'video/mp4'
                    and all(type(media[k]) is int and 0 < media[k] <= 32768 for k in ('width','height'))
                    and type(media['duration']) in (int,float) and math.isfinite(media['duration']) and media['duration'] > 0,
                    'DAILY_WAIT_RESULT_UNVERIFIED')
        else:
            require(value['state'] == 'DOWNLOADING', 'DAILY_WAIT_RESULT_UNVERIFIED')
        return job, value


def video_started(store, task, lease, transfer):
    with store.transaction() as c:
        job, value = checked(c, task, lease)
        require(job['phase'] == 'GENERATED', 'DAILY_WAIT_RESULT_UNVERIFIED')
        value.update(state='DOWNLOADING', transfer_id=transfer)
        save(c, task, value)


def video_staged(store, task, lease, mid):
    with store.transaction() as c:
        job, value = checked(c, task, lease)
        require(job['state'] == 'SUCCEEDED' and job['phase'] == 'DONE' and value['state'] == 'DOWNLOADING',
                'DAILY_WAIT_RESULT_UNVERIFIED')
        value.update(state='DELIVERING', outbox_ids=[mid])
        save(c, task, value)


def delivery(store, task, lease):
    with store.transaction() as c:
        job, value = checked(c, task, lease)
        require(job['state'] == 'SUCCEEDED' and value['state'] == 'DELIVERING', 'DAILY_WAIT_RESULT_UNVERIFIED')
        state = receipt_state(c, value['outbox_ids'])
        require(state != 'UNCONFIRMED', 'DAILY_WAIT_DELIVERY_UNCONFIRMED')
        return state


def close_state(value):
    return value.get('closing') or {'version':1, 'reader':{'phase':'NONE','document':value['reader']},
                                  'original':{'phase':'NONE','document':None}}


def close_event(store, task, lease, role, stage, document, binding, now):
    require(role in ('reader','original') and stage in ('PREPARED','REQUESTED','CLOSED')
            and type(document) is dict and set(document)=={'tab_id','window_id','document_id'}
            and all(type(document[k]) is int and 0 < document[k] < 2147483648 for k in ('tab_id','window_id'))
            and matches(DOCUMENT, document['document_id']), 'DAILY_WAIT_CLOSE_INVALID')
    with store.transaction() as c:
        job,value = checked(c,task,lease)
        require(job['state']=='SUCCEEDED' and job['phase']=='DONE' and value['state']=='DELIVERING'
                and value['reader_phase']=='BOUND' and binding==value['binding']
                and job['question_id']==binding['question_id'] and job['answer_id']==binding['answer_id'],
                'DAILY_WAIT_CLOSE_BINDING_CHANGED')
        require(receipt_state(c,value['outbox_ids'])=='SENT','DAILY_WAIT_DELIVERY_UNCONFIRMED')
        closing=close_state(value)
        require(closing['version']==1,'DAILY_WAIT_CLOSE_INVALID')
        if role=='reader':
            require(document==value['reader'],'DAILY_WAIT_CLOSE_BINDING_CHANGED')
        else:
            require(document['tab_id']==job['tab_id'] and document['document_id']==job['document_id']
                    and document['window_id']!=value['reader']['window_id']
                    and closing['reader']['phase']=='CLOSED','DAILY_WAIT_CLOSE_BINDING_CHANGED')
        before=closing[role]
        require(before['document'] in (None,document),'DAILY_WAIT_CLOSE_BINDING_CHANGED')
        require(before['phase'] in {'PREPARED':('NONE','PREPARED'),
                                   'REQUESTED':('PREPARED','REQUESTED'),
                                   'CLOSED':('REQUESTED','CLOSED')}[stage], 'DAILY_WAIT_CLOSE_NOT_REQUESTED')
        closing[role]={'phase':stage,'document':document,
                       'request_count':before.get('request_count',0)+(stage=='REQUESTED'),'recorded_at':now}
        value.update(closing=closing,heartbeat=now)
        save(c,task,value)
        return closing


def release(store, task, lease, now):
    with store.transaction() as c:
        job, value = checked(c, task, lease)
        require(value['state'] == 'DELIVERING' and job['state']=='SUCCEEDED' and job['phase']=='DONE', 'DAILY_WAIT_RESULT_UNVERIFIED')
        require(receipt_state(c,value['outbox_ids'])=='SENT','DAILY_WAIT_DELIVERY_UNCONFIRMED')
        closing=close_state(value)
        require(closing['version']==1 and all(closing[role]['phase']=='CLOSED' for role in ('reader','original'))
                and closing['reader']['document']==value['reader']
                and closing['original']['document']['tab_id']==job['tab_id']
                and closing['original']['document']['document_id']==job['document_id'], 'DAILY_WAIT_CLOSE_UNCONFIRMED')
        value.update(state='DONE', reader_phase='CLOSED', original_closed=True, resource_released=True,
                     page_cleanup_verified=False, finished=now)
        save(c, task, value)
        c.execute('UPDATE daily_executor SET clean=1,code=NULL WHERE id=1')


def cancel(c, task, scope, now=None):
    job, value = checked(c, task)
    require(job['scope'] == scope and job['state'] == 'RUNNING' and value['state'] in ACTIVE
            and job['phase'] in ('INTENT','SUBMITTED'), 'DAILY_WAIT_NOT_CANCELLABLE')
    value.update(state='CANCELLED', finished=time.time() if now is None else now)
    save(c, task, value)
    c.execute("UPDATE tasks SET state='NEEDS_REVIEW',finished=? WHERE id=?", (value['finished'], task))
    c.execute("UPDATE daily_jobs SET phase='NEEDS_REVIEW',error_code='DAILY_RESULT_CANCELLED' WHERE task_id=?", (task,))
    c.execute("UPDATE daily_batches SET state='NEEDS_REVIEW' WHERE id=?", (job['batch_id'],))
    c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?", (job['session_id'],))
    c.execute("UPDATE daily_executor SET code='DAILY_RESULT_CANCELLED' WHERE id=1")


def cleaned(store, task, now):
    # This runs only after the existing Native original-page cleanup accepted
    # its exact tab/document proof. A separate reader cannot take this path.
    with store.transaction() as c:
        value = read(c, task)
        if value is None:
            return
        row = c.execute('SELECT clean,task_id FROM daily_executor WHERE id=1').fetchone()
        require(row['clean'] == 1 and row['task_id'] == task and value['reader_phase'] == 'NONE',
                'DAILY_WAIT_OWNERSHIP_CHANGED')
        value.update(state='DONE', page_cleanup_verified=True, finished=now)
        save(c, task, value)
