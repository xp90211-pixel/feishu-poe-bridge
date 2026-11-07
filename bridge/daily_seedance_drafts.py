"""Exact, same-topic Seedance draft completion; never use account-wide last draft."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .daily_execution import CHAT, CODE, DOCUMENT, MESSAGE, TOKEN, DailyExecution, matches
from .daily_store import DailyStore, encoded, require
from .domain import BridgeError, Scope
from .lock import ProcessLock


PROFILE = 'seedance-25-el-video-v2'
QUESTION = '完成本话题已确认的草稿，渲染为1080p。'
DRAFT_ID = re.compile(r'[A-Za-z0-9_-]{1,128}', re.ASCII)
MARKER = 'daily_seedance_drafts_schema'
LOOKUP_PREFIX = 'daily_seedance_lookup:'
FORM_FIELD = 'seedance_draft_id'
SCHEMA = '''CREATE TABLE daily_seedance_drafts (
 source_task_id TEXT PRIMARY KEY REFERENCES tasks(id),
 scope TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES daily_sessions(id),
 question_id TEXT NOT NULL, answer_id TEXT NOT NULL, draft_id TEXT NOT NULL,
 poe_url TEXT NOT NULL, document_id TEXT NOT NULL, tab_id INTEGER NOT NULL,
 submission_id TEXT NOT NULL, snapshot TEXT NOT NULL,
 final_task_id TEXT UNIQUE REFERENCES tasks(id), created REAL NOT NULL,
 UNIQUE(poe_url,draft_id), UNIQUE(session_id,question_id,answer_id));
INSERT INTO meta(key,value) VALUES('daily_seedance_drafts_schema','1');'''


def available(c):
    marker = c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone()
    require(marker is None or marker[0] == '1', 'DAILY_VIDEO_DRAFT_SCHEMA_UNSUPPORTED')
    return marker is not None


def migrate_seedance_drafts(root):
    """Explicit idle-only migration with a verified backup; no runtime DDL."""
    root = Path(root)
    store = DailyStore(root / '.local/state.sqlite3')
    with ProcessLock(root / '.local/gateway.lock'), ProcessLock(root / '.local/browser-executor.lock'):
        with closing(store.connect()) as c:
            if available(c):
                return None
            require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()
                    and not c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','WAITING_FILE')").fetchone()
                    and not c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone()
                    and c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1,
                    'DAILY_VIDEO_DRAFT_MIGRATION_REQUIRES_IDLE')
            require([tuple(row) for row in c.execute('PRAGMA quick_check')] == [('ok',)], 'DAILY_DATABASE_INVALID')
            directory = root / '.local/backups'
            directory.mkdir(parents=True, exist_ok=True)
            backup = directory / ('before-seedance-drafts-' + uuid.uuid4().hex + '.sqlite3')
            with closing(sqlite3.connect(backup)) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
            try:
                c.executescript('BEGIN IMMEDIATE;\n' + SCHEMA)
                c.commit()
            except BaseException:
                c.rollback()
                raise
            return backup


def _job(c, task_id):
    row = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.document_id,j.tab_id,j.submission_id,j.error_code,'
                    'j.question_id,j.answer_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',
                    (task_id,)).fetchone()
    require(row is not None, 'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
    return dict(row)


def _topic_identity(topic, snapshot, scope):
    return (Scope(topic['app_id'],topic['tenant_key'],topic['user_id'],topic['chat_id']).key() == scope
            and topic['scope'] == scope and snapshot.get('mode') == 'daily'
            and all(snapshot.get(key) == topic[field] for key,field in (
                ('app_id','app_id'),('tenant_key','tenant_key'),('user_id','user_id'),
                ('reply_chat_id','chat_id'),('thread_id','thread_id'),('root_id','root_id'),('session_id','id'))))


def _source_configuration(snapshot, topic):
    return (snapshot.get('model',{}).get('id') == 'Seedance-2.5-EL'
            and snapshot['model'].get('profile') == PROFILE
            and snapshot['model'].get('url') == 'https://poe.com/Seedance-2.5-EL'
            and snapshot.get('parameters',{}).get('draft') == 'draft'
            and snapshot['parameters'].get('resolution') == '480p'
            and snapshot['model'] == json.loads(topic['model'])
            and snapshot['parameters'] == json.loads(topic['parameters'])
            and 'seedance_draft' not in snapshot)


def record_source(store, task_id, lease, document_id, tab_id, permit, question_id, answer_id, draft_id, *, clock=time.time):
    """Persist the completed page's draft ID before its unique result is staged.

    The caller validates the observed completed video/reader. This function
    validates the live original submission, not a user-supplied draft ID.
    """
    require(matches(TOKEN,task_id) and matches(TOKEN,lease) and matches(TOKEN,permit)
            and matches(DOCUMENT,document_id) and type(tab_id) is int and 0 < tab_id < 2147483648
            and matches(MESSAGE,question_id) and matches(MESSAGE,answer_id) and question_id != answer_id
            and matches(DRAFT_ID,draft_id), 'DAILY_VIDEO_DRAFT_PROOF_INVALID')
    with store.transaction() as c:
        require(available(c), 'DAILY_VIDEO_DRAFT_MIGRATION_REQUIRED')
        job = DailyExecution(store,clock=clock).bound(c,task_id,lease,{'SUBMITTED','GENERATED'})
        topic = store.topic(c,job['session_id'],job['scope'])
        snapshot = json.loads(job['snapshot'])
        require(topic['state'] == 'ACTIVE' and matches(CHAT,topic['poe_url'])
                and _topic_identity(topic,snapshot,job['scope']) and _source_configuration(snapshot,topic)
                and job['document_id'] == document_id and job['tab_id'] == tab_id
                and job['submission_id'] == permit and job['question_id'] == question_id
                and job['answer_id'] in (None,answer_id)
                and question_id not in (topic['last_question_id'],topic['last_answer_id'])
                and answer_id not in (topic['last_question_id'],topic['last_answer_id']),
                'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
        executor = c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone()
        require(executor and not executor['clean'] and executor['task_id'] == task_id
                and executor['document_id'] == document_id and executor['tab_id'] == tab_id,
                'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
        from .daily_answer_wait import read, checked
        waiting = read(c,task_id)
        if waiting is not None:
            _, waiting = checked(c,task_id,lease,value=waiting)
            binding = waiting.get('binding')
            require(binding and binding['url'] == topic['poe_url'] and binding['question_id'] == question_id
                    and binding['answer_id'] in (None,answer_id), 'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
        value = dict(source_task_id=task_id,scope=job['scope'],session_id=job['session_id'],
                     question_id=question_id,answer_id=answer_id,draft_id=draft_id,poe_url=topic['poe_url'],
                     document_id=document_id,tab_id=tab_id,submission_id=permit,snapshot=job['snapshot'])
        old = c.execute('SELECT * FROM daily_seedance_drafts WHERE source_task_id=?',(task_id,)).fetchone()
        if old:
            require(all(old[key] == val for key,val in value.items()), 'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
            return dict(old)
        require(not c.execute('SELECT 1 FROM daily_seedance_drafts WHERE poe_url=? AND draft_id=?',
                              (topic['poe_url'],draft_id)).fetchone(), 'DAILY_VIDEO_DRAFT_ID_REUSED')
        columns = tuple(value)
        c.execute('INSERT INTO daily_seedance_drafts('+','.join(columns)+',created) VALUES('
                  + ','.join('?' for _ in columns) + ',?)', (*value.values(),clock()))
        return dict(c.execute('SELECT * FROM daily_seedance_drafts WHERE source_task_id=?',(task_id,)).fetchone())


def _confirmed_source(c, record, topic):
    source = _job(c,record['source_task_id'])
    snapshot = json.loads(source['snapshot'])
    require(source['state'] == 'SUCCEEDED' and source['phase'] == 'DONE'
            and source['scope'] == record['scope'] == topic['scope']
            and source['session_id'] == record['session_id'] == topic['id']
            and source['question_id'] == record['question_id'] and source['answer_id'] == record['answer_id']
            and source['document_id'] == record['document_id'] and source['tab_id'] == record['tab_id']
            and source['submission_id'] == record['submission_id'] and source['snapshot'] == record['snapshot']
            and matches(DRAFT_ID,record['draft_id']) and matches(CHAT,record['poe_url'])
            and topic['poe_url'] == record['poe_url'] and _topic_identity(topic,snapshot,record['scope'])
            and _source_configuration(snapshot,topic), 'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
    _confirmed_delivery(c,source,topic)
    return source, snapshot


def _confirmed_delivery(c,source,topic):
    mid = uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:answer:'+source['id']+':0').hex
    output = c.execute('SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.msg_type,d.purpose,'
                       'd.platform_message_id FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.id=?',(mid,)).fetchone()
    result = json.loads(source['result'])
    require(type(result) is dict and result.get('kind') in ('video_download_link','video_file')
            and output is not None and output['state'] == 'SENT' and output['platform_message_id']
            and output['scope'] == topic['scope'] and output['chat_id'] == topic['chat_id']
            and output['session_id'] == topic['id'] and output['thread_id'] == topic['thread_id']
            and output['reply_to'] == topic['root_id'] and output['reply_in_thread'] == 1
            and ((result['kind']=='video_download_link' and output['msg_type']=='text' and output['purpose']=='video_link')
                 or (result['kind']=='video_file' and output['msg_type']=='file' and output['purpose']=='answer')),
            'DAILY_VIDEO_DRAFT_RECEIPT_REQUIRED')


def _confirmed_context(c,topic,reference=None):
    """A delivered conversation position, independent of the selected draft."""
    if reference is None:
        rows=c.execute('SELECT j.task_id FROM daily_jobs j JOIN tasks t ON t.id=j.task_id '
                       'WHERE j.session_id=? AND t.scope=? AND j.question_id=? AND j.answer_id=?',
                       (topic['id'],topic['scope'],topic['last_question_id'],topic['last_answer_id'])).fetchall()
        require(len(rows)==1, 'DAILY_VIDEO_DRAFT_CONTEXT_UNVERIFIED')
        reference={'task_id':rows[0]['task_id'],'question_id':topic['last_question_id'],
                   'answer_id':topic['last_answer_id']}
    require(type(reference) is dict and set(reference)=={'task_id','question_id','answer_id'}
            and matches(TOKEN,reference['task_id']) and matches(MESSAGE,reference['question_id'])
            and matches(MESSAGE,reference['answer_id']) and reference['question_id']!=reference['answer_id'],
            'DAILY_VIDEO_DRAFT_CONTEXT_UNVERIFIED')
    prior=_job(c,reference['task_id']);snapshot=json.loads(prior['snapshot'])
    require(prior['state']=='SUCCEEDED' and prior['phase']=='DONE' and prior['scope']==topic['scope']
            and prior['session_id']==topic['id'] and _topic_identity(topic,snapshot,topic['scope'])
            and prior['question_id']==reference['question_id'] and prior['answer_id']==reference['answer_id']
            and snapshot['model']==json.loads(topic['model']), 'DAILY_VIDEO_DRAFT_CONTEXT_UNVERIFIED')
    _confirmed_delivery(c,prior,topic)
    return dict(reference)


def final_anchor(snapshot):
    """Legacy finals keep their original source anchor; new finals freeze both."""
    context=snapshot.get('seedance_context',snapshot['seedance_draft'])
    return context['question_id'],context['answer_id']


def _idle_topic(c, topic, *, source_task_id, allow_batch=None, allow_task=None):
    require(topic['state'] == 'ACTIVE' and topic['root_id'] and topic['thread_id'], 'TOPIC_PAUSED_REVIEW_REQUIRED')
    require(not c.execute("SELECT 1 FROM daily_jobs j JOIN tasks t ON t.id=j.task_id WHERE j.session_id=? "
                          "AND t.state IN ('QUEUED','RUNNING','NEEDS_REVIEW','CLOSED_UNCONFIRMED') AND t.id!=?",
                          (topic['id'],allow_task or '')).fetchone(), 'DAILY_VIDEO_DRAFT_TOPIC_BUSY')
    require(not c.execute("SELECT 1 FROM daily_batches WHERE session_id=? AND state IN ('OPEN','RETAINED') AND id!=?",
                          (topic['id'],allow_batch or '')).fetchone(), 'DAILY_VIDEO_DRAFT_PENDING_BATCH')
    require(not c.execute("SELECT 1 FROM daily_outbox d JOIN outbox o ON o.id=d.id WHERE d.session_id=? "
                          "AND (o.state='UNKNOWN' OR ((d.msg_type='file' OR d.purpose='video_link') AND o.state!='SENT'))",
                          (topic['id'],)).fetchone(), 'DAILY_VIDEO_DRAFT_RECEIPT_REQUIRED')
    require(not c.execute('SELECT 1 FROM daily_executor WHERE task_id=? AND clean=0',(source_task_id,)).fetchone(),
            'DAILY_EXECUTOR_CLEANUP_REQUIRED')


def _retryable_failed_final(c,record,topic):
    """Only an explicitly failed, never-submitted and cleaned attempt is reusable.

    This only checks eligibility. It never resets or resubmits the old task.
    """
    previous=_job(c,record['final_task_id'])
    require(previous['state']=='FAILED' and previous['phase']=='FAILED'
            and previous['finished'] is not None and previous['result'] is None
            and matches(CODE,previous['error_code'])
            and all(previous[key] is None for key in ('submission_id','question_id','answer_id')),
            'DAILY_VIDEO_DRAFT_ALREADY_USED_OR_UNAVAILABLE')
    _final_configuration(c,previous,topic,json.loads(previous['snapshot']))
    require(topic['state']=='ACTIVE', 'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
    _confirmed_context(c,topic)
    batch=c.execute('SELECT state FROM daily_batches WHERE id=?',(previous['batch_id'],)).fetchone()
    executor=c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()
    from .daily_answer_wait import read
    require(batch and batch['state']=='FAILED' and executor and executor['clean']==1
            and read(c,previous['id']) is None, 'DAILY_VIDEO_DRAFT_ALREADY_USED_OR_UNAVAILABLE')
    return previous


def _offer_record(c,topic,source_task_id,*,allow_batch=None):
    require(available(c), 'DAILY_VIDEO_DRAFT_MIGRATION_REQUIRED')
    record = c.execute('SELECT * FROM daily_seedance_drafts WHERE source_task_id=? AND scope=? AND session_id=?',
                       (source_task_id,topic['scope'],topic['id'])).fetchone()
    require(record is not None, 'DAILY_VIDEO_DRAFT_ALREADY_USED_OR_UNAVAILABLE')
    record = dict(record)
    if record['final_task_id'] is not None:
        _retryable_failed_final(c,record,topic)
    source,snapshot = _confirmed_source(c,record,topic)
    _confirmed_context(c,topic)
    _idle_topic(c,topic,source_task_id=source_task_id,allow_batch=allow_batch)
    return record,snapshot


def draft_offer(c,topic):
    """Only the current, delivered, same-person/topic draft can be completed."""
    if not available(c):
        return None
    try:
        record = c.execute('SELECT source_task_id FROM daily_seedance_drafts WHERE scope=? AND session_id=? '
                           'AND question_id=? AND answer_id=?',
                           (topic['scope'],topic['id'],topic['last_question_id'],topic['last_answer_id'])).fetchone()
        if not record:
            return None
        found,_ = _offer_record(c,topic,record['source_task_id'])
        return {key:found[key] for key in ('source_task_id','question_id','answer_id','draft_id')}
    except (BridgeError,ValueError,TypeError,KeyError):
        return None


def queue_overrides(c,topic,batch,reference,files):
    """Internal queue extension: validate before deriving a final-only snapshot."""
    require(type(reference) is dict and set(reference)=={'source_task_id','question_id','answer_id','draft_id'}
            and not files and batch['question']==QUESTION and batch['scope']==topic['scope']
            and batch['session_id']==topic['id'], 'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    record,source = _offer_record(c,topic,reference['source_task_id'],allow_batch=batch['id'])
    require(reference=={key:record[key] for key in reference}, 'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    return {'parameters':{**source['parameters'],'draft':'final','resolution':'1080p'},
            'seedance_draft':dict(reference),'seedance_context':_confirmed_context(c,topic)}


def reserve_final(c,reference,task_id):
    record=c.execute('SELECT * FROM daily_seedance_drafts WHERE source_task_id=?',
                     (reference['source_task_id'],)).fetchone()
    require(record and all(record[key]==value for key,value in reference.items()),
            'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    previous=record['final_task_id']
    if previous is not None:
        topic=c.execute('SELECT * FROM daily_sessions WHERE id=? AND scope=?',
                        (record['session_id'],record['scope'])).fetchone()
        require(topic is not None, 'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
        _retryable_failed_final(c,record,topic)
    changed=c.execute('UPDATE daily_seedance_drafts SET final_task_id=? WHERE source_task_id=? AND final_task_id IS ?',
                      (task_id,reference['source_task_id'],previous)).rowcount
    require(changed==1, 'DAILY_VIDEO_DRAFT_ALREADY_USED_OR_UNAVAILABLE')
    if previous is not None:
        c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                  ('seedance_final_retry',previous,'FAILED',encoded({'action':'manual-retry-before-submit',
                   'source_task_id':reference['source_task_id'],'new_task_id':task_id}),time.time()))


def enqueue_final(service,c,topic,card,source_task_id,*,draft_id):
    require(card['scope']==topic['scope'] and card['session_id']==topic['id'] and card['message_id'], 'CARD_ACCESS_DENIED')
    selected=_saved_selection(c,topic,card)
    # The current-topic shortcut must never override a separately selected ID,
    # including an unavailable/older draft. Only its explicit form may queue it.
    require(not selected or not selected['draft_id'], 'DAILY_VIDEO_DRAFT_SELECTION_CHANGED')
    offer=draft_offer(c,topic)
    require(offer and offer['source_task_id']==source_task_id, 'DAILY_VIDEO_DRAFT_ALREADY_USED_OR_UNAVAILABLE')
    require(type(draft_id) is str, 'CARD_EVENT_INVALID')
    if draft_id!=offer['draft_id']:
        lookup_input(c,topic,card,draft_id,search=False)
        return False
    _enqueue_source_final(service,c,topic,card['message_id'],offer)
    return True


def _enqueue_source_final(service,c,topic,source_message_id,offer):
    batch=service.store.batch(c,topic,source_message_id)
    c.execute('UPDATE daily_batches SET question=? WHERE id=?',(QUESTION,batch['id']))
    batch={**batch,'question':QUESTION}
    task_id=service.store.queue(c,topic,batch,seedance_draft=offer)
    c.execute('UPDATE daily_sessions SET revision=revision+1 WHERE id=?',(topic['id'],))
    return task_id


def _lookup_owner(topic,card,*,delivered=False):
    require(topic['state'] in ('DRAFT','ACTIVE') and json.loads(topic['model']).get('id')=='Seedance-2.5-EL'
            and card['scope']==topic['scope'] and card['session_id']==topic['id']
            and (not delivered or card['message_id']),
            'CARD_ACCESS_DENIED')


def _owned_draft(c,scope,draft_id):
    """Read only this principal's confirmed source; no account-wide ID lookup."""
    require(available(c) and matches(DRAFT_ID,draft_id), 'DAILY_VIDEO_DRAFT_NOT_FOUND')
    records=c.execute('SELECT * FROM daily_seedance_drafts WHERE scope=? AND draft_id=?',
                      (scope,draft_id)).fetchall()
    require(len(records)==1, 'DAILY_VIDEO_DRAFT_NOT_FOUND')
    record=dict(records[0])
    topic=c.execute('SELECT * FROM daily_sessions WHERE id=? AND scope=?',
                    (record['session_id'],scope)).fetchone()
    require(topic is not None, 'DAILY_VIDEO_DRAFT_NOT_FOUND')
    topic=dict(topic)
    _,snapshot=_confirmed_source(c,record,topic)
    return record,topic,snapshot


