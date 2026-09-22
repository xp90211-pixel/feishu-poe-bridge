// Inactive original-document endpoint for the explicit v9 preview. Receipts are
// acknowledged promptly; waiting for a model answer is polled separately.
import {AttachmentReceiver} from './attachment-transfer.mjs';
import {AttachmentCompletionFlow} from './attachment-completion-flow.mjs';
import {poeTextDom} from './poe-text-dom.mjs';
import {pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

export const COMPLETION_PAGE_VERSION='attachment_completion_page_preview_v1';
export const COMPLETION_PAGE_KEY='__feishuPoeAttachmentCompletionPageV1';
const ended=state=>['RECORDED','FAILED','CANCELLED'].includes(state);

export class AttachmentCompletionPageReceiver {
  #state='NEW';#code='ATTACHMENT_COMPLETION_PAGE_NOT_STARTED';#channel;#seq=0;#busy=false;
  #job;#context;#offer;#receiver;#flow;#manifest;#pending=null;#delivered=false;#done;
  #doc;#main;#clock;#mono;#schedule;#unschedule;#lastWall;#lastMono;#wallEnd;#monoEnd;#watch=null;
  #platform;#File;#waiters=new Set();#listener;
  constructor({doc=globalThis.document,clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id),platform,fileConstructor=globalThis.File}={}) {
    pageRequire(doc?.querySelectorAll&&doc.defaultView?.addEventListener&&
      [clock,monotonic,schedule,unschedule].every(f=>typeof f==='function'),'ATTACHMENT_COMPLETION_PAGE_OPTIONS_INVALID');
    this.#doc=doc;this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;
    this.#platform=platform;this.#File=fileConstructor;
  }
  status(){
    const child=this.#flow?.status();
    return {state:this.#state,code:this.#code,phase:child?.phase||'NOT_STARTED',
      native_requests:child?.native_requests||0,request_available:!!this.#pending&&!this.#delivered,
      buffered_bytes:(this.#receiver?.bufferedBytes||0)+(child?.buffered_bytes||0),prepared_files:child?.prepared_files||0,
      submit_attempted:child?.submit_attempted||false,completion_intent:child?.completion_intent||'NOT_REQUESTED',
      poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};
  }
  #finish(state,code){
    if(ended(this.#state))return;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    if(this.#listener)this.#doc.defaultView.removeEventListener('pagehide',this.#listener);
    this.#receiver?.cancel();this.#flow?.cancel();
    const pending=this.#pending;this.#pending=null;pending?.detach();pending?.reject(pageError(code));
    if(state!=='RECORDED')for(const reject of this.#waiters)reject(pageError(code));this.#waiters.clear();
  }
  #guard(){
    pageRequire(!ended(this.#state)&&this.#state!=='NEW',this.#code);
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>=this.#lastWall&&Number.isFinite(mono)&&mono>=this.#lastMono,
      'ATTACHMENT_COMPLETION_PAGE_CLOCK_CHANGED');this.#lastWall=wall;this.#lastMono=mono;
    pageRequire(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_COMPLETION_PAGE_EXPIRED');
    pageRequire(document===this.#doc&&this.#doc.querySelectorAll('main').length===1&&this.#doc.querySelector('main')===this.#main,
      'ATTACHMENT_COMPLETION_PAGE_DOCUMENT_CHANGED');
    // The flow pins the first post-click URL. Before it owns the page no route
    // change or history mutation is accepted.
    if(!this.#flow)pageRequire(location.href===this.#context.target_url&&
      this.#main.querySelectorAll('[class*="ChatMessage_chatMessage__"]').length===0,
      'ATTACHMENT_COMPLETION_PAGE_HISTORY_CHANGED');
  }
  #watchNext(){this.#watch=this.#schedule(()=>{this.#watch=null;
    try{this.#guard();this.#watchNext();}catch(e){this.#finish('FAILED',pageDiagnostic(e));}},200);}
  async #wait(operation){
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>this.#finish('FAILED','ATTACHMENT_COMPLETION_PAGE_TIMEOUT'),5000);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#waiters.delete(rejectPending);this.#unschedule(timer);}
  }
  async #start(request){
    pageRequire(this.#state==='NEW','ATTACHMENT_COMPLETION_PAGE_ALREADY_STARTED');
    const fields=['task_id','question','history','target_url','history_sha256','tab_id','document_id','parameters','parameter_version'];
    pageRequire(pageExact(request.job,fields)&&pageHex(request.job.task_id,32)&&Array.isArray(request.job.history)&&
      request.job.history.length===0,'ATTACHMENT_COMPLETION_PAGE_JOB_INVALID');
    this.#job=request.job;this.#offer=request.offer;
    this.#context=pageContext(Object.fromEntries(['tab_id','document_id','target_url','history_sha256'].map(k=>[k,this.#job[k]])));
    this.#receiver=new AttachmentReceiver(this.#offer,{clock:this.#clock,schedule:this.#schedule,unschedule:this.#unschedule});
    this.#lastWall=this.#clock();this.#lastMono=this.#mono();
    this.#wallEnd=Math.min(this.#offer.deadline_ms,this.#lastWall+30000);
    this.#monoEnd=this.#lastMono+Math.min(30000,this.#offer.deadline_ms-this.#lastWall);
    this.#main=this.#doc.querySelector('main');this.#state='STARTING';this.#code='ATTACHMENT_COMPLETION_PAGE_STARTING';
    this.#listener=()=>this.#finish('CANCELLED','ATTACHMENT_COMPLETION_PAGE_HIDDEN');
    this.#doc.defaultView.addEventListener('pagehide',this.#listener);this.#guard();this.#watchNext();
    const inspected=await poeTextDom('inspect',{task_id:this.#job.task_id,question:this.#job.question,
      history:[],target_url:this.#context.target_url});this.#guard();
    pageRequire(inspected.ok===true&&inspected.target_url===this.#context.target_url&&inspected.empty_draft===true&&
      inspected.history_hash===this.#context.history_sha256,'ATTACHMENT_COMPLETION_PAGE_HISTORY_UNVERIFIED');
    this.#state='RECEIVING';this.#code='ATTACHMENT_COMPLETION_PAGE_RECEIVING';return {};
  }
  #startFlow(){
    this.#guard();pageRequire(this.#receiver.state==='DONE'&&!this.#flow,'ATTACHMENT_COMPLETION_PAGE_TRANSFER_INCOMPLETE');
    this.#flow=new AttachmentCompletionFlow({offer:this.#offer,context:this.#context,manifest:this.#manifest,
      job:Object.fromEntries(['task_id','question','parameters','parameter_version'].map(k=>[k,this.#job[k]])),
      doc:this.#doc,clock:this.#clock,monotonic:this.#mono,schedule:this.#schedule,unschedule:this.#unschedule,
      platform:this.#platform,fileConstructor:this.#File,readContext:()=>{this.#guard();return {...this.#context};},
      exchange:(action,request,signal)=>new Promise((resolve,reject)=>{
        this.#guard();pageRequire(!this.#pending,'ATTACHMENT_COMPLETION_PAGE_REQUEST_REPEATED');
        const aborted=()=>{
          if(this.#pending?.reject!==reject)return;
          this.#pending.detach();this.#pending=null;reject(pageError('ATTACHMENT_COMPLETION_PAGE_REQUEST_CANCELLED'));
        };
        this.#pending={action,request:pageCopy(request),resolve,reject,detach:()=>signal.removeEventListener('abort',aborted)};
        this.#delivered=false;signal.addEventListener('abort',aborted,{once:true});
        if(signal.aborted)aborted();
      })});
    this.#state='ACTIVE';this.#code='ATTACHMENT_COMPLETION_PAGE_RUNNING';
    this.#done=this.#flow.run(this.#receiver.takeBatch()).then(result=>{
      if(ended(this.#state))return;
      if(result.state==='RECORDED')this.#finish('RECORDED','ATTACHMENT_COMPLETION_PAGE_RECORDED');
      else this.#finish('FAILED','ATTACHMENT_COMPLETION_PAGE_UNRECORDED');
    },error=>this.#finish('FAILED',pageDiagnostic(error)));
  }
  async #execute(request){
    if(request.action==='start')return this.#start(request);
    if(request.action==='cancel'){this.#finish('CANCELLED','ATTACHMENT_COMPLETION_PAGE_CANCELLED');return {};}
    if(request.action==='status'){if(!ended(this.#state))this.#guard();return {};}
    this.#guard();
    if(request.action==='frame'){
      pageRequire(this.#state==='RECEIVING','ATTACHMENT_COMPLETION_PAGE_TRANSFER_CLOSED');
      await this.#receiver.accept(request.frame);this.#guard();
      if(request.frame.kind==='begin')this.#manifest=pageCopy(request.frame.manifest);
      if(this.#receiver.state==='DONE')this.#startFlow();
      else pageRequire(this.#receiver.state==='RECEIVING','ATTACHMENT_COMPLETION_PAGE_TRANSFER_FAILED');
      return {};
    }
    if(request.action==='take_request'){
      pageRequire(this.#state==='ACTIVE'&&!this.#delivered,'ATTACHMENT_COMPLETION_PAGE_REQUEST_ALREADY_DELIVERED');
      if(!this.#pending)return {available:false};
      this.#delivered=true;return {available:true,request:{action:this.#pending.action,request:pageCopy(this.#pending.request)}};
    }
    pageRequire(request.action==='receipt'&&this.#state==='ACTIVE'&&this.#delivered&&this.#pending,
      'ATTACHMENT_COMPLETION_PAGE_RECEIPT_UNEXPECTED');
    const pending=this.#pending;this.#pending=null;this.#delivered=false;pending.detach();pending.resolve(pageCopy(request.receipt));
    // Do not await the next exchange: model generation may exceed the short RPC
    // timeout. A separate status/take_request call observes later progress.
    return {};
  }
  async dispatch(input){
    let own=false;
    try {
      pageRequire(!this.#busy,'ATTACHMENT_COMPLETION_PAGE_CONCURRENT_REQUEST');
      const request=pageCopy(input),extra={start:['offer','job'],frame:['frame'],status:[],take_request:[],receipt:['receipt'],cancel:[]}[request?.action];
      pageRequire(extra&&pageExact(request,['v','action','channel','seq',...extra])&&request.v===1&&pageHex(request.channel,32)&&
        Number.isSafeInteger(request.seq)&&request.seq===this.#seq+1&&request.seq<=256,'ATTACHMENT_COMPLETION_PAGE_REQUEST_INVALID');
      if(this.#channel===undefined){pageRequire(request.action==='start'&&request.seq===1,'ATTACHMENT_COMPLETION_PAGE_START_REQUIRED');this.#channel=request.channel;}
      else pageRequire(request.channel===this.#channel,'ATTACHMENT_COMPLETION_PAGE_CHANNEL_CHANGED');
      this.#seq=request.seq;this.#busy=true;own=true;
      const result=await this.#wait(this.#execute(request));
      return {v:1,version:COMPLETION_PAGE_VERSION,channel:this.#channel,seq:this.#seq,
        ok:!['FAILED','CANCELLED'].includes(this.#state),...this.status(),...result};
    }catch(e){this.#finish('FAILED',pageDiagnostic(e));return {v:1,version:COMPLETION_PAGE_VERSION,
      channel:this.#channel||null,seq:this.#seq,ok:false,...this.status()};}
    finally{if(own)this.#busy=false;}
  }
}

export function installAttachmentCompletionPageReceiver(root=globalThis){
  if(Object.hasOwn(root,COMPLETION_PAGE_KEY))return {ok:false,code:'ATTACHMENT_COMPLETION_PAGE_ALREADY_INSTALLED'};
  const receiver=new AttachmentCompletionPageReceiver();
  Object.defineProperty(root,COMPLETION_PAGE_KEY,{value:Object.freeze({version:COMPLETION_PAGE_VERSION,
    dispatch:request=>receiver.dispatch(request)}),writable:false,configurable:false,enumerable:false});
  return {ok:true,version:COMPLETION_PAGE_VERSION,poe_send_enabled:false,file_selection_enabled:false};
}
