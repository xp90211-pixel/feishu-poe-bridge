// Inactive isolated-document endpoint. No runtime/onMessage listener is exposed
// to the web page. The background must target and verify the original documentId.
import {AttachmentReceiver} from './attachment-transfer.mjs';
import {AttachmentIntentClient} from './attachment-intent-client.mjs';
import {AttachmentSelectionFlow} from './attachment-selection-flow.mjs';
import {poeTextDom} from './poe-text-dom.mjs';
import {poeAttachmentDom} from './poe-attachment-dom.mjs';
import {runAttachmentPageSelfTest} from './attachment-page-selftest.mjs';
import {ATTACHMENT_PAGE_KEY,ATTACHMENT_PAGE_VERSION,ATTACHMENT_SELECTION_PAGE_VERSION,pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

const ended=state=>['RECORDED','FAILED','CANCELLED'].includes(state);
const signal=()=>{const listeners=new Set();return {addListener:f=>listeners.add(f),removeListener:f=>listeners.delete(f),
  emit:value=>{for(const f of [...listeners])f(value);}};};

export class AttachmentPageReceiver {
  #state='NEW';#code='ATTACHMENT_PAGE_NOT_STARTED';#channel;#seq=0;#busy=false;#job;#context;#offer;
  #receiver;#client;#intentRequest=null;#delivered=false;#intentDone;#intentPort;
  #main;#signature;#clock;#mono;#schedule;#unschedule;#lastWall;#lastMono;#wallEnd;#monoEnd;#watch=null;
  #eventTarget;#pagehide;#waiters=new Set();#File;
  #selectionPreview;#version;#exchangePending=null;#stepDone=null;
  constructor({clock=()=>Date.now(),monotonic=()=>performance.now(),schedule=(fn,ms)=>setTimeout(fn,ms),
    unschedule=id=>clearTimeout(id),eventTarget=globalThis,fileConstructor=globalThis.File,selectionPreview=false}={}) {
    pageRequire(typeof selectionPreview==='boolean','ATTACHMENT_PAGE_OPTIONS_INVALID');
    this.#selectionPreview=selectionPreview;this.#version=selectionPreview?ATTACHMENT_SELECTION_PAGE_VERSION:ATTACHMENT_PAGE_VERSION;
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;
    this.#eventTarget=eventTarget;this.#File=fileConstructor;
    this.#pagehide=()=>this.#stop('ATTACHMENT_PAGE_HIDDEN','CANCELLED');
  }
  status() {
    const child=this.#client?.status();
    return {state:this.#state,code:this.#code,buffered_bytes:(this.#receiver?.bufferedBytes||0)+(child?.buffered_bytes||0),
      prepared_files:child?.prepared_files||0,intent_available:!!this.#intentRequest&&!this.#delivered,
      intent_state:child?.intent_state||'NOT_REQUESTED',file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};
  }
  #stop(code,state='FAILED') {
    if(ended(this.#state))return;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    this.#eventTarget.removeEventListener('pagehide',this.#pagehide);
    this.#receiver?.cancel();this.#client?.cancel();this.#intentRequest=null;
    const pending=this.#exchangePending;this.#exchangePending=null;pending?.reject(pageError(code));
    const done=this.#stepDone;this.#stepDone=null;done?.();
    // A normal recorded receipt completes its own in-flight RPC. Only an
    // interrupted operation rejects waiters; otherwise success became an error.
    if(state!=='RECORDED')for(const reject of this.#waiters)reject(pageError(code));
    this.#waiters.clear();
  }
  #time() {
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>0&&Number.isFinite(mono)&&mono>=0,'ATTACHMENT_PAGE_CLOCK_INVALID');
    pageRequire(wall>=this.#lastWall&&mono>=this.#lastMono,'ATTACHMENT_PAGE_CLOCK_CHANGED');
    this.#lastWall=wall;this.#lastMono=mono;
    pageRequire(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_PAGE_EXPIRED');
  }
  #historySignature() {
    const mains=document.querySelectorAll('main');
    pageRequire(mains.length===1&&mains[0]===this.#main,'ATTACHMENT_PAGE_DOCUMENT_CHANGED');
    const rows=[...this.#main.querySelectorAll('.ChatMessage_chatMessage__xkgHx')];
    pageRequire(rows.length===this.#job.history.length*2,'ATTACHMENT_PAGE_HISTORY_CHANGED');
    const signature=JSON.stringify(rows.map(row=>({id:row.id,complete:row.getAttribute('data-complete'),html:row.innerHTML})));
    pageRequire(signature.length<=180000,'ATTACHMENT_PAGE_HISTORY_CHANGED');
    return signature;
  }
  #guard(checkHistory=true) {
    pageRequire(!ended(this.#state)&&this.#state!=='NEW',this.#code);this.#time();
    pageRequire(location.href===this.#context.target_url,'ATTACHMENT_PAGE_DOCUMENT_CHANGED');
    if(checkHistory&&this.#signature!==undefined)
      pageRequire(this.#historySignature()===this.#signature,'ATTACHMENT_PAGE_HISTORY_CHANGED');
    this.#time();
  }
  #watchNext() {
    this.#watch=this.#schedule(()=>{
      this.#watch=null;
      try{this.#guard();this.#watchNext();}catch(e){this.#stop(pageDiagnostic(e));}
    },250);
  }
  async #wait(operation) {
    let rejectPending;
    const closed=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>this.#stop('ATTACHMENT_PAGE_OPERATION_TIMEOUT'),5000);
    try{return await Promise.race([operation,closed]);}
    finally{this.#waiters.delete(rejectPending);this.#unschedule(timer);}
  }
  async #start(request) {
    pageRequire(this.#state==='NEW','ATTACHMENT_PAGE_ALREADY_STARTED');
    const fields=['task_id','question','history','tab_id','document_id','target_url','history_sha256'];
    pageRequire(pageExact(request.job,fields)&&pageHex(request.job.task_id,32)&&
      typeof request.job.question==='string'&&request.job.question.length<=4000&&Array.isArray(request.job.history)&&
      request.job.history.length<10,'ATTACHMENT_PAGE_JOB_INVALID');
    this.#context=pageContext(Object.fromEntries(fields.slice(3).map(k=>[k,request.job[k]])));
    this.#job=request.job;this.#offer=request.offer;
    this.#receiver=new AttachmentReceiver(this.#offer,{clock:this.#clock,schedule:this.#schedule,unschedule:this.#unschedule});
    this.#lastWall=this.#clock();this.#lastMono=this.#mono();
    this.#wallEnd=Math.min(this.#offer.deadline_ms,this.#lastWall+30000);
    this.#monoEnd=this.#lastMono+Math.min(30000,this.#offer.deadline_ms-this.#lastWall);
    this.#state='STARTING';this.#code='ATTACHMENT_PAGE_STARTING';
    this.#eventTarget.addEventListener('pagehide',this.#pagehide);this.#watchNext();this.#guard(false);
    const mains=document.querySelectorAll('main');pageRequire(mains.length===1,'ATTACHMENT_PAGE_DOCUMENT_CHANGED');
    this.#main=mains[0];const before=this.#historySignature();
    const observed=await poeTextDom('inspect',{task_id:this.#job.task_id,question:this.#job.question,
      history:this.#job.history,target_url:this.#context.target_url});
    this.#guard(false);
    pageRequire(observed.ok===true&&observed.history_hash===this.#context.history_sha256&&
      observed.target_url===this.#context.target_url&&observed.empty_draft===true,'ATTACHMENT_PAGE_HISTORY_UNVERIFIED');
    pageRequire(this.#historySignature()===before,'ATTACHMENT_PAGE_HISTORY_CHANGED');this.#signature=before;
    this.#guard();this.#state='RECEIVING';this.#code='ATTACHMENT_PAGE_RECEIVING';return {};
  }
  #prepare() {
    this.#guard();pageRequire(this.#receiver.state==='DONE'&&!this.#client,'ATTACHMENT_PAGE_TRANSFER_INCOMPLETE');
    if(this.#selectionPreview){this.#prepareSelection();return;}
    this.#intentPort={onMessage:signal(),onDisconnect:signal(),
      postMessage:request=>{
        this.#guard();pageRequire(!this.#intentRequest&&!this.#delivered,'ATTACHMENT_PAGE_INTENT_REPEATED');
        this.#intentRequest=pageCopy(request);this.#state='WAITING_INTENT';this.#code='ATTACHMENT_PAGE_INTENT_AVAILABLE';
      },disconnect:()=>this.#intentPort.onDisconnect.emit()};
    this.#client=new AttachmentIntentClient({port:this.#intentPort,offer:this.#offer,context:this.#context,
      readContext:()=>{this.#guard();return {...this.#context};},inspectEmpty:poeAttachmentDom,
      clock:this.#clock,monotonic:this.#mono,schedule:this.#schedule,unschedule:this.#unschedule,fileConstructor:this.#File});
    this.#state='PREPARING';this.#code='ATTACHMENT_PAGE_PREPARING';
    this.#intentDone=this.#client.run(this.#receiver.takeBatch()).then(result=>{
      if(ended(this.#state))return;
      try{this.#guard();pageRequire(result.state==='RECORDED','ATTACHMENT_PAGE_INTENT_FAILED');
        this.#stop('ATTACHMENT_PAGE_INTENT_RECORDED','RECORDED');}
      catch(e){this.#stop(pageDiagnostic(e));}
    },()=>this.#stop('ATTACHMENT_PAGE_INTENT_FAILED'));
  }
  #prepareSelection() {
    this.#state='PREPARING';this.#code='ATTACHMENT_PAGE_PREPARING';
    this.#client=new AttachmentSelectionFlow({offer:this.#offer,context:this.#context,
      readContext:()=>{this.#guard();return {...this.#context};},
      exchange:(action,request)=>new Promise((resolve,reject)=>{
        this.#guard();pageRequire(!this.#exchangePending&&!this.#intentRequest&&!this.#delivered,
          'ATTACHMENT_PAGE_INTENT_REPEATED');
        this.#exchangePending={resolve,reject};this.#intentRequest=pageCopy({action,request});
        this.#state='WAITING_INTENT';this.#code='ATTACHMENT_PAGE_INTENT_AVAILABLE';
        const done=this.#stepDone;this.#stepDone=null;done?.();
      }),clock:this.#clock,monotonic:this.#mono,schedule:this.#schedule,unschedule:this.#unschedule,fileConstructor:this.#File});
    this.#intentDone=this.#client.run(this.#receiver.takeBatch()).then(result=>{
      if(ended(this.#state))return;
      try{this.#guard();pageRequire(result.state==='RECORDED','ATTACHMENT_PAGE_SELECTION_FAILED');
        this.#stop('ATTACHMENT_PAGE_SELECTION_RECORDED','RECORDED');}
      catch(e){this.#stop(pageDiagnostic(e));}
    },()=>this.#stop('ATTACHMENT_PAGE_SELECTION_FAILED'));
  }
  async #execute(request) {
    if(request.action==='start')return this.#start(request);
    if(request.action==='status') {if(!ended(this.#state))this.#guard();return {};}
    if(request.action==='cancel'){this.#stop('ATTACHMENT_PAGE_CANCELLED','CANCELLED');return {};}
    this.#guard();
    if(request.action==='frame') {
      pageRequire(this.#state==='RECEIVING','ATTACHMENT_PAGE_TRANSFER_CLOSED');
      try{await this.#receiver.accept(request.frame);}catch{throw pageError('ATTACHMENT_PAGE_TRANSFER_FAILED');}
      this.#guard();
      if(this.#receiver.state==='DONE')this.#prepare();
      else pageRequire(this.#receiver.state==='RECEIVING','ATTACHMENT_PAGE_TRANSFER_FAILED');
      return {};
    }
    if(request.action==='take_intent') {
      pageRequire(!this.#delivered,'ATTACHMENT_PAGE_INTENT_ALREADY_DELIVERED');
      if(!this.#intentRequest)return {available:false};
      this.#delivered=true;return {available:true,request:pageCopy(this.#intentRequest)};
    }
    pageRequire(request.action==='receipt'&&this.#delivered&&this.#state==='WAITING_INTENT','ATTACHMENT_PAGE_RECEIPT_UNEXPECTED');
    if(this.#selectionPreview) {
      pageRequire(this.#exchangePending,'ATTACHMENT_PAGE_RECEIPT_UNEXPECTED');
      const pending=this.#exchangePending;this.#exchangePending=null;this.#intentRequest=null;this.#delivered=false;
      this.#state='PREPARING';this.#code='ATTACHMENT_PAGE_PREPARING';
      const boundary=new Promise(resolve=>{this.#stepDone=resolve;});
      pending.resolve(pageCopy(request.receipt));await boundary;return {};
    }
    this.#intentPort.onMessage.emit(request.receipt);await this.#intentDone;return {};
  }
  async dispatch(input) {
    let ownBusy=false;
    try {
      pageRequire(!this.#busy,'ATTACHMENT_PAGE_CONCURRENT_REQUEST');
      const request=pageCopy(input),extra={start:['offer','job'],frame:['frame'],status:[],take_intent:[],receipt:['receipt'],cancel:[]}[request?.action];
      pageRequire(extra&&pageExact(request,['v','action','channel','seq',...extra])&&request.v===1&&
        pageHex(request.channel,32)&&Number.isSafeInteger(request.seq)&&request.seq===this.#seq+1&&request.seq<=128,
        'ATTACHMENT_PAGE_REQUEST_INVALID');
      if(this.#channel===undefined) {
        pageRequire(request.action==='start'&&request.seq===1,'ATTACHMENT_PAGE_START_REQUIRED');this.#channel=request.channel;
      } else pageRequire(request.channel===this.#channel,'ATTACHMENT_PAGE_CHANNEL_CHANGED');
      this.#seq=request.seq;this.#busy=true;ownBusy=true;
      const extraResult=await this.#wait(this.#execute(request));
      return {v:1,version:this.#version,channel:this.#channel,seq:this.#seq,
        ok:!['FAILED','CANCELLED'].includes(this.#state),...this.status(),...extraResult};
    } catch(e) {
      this.#stop(pageDiagnostic(e));return {v:1,version:this.#version,channel:this.#channel||null,
        seq:this.#seq,ok:false,...this.status()};
    } finally{if(ownBusy)this.#busy=false;}
  }
}

export function installAttachmentPageReceiver(root=globalThis) {
  if(Object.hasOwn(root,ATTACHMENT_PAGE_KEY))return {ok:false,code:'ATTACHMENT_PAGE_ALREADY_INSTALLED'};
  const receiver=new AttachmentPageReceiver();
  let selfTest=null,testing=false;
  Object.defineProperty(root,ATTACHMENT_PAGE_KEY,{value:Object.freeze({version:ATTACHMENT_PAGE_VERSION,
    dispatch:request=>testing?Promise.resolve({ok:false,code:'ATTACHMENT_PAGE_SELFTEST_RUNNING'}):receiver.dispatch(request),
    selfTest:()=>{
      if(receiver.status().state!=='NEW')return Promise.resolve({ok:false,code:'ATTACHMENT_PAGE_ALREADY_STARTED'});
      if(selfTest)return selfTest;
      testing=true;
      selfTest=runAttachmentPageSelfTest().finally(()=>{testing=false;});
      return selfTest;
    }}),writable:false,configurable:false,enumerable:false});
  return {ok:true,version:ATTACHMENT_PAGE_VERSION,poe_send_enabled:false,file_selection_enabled:false};
}

export function installAttachmentSelectionPageReceiver(root=globalThis) {
  const key='__feishuPoeAttachmentSelectionPageV1';
  if(Object.hasOwn(root,key))return {ok:false,code:'ATTACHMENT_PAGE_ALREADY_INSTALLED'};
  const receiver=new AttachmentPageReceiver({selectionPreview:true});
  Object.defineProperty(root,key,{value:Object.freeze({version:ATTACHMENT_SELECTION_PAGE_VERSION,
    dispatch:request=>receiver.dispatch(request)}),writable:false,configurable:false,enumerable:false});
  return {ok:true,version:ATTACHMENT_SELECTION_PAGE_VERSION,poe_send_enabled:false,file_selection_enabled:false};
}
