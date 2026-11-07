"""Original video links; anonymous HEAD proof, never a downloader/generator.

The ordinary result uses the same deterministic answer outbox. The explicit
review path can deliver a link after an upload-only uncertainty; it preserves
that old row, old outbox, original file, and topic pause without retrying them.
"""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .daily_execution import CHAT, DOCUMENT, MESSAGE, TOKEN, CODE, matches
from .daily_store import encoded, require
from .domain import Scope
from .lock import ProcessLock

DECISION = 'read-existing-link-once'
SOURCE = re.compile(r'https://pfst\.cf2\.poecdn\.net/base/video/[A-Za-z0-9_-]{1,256}(?:\?pmaid=[0-9]{1,20})?')


def validate_link(url, checked_at_ms, *, now=None):
    now = time.time() if now is None else now
    require(type(url) is str and SOURCE.fullmatch(url) and type(checked_at_ms) is int
            and 0 <= now*1000-checked_at_ms <= 30000, 'DAILY_VIDEO_LINK_UNVERIFIED')


def link_text(url):
    return '视频已生成，可通过原下载链接保存：\n'+url+'\n请及时保存，链接有效期由 Poe 决定。'


def _context(store, c, task_id):
    from .daily_video_results import has_video_profile, require_video_inputs
    from .daily_seedance_drafts import configuration_matches
    row = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.document_id,j.tab_id,'
        'j.parameters_readback,j.submission_id,j.question_id,j.answer_id FROM tasks t '
        'JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',(task_id,)).fetchone()
    require(row and row['state']=='SUCCEEDED' and row['phase']=='DONE'
        and matches(TOKEN,row['lease']) and matches(TOKEN,row['submission_id'])
        and matches(DOCUMENT,row['document_id']) and type(row['tab_id']) is int
        and matches(MESSAGE,row['question_id']) and matches(MESSAGE,row['answer_id'])
        and row['question_id']!=row['answer_id'], 'DAILY_VIDEO_LINK_GENERATION_UNVERIFIED')
    job=dict(row); topic=store.topic(c,job['session_id'],job['scope']); snap=json.loads(job['snapshot'])
    require(has_video_profile(snap['model']) and snap['model']['url']=='https://poe.com/'+snap['model']['id']
        and configuration_matches(c,job,topic,snap)
        and snap['parameters']==json.loads(job['parameters_readback']) and topic['state']=='REVIEW'
        and matches(CHAT,topic['poe_url']) and topic['thread_id'] and topic['root_id']
        and topic['last_question_id']==job['question_id'] and topic['last_answer_id']==job['answer_id']
        and Scope(topic['app_id'],topic['tenant_key'],topic['user_id'],topic['chat_id']).key()==job['scope']
        and all(snap.get(k)==topic[k] for k in ('app_id','tenant_key','user_id','thread_id','root_id'))
        and snap.get('session_id')==topic['id'] and snap.get('reply_chat_id')==topic['chat_id']
        and snap.get('batch_id')==job['batch_id'], 'DAILY_VIDEO_LINK_BINDING_CHANGED')
    require_video_inputs(snap['model'],snap['parameters'],snap['files'])
    batch=c.execute('SELECT * FROM daily_batches WHERE id=?',(job['batch_id'],)).fetchone()
    files=c.execute("SELECT * FROM daily_files WHERE batch_id=? AND state!='REMOVED' ORDER BY rowid",(job['batch_id'],)).fetchall()
    cleaned = batch and batch['state']=='CLEANED' and batch['spool_ref'] is None
    require(batch and (batch['state']=='DONE' or cleaned) and batch['task_id']==task_id and batch['scope']==job['scope']
        and batch['session_id']==topic['id'] and len(files)==len(snap['files'])
        and all(all(f[k]==s[k] for k in ('id','name','size','mime')) and matches(TOKEN,s['local_ref'])
            and (f['state']=='CLEANED' and f['local_ref'] is None if cleaned else
                 f['state']=='READY' and f['local_ref']==s['local_ref']) for f,s in zip(files,snap['files'])),
        'DAILY_VIDEO_LINK_INPUT_CHANGED')
    executor=c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone()
    require(executor and executor['clean']==1 and executor['task_id']==task_id
        and executor['document_id']==job['document_id'] and executor['tab_id']==job['tab_id'],
        'DAILY_VIDEO_LINK_EXECUTOR_CHANGED')
    result=c.execute('SELECT * FROM daily_video_results WHERE task_id=?',(task_id,)).fetchone()
    require(result and result['state'] in ('UNKNOWN','REJECTED') and result['file_key'] is None
        and result['local_ref']==result['transfer_id'] and type(result['size']) is int and result['size']>0
        and result['outbox_id']==uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:answer:'+task_id+':0').hex
        and json.loads(job['result'])=={'kind':'video_file','bytes':result['size']}, 'DAILY_VIDEO_LINK_UPLOAD_REQUIRED')
    item=c.execute('SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.msg_type,d.purpose,'
        'd.platform_message_id FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.id=?',(result['outbox_id'],)).fetchone()
    code=result['error_code']
    upload_only=code in ('DAILY_VIDEO_UPLOAD_UNCERTAIN','DAILY_VIDEO_UPLOAD_INTERRUPTED') or (
        type(code) is str and re.fullmatch(r'FEISHU_FILE_UPLOAD_FAILED_[1-9][0-9]{0,8}',code))
    require(upload_only and item and item['state']=='UNKNOWN' and item['error_code']==code
        and json.loads(item['content'])=={} and item['platform_message_id'] is None
        and item['msg_type']=='file' and item['purpose']=='answer' and item['scope']==job['scope']
        and item['session_id']==topic['id'] and item['chat_id']==topic['chat_id']
        and item['thread_id']==topic['thread_id'] and item['reply_to']==topic['root_id'] and item['reply_in_thread']==1,
        'DAILY_VIDEO_LINK_PRIOR_SEND_UNRESOLVED')
    fixed={k:topic[k] for k in ('id','scope','app_id','tenant_key','user_id','chat_id','thread_id','root_id',
        'model','parameters','poe_url','last_question_id','last_answer_id','state')}
    return {'job':job,'topic':fixed,'result':dict(result),'outbox':dict(item),
            'batch':dict(batch),'files':[dict(f) for f in files]}


