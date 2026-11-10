// One original-profile tab, one Native port, sequential request/response. The
// host owns durable tasks; reconnecting this client never replays a question.
import {inspectDailyIdleHome} from './daily-idle-home.mjs';
import {ensureDailyWindow,assertDailyWindow} from './daily-window.mjs';
import {checkLogin} from './daily-login-check.mjs';
import {shutdownHeadlessWindows,ensureHeadlessBootstrap} from './daily-headless-windows.mjs';
import {ResultCheck,IMAGE_READER_CAPABILITY} from './daily-result-check.mjs';
import {receiveOriginalImage} from './daily-image-client.mjs';
import {closeWaitPages,RESULT_CLOSE_CAPABILITY} from './daily-wait-close.mjs';
import {LEGACY_CHUNK_BYTES,MAX_CHUNK_BYTES,TRANSFER_CAPABILITY,base64Limit} from './daily-transfer.mjs';
import {expectedDailyVideoMime} from './daily-video.mjs';
const ORIGIN={origins:['https://poe.com/*']};
const CODE=/^[A-Z][A-Z0-9_]{0,95}$/;
const fail=code=>Object.assign(new Error(code),{code});
const safe=error=>typeof error?.code==='string'&&CODE.test(error.code)?error.code:'DAILY_CLIENT_FAILED';
const allowed=url=>typeof url==='string'&&/^https:\/\/poe\.com\/(?:[A-Za-z0-9_.-]{1,100}|chat\/[A-Za-z0-9]{8,64})$/.test(url);
const isVideo=job=>['omni-video-v1','omni-video-v2','omni-12-video-v1','omni-12-video-v2','seedance-25-el-video-v1','seedance-25-el-video-v2'].includes(job.model.profile);
const isSeedanceDraft=job=>job.model.profile==='seedance-25-el-video-v2'&&job.parameters.draft==='draft';
const isImage=job=>['sunburst-image-v1','sunburst-26-image-v1'].includes(job.model.profile);
const PENDING_REASONS={
  prepare:new Set(['panel_absent','panel_initial','parameter_readback','panel_closing']),
  verify_parameters:new Set(['panel_absent','panel_initial','panel_closing']),
  ready:new Set(['notice','files','send_disabled']),
  cleanup:new Set(['panel_closing','attachments','composer_value','composer_mirror','native_files','notice']),
};

