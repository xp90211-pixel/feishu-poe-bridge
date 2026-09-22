// A one-use typed transport, not a page executor. No automatic business reconnect.
import {validVideoStartCommand} from './poe-video-start-target.mjs';
import {VIDEO_VERSION,VIDEO_MODE,VIDEO_CAPABILITY,MAX_VIDEO_FRAMES,UUID,matches,ensure,videoError,safeVideoCode,
  encodeVideoFrame,videoEnvelope,validateVideoHello,validateVideoObservation,validateVideoResult,videoCompletionOutboxId} from './poe-video-wire.mjs';

export class VideoNativeClient {
  constructor({connect,clock=()=>Date.now(),monotonic=()=>performance.now(),nonce=()=>crypto.randomUUID(),
    schedule=(fn,ms)=>setTimeout(fn,ms),cancel=id=>clearTimeout(id),requestTimeout=10000,idleTimeout=20000}){
    ensure([connect,clock,monotonic,nonce,schedule,cancel].every(fn=>typeof fn==='function')&&
      Number.isInteger(requestTimeout)&&requestTimeout>=100&&requestTimeout<=15000&&
      Number.isInteger(idleTimeout)&&idleTimeout>=requestTimeout&&idleTimeout<=20000,'POE_VIDEO_CLIENT_CONFIGURATION_INVALID');
    Object.assign(this,{connect,clock,monotonic,nonce,schedule,cancel,requestTimeout,idleTimeout});
    this.port=null;this.state='NEW';this.code='POE_VIDEO_CLIENT_NOT_STARTED';this._firstError=null;
    this._started=false;this._generation=0;this._pending=null;this._seq=0;this._nonces=new Set();this._session=null;
    this._command=null;this._hello=null;this._permit=null;this._posted=null;this._mayHaveIntent=false;
    this._wall=null;this._mono=null;this._deadline=null;this._monoDeadline=null;this._nextObservation=null;
    this._deadlineTimer=null;this._idleTimer=null;this._onMessage=null;this._onDisconnect=null;
    this._completionOutboxId=null;this._terminalResponsePending=false;this._completionVerified=false;
  }
  get busy(){return this.port!==null;}
  get job(){return this._hello?structuredClone(this._hello):null;}
  status(){return {state:this.state,code:this.code,connected:this.port!==null,mode:VIDEO_MODE,
    submission_intent_attempted:this._mayHaveIntent,video_submission_allowed:false,
    file_selection_enabled:false,automatic_retry:false,video_completion_verified:this._completionVerified};}
  _time(){
    const wall=this.clock(),mono=this.monotonic();
    ensure(Number.isFinite(wall)&&wall>=0&&Number.isFinite(mono)&&mono>=0,'POE_VIDEO_CLIENT_CLOCK_INVALID');
    ensure((this._wall===null||wall>=this._wall)&&(this._mono===null||mono>=this._mono),'POE_VIDEO_CLIENT_CLOCK_REGRESSED');
    ensure((this._deadline===null||wall<this._deadline)&&(this._monoDeadline===null||mono<this._monoDeadline),
      'POE_VIDEO_CLIENT_EXPIRED');
    this._wall=wall;this._mono=mono;return {wall,mono};
  }
  _live(generation){ensure(this.port!==null&&generation===this._generation,this._firstError||'POE_VIDEO_NATIVE_DISCONNECTED');return this._time();}
  _clearTimer(key){if(this[key]!==null)this.cancel(this[key]);this[key]=null;}
  _armIdle(){
    this._clearTimer('_idleTimer');const generation=this._generation;
    this._idleTimer=this.schedule(()=>{if(generation===this._generation)this.close('POE_VIDEO_NATIVE_IDLE_TIMEOUT');},this.idleTimeout);
  }
  _limit(deadline){
    const {wall,mono}=this._time();
    this._deadline=deadline;this._monoDeadline=mono+deadline-wall;
    this._clearTimer('_deadlineTimer');const generation=this._generation;
    this._deadlineTimer=this.schedule(()=>{if(generation===this._generation)this.close('POE_VIDEO_CLIENT_EXPIRED');},Math.max(0,deadline-wall));
  }
  _dispose(code,state){
    const port=this.port;this.port=null;++this._generation;
    this._clearTimer('_deadlineTimer');this._clearTimer('_idleTimer');
    if(this._pending){const pending=this._pending;this._pending=null;this.cancel(pending.timer);pending.reject(videoError(code));}
    this._permit=null;this._terminalResponsePending=false;this.state=state;this.code=code;
    if(port){
      try{port.onMessage?.removeListener?.(this._onMessage);port.onDisconnect?.removeListener?.(this._onDisconnect);}catch{}
      try{port.disconnect();}catch{}
    }
    return this.status();
  }
  close(code='POE_VIDEO_CLIENT_STOPPED'){
    if(this.port===null&&['CLOSED','FAILED','NEEDS_REVIEW','COMPLETED'].includes(this.state))return this.status();
    if(this._firstError===null)this._firstError=safeVideoCode(code);
    return this._dispose(this._firstError,this._mayHaveIntent?'NEEDS_REVIEW':'FAILED');
  }
  async open(command){
    // A second call never reconnects, even if the first transport failed.
    ensure(!this._started,'POE_VIDEO_NATIVE_RECONNECT_REJECTED');
    const {wall}=this._time();ensure(validVideoStartCommand(command,command?.boot_id,wall),'POE_VIDEO_START_PARAMS_INVALID');
    this._started=true;this._command=structuredClone(command);this.state='CONNECTING';this.code='POE_VIDEO_NATIVE_CONNECTING';
    const generation=++this._generation;
    try{
      this._limit(command.deadline_ms);
      const port=this.connect();
      ensure(port&&typeof port.postMessage==='function'&&typeof port.disconnect==='function'&&
        typeof port.onMessage?.addListener==='function'&&typeof port.onDisconnect?.addListener==='function',
        'POE_VIDEO_NATIVE_PORT_INVALID');
      this.port=port;
      this._onDisconnect=()=>{
        // A complete response may be delivered just before the Host closes its
        // pipe. Keep the bounded reservation only until that response is fully
        // validated; a missing response still fails immediately.
        if(this.port===port&&!this._terminalResponsePending)this.close('POE_VIDEO_NATIVE_DISCONNECTED');
      };
      this._onMessage=reply=>{
        if(this.port!==port||generation!==this._generation)return;
        const pending=this._pending;
        if(!pending){this.close('POE_VIDEO_NATIVE_UNEXPECTED_RESPONSE');return;}
        try{
          this._live(generation);videoEnvelope(reply,pending,this._session);
          this._terminalResponsePending=pending.action==='observe'&&reply.video_completion_verified===true;
          this._pending=null;this.cancel(pending.timer);pending.resolve(structuredClone(reply));
        }catch(error){this.close(safeVideoCode(error?.code));}
      };
      port.onMessage.addListener(this._onMessage);port.onDisconnect.addListener(this._onDisconnect);
      const reply=await this._rpc('hello',{});
      ensure(reply.ok===true,'POE_VIDEO_NATIVE_HELLO_INVALID');
      const hello=await validateVideoHello(reply.result,this._command.params,this._live(generation).wall);
      this._completionOutboxId=await videoCompletionOutboxId(this._command.params.target.task_id);
      this._live(generation);this._session=reply.native_session;this._hello=hello;
      this._limit(hello.deadline_ms);this._armIdle();this.state='CLAIMED';this.code='POE_VIDEO_NATIVE_READY';
      return this.job;
    }catch(error){this.close(safeVideoCode(error?.code));throw videoError(this.code);}
  }
  _rpc(action,payload){
    const generation=this._generation;this._live(generation);
    ensure(this._pending===null&&!this._terminalResponsePending,'POE_VIDEO_NATIVE_REQUEST_PENDING');
    ensure(this._seq<MAX_VIDEO_FRAMES,'POE_VIDEO_NATIVE_FRAME_LIMIT');
    const nonce=this.nonce();ensure(matches(nonce,UUID)&&!this._nonces.has(nonce),'POE_VIDEO_NATIVE_NONCE_REUSED');
    const t=this._command.params.target,seq=this._seq+1;
    const frame={v:VIDEO_VERSION,mode:VIDEO_MODE,capability:VIDEO_CAPABILITY,action,nonce,seq,native_session:this._session,
      run_id:t.run_id,command_id:t.command_id,browser_instance:t.browser_instance,task_id:t.task_id,request_sha256:t.request_sha256,payload};
    encodeVideoFrame(frame);this._seq=seq;this._nonces.add(nonce);this._clearTimer('_idleTimer');
    return new Promise((resolve,reject)=>{
      const timer=this.schedule(()=>{if(generation===this._generation)this.close('POE_VIDEO_NATIVE_RESPONSE_TIMEOUT');},this.requestTimeout);
      this._pending={nonce,seq,action,resolve,reject,timer};
      if(action==='submit_intent')this._mayHaveIntent=true;
      try{this.port.postMessage(frame);}catch{this.close('POE_VIDEO_NATIVE_DISCONNECTED');}
    });
  }
  async _perform(action,observation){
    const generation=this._generation;
    try{
      const {wall}=this._live(generation);
      const phases={prepare:'CLAIMED',submit_intent:'PREPARED',submitted:'SUBMIT_INTENT',observe:'SUBMITTED'};
      ensure(this.state===phases[action],'POE_VIDEO_CLIENT_PHASE_INVALID');
      if(action==='observe')ensure(this._nextObservation!==null&&wall>=this._nextObservation,'POE_VIDEO_OBSERVATION_TOO_SOON');
      const checked=validateVideoObservation(action,observation,this._hello,this._command.params,wall,this._posted);
      const payload={observation:checked};
      if(action==='submitted'){ensure(this._permit!==null,'POE_VIDEO_PERMIT_REQUIRED');payload.permit=this._permit;this._permit=null;}
      const reply=await this._rpc(action,payload);this._live(generation);
      const result=validateVideoResult(action,reply,this._hello.deadline_ms);
      if(reply.ok===false){
        this._firstError=result.code;this._dispose(result.code,result.state==='NEEDS_REVIEW'?'NEEDS_REVIEW':'FAILED');return result;
      }
      if(action==='observe'&&result.state==='COMPLETED'){
        ensure(checked.blocked===false&&checked.video_count===1&&checked.completion_marker_visible===true&&
          this._posted!==null&&result.page_url===this._posted.location_url&&result.outbox_id===this._completionOutboxId,
          'POE_VIDEO_COMPLETION_BINDING_CHANGED');
        this._completionVerified=true;this._dispose(result.code,'COMPLETED');return result;
      }
      if(action==='prepare')this.state='PREPARED';
      else if(action==='submit_intent'){this.state='SUBMIT_INTENT';this._permit=result.permit;}
      else{
        this.state='SUBMITTED';this._posted=checked;this._nextObservation=this._time().wall+5000;
      }
      this._armIdle();return result;
    }catch(error){this.close(safeVideoCode(error?.code));throw videoError(this.code);}
  }
  prepare(observation){return this._perform('prepare',observation);}
  submitIntent(observation){return this._perform('submit_intent',observation);}
  submitted(observation){return this._perform('submitted',observation);}
  observe(observation){return this._perform('observe',observation);}
  async stop(){
    if(!this.port)return this.status();
    if(this._pending||!this._hello)return this.close('POE_VIDEO_CLIENT_STOPPED_BEFORE_READY');
    const generation=this._generation;
    try{
      const reply=await this._rpc('stop',{});this._live(generation);
      const result=validateVideoResult('stop',reply,this._hello.deadline_ms);
      if(reply.ok===false){this._firstError=result.code;this._dispose(result.code,'NEEDS_REVIEW');return result;}
      this._dispose(result.code,result.cleanup==='CONFIRMED'&&result.task_state==='CANCELLED'?'CLOSED':'NEEDS_REVIEW');
      return result;
    }catch(error){this.close(safeVideoCode(error?.code));throw videoError(this.code);}
  }
}