def _lookup_reason(c,record,code):
    if record['final_task_id']:
        final=_job(c,record['final_task_id'])
        if final['state']=='SUCCEEDED':return '这份草稿已完成1080p，不会重复生成。'
        if final['state']=='QUEUED':return '这份草稿的完成请求已排队，请查看原话题。'
        if final['state']=='RUNNING':return '这份草稿的完成请求正在处理，请查看原话题。'
        if final['state']=='CANCELLED':return '这份草稿的完成请求已取消，不会再次提交。'
        if final['state'] in ('NEEDS_REVIEW','CLOSED_UNCONFIRMED'):
            return '这份草稿已有状态未确认的完成请求，需在原话题核对，不会再次提交。'
    return {
        'DAILY_VIDEO_DRAFT_SOURCE_CHANGED':'原草稿或话题绑定已变化，暂不能完成这份草稿。',
        'DAILY_VIDEO_DRAFT_CONTEXT_UNVERIFIED':'原话题当前问答归属或回传尚未核实，暂不能完成这份草稿。',
        'TOPIC_PAUSED_REVIEW_REQUIRED':'原草稿话题已暂停，请先核对原话题状态。',
        'DAILY_VIDEO_DRAFT_TOPIC_BUSY':'原草稿话题有排队或执行中的任务，暂不能完成草稿。',
        'DAILY_VIDEO_DRAFT_PENDING_BATCH':'原草稿话题有待发送的问题或附件，请先在原话题处理。',
        'DAILY_VIDEO_DRAFT_RECEIPT_REQUIRED':'原草稿话题的回传尚未确认，暂不能完成草稿。',
        'DAILY_EXECUTOR_CLEANUP_REQUIRED':'原执行页尚未安全清理，暂不能完成草稿。',
        'DAILY_VIDEO_DRAFT_ALREADY_USED_OR_UNAVAILABLE':'上一完成请求不满足明确未提交且已安全清理的条件，不会再次提交。',
    }.get(code,'原草稿当前不满足完成条件，请核对原话题。')


