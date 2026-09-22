"""Typed daily Native Messaging channel; no arbitrary browser/script commands."""
from contextlib import closing
import json
from pathlib import Path
import time
import uuid

from .attachment_stream import AttachmentStream
from .daily_config import load_daily_config
from .daily_execution import DailyExecution, DOCUMENT, TOKEN, matches
from .daily_files import restore_batch
from .daily_store import DailyStore, encoded, require
from .daily_status import stop_requested
from .daily_video_results import DailyVideoResults, CAPABILITY, REFERENCE_CAPABILITY, is_video
from .daily_video_recovery import CAPABILITY as RECOVERY_CAPABILITY, scheduled, begin_read, fail_read
from .domain import BridgeError
from .lock import ProcessLock


class DailyNativeHost:
    def __init__(self,root,origin,*,clock=time.time,headless_gate=None):
        self.root=Path(root)
        self.config=load_daily_config(root)
        require(origin=='chrome-extension://'+self.config.extension_id+'/', 'DAILY_NATIVE_ORIGIN_REJECTED')
        self.store=DailyStore(self.root/'.local/state.sqlite3')
        self.execution=DailyExecution(self.store,clock=clock)
        self.video_results=DailyVideoResults(self.store,clock=clock)
        self.clock=clock
        self.lock=ProcessLock(self.root/'.local/browser-executor.lock')
        self.owned=False
        self.session,self.run_id=None,None
        self.seq=0
        self.job,self.stream=None,None
        self.transfer_finished=False
        self.closed=False
        self.last_report=None
        self.video_capability = None
        self.reference_capability = None
        self.recovery_capability = None
        self.recovery = False
        self.link_capability = None
        self.link_recovery = False
        if headless_gate is None:
            from .daily_headless_lifecycle import native_gate
            headless_gate = native_gate(self.root, clock=clock)
        self.headless_gate = headless_gate

    def report_health(self, *, force=False):
        if not self.owned:return
        now=self.clock()
        if not force and self.last_report is not None and now-self.last_report<1:return
        value={'state':'CLOSED' if self.closed else 'CONNECTED','heartbeat':now,
               'video_capability':self.video_capability if self.video_results.enabled else None,
               'reference_capability':self.reference_capability if self.video_results.enabled else None,
               'link_capability':self.link_capability if self.video_results.enabled else None,
               'gateway_run_id':self.run_id,'poe_page_state':'CHECKED_PER_TASK_ONLY'}
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_native',?)",(encoded(value),))
        self.last_report=now

    def health(self, *, connected=False):
        with closing(self.store.connect()) as c:
            row=c.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()
            stopping=bool(row and stop_requested(c,json.loads(row[0]).get('run_id')))
        require(not stopping,'DAILY_GATEWAY_STOP_REQUESTED')
        require(row is not None,'DAILY_GATEWAY_REQUIRED')
        value=json.loads(row[0])
        require(type(value) is dict and value.get('mode')=='daily' and value.get('state')=='RUNNING'
                and value.get('app_id')==self.config.app_id and value.get('tenant_key')==self.config.tenant_key
                and value.get('extension_id')==self.config.extension_id,'DAILY_GATEWAY_NOT_READY')
        stamp=value.get('heartbeat')
        require(type(stamp) in (float,int) and 0 <= self.clock()-stamp < 8,'DAILY_GATEWAY_STALE')
        require(matches(TOKEN,value.get('run_id')) and self.run_id in (None,value['run_id']),'DAILY_GATEWAY_CHANGED')
        require(not connected or value.get('connected') is True and value.get('poe_send_enabled') is True,
                'DAILY_GATEWAY_RECONNECTING')
        return value

    def interrupted(self):
        if self.closed:return True
        try:self.health();return False
        except Exception:return True

    def _request(self,job):
        snap=job['snapshot']
        if isinstance(snap,str):snap=json.loads(snap)
        with closing(self.store.connect()) as c:
            topic=self.store.topic(c,snap['session_id'],job['scope'])
            batch=dict(c.execute('SELECT * FROM daily_batches WHERE id=?',(snap['batch_id'],)).fetchone())
        files=json.loads(batch['spool_ref'])['files'] if snap['files'] else []
        return {'task_id':job['id'],'session_id':snap['session_id'],'model':snap['model'],
                'question':snap['question'],'parameters':snap['parameters'],'files':files,
                'target_url':topic['poe_url'] or snap['model']['url'],
                'last_question_id':topic['last_question_id'],'last_answer_id':topic['last_answer_id']}

    def dirty(self):
        with closing(self.store.connect()) as c:
            row=dict(c.execute('SELECT * FROM daily_executor WHERE id=1').fetchone())
            if row['clean']:return None
            job=c.execute('SELECT t.*,j.phase AS daily_phase,j.submission_id,j.document_id AS job_document_id,'
                          'j.tab_id AS job_tab_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',
                          (row['task_id'],)).fetchone()
        require(job is not None,'DAILY_EXECUTOR_STATE_INVALID')
        # recover_execution preserves the executor's original page binding but
        # resets the unsubmitted task's lease and job binding when requeuing.
        # A queued label alone does not authorize touching an existing draft.
        requeued=(job['state']=='QUEUED' and job['daily_phase']=='QUEUED' and job['submission_id'] is None
                  and job['lease'] is None and job['lease_until'] is None
                  and job['job_document_id'] is None and job['job_tab_id'] is None
                  and matches(DOCUMENT,row['document_id']) and type(row['tab_id']) is int)
        result = {**row,'task_state':job['state'],'requeued_before_intent':requeued,'job':self._request(dict(job))}
        if self.recovery_capability == RECOVERY_CAPABILITY and self.video_results.enabled:
            with closing(self.store.connect()) as c:
                found = scheduled(self.store, c, row['task_id'])
            if found:
                binding, video = found
                topic, saved = binding['topic'], binding['job']
                if topic['last_answer_id'] is None:
                    result['job']['target_url'] = result['job']['model']['url']
                result['recovery'] = {'transfer_id':video['transfer_id'], 'binding':{
                    'url':topic['poe_url'], 'question_id':saved['question_id'], 'answer_id':saved['answer_id']}}
        return result

    def respond(self,obj):
        require(not self.closed and type(obj) is dict,'DAILY_NATIVE_CLOSED')
        extras={'hello':set(),'poll':{'tab_id'},'bind':{'task_id','document_id','tab_id','url'},
                'frame':{'task_id'},'prepared':{'task_id','document_id','tab_id','parameters'},
                'intent':{'task_id','document_id','tab_id'},
                'submitted':{'task_id','document_id','tab_id','permit','chat_url','question_id'},
                'complete':{'task_id','document_id','tab_id','permit','question_id','answer_id','answer'},
                'video_begin':{'task_id','document_id','tab_id','permit','question_id','answer_id','declared_size'},
                'video_recover':{'task_id','document_id','tab_id','transfer_id'},
                'video_link_recover':{'task_id','document_id','tab_id','transfer_id'},
                'video_link':{'task_id','document_id','tab_id','transfer_id','url','checked_at_ms'},
                'video_chunk':{'task_id','document_id','tab_id','transfer_id','offset','data'},
                'video_end':{'task_id','document_id','tab_id','transfer_id','size'},
                'fail':{'task_id','code'},'cleaned':{'task_id','tab_id','document_id','tab_closed'},
                'peek':set(),'login_begin':set(),'login_report':{'check_id','report'},
                'headless_shutdown':set(),'headless_quiesce':set(),'ping':set(),'stop':set()}
        action=obj.get('action')
        require(type(action) is str and action in extras,'DAILY_NATIVE_ACTION_INVALID')
        expected={'v','action','seq','session'}|extras[action]
        if action=='hello' and 'headless_capability' in obj:
            from .daily_headless import CAPABILITY as HEADLESS_CAPABILITY
            expected.add('headless_capability')
            require(obj['headless_capability']==HEADLESS_CAPABILITY,'DAILY_HEADLESS_CAPABILITY_UNSUPPORTED')
        if action=='hello' and 'video_capability' in obj:
            expected.add('video_capability')
            require(obj['video_capability']==CAPABILITY,'DAILY_VIDEO_CAPABILITY_UNSUPPORTED')
        if action=='hello' and 'reference_capability' in obj:
            expected.add('reference_capability')
            require(obj.get('video_capability')==CAPABILITY and obj['reference_capability']==REFERENCE_CAPABILITY,
                    'DAILY_VIDEO_REFERENCE_CAPABILITY_UNSUPPORTED')
        if action=='hello' and 'recovery_capability' in obj:
            expected.add('recovery_capability')
            require(obj.get('video_capability')==CAPABILITY and obj['recovery_capability']==RECOVERY_CAPABILITY,
                    'DAILY_VIDEO_RECOVERY_CAPABILITY_UNSUPPORTED')
        if action=='hello' and 'link_capability' in obj:
            from .daily_video_results import LINK_CAPABILITY
            expected.add('link_capability')
            require(obj.get('video_capability')==CAPABILITY and obj['link_capability']==LINK_CAPABILITY,
                    'DAILY_VIDEO_LINK_CAPABILITY_UNSUPPORTED')
        require(set(obj)==expected and type(obj['v']) is int and obj['v']==15
                and type(obj['seq']) is int and obj['seq']==self.seq+1,'DAILY_NATIVE_FRAME_INVALID')
        require(len(encoded(obj).encode('utf-8'))<=768*1024,'DAILY_NATIVE_FRAME_TOO_LARGE')
        if action=='hello':
            require(self.seq==0 and obj['session'] is None,'DAILY_NATIVE_HELLO_INVALID')
            require(bool(self.headless_gate)==('headless_capability' in obj),'DAILY_BROWSER_MODE_CHANGED')
            value=self.health(connected=True)
            self.video_capability=obj.get('video_capability')
            self.reference_capability=obj.get('reference_capability')
            self.recovery_capability=obj.get('recovery_capability')
            self.link_capability=obj.get('link_capability')
            self.lock.__enter__();self.owned=True
            self.run_id=value['run_id'];self.session=uuid.uuid4().hex
            # The lock proves the preceding Native process has ended. It does
            # not prove its browser page is clean; dirty() remains mandatory.
            self.store.recover_execution()
            reply={'session':self.session,'run_id':self.run_id,'dirty':self.dirty()}
            if self.headless_gate:
                with self.store.transaction() as c:self.headless_gate.connected(c)
                reply['headless_required']=True
                from .daily_headless import stop_requested as headless_stop
                with closing(self.store.connect()) as c:
                    reply['headless_stop_requested']=headless_stop(c,self.headless_gate.config,self.headless_gate.context)
            if self.link_capability and self.video_results.enabled and reply['dirty'] is None:
                from .daily_video_links import pending_link, link_job
                with closing(self.store.connect()) as c: saved=pending_link(self.store,c)
                if saved:
                    job=saved['binding']['job'];topic=saved['binding']['topic']
                    reply['link_recovery']={'task_id':job['id'],'task_state':'SUCCEEDED','job':link_job(saved),
                        'tab_id':job['tab_id'],'document_id':job['document_id'],'recovery':{
                            'transfer_id':saved['transfer_id'],'binding':{'url':topic['poe_url'],
                                'question_id':job['question_id'],'answer_id':job['answer_id']}}}
        else:
            require(self.owned and obj['session']==self.session,'DAILY_NATIVE_SESSION_CHANGED')
            health=self.health()
            if self.recovery:
                require(action in ('video_chunk','video_end','fail','cleaned','ping'), 'DAILY_VIDEO_RECOVERY_READ_ONLY')
            if self.link_recovery:
                require(action in ('video_link','fail','cleaned','ping'),'DAILY_VIDEO_LINK_READ_ONLY')
            if action in ('peek','login_begin','login_report','headless_shutdown','headless_quiesce'):
                require(self.headless_gate is not None,'DAILY_HEADLESS_CAPABILITY_REQUIRED')
                require(self.job is None and self.dirty() is None,'DAILY_EXECUTOR_CLEANUP_REQUIRED')
                with self.store.transaction() as c:
                    if action=='peek':
                        row=self.store.next_eligible(c,
                            allow_video=self.video_capability==CAPABILITY and self.video_results.enabled
                                and health.get('video_capability')==CAPABILITY,
                            allow_video_references=self.reference_capability==REFERENCE_CAPABILITY
                                and health.get('reference_capability')==REFERENCE_CAPABILITY)
                        from .daily_headless import stop_requested as headless_stop
                        reply={'work_pending':bool(row and health.get('connected') and health.get('poe_send_enabled')),
                               'headless_stop_requested':headless_stop(c,self.headless_gate.config,self.headless_gate.context)}
                    elif action=='login_begin':reply={'check_id':self.headless_gate.begin(c)}
                    elif action=='login_report':reply=self.headless_gate.finish(c,obj['check_id'],obj['report'])
                    else:
                        reply=self.headless_gate.quiesce(c) if action=='headless_quiesce' else self.headless_gate.shutdown(c)
                        self.closed=True
            elif action=='video_link_recover':
                require(self.job is None and self.link_capability and self.dirty() is None,'DAILY_VIDEO_LINK_NOT_SCHEDULED')
                from .daily_video_links import begin_link
                self.job=begin_link(self.store,obj['task_id'],obj['document_id'],obj['tab_id'],obj['transfer_id'])
                self.link_recovery=True
                reply={'transfer_id':obj['transfer_id'],'read_only':True}
            elif action=='video_recover':
                require(self.job is None and self.recovery_capability==RECOVERY_CAPABILITY,
                        'DAILY_VIDEO_RECOVERY_NOT_SCHEDULED')
                dirty=self.dirty()
                require(dirty and dirty['task_id']==obj['task_id'] and dirty.get('recovery')
                    and dirty['recovery']['transfer_id']==obj['transfer_id'], 'DAILY_VIDEO_RECOVERY_NOT_SCHEDULED')
                # Claim only the previously saved generation, never poll/lease
                # it as a new question. close() records failures after consume.
                self.job=dict(self.store.task(obj['task_id']))
                self.recovery=True
                job,transfer=begin_read(self.video_results,obj['task_id'],obj['document_id'],obj['tab_id'])
                self.job=job
                reply={'transfer_id':transfer,'read_only':True}
            elif action=='poll':
                require(self.job is None and self.dirty() is None,'DAILY_EXECUTOR_CLEANUP_REQUIRED')
                tab=obj['tab_id']
                require(type(tab) is int and 0<tab<2147483648,'DAILY_TAB_INVALID')
                allow_video=self.video_capability==CAPABILITY and self.video_results.enabled and health.get('video_capability')==CAPABILITY
                allow_references=self.reference_capability==REFERENCE_CAPABILITY and health.get('reference_capability')==REFERENCE_CAPABILITY
                def validate_claim(c):
                    require(not stop_requested(c,self.run_id),'DAILY_GATEWAY_STOP_REQUESTED')
                    if self.headless_gate:
                        self.headless_gate.claim(c,self.store,allow_video=allow_video,allow_video_references=allow_references)
                self.job=self.store.claim(seconds=1800,validator=validate_claim,
                    allow_video=allow_video,allow_video_references=allow_references) \
                    if health.get('connected') and health.get('poe_send_enabled') else None
                self.transfer_finished=False
                if self.job:
                    # Save the browser tab before navigating or preparing it.
                    with self.store.transaction() as c:
                        c.execute('UPDATE daily_executor SET task_id=?,tab_id=?,document_id=NULL,clean=0 WHERE id=1',
                                  (self.job['id'],tab))
                reply={'job':self._request(self.job) if self.job else None}
            elif action=='cleaned':
                self.execution.cleaned(obj['task_id'],tab_id=obj['tab_id'],document_id=obj['document_id'],
                                       tab_closed=obj['tab_closed'])
                self.job=None
                self.recovery=False
                self.link_recovery=False
                if self.stream:self.stream.cancel();self.stream=None
                reply={'cleaned':True}
            elif action in ('ping','stop'):
                if action=='stop':
                    require(self.job is None and self.dirty() is None,'DAILY_EXECUTOR_CLEANUP_REQUIRED')
                    self.closed=True
                reply={'state':'CLOSED' if self.closed else 'READY'}
                if self.headless_gate:
                    from .daily_headless import stop_requested as headless_stop
                    with closing(self.store.connect()) as c:
                        reply['headless_stop_requested']=headless_stop(c,self.headless_gate.config,self.headless_gate.context)
            else:
                require(self.job is not None and self.job['id']==obj['task_id'],'DAILY_NATIVE_TASK_CHANGED')
                task,lease=self.job['id'],self.job['lease']
                if action=='bind':
                    self.execution.bind_page(task,lease,obj['document_id'],obj['tab_id'],obj['url'])
                    snap=self.job['snapshot']
                    if snap['files']:
                        with closing(self.store.connect()) as c:
                            topic=self.store.topic(c,snap['session_id'],self.job['scope'])
                            batch=dict(c.execute('SELECT * FROM daily_batches WHERE id=?',(snap['batch_id'],)).fetchone())
                        spool=restore_batch(self.store,topic,batch,task_id=task)
                        binding=spool.reference()['binding']
                        self.stream=AttachmentStream(spool,binding=spool.binding)
                        reply={'bound':True,'transfer_id':self.stream.transfer_id,'binding':binding}
                    else:
                        self.transfer_finished=True;reply={'bound':True,'transfer_id':None,'binding':None}
                elif action=='frame':
                    require(self.stream is not None and not self.transfer_finished,'DAILY_TRANSFER_NOT_ACTIVE')
                    frame=self.stream.next_frame()
                    require(type(frame) is dict,'DAILY_TRANSFER_INCOMPLETE')
                    if frame['kind']=='end':self.transfer_finished=True
                    reply={'frame':frame}
                elif action=='prepared':
                    require(self.transfer_finished,'DAILY_TRANSFER_INCOMPLETE')
                    self.execution.prepared(task,lease,obj['document_id'],obj['tab_id'],obj['parameters'])
                    reply={'prepared':True}
                elif action=='intent':
                    if is_video(self.job['snapshot']):
                        require(self.video_capability==CAPABILITY,'DAILY_VIDEO_CAPABILITY_NOT_READY')
                    permit=(self.execution.intent(task,lease,obj['document_id'],obj['tab_id'])
                            if health.get('connected') and health.get('poe_send_enabled') else None)
                    reply={'permit':permit}
                elif action=='submitted':
                    self.execution.submitted(task,lease,obj['document_id'],obj['tab_id'],obj['permit'],obj['chat_url'],obj['question_id'])
                    reply={'submitted':True}
                elif action=='complete':
                    self.execution.complete(task,lease,obj['document_id'],obj['tab_id'],obj['permit'],
                                            obj['question_id'],obj['answer_id'],obj['answer'])
                    reply={'complete':True}
                elif action=='video_begin':
                    transfer=self.video_results.begin(task,lease,obj['document_id'],obj['tab_id'],obj['permit'],
                        obj['question_id'],obj['answer_id'],obj['declared_size'])
                    reply={'transfer_id':transfer}
                elif action=='video_chunk':
                    size=self.video_results.append(task,lease,obj['document_id'],obj['tab_id'],obj['transfer_id'],
                                                   obj['offset'],obj['data'])
                    reply={'received_bytes':size}
                elif action=='video_end':
                    self.video_results.finish(task,lease,obj['document_id'],obj['tab_id'],obj['transfer_id'],obj['size'])
                    reply={'complete':True}
                elif action=='video_link':
                    require(self.link_capability,'DAILY_VIDEO_LINK_CAPABILITY_UNSUPPORTED')
                    if self.link_recovery:
                        from .daily_video_links import complete_link
                        complete_link(self.store,task,obj['document_id'],obj['tab_id'],obj['transfer_id'],obj['url'],obj['checked_at_ms'])
                    else:
                        self.video_results.finish_link(task,lease,obj['document_id'],obj['tab_id'],obj['transfer_id'],obj['url'],obj['checked_at_ms'])
                    reply={'complete':True,'result_type':'video_link'}
                else:
                    if self.link_recovery:
                        from .daily_video_links import fail_link
                        fail_link(self.store,task,obj['code']);state='SUCCEEDED'
                    elif self.recovery:
                        from .daily_execution import CODE
                        require(matches(CODE,obj['code']),'DAILY_ERROR_CODE_INVALID')
                        fail_read(self.store,task,obj['code']);state='NEEDS_REVIEW'
                    else:state=self.execution.fail(task,lease,obj['code'])
                    reply={'state':state}
        if action in ('hello','stop'):
            with self.store.transaction() as c:
                c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_browser_preference',?)",
                          (encoded({'enabled':action=='hello','at':self.clock()}),))
        self.seq=obj['seq']
        self.report_health(force=action in ('hello','stop'))
        return {'v':15,'ok':True,'seq':self.seq,**reply}

    def close(self):
        if self.closed and not self.owned:return
        self.closed=True
        try:
            if self.stream:self.stream.cancel();self.stream=None
            if self.job:
                row=self.store.task(self.job['id'])
                if self.link_recovery:
                    from .daily_video_links import fail_link
                    fail_link(self.store,self.job['id'],'DAILY_NATIVE_INTERRUPTED')
                elif self.recovery:
                    fail_read(self.store,self.job['id'],'DAILY_NATIVE_INTERRUPTED')
                elif row and row['state']=='RUNNING':
                    self.execution.fail(self.job['id'],self.job['lease'],'DAILY_NATIVE_INTERRUPTED')
        finally:
            if self.owned:
                try:
                    if self.headless_gate:
                        from .daily_headless import read_health
                        with self.store.transaction() as c:
                            current=read_health(c)
                            if current.get('state') in ('READY','CHECKING') and all(
                                    current.get(k)==v for k,v in self.headless_gate.context.items()):
                                clean=(self.job is None and c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0]==1)
                                interrupted_check=self.headless_gate.check_id is not None
                                self.headless_gate.record(c,'REVIEW_REQUIRED' if interrupted_check else 'DISCONNECTED',
                                                          code='DAILY_HEADLESS_LOGIN_CHECK_INTERRUPTED' if interrupted_check else 'DAILY_HEADLESS_NATIVE_DISCONNECTED',
                                                          shutdown_safe=False,clean_disconnect=clean)
                    self.report_health(force=True)
                finally:self.lock.__exit__(None,None,None);self.owned=False


def serve_native(root,first,input_fd,output_fd,origin):
    from .attachment_native_preview import CancellablePipeIO
    transport=CancellablePipeIO(input_fd,output_fd,read_timeout=20,write_timeout=5,frame_limit=768*1024)
    host=None
    try:
        host=DailyNativeHost(root,origin)
        obj=first
        while obj is not None:
            reply=host.respond(obj)
            transport.write(reply,host.interrupted if not host.closed else lambda:False)
            if host.closed:return 0
            obj=transport.read(host.interrupted)
        return 0
    except Exception as error:
        code=error.code if isinstance(error,BridgeError) else 'DAILY_NATIVE_FAILED'
        try:transport.write({'v':15,'ok':False,'code':code})
        except Exception:pass
        return 2
    finally:
        if host:host.close()