export class DailyNativeClient {
  constructor({chromeAPI,connect,otherBusy=()=>false,clock=()=>Date.now(),
    pause=ms=>new Promise(resolve=>setTimeout(resolve,ms)),page=null,headless=false,loginCheck=checkLogin,
    resultCheck=options=>new ResultCheck(options),maintenance=null}) {
    this.chrome=chromeAPI;this.connect=connect;this.otherBusy=otherBusy;this.clock=clock;this.pause=pause;
    this.page=page;this.port=null;this.pending=null;this.session=null;this.seq=0;
    this.running=false;this.stopping=false;this.job=null;this.tab=null;this.documentId=null;
    this.code='DAILY_STOPPED';this.completed=0;
    this.windowExecution=false;
    this.headless=headless;this.loginCheck=loginCheck;this.loginPaused=false;
    this.resultCheck=resultCheck;this.recheckAvailable=false;
    this.imageAvailable=false;this.imageActive=false;
    this.prebindAvailable=false;
    this.closeAvailable=false;
    this.maintenance=maintenance;this.runId=null;
    this.chunkBytes=LEGACY_CHUNK_BYTES;
  }
  get busy(){return Boolean(this.port||this.running||this.job);}
  status(){return {ok:this.running,state:this.running?'RUNNING':'STOPPED',code:this.code,
    mode:'daily_private_topics',completed:this.completed,task_active:Boolean(this.job||this.imageActive)};}
  async request(action,fields={}) {
    if (!this.port||this.pending) throw fail('DAILY_NATIVE_NOT_READY');
    const seq=++this.seq, port=this.port;
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>{
        this.pending=null;reject(fail('DAILY_NATIVE_TIMEOUT'));this.disconnect();
      },12000);
      this.pending={seq,resolve,reject,timer};
      try {port.postMessage({v:15,action,seq,session:this.session,...fields});}
      catch {clearTimeout(timer);this.pending=null;reject(fail('DAILY_NATIVE_DISCONNECTED'));this.disconnect();}
    });
  }
  disconnect() {
    const port=this.port;this.port=null;this.running=false;
    if (this.pending) {
      clearTimeout(this.pending.timer);this.pending.reject(fail('DAILY_NATIVE_DISCONNECTED'));this.pending=null;
    }
    if (port) {try {port.disconnect();}catch {}}
  }
  async open() {
    if (this.busy||this.otherBusy()) throw fail('DAILY_EXECUTOR_BUSY');
    if (!await this.chrome.permissions.contains(ORIGIN)) throw fail('DAILY_POE_PERMISSION_REQUIRED');
    this.stopping=false;this.seq=0;this.session=null;
    const port=this.connect();this.port=port;
    port.onMessage.addListener(reply=>{
      const wait=this.pending;
      if (this.port!==port||!wait) {this.disconnect();return;}
      clearTimeout(wait.timer);this.pending=null;
      if (reply?.v!==15||reply.ok!==true||reply.seq!==wait.seq) {
        wait.reject(fail(typeof reply?.code==='string'&&CODE.test(reply.code)?reply.code:'DAILY_NATIVE_RESPONSE_INVALID'));
        this.disconnect();return;
      }
      wait.resolve(reply);
    });
    port.onDisconnect.addListener(()=>{
      void this.chrome.runtime.lastError;
      if (this.port===port) {this.code='DAILY_NATIVE_DISCONNECTED';this.disconnect();}
    });
    const hello=await this.request('hello',{video_capability:'omni-mp4-v1',reference_capability:'omni-reference-v1',
      recovery_capability:'omni-result-recovery-v1',link_capability:'omni-link-v1',wait_capability:'daily-result-wait-v1',
      models_capability:'daily-models-20261110-v1',
      prebind_capability:'daily-prebind-cleanup-v1',
      close_capability:RESULT_CLOSE_CAPABILITY,
      image_capability:IMAGE_READER_CAPABILITY,
      ...(this.headless?{headless_capability:'dedicated-headless-v1'}:{}),
      ...(this.headless&&this.maintenance?{maintenance:await this.maintenance.hello()}:{})});
    if (typeof hello.session!=='string'||!/^[0-9a-f]{32}$/.test(hello.session)) throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    this.session=hello.session;
    this.chunkBytes=LEGACY_CHUNK_BYTES;
    if(hello.transfer_capability!==undefined){
      if(hello.transfer_capability!==TRANSFER_CAPABILITY)throw fail('DAILY_TRANSFER_SIZE_UNSUPPORTED');
      const configured=await this.request('transfer_configure',{chunk_bytes:MAX_CHUNK_BYTES});
      if(configured.chunk_bytes!==MAX_CHUNK_BYTES)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      this.chunkBytes=MAX_CHUNK_BYTES;
    }
    this.runId=hello.run_id;
    this.recheckAvailable=hello.result_wait_available===true;
    this.imageAvailable=hello.image_browser_available===true;
    this.prebindAvailable=hello.prebind_recovery_available===true;
    this.closeAvailable=hello.result_close_available===true;
    if(!this.recheckAvailable)throw fail('DAILY_WAIT_UPGRADE_REQUIRED');
    if(this.headless!==(hello.headless_required===true))throw fail('DAILY_BROWSER_MODE_CHANGED');
    if(hello.maintenance||this.maintenance){
      if(!this.maintenance||hello.maintenance&&hello.maintenance.state!=='CANCELLED'
        &&(hello.dirty||hello.image_read||hello.link_recovery))
        throw fail('DAILY_MAINTENANCE_INSTANCE_CHANGED');
      this.running=true;
      if(hello.headless_stop_requested===true&&!hello.dirty&&!hello.image_read&&!hello.link_recovery){
        await this.quiesceHeadless();return;
      }
      if(await this.maintenance.handle(this,hello.maintenance,{opening:true}))return;
    }
    if(hello.image_read){
      this.running=true;
      // Interrupted original-file reads retain their exact page. Close only
      // after rechecking that page; never restart upload or generation here.
      const saved=hello.image_read;
      const borrowed=saved.borrowed?this.resultCheck({chromeAPI:this.chrome,job:saved.job,binding:saved.binding,
        originalTab:hello.dirty?.tab_id,reader:saved.reader,clock:this.clock,pause:this.pause,
        ping:()=>this.request('ping'),live:()=>this.running&&!this.stopping}):null;
      await receiveOriginalImage(this,saved,borrowed,{cleanupOnly:true});
    }
    if (hello.dirty?.result_wait) {
      try {await this.resumeWaiting(hello.dirty);}
      catch(error){
        if(this.port&&!['DAILY_CLIENT_STOPPING','DAILY_NATIVE_TIMEOUT','DAILY_NATIVE_DISCONNECTED','DAILY_PAGE_OPERATION_TIMEOUT'].includes(safe(error))){
          try{await this.request('fail',{task_id:hello.dirty.task_id,code:safe(error)});}catch{}
        }
        throw error;
      }
      hello.dirty=null;
    }
    if (hello.link_recovery) {
      if(hello.dirty)throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');
      await this.recoverVideo(hello.link_recovery,true);
    }
    if (hello.dirty?.recovery) {
      await this.recoverVideo(hello.dirty);
      hello.dirty=null;
    }
    if (hello.dirty?.prebind_recovery===true) {
      await this.recoverPrebind(hello.dirty);
      hello.dirty=null;
    }
    if (hello.dirty) {
      // Closing a tab does not remove Poe's persistent draft. Only a known
      // terminal (or Host-verified unsubmitted requeue) and the still-bound
      // adapter may confirm actual cleanup.
      const dirty=hello.dirty;
      const recoverable=['FAILED','SUCCEEDED'].includes(dirty.task_state)
        ||dirty.task_state==='QUEUED'&&dirty.requeued_before_intent===true;
      if (!recoverable||!dirty.document_id
          ||dirty.job?.task_id!==dirty.task_id) throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');
      const saved=await this.chrome.storage.local.get('dailyTabId');
      if (saved.dailyTabId!==dirty.tab_id) throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');
      const tabs=await this.chrome.tabs.query({});
      const old=tabs.find(t=>t.id===dirty.tab_id);
      const owned=(await this.chrome.storage.session.get('dailyOwnedTab')).dailyOwnedTab;
      if (!old||owned?.id!==old.id) throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');
      if (!allowed(old.url)) throw fail('DAILY_EXECUTOR_TAB_CHANGED');
      let proof;
      try {proof=await this.chrome.scripting.executeScript({
        target:{tabId:old.id,documentIds:[dirty.document_id]},world:'ISOLATED',
        func:()=>(globalThis.__feishuPoeDailyPageV3??globalThis.__feishuPoeDailyPageV2??globalThis.__feishuPoeDailyPageV1)?.ownership()??null});}
      catch {throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');}
      if (proof.length!==1||proof[0].frameId!==0||proof[0].documentId!==dirty.document_id
          ||proof[0].result?.task_id!==dirty.task_id) throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');
      this.tab=old.id;this.documentId=dirty.document_id;this.job=dirty.job;this.running=true;
      try {
        // Do not initialize a new adapter or infer cleanup from equal text.
        // Existing ownership, intervention and foreign-draft guards still run.
        await this.waitFor('cleanup','cleaned',15000);
        await this.request('cleaned',{task_id:dirty.task_id,tab_id:old.id,
          document_id:dirty.document_id,tab_closed:false});
      } catch {throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');}
      finally {
        this.running=false;this.job=null;this.documentId=null;
      }
    }
    this.running=true;this.code='DAILY_READY';
    if(this.headless&&hello.headless_stop_requested===true){await this.quiesceHeadless();return;}
    if(this.headless)await this.checkHeadlessLogin();
  }
  async quiesceHeadless(){
    if(!this.headless||this.job||this.imageActive)throw fail('DAILY_EXECUTOR_BUSY');
    this.loginPaused=true;this.running=false;
    await this.chrome.storage.session.set({dailyHeadlessPaused:true});
    await shutdownHeadlessWindows(this.chrome,async()=>{
      const reply=await this.request('headless_quiesce');
      if(reply.shutdown_permitted!==true)throw fail('DAILY_HEADLESS_SHUTDOWN_NOT_PERMITTED');
      this.disconnect();
    });
    this.code='DAILY_HEADLESS_STOPPED';
  }
  async checkHeadlessLogin(){
    const begin=await this.request('login_begin');
    if(!/^[0-9a-f]{32}$/.test(begin.check_id??''))throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    let lastPing=this.clock();
    const report=await this.loginCheck({chromeAPI:this.chrome,clock:this.clock,pause:async ms=>{
      if(this.clock()-lastPing>=3000){await this.request('ping');lastPing=this.clock();}
      await this.pause(ms);
    }});
    // Persist a challenge/layout stop even if its subsequent Native report
    // acknowledgement is lost. A reconnect must not automatically re-probe it.
    if(report.ok!==true){
      this.loginPaused=true;
      await this.chrome.storage.session.set({dailyHeadlessPaused:true});
    }
    const result=await this.request('login_report',{check_id:begin.check_id,report});
    if(result.login_ready===true){
      if(report.ok!==true||result.shutdown_safe!==false)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      return;
    }
    if(result.login_ready!==false||typeof result.shutdown_safe!=='boolean')throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    this.loginPaused=true;this.running=false;this.code='DAILY_POE_LOGIN_NOT_READY';
    if(result.shutdown_safe){
      // Verify the exact bootstrap/idle windows before requesting normal exit.
      // No generic tab/window selector or process termination is exposed.
      await shutdownHeadlessWindows(this.chrome,async()=>{
        const reply=await this.request('headless_shutdown');
        if(reply.shutdown_permitted!==true)throw fail('DAILY_HEADLESS_SHUTDOWN_NOT_PERMITTED');
        this.disconnect();
      });
    } else this.disconnect();
    throw fail('DAILY_POE_LOGIN_NOT_READY');
  }
  async recoverVideo(dirty,linkOnly=false) {
    const recovery=dirty.recovery, binding=recovery?.binding;
    if (dirty.task_state!==(linkOnly?'SUCCEEDED':'NEEDS_REVIEW')||dirty.job?.task_id!==dirty.task_id
      ||!isVideo(dirty.job)||!dirty.document_id||!binding||!allowed(binding.url)
      ||!/^https:\/\/poe\.com\/chat\/[A-Za-z0-9]{8,64}$/.test(binding.url)
      ||!['question_id','answer_id'].every(k=>/^message-[1-9][0-9]{0,23}$/.test(binding[k]??''))
      ||binding.question_id===binding.answer_id||!/^[0-9a-f]{32}$/.test(recovery.transfer_id??''))
      throw fail('DAILY_VIDEO_RECOVERY_BINDING_INVALID');
    const saved=(await this.chrome.storage.local.get('dailyTabId')).dailyTabId;
    const owned=(await this.chrome.storage.session.get('dailyOwnedTab')).dailyOwnedTab;
    const tab=(await this.chrome.tabs.query({})).find(t=>t.id===dirty.tab_id);
    // A failed old review can be followed by idle reconnect creating a new
    // blank tab. For this explicit link-only review, the Host's original
    // document/Q/A binding remains authoritative. Restore only a lost idle
    // cursor after full read-only page proof; never adopt another live owner.
    const restoreLinkCursor=linkOnly&&owned==null&&Number.isSafeInteger(saved)&&saved>0&&saved!==dirty.tab_id;
    if (!tab||saved!==tab.id&&!restoreLinkCursor||(owned!=null&&owned.id!==tab.id)||tab.url!==binding.url||tab.status!=='complete'
      ||tab.pendingUrl||tab.incognito||tab.discarded||tab.frozen) throw fail('DAILY_EXECUTOR_TAB_CHANGED');
    const target={tabId:tab.id,documentIds:[dirty.document_id]};
    const proof=await this.chrome.scripting.executeScript({target,world:'ISOLATED',
      func:()=>{
        const api=globalThis.__feishuPoeDailyPageV3??globalThis.__feishuPoeDailyPageV2??globalThis.__feishuPoeDailyPageV1;
        return {present:api!=null,task_id:api?.ownership()?.task_id??null};
      }});
    const owner=proof[0]?.result;
    // Extension reload clears storage.session and may replace its isolated
    // world. An explicit Host recovery still pins the original browser
    // document, persistent tab ID and complete Q/A/input binding. Never adopt
    // another live owner, or infer a new document from matching page text.
    const originalOwner=owner?.present===true&&owner.task_id===dirty.task_id;
    const freshWorld=owned==null&&owner?.present===false&&owner.task_id===null;
    const unownedLinkPage=linkOnly&&owned==null&&owner?.present===true&&owner.task_id===null;
    if (proof.length!==1||proof[0].frameId!==0||proof[0].documentId!==dirty.document_id
      ||!(originalOwner||freshWorld||unownedLinkPage)) throw fail('DAILY_EXECUTOR_CLEANUP_REQUIRED');
    this.tab=tab.id;this.documentId=dirty.document_id;this.job=dirty.job;this.running=true;
    const context=()=>({task_id:dirty.task_id,tab_id:tab.id,document_id:dirty.document_id});
    let bound=false,claimed=false;
    try {
      const claim=async()=>{
        const result=await this.request(linkOnly?'video_link_recover':'video_recover',{...context(),transfer_id:recovery.transfer_id});
        if(result.transfer_id!==recovery.transfer_id||result.read_only!==true)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
        claimed=true;
      };
      if(!linkOnly)await claim();
      // Abort only the former reader; do not ask an intervened old adapter to
      // clear its composer. V1 remains immutable in this same document.
      if(originalOwner&&!linkOnly)await this.invoke('video_abort');
      if (!this.page) {
        const installed=await this.chrome.scripting.executeScript({target,world:'ISOLATED',files:['daily-page-bundle.js']});
        if(installed.length!==1||installed[0].frameId!==0||installed[0].documentId!==dirty.document_id)
          throw fail('DAILY_DOCUMENT_CHANGED');
      }
      const ready=await this.invoke(linkOnly?'link_review_init':'recovery_init',{job:dirty.job,binding});
      if(ready.read_only!==true)throw fail('DAILY_VIDEO_RECOVERY_BINDING_INVALID');
      bound=true;
      if(restoreLinkCursor)await this.chrome.storage.local.set({dailyTabId:tab.id});
      if(owned==null)await this.chrome.storage.session.set({dailyOwnedTab:{id:tab.id}});
      if(linkOnly) {
        // Read-only metadata/page preflight consumes no HEAD attempt. Persist
        // the once-only claim immediately before the first network check.
        await claim();
        if(!await this.deliverVideoLink(recovery.transfer_id,context))throw fail('DAILY_VIDEO_LINK_UNAVAILABLE');
      } else await this.receiveVideo(recovery.transfer_id,context);
      await this.waitFor('cleanup','cleaned',15000);
      await this.request('cleaned',{...context(),tab_closed:false});
      this.completed++;this.job=null;this.documentId=null;
    } catch(error) {
      const code=safe(error);
      if(!linkOnly)try {await this.invoke('video_abort');}catch{}
      if(this.port&&claimed) {
        try {
          await this.request('fail',{task_id:dirty.task_id,code});
          if(bound) {
            await this.waitFor('cleanup','cleaned',15000);
            await this.request('cleaned',{...context(),tab_closed:false});
            this.job=null;this.documentId=null;
          }
        }catch{}
      }
      if(linkOnly&&bound&&!claimed) {
        try {
          const released=await this.invoke('link_review_release');
          if(released.cleaned===true){this.job=null;this.documentId=null;}
        }catch{}
      }
      this.code=code;this.disconnect();throw error;
    }
  }
  async ensureTab() {
    const saved=await this.chrome.storage.local.get('dailyTabId');
    const owned=(await this.chrome.storage.session.get('dailyOwnedTab')).dailyOwnedTab;
    const tabs=await this.chrome.tabs.query({});
    let tab=owned?.id===saved.dailyTabId?tabs.find(t=>t.id===saved.dailyTabId):null;
    if (tab && (tab.incognito||!allowed(tab.url)&&tab.url!=='about:blank'&&tab.url!=='https://poe.com/'))
      throw fail('DAILY_EXECUTOR_TAB_CHANGED');
    if(tab?.url==='https://poe.com/'&&(tab.incognito||tab.pendingUrl||tab.discarded===true))
      throw fail('DAILY_EXECUTOR_TAB_CHANGED');
    tab=await ensureDailyWindow(this.chrome,tab);
    this.tab=tab.id;return tab;
  }
  async inspectIdleHome(tab,documentId=null){
    if(tab.incognito||tab.url!=='https://poe.com/'||tab.status!=='complete'||tab.pendingUrl
      ||tab.frozen===true||tab.discarded===true)throw fail('DAILY_EXECUTOR_TAB_CHANGED');
    const target=documentId?{tabId:tab.id,documentIds:[documentId]}:{tabId:tab.id,frameIds:[0]};
    let proof;
    try{proof=await this.chrome.scripting.executeScript({target,world:'ISOLATED',func:inspectDailyIdleHome});}
    catch{throw fail('DAILY_IDLE_HOME_UNVERIFIED');}
    if(proof.length!==1||proof[0].frameId!==0||typeof proof[0].documentId!=='string'
      ||documentId&&proof[0].documentId!==documentId||proof[0].result?.ok!==true
      ||proof[0].result?.code!=='DAILY_IDLE_HOME_VERIFIED')throw fail('DAILY_IDLE_HOME_UNVERIFIED');
    return proof[0].documentId;
  }
  async recoverPrebind(dirty) {
    if(!this.prebindAvailable || dirty.prebind_recovery!==true || dirty.document_id!=null
      ||!['FAILED','QUEUED'].includes(dirty.task_state) || dirty.job?.task_id!==dirty.task_id)
      throw fail('DAILY_PREBIND_RECOVERY_REQUIRED');
    const wasRunning=this.running;
    this.tab=dirty.tab_id;this.job=dirty.job;this.documentId=null;this.running=true;
    const bounded=async work=>{
      let timer;
      try{return await Promise.race([work,new Promise((_,reject)=>{
        timer=setTimeout(()=>reject(fail('DAILY_PREBIND_PAGE_TIMEOUT')),10000);
      })]);}finally{clearTimeout(timer);}
    };
    const verifyTab=async()=>{
      const tab=await this.chrome.tabs.get(this.tab);
      await assertDailyWindow(this.chrome,tab);
      if(tab.url!==dirty.job.target_url && tab.url!=='https://poe.com/' || tab.status!=='complete'
        ||tab.incognito||tab.pendingUrl||tab.frozen||tab.discarded)throw fail('DAILY_PREBIND_PAGE_UNVERIFIED');
      return tab;
    };
    try {
      let tab=await verifyTab();
      const url=tab.url;
      if(url==='https://poe.com/') {
        this.documentId=await bounded(this.inspectIdleHome(tab));
        await bounded(this.inspectIdleHome(await verifyTab(),this.documentId));
      } else {
        if(!this.page) {
          const observed=await bounded(this.chrome.scripting.executeScript({target:{tabId:this.tab,frameIds:[0]},world:'ISOLATED',
            func:()=>({url:location.href,legacy:!globalThis.__feishuPoeDailyPageV3
              &&Boolean(globalThis.__feishuPoeDailyPageV2??globalThis.__feishuPoeDailyPageV1)})}));
          if(observed.length!==1||observed[0].frameId!==0||observed[0].result?.url!==url
            ||observed[0].result?.legacy!==false||!/^[a-zA-Z0-9-]{1,80}$/.test(observed[0].documentId??''))
            throw fail('DAILY_PREBIND_PAGE_UNVERIFIED');
          this.documentId=observed[0].documentId;
          const installed=await bounded(this.chrome.scripting.executeScript({target:{tabId:this.tab,documentIds:[this.documentId]},
            world:'ISOLATED',files:['daily-page-bundle.js']}));
          if(installed.length!==1||installed[0].frameId!==0||installed[0].documentId!==this.documentId)
            throw fail('DAILY_DOCUMENT_CHANGED');
        }
        for(let sample=0;sample<2;sample++) {
          tab=await verifyTab();
          if(tab.url!==url)throw fail('DAILY_PREBIND_PAGE_UNVERIFIED');
          const proof=await this.invoke('prebind_empty',{job:dirty.job});
          if(proof.code!=='DAILY_PREBIND_EMPTY_VERIFIED'||proof.empty!==true||proof.read_only!==true)
            throw fail('DAILY_PREBIND_PAGE_UNVERIFIED');
        }
      }
      if((await verifyTab()).url!==url)throw fail('DAILY_PREBIND_PAGE_UNVERIFIED');
      const released=await this.request('prebind_release',{task_id:dirty.task_id,tab_id:this.tab,
        document_id:this.documentId,url,proof:{code:'DAILY_PREBIND_EMPTY_VERIFIED',empty:true,read_only:true}});
      if(released.released!==true)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      this.job=null;this.documentId=null;
    } finally {
      this.running=wasRunning;
    }
  }
  async invoke(action,args={}) {
    // Cancellation only may still release this exact document's reader after
    // Native disconnects. It cannot start a fetch or issue another submission.
    if (!this.running && !['video_abort','link_review_release'].includes(action)) throw fail('DAILY_CLIENT_STOPPING');
    if(this.windowExecution){
      const tab=await this.chrome.tabs.get(this.tab);
      await assertDailyWindow(this.chrome,tab);
      if(tab.frozen===true||tab.discarded===true||tab.pendingUrl)throw fail('DAILY_EXECUTOR_PAGE_PAUSED');
    }
    let result;
    if (this.page) result=await this.page(action,{...args,job:this.job},this);
    else {
    const target=this.documentId?{tabId:this.tab,documentIds:[this.documentId]}:{tabId:this.tab,frameIds:[0]};
    const work=this.chrome.scripting.executeScript({target,world:'ISOLATED',
      func:async(action,args,expires)=>{
        // Frozen pages may queue an injection. Never execute a delayed write
        // after its caller has already timed out and retained an unknown task.
        if(Date.now()>expires)return {ok:false,code:'DAILY_PAGE_DISPATCH_EXPIRED'};
        const api=globalThis.__feishuPoeDailyPageV3??globalThis.__feishuPoeDailyPageV2??globalThis.__feishuPoeDailyPageV1;
        return api?api.call(action,args):{ok:false,code:'DAILY_PAGE_NOT_INSTALLED'};
      },args:[action,{task_id:this.job?.task_id,...args},Date.now()+5000]});
    let timer;
    const timeout=new Promise((_,reject)=>{timer=setTimeout(()=>reject(fail('DAILY_PAGE_OPERATION_TIMEOUT')),10000);});
    let results;
    try{results=await Promise.race([work,timeout]);}finally{clearTimeout(timer);}
    if (results.length!==1||results[0].frameId!==0||typeof results[0].documentId!=='string'
        ||this.documentId&&this.documentId!==results[0].documentId) throw fail('DAILY_DOCUMENT_CHANGED');
    this.documentId=results[0].documentId;
    result=results[0].result;
    }
    // Preserve an observed post-click error for the normal failure path.
    // Pending page IDs are not recorded as canonical submission evidence.
    if (!result?.ok && !(action==='observe'&&result?.submitted===true)) throw fail(safe(result));
    return result;
  }
  async waitFor(action,field,timeout=30000) {
    const until=this.clock()+timeout;
    let pendingReason=null;
    while (this.clock()<until) {
      if (!this.running||this.stopping) throw fail('DAILY_CLIENT_STOPPING');
      const result=await this.invoke(action);
      if (result[field]===true) return result;
      // Only an enumerated final observation may enter the persisted error.
      // Page text, arbitrary diagnostics and an earlier pending reason cannot.
      pendingReason=PENDING_REASONS[action]?.has(result.pending_reason)?result.pending_reason:null;
      await this.request('ping');
      await this.pause(400);
    }
    throw fail('DAILY_'+action.toUpperCase()+(pendingReason?'_'+pendingReason.toUpperCase():'')+'_TIMEOUT');
  }
  async videoOperation(action,args={}) {
    // Page timers can be throttled when Chrome is minimized. Keep the Native
    // connection alive from the worker while this one page operation waits;
    // never overlap Native requests or issue a second download operation.
    let settled=false,result,error;
    const work=(async()=>{
      try {result=await this.invoke(action,args);} catch(failure) {error=failure;}
      finally {settled=true;}
    })();
    const until=this.clock()+10000;
    while(!settled) {
      if(!this.running||this.stopping)throw fail('DAILY_CLIENT_STOPPING');
      await Promise.race([work,this.pause(1000)]);
      if(settled)break;
      if(this.clock()>=until)throw fail('DAILY_VIDEO_DOWNLOAD_IDLE_TIMEOUT');
      await this.request('ping');
    }
    if(error)throw error;
    return result;
  }
  async receiveVideo(transfer_id,context) {
    await this.videoOperation('video_open',{chunk_bytes:this.chunkBytes});
    let size=0;
    while(true) {
      await this.request('ping');
      const frame=await this.videoOperation('video_read',{offset:size});
      if(frame.done===true) {
        if(!Number.isSafeInteger(frame.size)||frame.size!==size||size<=0)throw fail('DAILY_VIDEO_DOWNLOAD_INCOMPLETE');
        const ended=await this.request('video_end',{...context(),transfer_id,size});
        if(ended.complete!==true)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
        return;
      }
      if(frame.done!==false||frame.offset!==size||typeof frame.data!=='string'||frame.data.length>base64Limit(this.chunkBytes)
        ||!Number.isSafeInteger(frame.size)||frame.size<=size||frame.size-size>this.chunkBytes)throw fail('DAILY_VIDEO_CHUNK_INVALID');
      const ack=await this.request('video_chunk',{...context(),transfer_id,offset:size,data:frame.data});
      if(ack.received_bytes!==frame.size)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      size=frame.size;
    }
  }
  async deliverVideoLink(transfer_id,context) {
    const link=await this.videoOperation('video_link');
    if(link.available===false)return false;
    if(link.available!==true||typeof link.url!=='string'||!Number.isSafeInteger(link.checked_at_ms))
      throw fail('DAILY_VIDEO_LINK_UNVERIFIED');
    // An unknown completion ACK must never enter the file fallback.
    const ended=await this.request('video_link',{...context(),transfer_id,url:link.url,checked_at_ms:link.checked_at_ms});
    if(ended.complete!==true||ended.result_type!=='video_link')throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    return true;
  }
  async heartbeatPause(ms) {
    const until=this.clock()+ms;
    while(this.clock()<until){
      if(!this.running||this.stopping)throw fail('DAILY_CLIENT_STOPPING');
      await this.request('ping');
      await this.pause(Math.min(3000,until-this.clock()));
    }
  }
  async verifyWaitOriginal(binding){
    const tab=await this.chrome.tabs.get(this.tab);
    await assertDailyWindow(this.chrome,tab);
    if(tab.url!==binding.url||tab.pendingUrl)throw fail('DAILY_WAIT_ORIGINAL_UNVERIFIED');
    if((await this.invoke('verify_result_close',{binding})).close_safe!==true)throw fail('DAILY_WAIT_ORIGINAL_UNVERIFIED');
    return {tab_id:this.tab,window_id:tab.windowId,document_id:this.documentId};
  }
  async finishFromReader(checker,binding,result,{recorded=false}={}) {
    const task_id=this.job.task_id;
    if(!this.closeAvailable)throw fail('DAILY_WAIT_CLOSE_UPGRADE_REQUIRED');
    if(!recorded)await this.verifyWaitOriginal(binding);
    if(!recorded && isSeedanceDraft(this.job)) {
      const wait=await this.request('wait_draft_ready',{task_id,reader:checker.reader,binding,draft_id:result.draft_id??null});
      if(wait.recorded!==true)throw fail('DAILY_VIDEO_DRAFT_ID_UNVERIFIED');
    }
    if(!recorded&&isVideo(this.job)&&result.available===false){
      await this.receiveReaderVideo(checker,binding,result.video);
    }else if(!recorded){
      const proof=isVideo(this.job)?{binding,url:result.url,checked_at_ms:result.checked_at_ms,video:result.video}
        :isImage(this.job)?{binding,images:result.images}:{binding,answer:result.answer};
      if((await this.request('wait_complete',{task_id,reader:checker.reader,proof})).complete!==true)
        throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    }
    // Delivery has its own durable outbox. Waiting never invokes Poe again.
    let status;
    while(this.running&&!this.stopping){
      status=await this.request('wait_delivery',{task_id});
      if(status.delivery_state==='SENT')break;
      if(status.delivery_state!=='PENDING')throw fail('DAILY_WAIT_DELIVERY_UNCONFIRMED');
      if(isImage(this.job)&&this.imageAvailable){
        const {image_read}=await this.request('image_poll',{task_id,reader:checker.reader});
        if(image_read)await receiveOriginalImage(this,image_read,checker);
      }
      await this.heartbeatPause(3000);
    }
    if(!this.running||this.stopping)throw fail('DAILY_CLIENT_STOPPING');
    if(this.headless)await ensureHeadlessBootstrap(this.chrome);
    await closeWaitPages(this,checker,binding,status.closing);
    const released=await this.request('wait_release',{task_id});
    if(released.released!==true||released.page_cleanup_verified!==false)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    await this.chrome.storage.local.remove('dailyTabId');
    await this.chrome.storage.session.remove('dailyOwnedTab');
    await this.chrome.storage.session.remove('dailyOwnedWindow');
    await this.chrome.storage.session.remove('dailyResultReader');
    this.completed++;this.code='DAILY_READY';this.job=null;this.documentId=null;this.tab=null;
  }
  async receiveReaderVideo(checker,binding,video){
    const task_id=this.job.task_id,reader=checker.reader;
    const {transfer_id}=await this.request('wait_video_begin',{task_id,reader,proof:{binding,video}});
    if(!/^[0-9a-f]{32}$/.test(transfer_id??''))throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    let size=0;
    try{
      await checker.call('result_video_open',{task_id,chunk_bytes:this.chunkBytes});
      while(this.running&&!this.stopping){
        await this.request('ping');
        const frame=await checker.call('result_video_read',{task_id,offset:size});
        if(frame.done===true){
          if(!Number.isSafeInteger(frame.size)||frame.size!==size||size<=0)throw fail('DAILY_VIDEO_DOWNLOAD_INCOMPLETE');
          const ended=await this.request('wait_video_end',{task_id,reader,transfer_id,size});
          if(ended.complete!==true)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
          return;
        }
        if(frame.done!==false||frame.offset!==size||typeof frame.data!=='string'||frame.data.length>base64Limit(this.chunkBytes)
          ||!Number.isSafeInteger(frame.size)||frame.size<=size||frame.size-size>this.chunkBytes)throw fail('DAILY_VIDEO_CHUNK_INVALID');
        const ack=await this.request('wait_video_chunk',{task_id,reader,transfer_id,offset:size,data:frame.data});
        if(ack.received_bytes!==frame.size)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
        size=frame.size;
      }
      throw fail('DAILY_CLIENT_STOPPING');
    }catch(error){try{await checker.call('result_video_abort',{task_id});}catch{}throw error;}
  }
  async waitForAnswer(saved=null){
    const task_id=this.job.task_id,started=saved? saved.started*1000:this.clock();
    let binding=saved?.binding??null,checker=null,stable=0,last=null,pair=null,pairSince=0;
    let interval=2000,networkInterval=2000,lastRefresh=this.clock(),pendingRefresh=saved?.reader_phase==='REFRESHING';
    const transient=new Set(['DAILY_PAGE_OPERATION_TIMEOUT','DAILY_VIDEO_RECHECK_OPERATION_TIMEOUT',
      'DAILY_EXECUTOR_PAGE_PAUSED','DAILY_PAGE_DISPATCH_EXPIRED','DAILY_RESULT_NETWORK_UNAVAILABLE','DAILY_PAGE_LOADING']);
    const makeChecker=reader=>this.resultCheck({chromeAPI:this.chrome,job:this.job,binding,originalTab:this.tab,
      clock:this.clock,pause:this.pause,ping:()=>this.request('ping'),live:()=>this.running&&!this.stopping,
      reader,refreshing:pendingRefresh,onCreated:reader=>this.request('wait_reader',{task_id,event:'created',reader})});
    if(saved?.reader)checker=makeChecker(saved.reader);
    while(this.running&&!this.stopping){
      let result=null,state='GENERATING';
      try{
        if(checker){
          if(!checker.reader.document_id){
            const reader=await checker.loaded(false);
            if(reader)await this.request('wait_reader',{task_id,event:'bind',reader});
            else state='NETWORK';
          }else if(pendingRefresh){
            const reader=await checker.refresh(false);
            if(reader){
              await this.request('wait_reader',{task_id,event:'refreshed',reader});pendingRefresh=false;
              lastRefresh=this.clock();
            }else state='NETWORK';
          }
          if(checker.reader.document_id&&!pendingRefresh){
            result=await checker.inspect();
            if(result.read_only!==true)throw fail('DAILY_WAIT_RESULT_UNVERIFIED');
            if(result.binding&&JSON.stringify(result.binding)!==JSON.stringify(binding)){
              binding=(await this.request('wait_update',{task_id,state:'GENERATING',binding:result.binding})).binding;
              checker.binding=binding;
            }
          }
        }else result=await this.invoke('observe');
        if(result?.ok===false)throw fail(safe(result));
        if(result?.pending_reason==='network')state='NETWORK';
      }catch(error){
        if(!transient.has(safe(error)))throw error;
        state='NETWORK';
      }
      if(result?.complete&&(checker||result.submitted)){
        const value=JSON.stringify([result.chat_url??binding?.url,result.question_id??binding?.question_id,
          result.answer_id??binding?.answer_id,result.answer,result.video,result.url,result.draft_id]);
        stable=value===last?stable+1:1;last=value;
        if(stable>=3){
          if(checker){await this.finishFromReader(checker,binding,result);return null;}
          binding={url:result.chat_url,question_id:result.question_id,answer_id:result.answer_id};
          await this.request('wait_update',{task_id,state:'GENERATING',binding});
          return result;
        }
      }else {stable=0;last=null;}
      if(!checker&&result?.submitted&&result.pending_reason!=='posted_files_unconfirmed'){
        const candidate={url:result.chat_url,question_id:result.question_id,answer_id:result.pending_answer_id??null};
        const key=JSON.stringify(candidate);
        if(key!==pair){pair=key;pairSince=this.clock();}
        if(this.clock()-pairSince>=10000){
          binding=(await this.request('wait_update',{task_id,state:'GENERATING',binding:candidate})).binding;
        }
      }
      await this.request('wait_update',{task_id,state:binding||state==='NETWORK'?state:'VERIFYING',binding});
      this.code=state==='NETWORK'?'DAILY_RESULT_WAIT_NETWORK':binding?'DAILY_RESULT_GENERATING':'DAILY_RESULT_VERIFYING';
      if(binding&&!checker&&this.clock()-started>=120000){
        await this.request('wait_reader',{task_id,event:'create',reader:null});
        checker=makeChecker(null);
        const reader=await checker.open();
        if(reader){
          checker.reader=reader;
          if((await this.request('wait_reader',{task_id,event:'bind',reader})).reader_phase!=='BOUND')throw fail('DAILY_NATIVE_RESPONSE_INVALID');
        }
        lastRefresh=this.clock();
      }else if(checker?.reader.document_id&&!pendingRefresh&&!result?.complete&&state!=='NETWORK'&&this.clock()-lastRefresh>=120000){
        await checker.prepareRefresh();
        await this.request('wait_reader',{task_id,event:'refresh',reader:checker.reader});
        pendingRefresh=true;
        const reader=await checker.refresh(true);
        if(reader){
          await this.request('wait_reader',{task_id,event:'refreshed',reader});pendingRefresh=false;lastRefresh=this.clock();
        }
      }
      // Slow down only failed reads. A healthy long generation must not add
      // another 30 seconds before we notice its completed, stable result.
      await this.heartbeatPause(result?.complete?500:state==='NETWORK'?networkInterval:interval);
      if(state==='NETWORK')networkInterval=Math.min(30000,Math.ceil(networkInterval*1.5));
      else {
        networkInterval=2000;
        if(!result?.complete)interval=Math.min(5000,Math.ceil(interval*1.5));
      }
    }
    throw fail('DAILY_CLIENT_STOPPING');
  }
  async resumeWaiting(dirty){
    const wait=dirty.result_wait, original=wait.original;
    const delivering=wait.state==='DELIVERING'&&dirty.task_state==='SUCCEEDED';
    if((dirty.task_state!=='RUNNING'&&!delivering)||dirty.task_id!==wait.job.task_id||!wait.binding
      ||original.document_id!==dirty.document_id||original.tab_id!==dirty.tab_id)throw fail('DAILY_WAIT_BINDING_CHANGED');
    this.job=wait.job;this.tab=dirty.tab_id;this.documentId=dirty.document_id;this.running=true;this.windowExecution=true;
    try{
      if(delivering){
        const checker=this.resultCheck({chromeAPI:this.chrome,job:this.job,binding:wait.binding,originalTab:this.tab,
          reader:wait.reader,clock:this.clock,pause:this.pause,ping:()=>this.request('ping'),live:()=>this.running&&!this.stopping});
        await this.finishFromReader(checker,wait.binding,null,{recorded:true});return;
      }
      const tab=await this.chrome.tabs.get(dirty.tab_id);
      await assertDailyWindow(this.chrome,tab);
      if(tab.url!==wait.binding.url||tab.pendingUrl)throw fail('DAILY_WAIT_ORIGINAL_UNVERIFIED');
      const proof=await this.chrome.scripting.executeScript({target:{tabId:tab.id,documentIds:[dirty.document_id]},world:'ISOLATED',
        func:()=>globalThis.__feishuPoeDailyPageV3?.ownership()??null});
      if(proof.length!==1||proof[0].frameId!==0||proof[0].documentId!==dirty.document_id||proof[0].result?.task_id!==dirty.task_id)
        throw fail('DAILY_WAIT_ORIGINAL_UNVERIFIED');
      const answer=await this.waitForAnswer(wait);
      if(answer)await this.deliverObserved(answer,original.submission_id);
    }finally{this.windowExecution=false;}
  }
  async deliverObserved(answer,permit){
    const context=()=>({task_id:this.job.task_id,tab_id:this.tab,document_id:this.documentId});
    if(isVideo(this.job)){
      if(answer.result_type!=='video'||answer.video?.mime!==expectedDailyVideoMime(this.job))throw fail('DAILY_VIDEO_RESULT_UNVERIFIED');
      if(isSeedanceDraft(this.job) && (await this.request('video_draft_ready',{...context(),permit,
        question_id:answer.question_id,answer_id:answer.answer_id,draft_id:answer.draft_id??null})).recorded!==true)
        throw fail('DAILY_VIDEO_DRAFT_ID_UNVERIFIED');
      const started=await this.request('video_begin',{...context(),permit,question_id:answer.question_id,
        answer_id:answer.answer_id,declared_size:null});
      if(!/^[0-9a-f]{32}$/.test(started.transfer_id??''))throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      this.generationRecorded=true;
      if(!await this.deliverVideoLink(started.transfer_id,context))await this.receiveVideo(started.transfer_id,context);
    }else if(isImage(this.job)){
      if(answer.result_type!=='images'||!Array.isArray(answer.images)||!answer.images.length)throw fail('DAILY_IMAGE_RESULT_UNVERIFIED');
      if((await this.request('images_complete',{...context(),permit,question_id:answer.question_id,
        answer_id:answer.answer_id,images:answer.images})).complete!==true)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
    }else{
      if(answer.result_type==='video')throw fail('DAILY_VIDEO_TASK_REQUIRED');
      await this.request('complete',{...context(),permit,question_id:answer.question_id,answer_id:answer.answer_id,answer:answer.answer});
    }
    await this.waitFor('cleanup','cleaned',15000);
    await this.request('cleaned',{...context(),tab_closed:false});
    this.completed++;this.code='DAILY_READY';this.job=null;this.documentId=null;
  }
  async step() {
    if (!this.running||this.job||this.imageActive||this.stopping) return;
    if(this.headless){
      const pending=await this.request('peek');
      if(pending.headless_stop_requested===true){await this.quiesceHeadless();return;}
      if(pending.maintenance||this.maintenance){
        if(!this.maintenance)throw fail('DAILY_MAINTENANCE_CAPABILITY_REQUIRED');
        if(await this.maintenance.handle(this,pending.maintenance))return;
      }
      if(typeof pending.work_pending!=='boolean')throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      if(!pending.work_pending)return;
      await this.checkHeadlessLogin();
    }
    if(this.imageAvailable){
      const {image_read}=await this.request('image_poll',{task_id:null,reader:null});
      if(image_read){await receiveOriginalImage(this,image_read);return;}
    }
    let tab=await this.ensureTab();
    const {job}=await this.request('poll',{tab_id:tab.id});
    if (!job) return;
    this.job=job;this.documentId=null;this.generationRecorded=false;
    if (!this.running||this.stopping) return;
    let pageBound=false,submissionPossible=false,generationRecorded=false;
    try {
      if (!allowed(job.target_url)||job.model?.url!=='https://poe.com/'+job.model.id
          ||!Array.isArray(job.files)||job.files.length>5) throw fail('DAILY_JOB_INVALID');
      tab=await this.chrome.tabs.get(this.tab);
      await assertDailyWindow(this.chrome,tab);
      this.windowExecution=true;
      if(tab.url==='https://poe.com/'){
        // Wake only a verified exclusive execution window after claiming.
        // A frozen home must pass two unchanged-document empty proofs before
        // navigation; idle polling never injects into it or changes focus.
        await this.chrome.tabs.update(this.tab,{active:true});
        const homeDeadline=this.clock()+30000;
        do{
          tab=await this.chrome.tabs.get(this.tab);
          await assertDailyWindow(this.chrome,tab);
          if(tab.url!=='https://poe.com/'||tab.incognito||tab.pendingUrl||tab.discarded===true)
            throw fail('DAILY_EXECUTOR_TAB_CHANGED');
          if(tab.status==='complete'&&tab.frozen!==true)break;
          await this.request('ping');await this.pause(400);
        }while(this.clock()<homeDeadline);
        const homeDocument=await this.inspectIdleHome(tab);
        tab=await this.chrome.tabs.get(this.tab);
        await assertDailyWindow(this.chrome,tab);
        await this.inspectIdleHome(tab,homeDocument);
      }
      // Activation is confined to the verified, single-page execution window.
      // Never restore/focus the window or activate a tab in a user work window.
      await assertDailyWindow(this.chrome,tab);
      if (tab.url!==job.target_url||tab.discarded===true)await this.chrome.tabs.update(this.tab,{url:job.target_url,active:true});
      else await this.chrome.tabs.update(this.tab,{active:true});
      const until=this.clock()+30000;
      while (this.clock()<until) {
        tab=await this.chrome.tabs.get(this.tab);
        if (tab.status==='complete'&&!tab.pendingUrl&&tab.frozen!==true&&tab.discarded!==true) break;
        await this.request('ping');await this.pause(400);
      }
      if (tab.url!==job.target_url||tab.status!=='complete'||tab.pendingUrl||tab.incognito
          ||tab.frozen===true||tab.discarded===true) throw fail('DAILY_TARGET_NOT_READY');
      await assertDailyWindow(this.chrome,tab);
      if (!this.page) await this.chrome.scripting.executeScript({target:{tabId:this.tab,frameIds:[0]},world:'ISOLATED',files:['daily-page-bundle.js']});
      await this.invoke('init',{job});
      const context=()=>({task_id:job.task_id,tab_id:this.tab,document_id:this.documentId});
      const bound=await this.request('bind',{...context(),url:job.target_url});
      if (bound.bound!==true) throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      pageBound=true;
      if (job.files.length) {
        await this.invoke('receiver',{transfer_id:bound.transfer_id,binding:bound.binding});
        while (true) {
          const {frame}=await this.request('frame',{task_id:job.task_id});
          await this.invoke('frame',{frame});
          if (frame.kind==='end') break;
        }
      }
      let prepared=await this.waitFor('prepare','prepared');
      if (job.files.length) await this.invoke('set_files');
      await this.invoke('fill');
      await this.waitFor('ready','ready',120000);
      if ((isVideo(job)||isImage(job))&&job.files.length) prepared=await this.waitFor('verify_parameters','verified');
      await this.request('prepared',{...context(),parameters:prepared.parameters??{}});
      let permit;
      const intentDeadline=this.clock()+60000;
      do {
        if (this.clock()>=intentDeadline) throw fail('DAILY_CONNECTION_NOT_RECOVERED');
        // Recheck the actual draft and attachment state before each possible
        // permit; a temporary Feishu reconnect never authorizes a stale click.
        await this.waitFor('ready','ready',5000);
        submissionPossible=true;
        permit=(await this.request('intent',context())).permit;
        if (permit===null) submissionPossible=false;
        if (!permit) await this.pause(500);
      } while (!permit);
      await this.invoke('submit'); // exactly once, after durable intent ACK
      if((await this.request('wait_open',{...context(),permit})).waiting!==true)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      const answer=await this.waitForAnswer();
      if(answer)await this.deliverObserved(answer,permit);
    } catch (error) {
      const failureCode=safe(error);
      this.code=failureCode;
      let downloadAborted=false;
      if(isVideo(job)&&this.documentId) {
        try {await this.invoke('video_abort');downloadAborted=true;} catch {}
      }
      if (this.port && !['DAILY_CLIENT_STOPPING','DAILY_NATIVE_TIMEOUT','DAILY_NATIVE_DISCONNECTED','DAILY_PAGE_OPERATION_TIMEOUT'].includes(failureCode)) {
        try {
          const result=await this.request('fail',{task_id:job.task_id,code:this.code});
          if(!pageBound && !submissionPossible && result.state==='FAILED' && result.prebind_recovery===true) {
            await this.recoverPrebind({task_id:job.task_id,tab_id:this.tab,document_id:null,
              task_state:'FAILED',job,prebind_recovery:true});
          }
          const safeGeneratedCleanup=(generationRecorded||this.generationRecorded)&&downloadAborted
            &&['NEEDS_REVIEW','SUCCEEDED'].includes(result.state);
          if (pageBound&&(result.state==='FAILED'&&!submissionPossible||safeGeneratedCleanup)) {
            // Known generation plus a strictly verified empty bound page can
            // release the shared executor. The failed topic stays in REVIEW;
            // a missing begin ACK or unknown submission cannot take this path.
            await this.waitFor('cleanup','cleaned',15000);
            await this.request('cleaned',{task_id:job.task_id,tab_id:this.tab,
              document_id:this.documentId,tab_closed:false});
            this.job=null;this.documentId=null;
          }
        } catch {}
        // Preserve the original failure and dirty binding if cleanup or its
        // ACK is uncertain. A reconnect must verify the actual page again.
      }
      this.code=failureCode;
      this.disconnect();
    } finally {
      this.windowExecution=false;
    }
  }
  async stop() {
    this.stopping=true;
    if (!this.job&&!this.imageActive&&this.port) {try {await this.request('stop');}catch {}}
    this.disconnect();this.code='DAILY_STOPPED';return this.status();
  }
}
