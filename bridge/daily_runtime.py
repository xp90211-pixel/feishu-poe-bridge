"""Standalone daily intake/outbox/download workers, paired with the pinned SDK."""
from contextlib import closing
import json
import os
from pathlib import Path
import threading
import time
import uuid

from .daily_service import DailyService
from .daily_files import DailyFileDownloads
from .daily_video_results import DailyVideoResults, CAPABILITY, REFERENCE_CAPABILITY
from .daily_image_results import DailyImageResults
from .daily_image_browser import CAPABILITY as IMAGE_BROWSER_CAPABILITY
from .daily_model_support import CAPABILITY as MODELS_CAPABILITY
from .daily_execution import PREBIND_CAPABILITY
from .daily_answer_wait import CLOSE_CAPABILITY
from .daily_store import require
from .daily_status import stop_requested
from .domain import BridgeError
from .lock import ProcessLock
from .feishu import build_event_dispatcher, require_sdk
from .feishu_threads import normalize_daily


class DailyGatewayRuntime:
    def __init__(self,store,catalog,config,transport,*,resource_source):
        self.store,self.config,self.transport=store,config,transport
        self.service=DailyService(store,catalog,app_id=config.app_id,tenant_key=config.tenant_key)
        self.root=Path(store.path).resolve().parent.parent
        from .daily_startup import settings
        startup=settings(self.root)
        if startup and startup.get('mode')=='headless':
            from .daily_headless import admission
            self.service.admission=admission(startup)
        self._stop,self._closed,self._active=[threading.Event() for _ in range(3)]
        self._mutex,self._event_mutex,self._health_mutex=threading.RLock(),threading.Lock(),threading.Lock()
        self._state,self._error,self._connection='NEW',None,'disconnected'
        self._workers=[]
        self._cleanup_events={role:threading.Event() for role in ('download','upload')}
        self._gateway_lock=ProcessLock(self.root/'.local/gateway.lock')
        self._gateway_owned=False
        self._sdk_stopped=None
        self._gateway=self  # SDK adapter's existing health callback protocol.
        self.run_id=uuid.uuid4().hex
        self.files=DailyFileDownloads(self.service,resource_source,stopped=self._stop.is_set)
        self.video_results=DailyVideoResults(store)
        self.image_results=DailyImageResults(store, stopped=self._stop.is_set)
        from .daily_browser_wake import DailyBrowserWake
        self.browser_wake=DailyBrowserWake(store,catalog,config,video_enabled=self.video_results.enabled)

    @property
    def status(self):
        with self._mutex:
            return {'state':self._state,'code':self._error or 'DAILY_'+self._state,
                    'poe_send_enabled':self._state=='RUNNING' and self._connection=='connected' and not self._stop.is_set(),
                    'workers_alive':sum(t.is_alive() for t in self._workers),
                    'file_cleanup_codes':sorted(set(self.files.last_cleanup.get('retained',[])))}

    def _bind_sdk(self,event):
        require(self._state=='NEW' and self._sdk_stopped is None,'DAILY_SDK_BINDING_INVALID')
        self._sdk_stopped=event

    def update_health(self,*,connection=None):
        with self._mutex:
            if connection is not None:self._connection=connection
        self._write_health()

    def _write_health(self):
        with self._health_mutex:
            require(self._gateway_owned,'DAILY_GATEWAY_LOCK_REQUIRED')
            state=self.status
            value={'mode':'daily','state':state['state'],'connected':self._connection=='connected',
                   'process_id':os.getpid(),'launcher_worker_id':getattr(self,'launcher_worker_id',None),
                   'run_id':self.run_id,'app_id':self.config.app_id,'tenant_key':self.config.tenant_key,
                   'extension_id':self.config.extension_id,'heartbeat':time.time(),
                   'poe_send_enabled':state['poe_send_enabled'],
                   'video_capability':CAPABILITY if self.video_results.enabled else None,
                   'reference_capability':REFERENCE_CAPABILITY if self.video_results.enabled else None,
                   'models_capability':MODELS_CAPABILITY,
                   'image_capability':IMAGE_BROWSER_CAPABILITY if self.image_results.browser_enabled else None,
                   'prebind_capability':PREBIND_CAPABILITY,
                   'close_capability':CLOSE_CAPABILITY,
                   'file_cleanup_codes':state['file_cleanup_codes']}
            with self.store.transaction() as c:
                if stop_requested(c,self.run_id):
                    self._stop.set()
                    value['poe_send_enabled']=False
                c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)",
                          (json.dumps(value,separators=(',',':')),))

    def __enter__(self):
        require(self._state=='NEW' and self._sdk_stopped is not None,'DAILY_SDK_REQUIRED')
        self._state='STARTING'
        try:
            self._gateway_lock.__enter__();self._gateway_owned=True
            self._write_health()
            with ProcessLock(self.root/'.local/browser-executor.lock'):
                self.store.recover_execution()
                self.store.recover_delivery()
                self.files.recover()
                self.video_results.recover()
                self.image_results.recover()
            self._state='PREPARED'
            for role in ('delivery','download','upload','heartbeat','browser-wake'):
                thread=threading.Thread(target=self._work,args=(role,),name='daily-'+role,daemon=True)
                self._workers.append(thread);thread.start()
            self._manager=threading.Thread(target=self._manage,name='daily-close',daemon=True)
            self._manager.start()
            return self
        except BaseException:
            self._fail('DAILY_START_FAILED')
            for thread in self._workers:
                if thread.ident is not None:thread.join()
            self._state='FAILED'
            if self._gateway_owned:self._write_health()
            if self._gateway_owned:self._gateway_lock.__exit__(None,None,None);self._gateway_owned=False
            self._closed.set()
            raise

    def activate(self):
        require(self._state=='PREPARED' and not self._stop.is_set(),'DAILY_RUNTIME_NOT_PREPARED')
        self._state='RUNNING';self._active.set()

    def _fail(self,code):
        with self._mutex:
            if self._error is None:self._error=code
        self._stop.set()

    def _diagnose(self,code,error):
        from .daily_startup import log_code
        try:log_code(self.root,code,error=error)
        except Exception:pass  # A failed log write must not kill shutdown.

    def build_event_handler(self):
        return build_event_dispatcher(self.on_sdk_message,card_callback=self.on_sdk_card)

    def on_sdk_message(self,data):
        with self._event_mutex:
            require(self._state=='RUNNING' and not self._stop.is_set(),'DAILY_RUNTIME_NOT_RUNNING')
            sdk=require_sdk()
            raw=json.loads(sdk.JSON.marshal(data))
            msg=normalize_daily(raw,self.config.app_id,self.config.tenant_key)
            if msg:self.service.handle(msg)

    def on_sdk_card(self,data):
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse
        # The platform requires a callback within three seconds. Do not wait
        # behind an unrelated inbound callback or perform network I/O here.
        if not self._event_mutex.acquire(timeout=.1):
            return P2CardActionTriggerResponse({'toast':{'type':'error','content':'服务暂忙，本次未保存。'}})
        try:
            if self._state!='RUNNING' or self._stop.is_set():
                return P2CardActionTriggerResponse({'toast':{'type':'error','content':'服务已暂停，本次未保存。'}})
            payload=json.loads(require_sdk().JSON.marshal(data))
            return P2CardActionTriggerResponse(self.service.accept_card(payload))
        finally:self._event_mutex.release()

    def _deliver(self):
        if self._connection!='connected':return
        item=self.store.claim_delivery()
        if item is None:return
        try:
            receipt=self.transport.send(item)
        except Exception as error:
            self.store.delivery_failed(item,error.code if isinstance(error,BridgeError) else 'FEISHU_DELIVERY_UNCERTAIN')
            return
        # A storage failure must not return to transport.send. On restart the
        # SENDING row becomes UNKNOWN, while task execution remains unchanged.
        self.service.delivered_receipt(item,receipt)
        for event in self._cleanup_events.values():event.set()

    def _work(self,role):
        cleanup_at = 0
        while not self._stop.is_set():
            if not self._active.wait(.1):continue
            try:
                if role=='delivery':self._deliver()
                elif role=='download':
                    self.files.poll_once()
                    if self._cleanup_events[role].is_set() or time.monotonic() >= cleanup_at:
                        self._cleanup_events[role].clear()
                        self.files.cleanup_expired()
                        cleanup_at = time.monotonic() + 30
                elif role=='upload':
                    if self._connection=='connected':self.image_results.poll_once(self.transport)
                    if self._connection=='connected' and not self._stop.is_set():
                        self.video_results.upload_once(self.transport)
                    if self._cleanup_events[role].is_set() or time.monotonic() >= cleanup_at:
                        self._cleanup_events[role].clear()
                        self.image_results.cleanup()
                        self.video_results.cleanup()
                        cleanup_at = time.monotonic() + 30
                elif role=='browser-wake':self.browser_wake.tick()
                else:self._write_health()
            except Exception as error:
                code='DAILY_'+role.upper()+'_FAILED'
                self._fail(code);self._diagnose(code,error);return
            self._stop.wait(2 if role=='browser-wake' else 1 if role=='heartbeat' else .25)

    def _manage(self):
        self._stop.wait()
        attempt=0
        diagnosed=set()
        while True:
            self._state='STOPPING'
            stage='HEALTH'
            try:
                self._write_health()
                # Wait for event callbacks and owned downloads/delivery first.
                stage='DRAIN'
                with self._event_mutex:pass
                for thread in self._workers:thread.join()
                self._sdk_stopped.wait()
                # A Native peer sees STOPPING/stale health and exits. Never
                # release ownership while its executor is owned elsewhere.
                stage='EXECUTOR'
                while True:
                    executor=ProcessLock(self.root/'.local/browser-executor.lock')
                    try:executor.__enter__();break
                    except BridgeError:time.sleep(.1)
                try:
                    stage='RECOVERY'
                    self.store.recover_execution()
                    stage='FINAL_HEALTH'
                    self._state='FAILED' if self._error else 'CLOSED'
                    self._write_health()
                finally:executor.__exit__(None,None,None)
                stage='UNLOCK'
                self._gateway_lock.__exit__(None,None,None);self._gateway_owned=False
            except Exception as error:
                self._fail('DAILY_CLEANUP_FAILED')
                self._state='STOPPING'
                if stage not in diagnosed:
                    self._diagnose('DAILY_CLEANUP_'+stage+'_FAILED',error)
                    diagnosed.add(stage)
                # Retry only local drain/recovery, never an external send.
                # Previously this thread returned with the lock retained and
                # the SDK/main threads waited forever, defeating supervision.
                time.sleep(min(30,.25*2**min(attempt,7)))
                attempt+=1
                continue
            self._closed.set()
            return

    def close(self,timeout=5):
        self._stop.set()
        if self._state=='NEW':
            self._state='CLOSED';self._closed.set()
        return self._closed.wait(timeout)

    def wait_closed(self,timeout=0):return self._closed.wait(timeout)

    def __exit__(self,*_):
        require(self.close(),'DAILY_SHUTDOWN_PENDING')