def lookup_input(c,topic,card,draft_id,*,search=True):
    """Save a card-local selection; lookup never queues, changes, or adopts a topic."""
    _lookup_owner(topic,card,delivered=True)
    require(type(draft_id) is str, 'CARD_EVENT_INVALID')
    value={'version':1,'scope':topic['scope'],'session_id':topic['id'],'card_id':card['id'],
           'draft_id':draft_id,'selection_id':uuid.uuid4().hex,'state':'INPUT'}
    if search:
        value['state']='NOT_FOUND'
        try:
            record,_,_=_owned_draft(c,topic['scope'],draft_id)
            value.update(state='SELECTED',source_task_id=record['source_task_id'])
        except (BridgeError,ValueError,TypeError,KeyError):
            pass
    c.execute('INSERT OR REPLACE INTO runtime_health(key,value) VALUES(?,?)',
              (LOOKUP_PREFIX+card['id'],encoded(value)))
    return value['state']=='SELECTED'


def _saved_selection(c,topic,card):
    _lookup_owner(topic,card)
    row=c.execute('SELECT value FROM runtime_health WHERE key=?',(LOOKUP_PREFIX+card['id'],)).fetchone()
    if row is None:return None
    try:
        value=json.loads(row[0])
        require(type(value) is dict and value.get('version')==1 and value.get('scope')==topic['scope']
                and value.get('session_id')==topic['id'] and value.get('card_id')==card['id']
                and type(value.get('draft_id')) is str and matches(TOKEN,value.get('selection_id'))
                and value.get('state') in ('INPUT','NOT_FOUND','SELECTED'),
                'DAILY_VIDEO_DRAFT_SELECTION_CHANGED')
        return value
    except (BridgeError,ValueError,TypeError,KeyError):
        return None


