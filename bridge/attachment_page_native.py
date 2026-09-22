"""Inactive v6 byte-to-document preview. No upload or question-send capability.

Uses the existing bounded Windows I/O driver and process-locked intent journal.
It is intentionally absent from native_host.main and live gateway selection.
"""
import copy
import json
import re

from .attachment_native_preview import LIMIT, NONCE, require
from .attachment_transfer import FORMAT, canonical
from .attachment_upload_intent import AttachmentUploadIntentSession
from .domain import BridgeError
from .poe_text import ENTRY, history_hash

MODE='attachment_page_preview'
CAPABILITIES=[FORMAT,'attachment_upload_intent_v1']
HEX=re.compile(r'[0-9a-f]{32}\Z')


class AttachmentPageHost(AttachmentUploadIntentSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._candidate=None

    def _page_candidate(self, c, task_id):
        rows=self.repository._job(c,task_id)
        require(rows[3]['state']==rows[4]['phase']=='QUEUED','ATTACHMENT_PAGE_TASK_NOT_QUEUED')
        snapshot=json.loads(rows[3]['snapshot']);history=json.loads(rows[6]['history'])
        return {'task_id':task_id,'question':snapshot['question'],'history':history,
            'target_url':rows[6]['chat_url'] or ENTRY,'history_sha256':history_hash(history)}

    def candidate(self):
        with self._mutex:
            try:
                require(self.check()['state']=='OPEN' and self._claim is None,'ATTACHMENT_PAGE_CANDIDATE_CLOSED')
                with self.repository.store.transaction() as c:
                    self.repository._context(c)
                    row=c.execute("SELECT id FROM tasks WHERE state='QUEUED' ORDER BY created,id LIMIT 1").fetchone()
                    candidate=self._page_candidate(c,row['id']) if row else None
                self._time()
                if self._candidate is not None:
                    require(canonical(candidate)==canonical(self._candidate),'ATTACHMENT_PAGE_CANDIDATE_CHANGED')
                self._candidate=copy.deepcopy(candidate)
                return copy.deepcopy(candidate)
            except Exception as exc:
                code=exc.code if isinstance(exc,BridgeError) else 'ATTACHMENT_PAGE_CANDIDATE_FAILED'
                self._finish_locked(code);raise BridgeError(code) from None

    def start_page(self, request):
        with self._mutex:
            try:
                require(self._candidate is not None and request['task_id']==self._candidate['task_id'],
                    'ATTACHMENT_PAGE_CANDIDATE_REQUIRED')
                with self.repository.store.transaction() as c:
                    current=self._page_candidate(c,request['task_id'])
                    require(canonical(current)==canonical(self._candidate),'ATTACHMENT_PAGE_CANDIDATE_CHANGED')
                self._time()
                offer=self.start_transfer(request['task_id'],tab_id=request['tab_id'],document_id=request['document_id'],
                    target_url=request['target_url'],observed_history_sha256=request['history_sha256'])
                # Offer/binding checks in start_transfer use this same frozen
                # task and history. The browser never receives scope or paths.
                return {'offer':offer,'job':{**copy.deepcopy(self._candidate),
                    'tab_id':request['tab_id'],'document_id':request['document_id']}}
            except Exception as exc:
                code=exc.code if isinstance(exc,BridgeError) else 'ATTACHMENT_PAGE_START_FAILED'
                self._finish_locked(code);raise BridgeError(code) from None


class AttachmentPageProtocol:
    version=6
    mode=MODE
    capabilities=CAPABILITIES
    host_type=AttachmentPageHost
    extra_actions={}
    def __init__(self,repository):
        self.repository=repository;self.host=None;self.closed=False
        self.sequence=0;self.nonces=set();self.task_id=None

    def interrupted(self):return self.closed or self.host is not None and self.host.wait_closed(0)

    def respond(self,obj):
        try:
            require(not self.interrupted() and type(obj) is dict,'ATTACHMENT_PAGE_NATIVE_CLOSED')
            extras={'hello':{'capabilities'},'candidate':set(),
                'start':{'task_id','tab_id','document_id','target_url','history_sha256'},
                'frame':{'task_id','transfer_id','context_id','tab_id','document_id','frame_seq'},
                'intent':{'task_id','request'},'status':set(),'cancel':{'task_id'}}
            extras.update(self.extra_actions)
            action=obj.get('action')
            require(type(action) is str and action in extras,'ATTACHMENT_PAGE_NATIVE_ACTION_INVALID')
            fields={'v','action','seq','nonce'}|extras[action]|(set() if action=='hello' else {'session','run_id'})
            require(set(obj)==fields and type(obj['v']) is int and obj['v']==self.version,
                'ATTACHMENT_PAGE_NATIVE_MESSAGE_INVALID')
            require(type(obj['seq']) is int and obj['seq']==self.sequence+1 and obj['seq']<=128,
                'ATTACHMENT_PAGE_NATIVE_SEQUENCE_INVALID')
            require(type(obj['nonce']) is str and NONCE.fullmatch(obj['nonce']) and obj['nonce'] not in self.nonces,
                'ATTACHMENT_PAGE_NATIVE_NONCE_INVALID')
            require(len(canonical(obj))<=LIMIT,'ATTACHMENT_PAGE_NATIVE_MESSAGE_TOO_LARGE')
            if action=='hello':
                require(self.host is None and self.sequence==0,
                    'ATTACHMENT_PAGE_NATIVE_HELLO_INVALID')
                capabilities=self.hello_capabilities(obj['capabilities'])
                self.host=self.host_type(self.repository);self.host.__enter__()
                result={'session':self.host.native_session,'run_id':self.host.run_id,'capabilities':capabilities}
            else:
                require(self.host is not None and obj['session']==self.host.native_session and obj['run_id']==self.host.run_id,
                    'ATTACHMENT_PAGE_NATIVE_SESSION_INVALID')
                if action=='candidate':result={'candidate':self.host.candidate()}
                elif action=='start':
                    result=self.host.start_page(obj);self.task_id=obj['task_id']
                elif action=='status':
                    result={'status':self.host.check()};require(result['status']['state']=='OPEN','ATTACHMENT_PAGE_NATIVE_HOST_STOPPED')
                else:
                    require(type(obj['task_id']) is str and HEX.fullmatch(obj['task_id']) and obj['task_id']==self.task_id,
                        'ATTACHMENT_PAGE_NATIVE_TASK_CHANGED')
                    if action=='frame':
                        result={'frame':self.host.request({'transfer_id':obj['transfer_id'],'context_id':obj['context_id'],
                            'tab_id':obj['tab_id'],'document_id':obj['document_id'],'seq':obj['frame_seq']})}
                    elif action=='intent':result={'receipt':self.host.record_upload_intent(obj['request'])}
                    elif action=='cancel':self.close();result={'cancelled':True}
                    else:result=self.extra_response(action,obj)
            self.sequence=obj['seq'];self.nonces.add(obj['nonce'])
            return {'v':self.version,'ok':True,'mode':self.mode,'poe_send_enabled':False,'file_selection_enabled':False,
                'seq':obj['seq'],'nonce':obj['nonce'],**result}
        except Exception:
            self.close();raise

    def close(self):
        self.closed=True
        if self.host is not None:self.host.close()

    def extra_response(self,action,obj):
        raise BridgeError('ATTACHMENT_PAGE_NATIVE_ACTION_INVALID')

    def hello_capabilities(self, offered):
        require(offered==self.capabilities,'ATTACHMENT_PAGE_NATIVE_HELLO_INVALID')
        return list(self.capabilities)


def serve_page_preview(repository,transport):
    return serve_page_protocol(repository,transport,AttachmentPageProtocol)


def serve_page_protocol(repository,transport,protocol_type):
    protocol=protocol_type(repository);stage='read'
    try:
        while not protocol.closed:
            stage='read';request=transport.read(protocol.interrupted)
            if request is None:return 0
            stage='respond';reply=protocol.respond(request)
            stage='write';transport.write(reply,(lambda:False) if protocol.closed else protocol.interrupted)
        return 0
    except Exception as exc:
        protocol.close()
        if stage!='write':
            try:transport.write({'v':protocol.version,'ok':False,'mode':protocol.mode,'poe_send_enabled':False,'file_selection_enabled':False,
                'code':exc.code if isinstance(exc,BridgeError) else 'ATTACHMENT_PAGE_NATIVE_FAILED'})
            except Exception:pass
        return 2
    finally:protocol.close()
