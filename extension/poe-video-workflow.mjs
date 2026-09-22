// Fixed orchestration only. A real DOM adapter and control-ACK wiring are separate.
import {VideoNativeClient} from './poe-video-native-client.mjs';
import {VIDEO_ENTRY,VIDEO_STARTED,validVideoStartCommand} from './poe-video-start-target.mjs';
import {exact,equalVideoData,ensure,videoError,safeVideoCode} from './poe-video-wire.mjs';

export class VideoPageWorkflow {
  constructor({nativeOptions,page,identity,otherBusy=()=>false,clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),cancel=id=>clearTimeout(id),pageTimeout=10000,ackTimeout=8000}){
    ensure(typeof nativeOptions?.connect==='function'&&page&&
      ['guard','prepare','writeDraft','submit','observe'].every(key=>typeof page[key]==='function')&&
      [identity,otherBusy,clock,monotonic,schedule,cancel].every(value=>typeof value==='function')&&
      Number.isInteger(pageTimeout)&&pageTimeout>=100&&pageTimeout<=10000&&
      Number.isInteger(ackTimeout)&&ackTimeout>=100&&ackTimeout<=8000,'POE_VIDEO_WORKFLOW_CONFIGURATION_INVALID');
    Object.assign(this,{nativeOptions,page,identity,otherBusy,clock,monotonic,schedule,cancel,pageTimeout,ackTimeout});
    this.run=null;this.seen=new Set();
  }
  get busy(){return !!this.run&&(!this.run.terminal||this.run.pendingPages>0);}
  status(){
    const r=this.run;
    return {state:r?.state??'IDLE',code:r?.code??'POE_VIDEO_WORKFLOW_NOT_STARTED',busy:this.busy,
      command_id:r?.command.id??null,waiting_for_control_ack:r?.state==='WAITING_ACK',
      page_operation_pending:(r?.pendingPages??0)>0,page_submit_attempted:r?.submitAttempted??false,
      submission_intent_attempted:r?.native?.status().submission_intent_attempted??false,
      draft_cleanup:'NOT_REQUESTED',video_submission_allowed:false,video_completion_verified:r?.completed===true,
      file_selection_enabled:false,automatic_retry:false};
  }
  waitForIdle(){return this.run?.idle??Promise.resolve();}
  _settled(r){if(r.terminal&&r.pendingPages===0)r.resolveIdle(this.status());}
  _finish(r,code){
    if(r.terminal)return this.status();
    r.terminal=true;r.code=safeVideoCode(code);r.abort.abort();
    for(const id of r.timers)this.cancel(id);r.timers.clear();
    r.native?.close(r.code);
    r.state=r.native?.status().submission_intent_attempted?'NEEDS_REVIEW':'FAILED';
    this._settled(r);return this.status();
  }
  stop(code='POE_VIDEO_WORKFLOW_STOPPED'){return this.run?this._finish(this.run,code):this.status();}
  _check(r,{starting=false,allowNativeCompleted=false}={}){
    ensure(this.run===r&&!r.terminal&&!r.abort.signal.aborted,r.code||'POE_VIDEO_WORKFLOW_STOPPED');
    const wall=this.clock(),mono=this.monotonic();
    ensure(Number.isFinite(wall)&&Number.isFinite(mono)&&wall>=r.wall&&mono>=r.mono,'POE_VIDEO_WORKFLOW_CLOCK_REGRESSED');
    ensure(wall<r.deadline&&mono<r.monoDeadline&&(!starting||wall<r.command.deadline_ms),'POE_VIDEO_WORKFLOW_EXPIRED');
    r.wall=wall;r.mono=mono;
    const current=this.identity(),t=r.command.params.target;
    ensure(exact(current,['instance_id','boot_id','extension_id'])&&current.instance_id===t.browser_instance&&
      current.boot_id===r.command.boot_id&&current.extension_id===t.extension_id,'POE_VIDEO_START_CLIENT_CHANGED');
    ensure(this.otherBusy()===false,'STOP_OTHER_EXECUTOR_FIRST');
    if(r.native)ensure(r.native.busy||(allowNativeCompleted&&r.native.state==='COMPLETED'&&
      r.native.status().video_completion_verified===true),r.native.code||'POE_VIDEO_NATIVE_DISCONNECTED');
    return wall;
  }
  _timer(r,fn,ms){
    const id=this.schedule(()=>{r.timers.delete(id);if(!r.terminal)fn();},ms);r.timers.add(id);return id;
  }
  _unTimer(r,id){this.cancel(id);r.timers.delete(id);}
  async _bounded(r,operation,ms,{page=false}={}){
    this._check(r);let timer,onAbort;
    // An uncooperative page promise keeps the executor reserved after timeout.
    // Aborting does not prove an already injected page action was cancelled.
    if(page)r.pendingPages++;
    const pending=(async()=>{try{return await operation(r.abort.signal);}
      finally{if(page){r.pendingPages--;this._settled(r);}}})();
    const interrupted=new Promise((resolve,reject)=>{
      onAbort=()=>reject(videoError(r.code||'POE_VIDEO_WORKFLOW_STOPPED'));
      r.abort.signal.addEventListener('abort',onAbort,{once:true});
      if(r.abort.signal.aborted)onAbort();
      timer=this._timer(r,()=>reject(videoError(page?'POE_VIDEO_PAGE_OPERATION_UNCONFIRMED':'POE_VIDEO_WORKFLOW_EXPIRED')),
        Math.max(0,Math.min(ms,r.deadline-this.clock())));
    });
    try{const result=await Promise.race([pending,interrupted]);this._check(r);return result;}
    finally{this._unTimer(r,timer);r.abort.signal.removeEventListener('abort',onAbort);}
  }
  async _page(r,method,intent=null){
    const context={target:structuredClone(r.command.params.target),deadline_ms:r.deadline,
      ...(r.job?{question:r.job.request.payload.question,generation:structuredClone(r.job.generation)}:{})};
    return this._bounded(r,signal=>this.page[method](context,signal,method==='submit'?structuredClone(intent):undefined),this.pageTimeout,{page:true});
  }
  _guard(r,value){
    const now=this._check(r,{starting:true}),t=r.command.params.target;
    ensure(exact(value,['tab_id','document_id','url','blocked','observed_at_ms','empty_draft','attachment_count','message_count'])&&
      value.tab_id===t.tab_id&&value.document_id===t.document_id&&value.url===VIDEO_ENTRY&&value.blocked===false&&
      Number.isSafeInteger(value.observed_at_ms)&&value.observed_at_ms>=0&&value.observed_at_ms<=now&&now-value.observed_at_ms<=5000&&
      value.empty_draft===true&&value.attachment_count===0&&value.message_count===0,'POE_VIDEO_PAGE_GUARD_REJECTED');
  }
  async startBoundVideo(command){
    if(this.busy)return {ok:false,code:'POE_VIDEO_WORKFLOW_BUSY'};
    if(!validVideoStartCommand(command,command?.boot_id,this.clock()))return {ok:false,code:'DEV_INVALID_COMMAND'};
    if(this.seen.has(command.id))return {ok:false,code:'DEV_COMMAND_ALREADY_CONSUMED'};
    if(this.seen.size>=256)return {ok:false,code:'POE_VIDEO_WORKFLOW_HISTORY_FULL'};
    const wall=this.clock(),mono=this.monotonic();
    if(!Number.isFinite(wall)||wall<0||!Number.isFinite(mono)||mono<0)return {ok:false,code:'POE_VIDEO_WORKFLOW_CLOCK_REGRESSED'};
    const r={command:structuredClone(command),abort:new AbortController(),wall,mono,deadline:command.deadline_ms,
      monoDeadline:mono+command.deadline_ms-wall,terminal:false,pendingPages:0,timers:new Set(),native:null,job:null,
      state:'STARTING',code:'POE_VIDEO_WORKFLOW_STARTING',submitAttempted:false,task:null};
    r.idle=new Promise(resolve=>{r.resolveIdle=resolve;});this.run=r;this.seen.add(command.id);
    try{
      this._check(r,{starting:true});this._guard(r,await this._page(r,'guard'));
      // Guard is read-only and must return the exact original document before claim.
      r.native=new VideoNativeClient({...this.nativeOptions,clock:this.clock,monotonic:this.monotonic,
        schedule:this.schedule,cancel:this.cancel});
      r.job=await r.native.open(r.command);this._check(r,{starting:true});
      r.deadline=r.job.deadline_ms;r.monoDeadline=this.monotonic()+r.deadline-this.clock();
      r.state='WAITING_ACK';r.code=VIDEO_STARTED;
      r.ackTimer=this._timer(r,()=>this._finish(r,'POE_VIDEO_CONTROL_ACK_UNCONFIRMED'),
        Math.min(this.ackTimeout,r.command.deadline_ms-this.clock()));
      return {ok:true,code:VIDEO_STARTED};
    }catch(error){this._finish(r,safeVideoCode(error?.code));return {ok:false,code:r.code};}
  }
  acknowledgeStart(command,result){
    const r=this.run;
    if(!r||r.terminal||r.state!=='WAITING_ACK'||!equalVideoData(command,r.command)||
      !exact(result,['ok','code'])||result.ok!==true||result.code!==VIDEO_STARTED)
      return {ok:false,code:'POE_VIDEO_CONTROL_ACK_REJECTED'};
    try{
      this._check(r,{starting:true});this._unTimer(r,r.ackTimer);
      r.state='PREPARING';r.code='POE_VIDEO_WORKFLOW_RUNNING';
      r.task=this._execute(r);
      return {ok:true,code:r.code};
    }catch(error){this._finish(r,safeVideoCode(error?.code));return {ok:false,code:r.code};}
  }
  rejectStart(commandId,code='POE_VIDEO_CONTROL_ACK_UNCONFIRMED'){
    if(!this.run||this.run.command.id!==commandId)return {ok:false,code:'POE_VIDEO_CONTROL_ACK_REJECTED'};
    this._finish(this.run,code);return {ok:false,code:this.run.code};
  }
  async _native(r,method,observation,expected){
    this._check(r);const result=await r.native[method](observation);
    if(method==='observe'&&r.native.state==='COMPLETED'){
      this._check(r,{allowNativeCompleted:true});
      ensure(result.state==='COMPLETED'&&result.video_completion_verified===true&&r.pendingPages===0,
        'POE_VIDEO_COMPLETION_BINDING_CHANGED');
      r.terminal=true;r.completed=true;r.state='COMPLETED';r.code='POE_VIDEO_COMPLETED';r.abort.abort();
      for(const id of r.timers)this.cancel(id);r.timers.clear();this._settled(r);return result;
    }
    this._check(r);
    ensure(r.native.state===expected,result?.code??'POE_VIDEO_NATIVE_RESULT_INVALID');return result;
  }
  async _pause(r){
    let timer,onAbort;
    try{
      await new Promise((resolve,reject)=>{
        onAbort=()=>reject(videoError(r.code));r.abort.signal.addEventListener('abort',onAbort,{once:true});
        if(r.abort.signal.aborted){onAbort();return;}
        timer=this._timer(r,resolve,5000);
      });
      this._check(r);
    }finally{if(timer!==undefined)this._unTimer(r,timer);r.abort.signal.removeEventListener('abort',onAbort);}
  }
  async _execute(r){
    try{
      await this._native(r,'prepare',await this._page(r,'prepare'),'PREPARED');
      r.state='WRITING_DRAFT';
      const intent=await this._native(r,'submitIntent',await this._page(r,'writeDraft'),'SUBMIT_INTENT');
      this._check(r);r.state='SUBMITTING';r.submitAttempted=true;
      // Exactly one page submit call, after the Host persisted its intent.
      await this._native(r,'submitted',await this._page(r,'submit',intent),'SUBMITTED');
      r.state='OBSERVING';
      for(let count=0;count<180;count++){
        await this._pause(r);
        const result=await this._native(r,'observe',await this._page(r,'observe'),'SUBMITTED');
        if(result.state==='COMPLETED')return;
      }
      this._finish(r,'POE_VIDEO_OBSERVATION_LIMIT');
    }catch(error){this._finish(r,safeVideoCode(error?.code));}
  }
}