def preserve_changed_lookup(c,topic,card,selection_id,source_task_id,draft_id):
    value=_saved_selection(c,topic,card)
    if (value and value['state']=='SELECTED' and value['selection_id']==selection_id
            and value.get('source_task_id')==source_task_id and value['draft_id']!=draft_id):
        lookup_input(c,topic,card,draft_id,search=False)
        return True
    return False


def lookup_selection(c,topic,card):
    """Revalidate source ownership and current eligibility whenever a card renders."""
    value=_saved_selection(c,topic,card)
    if value is None:return None
    try:
        if value['state']!='SELECTED':return value
        record,source,snapshot=_owned_draft(c,topic['scope'],value['draft_id'])
        require(record['source_task_id']==value.get('source_task_id'), 'DAILY_VIDEO_DRAFT_SELECTION_CHANGED')
        try:
            _offer_record(c,source,record['source_task_id'])
            can_complete=True
            reason='可完成为1080p；确认后会消耗共享Poe点数，结果回到这份草稿的原话题。'
        except BridgeError as error:
            can_complete=False;reason=_lookup_reason(c,record,error.code)
        return {**value,'source':{'session_id':source['id'],'model':snapshot['model'],
                'parameters':snapshot['parameters'],'question':snapshot['question'],
                'can_complete':can_complete,'reason':reason}}
    except (BridgeError,ValueError,TypeError,KeyError):
        # Uniformly hide both non-existent and inaccessible/changed records.
        return {'state':'NOT_FOUND','draft_id':value.get('draft_id','') if type(value) is dict else ''}