def link_job(saved):
    """Frozen metadata for posted-input comparison, never restore an intake.

    Successfully submitted inputs may already have been lifecycle-cleaned.
    The dedicated read-only channel cannot select or transfer these files.
    """
    job=saved['binding']['job'];topic=saved['binding']['topic'];snap=json.loads(job['snapshot'])
    if 'seedance_draft' in snap:
        from .daily_seedance_drafts import final_anchor
        anchor=final_anchor(snap)
    else:
        anchor=(job['question_id'],job['answer_id'])
    return {'task_id':job['id'],'session_id':topic['id'],'model':snap['model'],'question':snap['question'],
        'parameters':snap['parameters'],'target_url':topic['poe_url'],
        'last_question_id':anchor[0],'last_answer_id':anchor[1],
        'files':[{'file_id':f['local_ref'],'name':f['name'],'mime':f['mime'],'actual_size':f['size'],
                  'declared_size':f['size'],'complete':True} for f in snap['files']],
        **({'seedance_draft':snap['seedance_draft']} if 'seedance_draft' in snap else {}),
        **({'seedance_context':snap['seedance_context']} if 'seedance_context' in snap else {})}


def _audit(c, task_id, previous, decision):
    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
              ('video_link',task_id,encoded(previous),decision,time.time()))


