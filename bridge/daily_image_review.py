"""Schedule the normal browser transport for a known pre-send image failure.

A reviewed original result is read once, never generated again. Old failures
and unknown receipts remain untouched; no existing file write is retried.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .attachment_stream import _linked
from .daily_headless_setup import idle
from .daily_image_results import DailyImageResults, _new_delivery, validate_images
from .daily_model_support import is_image
from .daily_store import encoded, require
from .lock import ProcessLock


def _delivery(c, mid):
    row=c.execute("SELECT i.*,o.state outbox_state,o.content,o.scope,o.chat_id,d.session_id,d.reply_to,"
                  "d.thread_id,d.reply_in_thread,d.purpose,d.msg_type,d.platform_message_id FROM daily_image_deliveries i "
                  "JOIN outbox o ON o.id=i.outbox_id JOIN daily_outbox d ON d.id=i.outbox_id WHERE i.outbox_id=?",(mid,)).fetchone()
    return dict(row) if row else None


def _closed_unread(c, mid):
    """Only the immutable failed attempt covered by an explicit close audit."""
    failed=_delivery(c,mid)
    read=c.execute('SELECT * FROM daily_image_reads WHERE outbox_id=?',(mid,)).fetchone()
    require(failed and read and failed['kind']=='review_link' and failed['state']==failed['outbox_state']=='FAILED'
            and failed['error_code']=='DAILY_WAIT_READER_CHANGED' and failed['attempts']==0 and failed['delivery_paused']==1
            and failed['content']==encoded({'text':''}) and failed['file_key'] is None and failed['platform_message_id'] is None
            and read['state']=='CLOSED' and read['reader'] is None and read['borrowed']==0 and read['size']==0
            and read['local_ref'] is None and read['mime'] is None and read['declared_size'] is None,
            'DAILY_IMAGE_RECOVERY_NOT_CLOSED_UNREAD')
    audits=c.execute("SELECT * FROM review_audit WHERE object_type='image-reader-close' AND object_id=?",
                     (read['transfer_id'],)).fetchall()
    require(len(audits)==1,'DAILY_IMAGE_RECOVERY_CLOSE_AUDIT_REQUIRED')
    audit=audits[0];before=json.loads(audit['previous_state']);decision=json.loads(audit['decision'])
    require(decision.get('action')=='operator-confirmed-close-without-retry' and decision.get('failed_delivery_preserved') is True
            and before['read']['state']=='FAILED' and before['read']['error_code']=='DAILY_WAIT_READER_CHANGED'
            and {k:read[k] for k in read.keys() if k not in ('state','updated')}==
                {k:v for k,v in before['read'].items() if k not in ('state','updated')}
            and all(failed[k]==v for k,v in before['delivery'].items()),'DAILY_IMAGE_RECOVERY_CLOSE_AUDIT_CHANGED')
    return {'delivery':failed,'read':dict(read),'close_audit_id':audit['id']}


def close_unregistered_reader(store, transfer_id, observation, *, apply=False):
    """Audit an operator-observed close before the creation ID reached Native.

    This only releases a failed, zero-byte read. It does not retry the read,
    confirm delivery, clear its failure, or reopen the original topic.
    """
    from .daily_execution import TOKEN, matches
    from .daily_headless import read_health
    from .daily_image_browser import BrowserImageReads
    from .daily_startup import read_json
    require(matches(TOKEN,transfer_id) and type(apply) is bool and type(observation) is dict,
            'DAILY_IMAGE_CLOSE_ARGUMENT_INVALID')
    root=Path(store.path).resolve().parent.parent
    reads=BrowserImageReads(DailyImageResults(store))
    def context(c):
        row=reads.active(c)
        require(row and row['transfer_id']==transfer_id and row['state']=='FAILED'
                and row['error_code']=='DAILY_WAIT_READER_CHANGED' and row['reader'] is None
                and row['borrowed']==0 and row['size']==0 and row['local_ref'] is None
                and row['mime'] is None and row['declared_size'] is None,'DAILY_IMAGE_CLOSE_NOT_UNREAD')
        delivery,image,job,binding=reads.context(c,row['outbox_id'])
        content=c.execute('SELECT content FROM outbox WHERE id=?',(row['outbox_id'],)).fetchone()[0]
        require(delivery['state']=='FAILED' and delivery['outbox_state']=='FAILED'
                and delivery['error_code']==row['error_code'] and delivery['delivery_paused']==1
                and delivery['attempts']==0 and delivery['kind'] in ('link','review_link')
                and content==encoded({'text':''}),'DAILY_IMAGE_CLOSE_NOT_UNREAD')
        # The browser tool's observation is explicitly operator evidence; never
        # fabricate a Native reader/document binding for this old orphan.
        launch=read_json(root/'.local/daily-headless-launch.json')
        browser=read_health(c)
        require(set(observation)=={'mode','launch_id','tab_id','binding','source_url','draft_empty',
                'send_disabled','closed','only_bootstrap_remaining','observed_at'}
                and observation['mode']=='operator-observed-unregistered-reader-close'
                and matches(TOKEN,observation['launch_id']) and observation['launch_id']==launch.get('launch_id')==browser.get('launch_id')
                and launch.get('state')=='STARTED' and browser.get('state')=='DISCONNECTED'
                and type(observation['tab_id']) is int and 0<observation['tab_id']<2147483648
                and observation['binding']==binding and observation['source_url']==image['source_url']
                and all(observation[k] is True for k in ('draft_empty','send_disabled','closed','only_bootstrap_remaining'))
                and type(observation['observed_at']) in (int,float) and 0<=time.time()-observation['observed_at']<=1800,
                'DAILY_IMAGE_CLOSE_OBSERVATION_INVALID')
        for key in ('daily_gateway','daily_native'):
            health=c.execute('SELECT value FROM runtime_health WHERE key=?',(key,)).fetchone()
            require(health and json.loads(health[0]).get('state')=='CLOSED','DAILY_IMAGE_CLOSE_SERVICE_ACTIVE')
        require(not c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
                             ('image-reader-close',transfer_id)).fetchone(),'DAILY_IMAGE_CLOSE_ALREADY_REVIEWED')
        require(c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0]==1
                and not c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.state IN ('QUEUED','RUNNING')").fetchone()
                and not c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone()
                and not c.execute("SELECT 1 FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state IN ('PENDING','SENDING','WAITING_FILE')").fetchone(),
                'DAILY_IMAGE_CLOSE_REQUIRES_IDLE')
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_video_results'").fetchone():
            require(not c.execute("SELECT 1 FROM daily_video_results WHERE state IN ('RECEIVING','UPLOADING','RECOVERY_RECEIVING','CLEANING')").fetchone(),
                    'DAILY_IMAGE_CLOSE_REQUIRES_IDLE')
        return {'read':row,'delivery':delivery,'image':image,'job':job,'binding':binding}
    with ProcessLock(root/'.local/gateway.lock'),ProcessLock(root/'.local/browser-executor.lock'), \
            ProcessLock(root/'.local/daily-headless-lifecycle.lock'):
        with closing(store.connect()) as c:
            before=context(c)
            preview={'ok':True,'code':'DAILY_IMAGE_READER_CLOSE_READY','applied':False,'will_retry':False}
            if not apply:return preview
            directory=root/'.local/backups';directory.mkdir(exist_ok=True)
            require(not _linked(directory.lstat()),'DAILY_BACKUP_FAILED')
            backup=directory/('image-reader-close-'+uuid.uuid4().hex+'.sqlite3')
            with sqlite3.connect(backup) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall()==[('ok',)],'DAILY_BACKUP_FAILED')
        with store.transaction() as c:
            require(context(c)==before,'DAILY_IMAGE_CLOSE_STATE_CHANGED')
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('image-reader-close',transfer_id,encoded(before),encoded({'action':'operator-confirmed-close-without-retry',
                       'observation':observation,'backup':backup.name,'failed_delivery_preserved':True}),time.time()))
            c.execute("UPDATE daily_image_reads SET state='CLOSED',updated=? WHERE transfer_id=?",(time.time(),transfer_id))
            idle(c)
        return {**preview,'code':'DAILY_IMAGE_READER_CLOSED_WITHOUT_RETRY','applied':True,'backup':str(backup)}


def recovered_read_failures(c, task_id):
    """Known pre-send failures covered by a separately audited, SENT receipt.

    This never rewrites an old UNKNOWN or reopens its topic for generation.
    """
    covered = set()
    for audit in c.execute("SELECT * FROM review_audit WHERE object_type='image-original' AND object_id LIKE ?",
                           (task_id+':%',)).fetchall():
        prior, decision = json.loads(audit['previous_state']), json.loads(audit['decision'])
        if (decision.get('action') != 'read-original-through-browser-once'
                or decision.get('old_failure_preserved') is not True
                or prior.get('task_id') != task_id or prior.get('kind') != 'link'
                or prior.get('state') != 'FAILED' or prior.get('error_code') != 'DAILY_IMAGE_SOURCE_ACCESS_DENIED'
                or prior.get('file_key') is not None or prior.get('platform_message_id') is not None
                or prior.get('content') != encoded({'text':''})
                or decision.get('previous_link_outbox_id') != prior.get('outbox_id')):
            continue
        old=_delivery(c,prior['outbox_id']);new=_delivery(c,decision.get('outbox_id'));previous_failed=None
        if new and new['state']=='FAILED':
            recovery=c.execute("SELECT * FROM review_audit WHERE object_type='image-reader-recovery' AND object_id=?",
                               (new['outbox_id'],)).fetchall()
            if len(recovery)==1:
                from .domain import BridgeError
                try:closed=_closed_unread(c,new['outbox_id'])
                except BridgeError:continue
                before=json.loads(recovery[0]['previous_state']);next_step=json.loads(recovery[0]['decision'])
                if (before!=closed or next_step.get('action')!='read-closed-original-once'
                        or next_step.get('original_audit_id')!=audit['id']):continue
                previous_failed=new['outbox_id'];new=_delivery(c,next_step.get('outbox_id'))
        job = c.execute('SELECT question_id,answer_id FROM daily_jobs WHERE task_id=?', (task_id,)).fetchone()
        image = c.execute('SELECT source_url FROM daily_image_results WHERE task_id=? AND position=?',
                          (task_id,prior['position'])).fetchone()
        if (old and dict(old) == prior and new and new['outbox_state'] == 'SENT' and new['platform_message_id']
                and new['state'] in ('STAGED','SENT') and not new['delivery_paused']
                and all(new[k] == prior[k] for k in ('task_id','position','scope','chat_id','session_id','reply_to','thread_id','reply_in_thread'))
                and job and all(decision.get(k) == job[k] for k in ('question_id','answer_id'))
                and image and image['source_url'] == decision.get('source_url')):
            covered.add(prior['outbox_id'])
            if previous_failed:covered.add(previous_failed)
    return covered


def resume_removed_link(store, mid, observation, *, apply=False):
    """Release a verified link lost only to the old immediate-close check.

    The observed failure is saved in the audit. This resumes the same unsent
    outbox; it never opens a page, fetches an image, or retries an external write.
    """
    from .daily_execution import TOKEN, matches
    from .daily_headless import read_health
    from .daily_image_browser import BrowserImageReads, reader_valid
    from .daily_image_results import MIMES, image_link_text
    from .daily_model_support import IMAGE_MODEL
    from .daily_startup import read_json
    require(matches(TOKEN,mid) and type(observation) is dict and type(apply) is bool,
            'DAILY_IMAGE_CLOSE_ARGUMENT_INVALID')
    root=Path(store.path).resolve().parent.parent
    reads=BrowserImageReads(DailyImageResults(store))
    def context(c):
        row=reads.active(c)
        require(row and row['outbox_id']==mid and row['state']=='FAILED'
                and row['error_code']=='DAILY_WAIT_CLOSE_UNVERIFIED' and row['borrowed']==0
                and row['size']==0 and row['local_ref'] is None and row['declared_size'] is None
                and row['mime'] in MIMES and row['reader'] and reader_valid(json.loads(row['reader'])),
                'DAILY_IMAGE_VERIFIED_LINK_REQUIRED')
        delivery,image,_,binding=reads.context(c,mid)
        outbox=dict(c.execute('SELECT * FROM outbox WHERE id=?',(mid,)).fetchone())
        expected=(f"[Poe / {IMAGE_MODEL}] 第{delivery['position']+1}张原图\n{image['source_url']}\n"
                  '请及时保存，链接有效期由Poe决定。\n直接回复本条“发送原图”可获取本次生成的全部原文件，不会重新生成。')
        require(delivery['kind'] in ('link','review_link','reader_review_link') and delivery['attempts']==0
                and delivery['state']==delivery['outbox_state']=='FAILED' and delivery['delivery_paused']==1
                and delivery['error_code']==outbox['error_code']==row['error_code']
                and outbox['content'] in (encoded({'text':expected}),
                                         encoded({'text':image_link_text(delivery['position'],image['source_url'])})),
                'DAILY_IMAGE_VERIFIED_LINK_REQUIRED')
        launch=read_json(root/'.local/daily-headless-launch.json');browser=read_health(c)
        require(set(observation)=={'mode','launch_id','reader','binding','source_url','closed',
                                    'only_bootstrap_remaining','observed_at'}
                and observation['mode']=='operator-observed-removed-reader-close'
                and observation['launch_id']==launch.get('launch_id')==browser.get('launch_id')
                and matches(TOKEN,observation['launch_id']) and launch.get('state')=='STARTED'
                and browser.get('state')=='DISCONNECTED' and observation['reader']==json.loads(row['reader'])
                and observation['binding']==binding and observation['source_url']==image['source_url']
                and observation['closed'] is True and observation['only_bootstrap_remaining'] is True
                and type(observation['observed_at']) in (int,float)
                and row['updated']<=observation['observed_at']<=time.time()
                and time.time()-observation['observed_at']<=1800,'DAILY_IMAGE_CLOSE_OBSERVATION_INVALID')
        health={}
        for key in ('daily_gateway','daily_native'):
            saved=c.execute('SELECT value FROM runtime_health WHERE key=?',(key,)).fetchone()
            require(saved is not None,'DAILY_IMAGE_CLOSE_SERVICE_ACTIVE')
            health[key]=json.loads(saved[0])
        require(all(value.get('state')=='CLOSED' for value in health.values())
                and matches(TOKEN,health['daily_gateway'].get('run_id'))
                and health['daily_gateway'].get('run_id')==health['daily_native'].get('gateway_run_id')
                and all(value.get('image_capability') in ('daily-image-browser-v2','daily-image-browser-v3')
                        for value in health.values()),'DAILY_IMAGE_CLOSE_SERVICE_ACTIVE')
        require(not c.execute("SELECT 1 FROM review_audit WHERE object_type='image-close-release' AND object_id=?",
                              (row['transfer_id'],)).fetchone(),'DAILY_IMAGE_CLOSE_ALREADY_REVIEWED')
        require(c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0]==1
                and not c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.state IN ('QUEUED','RUNNING')").fetchone()
                and not c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone()
                and not c.execute("SELECT 1 FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state IN ('PENDING','SENDING','WAITING_FILE')").fetchone(),
                'DAILY_IMAGE_CLOSE_REQUIRES_IDLE')
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_video_results'").fetchone():
            require(not c.execute("SELECT 1 FROM daily_video_results WHERE state IN ('RECEIVING','UPLOADING','RECOVERY_RECEIVING','CLEANING')").fetchone(),
                    'DAILY_IMAGE_CLOSE_REQUIRES_IDLE')
        return dict(read=row,delivery=delivery,outbox=outbox,image=image,binding=binding)
    with ProcessLock(root/'.local/gateway.lock'),ProcessLock(root/'.local/browser-executor.lock'), \
            ProcessLock(root/'.local/daily-headless-lifecycle.lock'):
        with closing(store.connect()) as c:
            before=context(c)
            preview=dict(ok=True,code='DAILY_IMAGE_CLOSED_LINK_RELEASE_READY',applied=False,
                         outbox_id=mid,new_generation=False,new_read=False,new_delivery=False)
            if not apply:return preview
            directory=root/'.local/backups';directory.mkdir(exist_ok=True)
            require(not _linked(directory.lstat()),'DAILY_BACKUP_FAILED')
            backup=directory/('image-close-release-'+uuid.uuid4().hex+'.sqlite3')
            with sqlite3.connect(backup) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall()==[('ok',)],'DAILY_BACKUP_FAILED')
        with store.transaction() as c:
            require(context(c)==before,'DAILY_IMAGE_CLOSE_STATE_CHANGED')
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('image-close-release',before['read']['transfer_id'],encoded(before),encoded(dict(
                       action='release-verified-link-after-observed-close',observation=observation,backup=backup.name,
                       original_failure_preserved=True,outbox_id=mid)),time.time()))
            c.execute("UPDATE daily_image_reads SET state='CLOSED',updated=? WHERE outbox_id=?",(time.time(),mid))
            # Failure details remain in the read and audit; only this unsent
            # delivery advances. A lost subsequent receipt still becomes UNKNOWN.
            c.execute("UPDATE daily_image_deliveries SET state='STAGED',delivery_paused=0,error_code=NULL WHERE outbox_id=?",(mid,))
            c.execute("UPDATE outbox SET state='PENDING',error_code=NULL WHERE id=?",(mid,))
        return {**preview,'code':'DAILY_IMAGE_CLOSED_LINK_RELEASED','applied':True,'backup':str(backup)}


def _context(store, c, task_id, position, source_url, question_id, answer_id):
    job = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.question_id,j.answer_id FROM tasks t '
                    'JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?', (task_id,)).fetchone()
    require(job is not None and job['state'] == 'SUCCEEDED' and job['phase'] == 'DONE',
            'DAILY_IMAGE_REVIEW_TASK_INVALID')
    snap = json.loads(job['snapshot'])
    topic = store.topic(c, job['session_id'], job['scope'])
    require(is_image(snap) and topic['state'] == 'REVIEW' and topic['thread_id'] and topic['root_id']
            and topic['poe_url'] and all(snap[k] == topic[k] for k in ('app_id','tenant_key','user_id','thread_id','root_id'))
            and snap['session_id'] == topic['id'] and snap['reply_chat_id'] == topic['chat_id']
            and snap['model'] == json.loads(topic['model']) and snap['parameters'] == json.loads(topic['parameters'])
            and job['question_id'] == question_id == topic['last_question_id']
            and job['answer_id'] == answer_id == topic['last_answer_id'], 'DAILY_IMAGE_REVIEW_BINDING_CHANGED')
    batch = c.execute('SELECT * FROM daily_batches WHERE id=?', (job['batch_id'],)).fetchone()
    require(batch and batch['state'] in ('DONE','CLEANED') and batch['task_id'] == task_id
            and batch['session_id'] == topic['id'] and batch['scope'] == job['scope']
            and snap['batch_id'] == batch['id'] and snap['question'] == batch['question']
            and snap['source_message_id'] == batch['source_message_id'], 'DAILY_IMAGE_REVIEW_BINDING_CHANGED')
    image = c.execute('SELECT * FROM daily_image_results WHERE task_id=? AND position=?', (task_id,position)).fetchone()
    require(image and image['source_url'] == source_url and image['local_ref'] is None and image['size'] == 0,
            'DAILY_IMAGE_REVIEW_SOURCE_CHANGED')
    validate_images([{k:image[k] for k in ('source_url','width','height')}])
    # Only the narrow pre-send HEAD failure is eligible. Never reinterpret an
    # upload failure, a staged/sent link, or an existing file delivery.
    prior = c.execute("SELECT i.*,o.state outbox_state,o.content,o.scope,o.chat_id,d.session_id,d.reply_to,"
                      "d.thread_id,d.reply_in_thread,d.purpose,d.msg_type,d.platform_message_id FROM daily_image_deliveries i "
                      "JOIN outbox o ON o.id=i.outbox_id JOIN daily_outbox d ON d.id=i.outbox_id "
                      "WHERE i.task_id=? AND i.position=? AND i.kind='link'", (task_id,position)).fetchone()
    require(prior and prior['state'] == 'FAILED' and prior['outbox_state'] in ('FAILED','UNKNOWN')
            and prior['error_code'] == 'DAILY_IMAGE_SOURCE_ACCESS_DENIED' and prior['delivery_paused'] == 1
            and prior['file_key'] is None and prior['platform_message_id'] is None
            and prior['content'] == encoded({'text':''}) and prior['scope'] == topic['scope']
            and prior['chat_id'] == topic['chat_id'] and prior['session_id'] == topic['id']
            and prior['reply_to'] == topic['root_id'] and prior['thread_id'] == topic['thread_id']
            and prior['reply_in_thread'] == 1 and prior['purpose'] == 'image_link' and prior['msg_type'] == 'text'
            and not c.execute("SELECT 1 FROM daily_image_deliveries WHERE task_id=? AND position=? AND kind='file'",
                              (task_id,position)).fetchone(), 'DAILY_IMAGE_REVIEW_NOT_KNOWN_UNSENT')
    return dict(topic), dict(image), dict(prior)


def schedule_original(store, task_id, position, *, source_url, question_id, answer_id, apply=False):
    require(type(position) is int and position >= 0 and type(apply) is bool, 'DAILY_IMAGE_REVIEW_ARGUMENT_INVALID')
    root = Path(store.path).resolve().parent.parent
    results = DailyImageResults(store)
    require(results.enabled and results.browser_enabled, 'DAILY_IMAGE_BROWSER_SCHEMA_REQUIRED')
    with ProcessLock(root/'.local/gateway.lock'), ProcessLock(root/'.local/browser-executor.lock'):
        with closing(store.connect()) as c:
            idle(c)
            topic, image, prior = _context(store,c,task_id,position,source_url,question_id,answer_id)
            require(not c.execute("SELECT 1 FROM review_audit WHERE object_type='image-original' AND object_id=?",
                                  (task_id+':'+str(position),)).fetchone(), 'DAILY_IMAGE_REVIEW_ALREADY_USED')
            preview = {'ok':True,'code':'DAILY_IMAGE_ORIGINAL_REVIEW_READY','task_id':task_id,'position':position,
                       'original_link_failure_preserved':True,'new_generation':False,'applied':False}
            if not apply:
                return preview
            directory = root/'.local/backups'
            directory.mkdir(exist_ok=True)
            require(not _linked(directory.lstat()), 'DAILY_BACKUP_FAILED')
            backup = directory/('image-original-review-'+uuid.uuid4().hex+'.sqlite3')
            with sqlite3.connect(backup) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
        with store.transaction() as c:
            idle(c)
            require(_context(store,c,task_id,position,source_url,question_id,answer_id) == (topic,image,prior),
                    'DAILY_IMAGE_REVIEW_BINDING_CHANGED')
            now = time.time()
            mid = _new_delivery(c,topic,task_id,position,'review_link',now)
            c.execute("UPDATE daily_image_deliveries SET state='WAIT_BROWSER' WHERE outbox_id=?", (mid,))
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('image-original',task_id+':'+str(position),encoded(prior),encoded({
                          'action':'read-original-through-browser-once','outbox_id':mid,
                          'previous_link_outbox_id':prior['outbox_id'],'question_id':question_id,'answer_id':answer_id,
                          'source_url':source_url,'backup':backup.name,'old_failure_preserved':True}),now))
        return {**preview,'code':'DAILY_IMAGE_ORIGINAL_READ_SCHEDULED','applied':True,'outbox_id':mid,'backup':str(backup)}


def recover_closed_reader(store, outbox_id, *, apply=False):
    """One explicit successor to a proven unread failure; all old rows stay put."""
    from .daily_execution import TOKEN, matches
    from .daily_image_browser import CAPABILITY
    require(matches(TOKEN,outbox_id) and type(apply) is bool,'DAILY_IMAGE_RECOVERY_ARGUMENT_INVALID')
    root=Path(store.path).resolve().parent.parent
    def context(c):
        idle(c);before=_closed_unread(c,outbox_id);failed=before['delivery']
        original=c.execute("SELECT * FROM review_audit WHERE object_type='image-original' AND object_id=?",
                           (failed['task_id']+':'+str(failed['position']),)).fetchall()
        require(len(original)==1,'DAILY_IMAGE_RECOVERY_ORIGINAL_AUDIT_REQUIRED')
        audit=original[0];decision=json.loads(audit['decision'])
        require(decision.get('action')=='read-original-through-browser-once' and decision.get('outbox_id')==outbox_id
                and decision.get('old_failure_preserved') is True,'DAILY_IMAGE_RECOVERY_ORIGINAL_AUDIT_CHANGED')
        topic,image,old=_context(store,c,failed['task_id'],failed['position'],decision['source_url'],decision['question_id'],decision['answer_id'])
        require(old==json.loads(audit['previous_state']) and decision.get('previous_link_outbox_id')==old['outbox_id']
                and all(failed[k]==old[k] for k in ('task_id','position','scope','chat_id','session_id','reply_to','thread_id','reply_in_thread')),
                'DAILY_IMAGE_RECOVERY_BINDING_CHANGED')
        require(not c.execute("SELECT 1 FROM review_audit WHERE object_type='image-reader-recovery' AND object_id=?",(outbox_id,)).fetchone()
                and not c.execute("SELECT 1 FROM daily_image_deliveries WHERE task_id=? AND position=? AND kind='reader_review_link'",
                                  (failed['task_id'],failed['position'])).fetchone(),'DAILY_IMAGE_RECOVERY_ALREADY_USED')
        return before,dict(audit),topic,image
    def worker(c):
        values={k:json.loads(v) for k,v in c.execute("SELECT key,value FROM runtime_health WHERE key IN ('daily_gateway','daily_native')")}
        g,n=(values.get(k,{}) for k in ('daily_gateway','daily_native'))
        return (g.get('state')==n.get('state')=='CLOSED' and g.get('run_id')
                and n.get('gateway_run_id')==g['run_id'] and g.get('image_capability')==n.get('image_capability')==CAPABILITY
                and all(type(v.get('heartbeat')) in (int,float) and 0<=time.time()-v['heartbeat']<120 for v in (g,n)))
    with ProcessLock(root/'.local/gateway.lock'),ProcessLock(root/'.local/browser-executor.lock'):
        with closing(store.connect()) as c:
            before,audit,topic,image=context(c)
            preview=dict(ok=True,code='DAILY_IMAGE_CLOSED_READ_RECOVERY_READY',applied=False,new_generation=False,
                         previous_failures_preserved=True,required_worker_capability=CAPABILITY,worker_verified=bool(worker(c)))
            if not apply:return preview
            require(worker(c),'DAILY_IMAGE_RECOVERY_WORKER_NOT_VERIFIED')
            directory=root/'.local/backups';directory.mkdir(exist_ok=True)
            require(not _linked(directory.lstat()),'DAILY_BACKUP_FAILED')
            backup=directory/('image-closed-read-recovery-'+uuid.uuid4().hex+'.sqlite3')
            with sqlite3.connect(backup) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall()==[('ok',)],'DAILY_BACKUP_FAILED')
        with store.transaction() as c:
            require(context(c)==(before,audit,topic,image) and worker(c),'DAILY_IMAGE_RECOVERY_STATE_CHANGED')
            failed=before['delivery'];now=time.time()
            mid=_new_delivery(c,topic,failed['task_id'],failed['position'],'reader_review_link',now)
            c.execute("UPDATE daily_image_deliveries SET state='WAIT_BROWSER' WHERE outbox_id=?",(mid,))
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('image-reader-recovery',outbox_id,encoded(before),encoded(dict(action='read-closed-original-once',
                       outbox_id=mid,original_audit_id=audit['id'],backup=backup.name,capability=CAPABILITY)),now))
        return {**preview,'code':'DAILY_IMAGE_CLOSED_READ_RECOVERY_SCHEDULED','applied':True,'outbox_id':mid,'backup':str(backup)}