def enqueue_selected(service,c,topic,card,selection_id,source_task_id,draft_id):
    _lookup_owner(topic,card,delivered=True)
    selected=lookup_selection(c,topic,card)
    require(selected and selected.get('state')=='SELECTED'
            and selected.get('selection_id')==selection_id and selected.get('source_task_id')==source_task_id
            and selected['draft_id']==draft_id, 'DAILY_VIDEO_DRAFT_SELECTION_CHANGED')
    require(selected['source']['can_complete'], 'DAILY_VIDEO_DRAFT_SELECTION_UNAVAILABLE')
    record,source,_=_owned_draft(c,topic['scope'],draft_id)
    require(record['source_task_id']==source_task_id, 'DAILY_VIDEO_DRAFT_SELECTION_CHANGED')
    service.admit(c,source)
    offer,_=_offer_record(c,source,source_task_id)
    reference={key:offer[key] for key in ('source_task_id','question_id','answer_id','draft_id')}
    task_id=_enqueue_source_final(service,c,source,source['root_id'],reference)
    if source['id']!=topic['id']:
        service.issue_card(c,service.store.topic(c,source['id'],source['scope']))
    return task_id


def _final_configuration(c,job,topic,snapshot):
    require(available(c), 'DAILY_VIDEO_DRAFT_MIGRATION_REQUIRED')
    reference=snapshot.get('seedance_draft')
    require(type(reference) is dict and set(reference)=={'source_task_id','question_id','answer_id','draft_id'},
            'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    record=c.execute('SELECT * FROM daily_seedance_drafts WHERE source_task_id=?',(reference['source_task_id'],)).fetchone()
    require(record and record['final_task_id']==job['id'] and record['source_task_id']!=job['id']
            and all(reference[key]==record[key] for key in reference), 'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    persisted=_job(c,job['id'])
    frozen={key:value for key,value in snapshot.items()
            if key not in ('target_url','last_question_id','last_answer_id')}
    require(persisted['scope']==job['scope'] and persisted['session_id']==job['session_id']
            and persisted['batch_id']==job['batch_id'] and json.loads(persisted['snapshot'])==frozen,
            'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    _,source=_confirmed_source(c,record,topic)
    if 'seedance_context' in snapshot:
        context=_confirmed_context(c,topic,snapshot['seedance_context'])
        require(context['task_id']!=job['id'], 'DAILY_VIDEO_DRAFT_CONTEXT_UNVERIFIED')
    require(job['scope']==record['scope'] and job['session_id']==record['session_id']
            and _topic_identity(topic,snapshot,job['scope']) and snapshot['model']==source['model']
            and snapshot['parameters']=={**source['parameters'],'draft':'final','resolution':'1080p'}
            and snapshot.get('files')==[] and snapshot.get('question')==QUESTION
            and snapshot.get('batch_id')==job['batch_id'], 'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    batch=c.execute('SELECT * FROM daily_batches WHERE id=?',(job['batch_id'],)).fetchone()
    require(batch and batch['task_id']==job['id'] and batch['scope']==job['scope']
            and batch['session_id']==topic['id'] and batch['question']==QUESTION
            and not c.execute('SELECT 1 FROM daily_files WHERE batch_id=?',(batch['id'],)).fetchone(),
            'DAILY_VIDEO_DRAFT_BINDING_INVALID')
    return record,persisted


def assert_final_binding(c,job,topic,snapshot=None):
    """Pre-send: verify the source and the separately frozen conversation tail."""
    snapshot=json.loads(job['snapshot']) if snapshot is None else snapshot
    if 'seedance_draft' not in snapshot:
        require(snapshot.get('parameters',{}).get('draft')!='final', 'DAILY_VIDEO_DRAFT_BINDING_INVALID')
        return
    record,_=_final_configuration(c,job,topic,snapshot)
    require(topic['state']=='ACTIVE' and (topic['last_question_id'],topic['last_answer_id'])
            == final_anchor(snapshot), 'DAILY_VIDEO_DRAFT_SOURCE_CHANGED')
    _idle_topic(c,topic,source_task_id=record['source_task_id'],allow_batch=job['batch_id'],allow_task=job['id'])


def configuration_matches(c,job,topic,snapshot):
    """Recovery config equality, including only this bound final's override."""
    try:
        if 'seedance_draft' not in snapshot:
            return (snapshot.get('model')==json.loads(topic['model'])
                    and snapshot.get('parameters')==json.loads(topic['parameters'])
                    and snapshot.get('parameters',{}).get('draft')!='final')
        record,persisted=_final_configuration(c,job,topic,snapshot)
        tail=(topic['last_question_id'],topic['last_answer_id'])
        if tail==final_anchor(snapshot):
            return True
        return (persisted['state']=='SUCCEEDED' and persisted['phase']=='DONE'
                and matches(MESSAGE,persisted['question_id']) and matches(MESSAGE,persisted['answer_id'])
                and persisted['question_id']!=persisted['answer_id']
                and tail==(persisted['question_id'],persisted['answer_id']))
    except (BridgeError,ValueError,TypeError,KeyError):
        return False