def schedule_link(store, task_id, *, apply=False, after_input_preflight_failure=False):
    from .daily_video_results import DailyVideoResults
    require(matches(TOKEN,task_id) and type(apply) is bool and type(after_input_preflight_failure) is bool,
            'DAILY_VIDEO_LINK_ARGUMENT_INVALID')
    directory=Path(store.path).resolve().parent
    with ProcessLock(directory/'gateway.lock'), ProcessLock(directory/'browser-executor.lock'):
        def check(c):
            require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()
                and not c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','WAITING_FILE')").fetchone()
                and not c.execute("SELECT 1 FROM daily_video_results WHERE state IN ('RECEIVING','RECOVERY_RECEIVING','UPLOADING','CLEANING')").fetchone(),
                'DAILY_VIDEO_LINK_REQUIRES_IDLE')
            history=c.execute("SELECT decision,previous_state FROM review_audit WHERE object_type='video_link' AND object_id=? ORDER BY rowid",(task_id,)).fetchall()
            if after_input_preflight_failure:
                # Explicit, once-only correction of the observed V3 argument
                # serialization failure, before videoLink could call HEAD.
                # Keep all three old records; never repair an unknown HEAD,
                # download, link send or another kind of failure this way.
                require([r['decision'] for r in history]==[DECISION,'link-started','link-failed']
                    and json.loads(history[2]['previous_state'])=={'code':'DAILY_PAGE_FILES_INVALID'},
                    'DAILY_VIDEO_LINK_PREFLIGHT_FAILURE_REQUIRED')
            else:
                require(not history,'DAILY_VIDEO_LINK_ALREADY_ATTEMPTED')
            value=_context(store,c,task_id)
            if after_input_preflight_failure:
                original=json.loads(history[0]['previous_state'])
                require(original['binding']==value and len(value['files'])>0
                    and not c.execute('SELECT 1 FROM outbox WHERE id=?',
                        (uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:video-link-recovery:'+task_id+':0').hex,)).fetchone(),
                    'DAILY_VIDEO_LINK_PREFLIGHT_FAILURE_REQUIRED')
            # Wait for normal successful-input cleanup before consuming this
            # explicit review. Do not race its legitimate lifecycle change.
            require(not value['files'] or value['batch']['state']=='CLEANED',
                    'DAILY_VIDEO_LINK_INPUT_CLEANUP_REQUIRED')
            with DailyVideoResults(store)._open(value['result']): pass
            return value
        with closing(store.connect()) as c:
            binding=check(c)
            response={'ok':True,'code':'DAILY_VIDEO_LINK_ELIGIBLE','task_id':task_id,'applied':False,'poe_submission':False}
            if not apply:return response
            backups=directory/'backups';backups.mkdir(exist_ok=True)
            backup=backups/('before-video-link-'+uuid.uuid4().hex+'.sqlite3')
            with closing(sqlite3.connect(backup)) as copy:
                c.backup(copy);require(copy.execute('PRAGMA quick_check').fetchall()==[('ok',)],'DAILY_BACKUP_FAILED')
        with store.transaction() as c:
            require(check(c)==binding,'DAILY_VIDEO_LINK_BINDING_CHANGED')
            _audit(c,task_id,{'binding':binding,'transfer_id':uuid.uuid4().hex,
                'after_input_preflight_failure':after_input_preflight_failure},DECISION)
        return {**response,'code':'DAILY_VIDEO_LINK_SCHEDULED','applied':True,'backup':str(backup)}


def pending_link(store, c, task_id=None, *, started=False):
    rows=c.execute("SELECT a.rowid attempt_row,object_id,previous_state FROM review_audit a WHERE object_type='video_link' AND decision=? "
        "AND (? IS NULL OR object_id=?) AND NOT EXISTS(SELECT 1 FROM review_audit b WHERE b.object_type=a.object_type "
        "AND b.object_id=a.object_id AND b.rowid>a.rowid AND b.decision IN ('read-existing-link-once','link-complete','link-failed'))",
        (DECISION,task_id,task_id)).fetchall()
    require(len(rows)<=1,'DAILY_VIDEO_LINK_MULTIPLE_PENDING')
    if not rows:return None
    row=rows[0]; count=c.execute("SELECT COUNT(*) FROM review_audit WHERE object_type='video_link' AND object_id=? "
        "AND decision='link-started' AND rowid>?",(row['object_id'],row['attempt_row'])).fetchone()[0]
    if count!=int(started):return None
    saved=json.loads(row['previous_state'])
    require(_context(store,c,row['object_id'])==saved['binding'],'DAILY_VIDEO_LINK_BINDING_CHANGED')
    return saved


def begin_link(store, task_id, document_id, tab_id, transfer_id):
    with store.transaction() as c:
        saved=pending_link(store,c,task_id)
        require(saved and saved['transfer_id']==transfer_id,'DAILY_VIDEO_LINK_NOT_SCHEDULED')
        job=saved['binding']['job']
        require(job['document_id']==document_id and job['tab_id']==tab_id,'DAILY_DOCUMENT_CHANGED')
        _audit(c,task_id,{'transfer_id':transfer_id},'link-started')
        return job


def complete_link(store, task_id, document_id, tab_id, transfer_id, url, checked_at_ms):
    validate_link(url,checked_at_ms)
    with store.transaction() as c:
        saved=pending_link(store,c,task_id,started=True)
        require(saved and saved['transfer_id']==transfer_id,'DAILY_VIDEO_LINK_NOT_SCHEDULED')
        job=saved['binding']['job']
        require(job['document_id']==document_id and job['tab_id']==tab_id,'DAILY_DOCUMENT_CHANGED')
        topic=store.topic(c,job['session_id'],job['scope'])
        from .daily_seedance_display import video_link_text
        mid=store.emit_daily(c,'video-link-recovery:'+task_id+':0',topic,
                            video_link_text(c,job,topic,url),purpose='video_link')
        _audit(c,task_id,{'url':url,'checked_at_ms':checked_at_ms,'outbox_id':mid},'link-complete')
        # The old upload UNKNOWN, file and paused topic remain unchanged.
        return mid


def fail_link(store, task_id, code):
    require(matches(CODE,code),'DAILY_ERROR_CODE_INVALID')
    with store.transaction() as c:
        row=c.execute("SELECT rowid FROM review_audit WHERE object_type='video_link' AND object_id=? AND decision=? ORDER BY rowid DESC LIMIT 1",(task_id,DECISION)).fetchone()
        if row and c.execute("SELECT 1 FROM review_audit WHERE object_type='video_link' AND object_id=? AND decision='link-started' AND rowid>?",(task_id,row[0])).fetchone() \
            and not c.execute("SELECT 1 FROM review_audit WHERE object_type='video_link' AND object_id=? AND decision IN ('link-complete','link-failed') AND rowid>?",(task_id,row[0])).fetchone():
            _audit(c,task_id,{'code':code},'link-failed')
