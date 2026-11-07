"""Durable daily execution checkpoints. Browser side effects happen elsewhere."""
import json
import re
import time
import uuid

from .daily_store import encoded, require

CHAT = re.compile(r'https://poe\.com/chat/[a-zA-Z0-9]{8,64}')
MESSAGE = re.compile(r'message-[1-9][0-9]{0,23}')
TOKEN = re.compile(r'[0-9a-f]{32}')
DOCUMENT = re.compile(r'[a-zA-Z0-9-]{1,80}')
CODE = re.compile(r'[A-Z][A-Z0-9_]{0,95}')
PREBIND_CAPABILITY = 'daily-prebind-cleanup-v1'


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def answer_parts(text, limit=12000):
    """Feishu limits bytes; split only at Unicode character boundaries."""
    require(type(limit) is int and limit >= 4, 'DAILY_ANSWER_PART_LIMIT_INVALID')
    raw = text.encode('utf-8')
    start = 0
    while start < len(raw):
        end = min(start + limit, len(raw))
        # The first byte after a slice must start a UTF-8 code point. This
        # preserves the existing greedy partition and deterministic part IDs.
        while end < len(raw) and raw[end] & 0xc0 == 0x80:
            end -= 1
        yield raw[start:end].decode('utf-8')
        start = end


class DailyExecution:
    def __init__(self, store, *, clock=time.time):
        self.store, self.clock = store, clock

    def unbound(self, c, task_id):
        executor = c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone()
        job = c.execute('SELECT t.*,j.phase,j.session_id,j.batch_id,j.document_id,j.tab_id,'
                        'j.submission_id,j.question_id,j.answer_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',
                        (task_id,)).fetchone()
        if (not executor or executor['clean'] or executor['task_id'] != task_id
                or executor['document_id'] is not None or type(executor['tab_id']) is not int
                or not job or job['state'] not in ('FAILED', 'QUEUED') or job['phase'] != job['state']
                or any(job[key] is not None for key in ('document_id','tab_id','submission_id','question_id','answer_id'))
                or job['state'] == 'QUEUED' and (job['lease'] is not None or job['lease_until'] is not None)):
            return None
        return dict(job)

    def release_unbound(self, task_id, tab_id, document_id, url, proof):
        require(matches(DOCUMENT, document_id) and type(tab_id) is int and 0 < tab_id < 2147483648
                and type(proof) is dict and set(proof)=={'code','empty','read_only'}
                and proof['code']=='DAILY_PREBIND_EMPTY_VERIFIED' and proof['empty'] is True and proof['read_only'] is True,
                'DAILY_PREBIND_PROOF_INVALID')
        with self.store.transaction() as c:
            job = self.unbound(c, task_id)
            require(job is not None, 'DAILY_PREBIND_STATE_CHANGED')
            executor = c.execute('SELECT tab_id FROM daily_executor WHERE id=1').fetchone()
            require(executor['tab_id'] == tab_id, 'DAILY_PREBIND_TAB_CHANGED')
            topic = self.store.topic(c, job['session_id'], job['scope'])
            target = topic['poe_url'] or json.loads(job['snapshot'])['model']['url']
            require(url in (target, 'https://poe.com/'), 'DAILY_PREBIND_URL_CHANGED')
            # A recovered pre-intent claim is retired, never silently submitted
            # again after its failed preparation. Existing failures stay intact.
            if job['state'] == 'QUEUED':
                c.execute("UPDATE tasks SET state='FAILED',finished=? WHERE id=?", (self.clock(),task_id))
                c.execute("UPDATE daily_jobs SET phase='FAILED',error_code='DAILY_PREBIND_INTERRUPTED' WHERE task_id=?", (task_id,))
                c.execute("UPDATE daily_batches SET state='FAILED' WHERE id=?", (job['batch_id'],))
                self.store.emit_daily(c, 'execution-failed:'+task_id, topic,
                    '本题准备阶段中断，未提交；已核对原页面为空，不会自动重试。\nDAILY_PREBIND_INTERRUPTED', purpose='execution_error')
            c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', ('daily_prebind_release:'+task_id,
                encoded({'at':self.clock(), 'task_id':task_id,'tab_id':tab_id,'document_id':document_id,
                         'url':url,'previous_state':job['state'],'proof':proof})))
            c.execute('UPDATE daily_executor SET clean=1,code=NULL WHERE id=1')

    def bound(self, c, task_id, lease, phases, *, live=True):
        row = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.document_id,j.tab_id,j.parameters_readback,'
            'j.submission_id,j.question_id,j.answer_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',
            (task_id,)).fetchone()
        require(row is not None and row['lease'] == lease and row['state']=='RUNNING'
                and row['phase'] in phases, 'DAILY_EXECUTION_STATE_CHANGED')
        require(not live or self.clock() < row['lease_until'], 'DAILY_LEASE_EXPIRED')
        return dict(row)

    def bind_page(self, task_id, lease, document_id, tab_id, url):
        require(matches(DOCUMENT, document_id) and type(tab_id) is int and 0 < tab_id < 2147483648,
                'DAILY_DOCUMENT_INVALID')
        with self.store.transaction() as c:
            job = self.bound(c,task_id,lease,{'PREPARING'})
            topic = self.store.topic(c,job['session_id'],job['scope'])
            snap = json.loads(job['snapshot'])
            require(url == (topic['poe_url'] or snap['model']['url']), 'DAILY_CONVERSATION_CHANGED')
            require(job['document_id'] is None, 'DAILY_DOCUMENT_ALREADY_BOUND')
            c.execute('UPDATE daily_jobs SET document_id=?,tab_id=? WHERE task_id=?',(document_id,tab_id,task_id))
            c.execute('UPDATE daily_executor SET task_id=?,tab_id=?,document_id=?,clean=0,code=NULL WHERE id=1',
                      (task_id,tab_id,document_id))

    def prepared(self, task_id, lease, document_id, tab_id, readback):
        with self.store.transaction() as c:
            job = self.bound(c,task_id,lease,{'PREPARING'})
            require(job['document_id']==document_id and job['tab_id']==tab_id,'DAILY_DOCUMENT_CHANGED')
            expected = json.loads(job['snapshot'])['parameters']
            # JSON equality is type sensitive (False must not equal zero).
            require(type(readback) is dict and encoded(readback)==encoded(expected),'DAILY_PARAMETERS_MISMATCH')
            c.execute("UPDATE daily_jobs SET phase='PREPARED',parameters_readback=? WHERE task_id=?",
                      (encoded(readback),task_id))

    def intent(self, task_id, lease, document_id, tab_id):
        with self.store.transaction() as c:
            job = self.bound(c,task_id,lease,{'PREPARED'})
            from .daily_video_results import is_video, require_generation_ready, needs_reference_capability, REFERENCE_CAPABILITY
            snapshot = json.loads(job['snapshot'])
            if snapshot.get('seedance_draft'):
                from .daily_seedance_drafts import assert_final_binding
                assert_final_binding(c,job,self.store.topic(c,job['session_id'],job['scope']),snapshot)
            from .daily_model_support import require_ready
            require_ready(c, snapshot['model'], live=True, now=self.clock())
            if is_video(snapshot):
                require_generation_ready(c, snapshot['model'], now=self.clock(), live=True)
                if needs_reference_capability(snapshot['model'], snapshot['files']):
                    health = dict(c.execute("SELECT key,value FROM runtime_health WHERE key IN ('daily_gateway','daily_native')"))
                    require(all(json.loads(health[key]).get('reference_capability') == REFERENCE_CAPABILITY
                                for key in ('daily_gateway','daily_native')), 'DAILY_VIDEO_REFERENCE_CAPABILITY_NOT_READY')
            require(job['document_id']==document_id and job['tab_id']==tab_id,'DAILY_DOCUMENT_CHANGED')
            permit = uuid.uuid4().hex
            c.execute("UPDATE daily_jobs SET phase='INTENT',submission_id=? WHERE task_id=?",(permit,task_id))
            return permit

    def submitted(self, task_id, lease, document_id, tab_id, permit, chat_url, question_id):
        require(matches(CHAT,chat_url) and matches(MESSAGE,question_id),'DAILY_SUBMISSION_UNVERIFIED')
        with self.store.transaction() as c:
            job = self.bound(c,task_id,lease,{'INTENT'})
            require(job['document_id']==document_id and job['tab_id']==tab_id and job['submission_id']==permit,
                    'DAILY_DOCUMENT_CHANGED')
            topic = self.store.topic(c,job['session_id'],job['scope'])
            require(topic['poe_url'] in (None,chat_url) and question_id not in (topic['last_question_id'],topic['last_answer_id']),
                    'DAILY_CONVERSATION_CHANGED')
            require(c.execute('SELECT 1 FROM daily_sessions WHERE poe_url=? AND id!=?',(chat_url,topic['id'])).fetchone() is None,
                    'DAILY_CONVERSATION_ALREADY_BOUND')
            if topic['poe_url'] is None:
                # A new daily topic must not adopt a legacy owner's conversation.
                require(c.execute('SELECT 1 FROM poe_text_sessions WHERE chat_url=?',(chat_url,)).fetchone() is None
                        and c.execute('SELECT 1 FROM poe_execution WHERE chat_url=?',(chat_url,)).fetchone() is None,
                        'DAILY_LEGACY_CONVERSATION_REJECTED')
            c.execute("UPDATE daily_jobs SET phase='SUBMITTED',question_id=? WHERE task_id=?",(question_id,task_id))
            c.execute('UPDATE daily_sessions SET poe_url=? WHERE id=?',(chat_url,topic['id']))

    def complete(self, task_id, lease, document_id, tab_id, permit, question_id, answer_id, answer):
        require(matches(MESSAGE,answer_id) and answer_id!=question_id and isinstance(answer,str)
                and answer.strip() and len(answer)<=120000 and '\x00' not in answer,'DAILY_ANSWER_INVALID')
        try:
            parts = list(answer_parts(answer))
        except UnicodeError:
            require(False,'DAILY_ANSWER_INVALID')
        with self.store.transaction() as c:
            job = self.bound(c,task_id,lease,{'SUBMITTED'})
            from .daily_video_results import is_video
            require(not is_video(json.loads(job['snapshot'])), 'DAILY_VIDEO_FILE_RESULT_REQUIRED')
            from .daily_model_support import is_image
            require(not is_image(json.loads(job['snapshot'])), 'DAILY_IMAGE_RESULT_REQUIRED')
            require(job['document_id']==document_id and job['tab_id']==tab_id and job['submission_id']==permit
                    and job['question_id']==question_id,'DAILY_DOCUMENT_CHANGED')
            topic = self.store.topic(c,job['session_id'],job['scope'])
            require(answer_id not in (topic['last_question_id'],topic['last_answer_id']),'DAILY_ANSWER_ID_REUSED')
            model = json.loads(topic['model'])['id']
            for i, part in enumerate(parts):
                prefix = '[Poe / ' + model + ']' + (f' ({i+1}/{len(parts)})' if len(parts)>1 else '')
                self.store.emit_daily(c,f'answer:{task_id}:{i}',topic,prefix+'\n'+part,purpose='answer')
            c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?",
                      (answer,self.clock(),task_id))
            c.execute("UPDATE daily_jobs SET phase='DONE',answer_id=? WHERE task_id=?",(answer_id,task_id))
            c.execute("UPDATE daily_batches SET state='DONE' WHERE id=?",(job['batch_id'],))
            c.execute('UPDATE daily_sessions SET last_question_id=?,last_answer_id=? WHERE id=?',
                      (question_id,answer_id,topic['id']))

    def fail(self, task_id, lease, code):
        require(matches(CODE,code),'DAILY_ERROR_CODE_INVALID')
        with self.store.transaction() as c:
            completed=c.execute("SELECT t.lease,j.phase FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
                                "WHERE t.id=? AND t.state='SUCCEEDED'",(task_id,)).fetchone()
            if completed:
                # An answer can already be durable when page cleanup fails.
                # Preserve success and its unique outbox; record only the
                # cleanup diagnostic, with the existing exact executor lease.
                executor=c.execute('SELECT task_id,clean FROM daily_executor WHERE id=1').fetchone()
                require(completed['lease']==lease and completed['phase']=='DONE' and executor
                        and executor['task_id']==task_id and not executor['clean'],'DAILY_EXECUTION_STATE_CHANGED')
                c.execute('UPDATE daily_jobs SET error_code=? WHERE task_id=?',(code,task_id))
                c.execute('UPDATE daily_executor SET code=? WHERE id=1',(code,))
                return 'SUCCEEDED'
            job = self.bound(c,task_id,lease,{'PREPARING','PREPARED','INTENT','SUBMITTED','GENERATED'},live=False)
            unknown = job['phase'] in ('INTENT','SUBMITTED','GENERATED')
            state = 'NEEDS_REVIEW' if unknown else 'FAILED'
            c.execute('UPDATE tasks SET state=?,finished=? WHERE id=?',(state,self.clock(),task_id))
            c.execute('UPDATE daily_jobs SET phase=?,error_code=? WHERE task_id=?',(state,code,task_id))
            c.execute('UPDATE daily_batches SET state=? WHERE id=?',(state,job['batch_id']))
            if unknown:
                c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?",(job['session_id'],))
            topic = self.store.topic(c,job['session_id'],job['scope'])
            text = ('本题可能已提交，已暂停本话题供核对，不会自动重发。' if unknown
                    else '本题未提交，执行失败；原任务不会自动重试。')
            if job['phase']=='GENERATED':
                text = '视频已生成，但文件接收未完成，已暂停本话题供核对；不会重新生成。'
            self.store.emit_daily(c,'execution-failed:'+task_id,topic,text+'\n'+code,purpose='execution_error')
            return state

    def cleaned(self, task_id, *, tab_id=None, document_id=None, tab_closed=False):
        require(type(tab_closed) is bool,'DAILY_CLEANUP_INVALID')
        with self.store.transaction() as c:
            row = c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone()
            require(row is not None and row['task_id']==task_id,'DAILY_CLEANUP_TASK_CHANGED')
            running = c.execute("SELECT 1 FROM tasks WHERE id=? AND state='RUNNING'",(task_id,)).fetchone()
            require(running is None,'DAILY_TASK_STILL_RUNNING')
            require(tab_closed or row['tab_id']==tab_id and row['document_id']==document_id,'DAILY_CLEANUP_DOCUMENT_CHANGED')
            c.execute('UPDATE daily_executor SET clean=1,code=NULL WHERE id=1')
            from .daily_video_results import resume_after_page_cleanup
            resume_after_page_cleanup(self.store,c,task_id)
            from .daily_image_results import resume_after_page_cleanup as resume_images
            resume_images(self.store,c,task_id)
