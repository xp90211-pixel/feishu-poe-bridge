// Inactive v9 background router. Every page operation after the first inspection
// targets the original documentId. It never reloads, navigates or retries a task.
import {pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';
import {attachmentFormatValid} from './attachment-transfer.mjs';
import {browserFailureObservation,browserFailureCode} from './attachment-failure-contract.mjs';

export function attachmentCompletionPageCall(request){
  const endpoint=globalThis.__feishuPoeAttachmentCompletionPageV1;
  if(!endpoint||endpoint.version!=='attachment_completion_page_preview_v1'||typeof endpoint.dispatch!=='function')
    throw new Error('ATTACHMENT_COMPLETION_ENDPOINT_UNAVAILABLE');
  return endpoint.dispatch(request);
}
const VERSION='attachment_completion_page_preview_v1';
const ENTRY='https://poe.com/GPT-5.4-Nano',CHAT=/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/;
const ACTIONS=['intent','selection_permit','selection_result','question_submit','answer_complete'];
const BASE=['v','version','channel','seq','ok','state','code','phase','native_requests','request_available',
  'buffered_bytes','prepared_files','submit_attempted','completion_intent','poe_send_enabled','file_selection_enabled','upload_verified'];
const terminal=state=>['RECORDED','FAILED','CANCELLED'].includes(state);

export class AttachmentCompletionPageRouter {
  #api;#job;#offer;#context;#channel;#seq=0;#state='NEW';#code='ATTACHMENT_COMPLETION_ROUTE_NOT_STARTED';
  #clock;#mono;#schedule;#unschedule;#current;#onClose;#wall;#monotonic;#wallEnd;#monoEnd;
  #pending=new Set();#watch=null;#closing=null;#busy=false;#installed=false;#cleanup='NOT_REQUESTED';
  #step=0;#taken=false;#receipts=[];#manifest;#submitPermit=false;#chat=null;#pageState='NEW';
  #failure=null;#onFailure;
  constructor({chromeAPI,job,offer,current=()=>true,onClose=()=>{},onFailure=()=>{},channel=crypto.randomUUID().replaceAll('-',''),
    clock=()=>Date.now(),monotonic=()=>performance.now(),schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id)}){
    pageRequire(typeof chromeAPI?.tabs?.get==='function'&&typeof chromeAPI?.scripting?.executeScript==='function'&&
      [current,onClose,onFailure,clock,monotonic,schedule,unschedule].every(f=>typeof f==='function')&&pageHex(channel,32),
      'ATTACHMENT_COMPLETION_ROUTE_OPTIONS_INVALID');
    this.#api=chromeAPI;this.#job=pageCopy(job);this.#offer=pageCopy(offer);this.#channel=channel;
    this.#context=pageContext(Object.fromEntries(['tab_id','document_id','target_url','history_sha256'].map(k=>[k,this.#job[k]])));
    pageRequire(pageExact(this.#job,['task_id','question','history','parameters','parameter_version',...Object.keys(this.#context)])&&
      pageHex(this.#job.task_id,32)&&this.#context.target_url===ENTRY&&Array.isArray(this.#job.history)&&this.#job.history.length===0&&
      pageExact(this.#offer,['format','transfer_id','context_id','deadline_ms','manifest_sha256'])&&attachmentFormatValid(this.#offer.format)&&
      pageHex(this.#offer.transfer_id,32)&&pageHex(this.#offer.context_id,64)&&pageHex(this.#offer.manifest_sha256,64)&&
      Number.isSafeInteger(this.#offer.deadline_ms),'ATTACHMENT_COMPLETION_ROUTE_BINDING_INVALID');
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;this.#current=current;this.#onClose=onClose;
    this.#onFailure=onFailure;
  }
  failure(){return this.#failure? pageCopy(this.#failure):null;}
  status(){return {state:this.#state,code:this.#code,page_state:this.#pageState,cleanup:this.#cleanup,
    poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};}
  #target(){return {tabId:this.#context.tab_id,documentIds:[this.#context.document_id]};}
  #check(){
    pageRequire(!terminal(this.#state)&&this.#state!=='NEW',this.#code);
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>=this.#wall&&Number.isFinite(mono)&&mono>=this.#monotonic,
      'ATTACHMENT_COMPLETION_ROUTE_CLOCK_CHANGED');this.#wall=wall;this.#monotonic=mono;
    pageRequire(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_COMPLETION_ROUTE_EXPIRED');
    pageRequire(this.#current()===true&&!terminal(this.#state),'ATTACHMENT_COMPLETION_ROUTE_OWNER_STOPPED');
  }
  #watchNext(){this.#watch=this.#schedule(()=>{this.#watch=null;
    try{this.#check();this.#watchNext();}catch(e){void this.#close(pageDiagnostic(e));}},200);}
  async #wait(operation,cleanup=false){
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;if(!cleanup)this.#pending.add(reject);});
    const timer=this.#schedule(()=>rejectPending(pageError('ATTACHMENT_COMPLETION_ROUTE_TIMEOUT')),5000);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#pending.delete(rejectPending);this.#unschedule(timer);}
  }
  async #pause(){
    let timer;
    try{await this.#wait(new Promise(resolve=>{timer=this.#schedule(resolve,100);}));}
    finally{this.#unschedule(timer);}
  }
  #result(results){
    pageRequire(Array.isArray(results)&&results.length===1,'ATTACHMENT_COMPLETION_ROUTE_TARGET_MISMATCH');
    const result=pageCopy(results[0]);
    pageRequire(pageExact(result,['frameId','documentId','result'])&&result.frameId===0&&result.documentId===this.#context.document_id,
      'ATTACHMENT_COMPLETION_ROUTE_TARGET_MISMATCH');return result.result;
  }
  async #tab(){
    this.#check();const tab=await this.#wait(this.#api.tabs.get(this.#context.tab_id));this.#check();
    pageRequire(tab?.id===this.#context.tab_id&&tab.status==='complete','ATTACHMENT_COMPLETION_ROUTE_TAB_CHANGED');
    if(!this.#submitPermit)pageRequire(tab.url===ENTRY,'ATTACHMENT_COMPLETION_ROUTE_TAB_CHANGED');
    else {
      pageRequire(tab.url===ENTRY&&this.#chat===null||CHAT.test(tab.url),'ATTACHMENT_COMPLETION_ROUTE_TAB_CHANGED');
      if(CHAT.test(tab.url)){pageRequire(this.#chat===null||this.#chat===tab.url,'ATTACHMENT_COMPLETION_ROUTE_TAB_CHANGED');this.#chat=tab.url;}
    }
  }
  #validate(reply,seq,extra=[]){
    pageRequire(pageExact(reply,[...BASE,...extra])&&reply.v===1&&reply.version===VERSION&&reply.channel===this.#channel&&
      reply.seq===seq&&typeof reply.ok==='boolean'&&['NEW','STARTING','RECEIVING','ACTIVE','RECORDED','FAILED','CANCELLED'].includes(reply.state)&&
      typeof reply.code==='string'&&/^(?:ATTACHMENT|POE)_[A-Z0-9_]{1,90}$/.test(reply.code)&&
      ['NOT_STARTED','SELECTING','PREPARING','SUBMITTING','CLICK_ATTEMPTED','OBSERVING'].includes(reply.phase)&&
      Number.isSafeInteger(reply.native_requests)&&reply.native_requests>=0&&reply.native_requests<=5&&
      typeof reply.request_available==='boolean'&&typeof reply.submit_attempted==='boolean'&&
      ['NOT_REQUESTED','UNKNOWN','RECORDED'].includes(reply.completion_intent)&&
      Number.isSafeInteger(reply.buffered_bytes)&&reply.buffered_bytes>=0&&reply.buffered_bytes<=262144&&
      Number.isSafeInteger(reply.prepared_files)&&reply.prepared_files>=0&&reply.prepared_files<=3&&
      reply.poe_send_enabled===false&&reply.file_selection_enabled===false&&reply.upload_verified===false,
      'ATTACHMENT_COMPLETION_ROUTE_RESPONSE_INVALID');
    this.#pageState=reply.state;return reply;
  }
  async #rpc(action,fields={}){
    await this.#tab();pageRequire(this.#seq<256,'ATTACHMENT_COMPLETION_ROUTE_REQUEST_LIMIT');
    const seq=++this.#seq;
    const result=await this.#wait(this.#api.scripting.executeScript({target:this.#target(),world:'ISOLATED',
      func:attachmentCompletionPageCall,args:[{v:1,action,channel:this.#channel,seq,...fields}]}));
    this.#check();const reply=this.#result(result);
    const extra=action==='take_request'&&reply.ok===true?(reply.available===true?['available','request']:['available']):[];
    this.#validate(reply,seq,extra);
    if(reply.ok===false){
      // Capture once, before cancel/status can replace the observed phase.
      this.#failure??=browserFailureObservation(reply);
      throw pageError(this.#failure?.code||browserFailureCode(reply)||'ATTACHMENT_PAGE_FAILED');
    }
    await this.#tab();return reply;
  }
  async #cleanupPage(){
    if(!this.#installed)return;this.#cleanup='UNCONFIRMED';
    try {
      const seq=++this.#seq,result=await this.#wait(this.#api.scripting.executeScript({target:this.#target(),world:'ISOLATED',
        func:attachmentCompletionPageCall,args:[{v:1,action:'cancel',channel:this.#channel,seq}]}),true);
      const reply=this.#validate(this.#result(result),seq);
      if(terminal(reply.state)&&reply.buffered_bytes===0&&reply.prepared_files===0)this.#cleanup='CONFIRMED';
    }catch{/* No tab-only or replacement-document fallback. */}
  }
  #close(code,state='FAILED'){
    if(this.#closing)return this.#closing;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    for(const reject of this.#pending)reject(pageError(code));this.#pending.clear();
    let finish;this.#closing=new Promise(resolve=>{finish=resolve;});
    void(async()=>{
      if(state==='FAILED'&&this.#failure){try{await this.#onFailure(this.failure());}catch{}}
      if(state==='RECORDED')this.#cleanup='CONFIRMED';else await this.#cleanupPage();
      try{Promise.resolve(this.#onClose()).catch(()=>{});}catch{}finish(this.status());})();return this.#closing;
  }
  cancel(){return this.#close('ATTACHMENT_COMPLETION_ROUTE_CANCELLED','CANCELLED');}
  async #operation(action){
    let own=false;
    try{pageRequire(!this.#busy&&!terminal(this.#state),'ATTACHMENT_COMPLETION_ROUTE_OPERATION_CLOSED');
      this.#busy=true;own=true;return await action();}
    catch(e){await this.#close(pageDiagnostic(e));throw pageError(this.#code);}
    finally{if(own)this.#busy=false;}
  }
  start(){return this.#operation(async()=>{
    pageRequire(this.#state==='NEW','ATTACHMENT_COMPLETION_ROUTE_ALREADY_STARTED');
    this.#wall=this.#clock();this.#monotonic=this.#mono();this.#wallEnd=Math.min(this.#offer.deadline_ms,this.#wall+30000);
    this.#monoEnd=this.#monotonic+Math.min(30000,this.#offer.deadline_ms-this.#wall);
    this.#state='INSTALLING';this.#code='ATTACHMENT_COMPLETION_ROUTE_INSTALLING';this.#watchNext();await this.#tab();
    this.#installed=true;
    const installed=this.#result(await this.#wait(this.#api.scripting.executeScript({target:this.#target(),world:'ISOLATED',
      files:['attachment-completion-bundle.js']})));this.#check();
    pageRequire(pageExact(installed,['ok','version','poe_send_enabled','file_selection_enabled'])&&installed.ok===true&&
      installed.version===VERSION&&installed.poe_send_enabled===false&&installed.file_selection_enabled===false,
      'ATTACHMENT_COMPLETION_ROUTE_INSTALL_FAILED');
    const reply=await this.#rpc('start',{job:this.#job,offer:this.#offer});
    pageRequire(reply.state==='RECEIVING','ATTACHMENT_COMPLETION_ROUTE_START_FAILED');
    this.#state='RECEIVING';this.#code='ATTACHMENT_COMPLETION_ROUTE_RECEIVING';return reply;
  });}
  accept(frame){return this.#operation(async()=>{
    pageRequire(this.#state==='RECEIVING','ATTACHMENT_COMPLETION_ROUTE_TRANSFER_CLOSED');
    const snapshot=pageCopy(frame),reply=await this.#rpc('frame',{frame:snapshot});
    if(snapshot.kind==='begin')this.#manifest=snapshot.manifest;
    if(snapshot.kind==='end'){this.#state='WAITING';this.#code='ATTACHMENT_COMPLETION_ROUTE_WAITING';}
    return reply;
  });}
  pullIntent(){return this.#operation(async()=>{
    pageRequire(this.#state==='WAITING'&&!this.#taken&&this.#step<5,'ATTACHMENT_COMPLETION_ROUTE_REQUEST_CLOSED');
    const reply=await this.#rpc('take_request');pageRequire(typeof reply.available==='boolean','ATTACHMENT_COMPLETION_ROUTE_RESPONSE_INVALID');
    if(!reply.available)return null;
    const envelope=reply.request,r=envelope?.request;
    pageRequire(pageExact(envelope,['action','request'])&&envelope.action===ACTIONS[this.#step]&&r&&
      r.context_id===this.#offer.context_id&&r.manifest_sha256===this.#offer.manifest_sha256&&
      Object.keys(this.#context).every(k=>r[k]===this.#context[k]),'ATTACHMENT_COMPLETION_ROUTE_REQUEST_BINDING_INVALID');
    if(this.#step===0)pageRequire(r.format==='attachment_upload_intent_request_v1'&&r.transfer_id===this.#offer.transfer_id&&
      r.prepared_files===this.#manifest.files.length&&r.prepared_bytes===this.#manifest.total_bytes,'ATTACHMENT_COMPLETION_ROUTE_INTENT_INVALID');
    else {
      pageRequire(r.deadline_ms===this.#offer.deadline_ms&&r.intent_id===this.#receipts[0].intent_id,
        'ATTACHMENT_COMPLETION_ROUTE_REQUEST_BINDING_INVALID');
      if(this.#step>=2)pageRequire(r.selection_id===this.#receipts[1].selection_id,'ATTACHMENT_COMPLETION_ROUTE_REQUEST_BINDING_INVALID');
      if(this.#step===4)pageRequire(r.submit_id===this.#receipts[3].submit_id&&r.question_sha256===this.#receipts[3].question_sha256&&
        r.preparation_sha256===this.#receipts[3].preparation_sha256&&r.ui?.chat_url===this.#chat,
        'ATTACHMENT_COMPLETION_ROUTE_ANSWER_BINDING_INVALID');
    }
    this.#taken=true;return pageCopy(envelope);
  });}
  receipt(value){return this.#operation(async()=>{
    pageRequire(this.#state==='WAITING'&&this.#taken,'ATTACHMENT_COMPLETION_ROUTE_RECEIPT_UNEXPECTED');
    const receipt=pageCopy(value);
    if(this.#step===3){
      pageRequire(receipt.format==='attachment_question_submit_permit_v2'&&receipt.max_clicks===1&&receipt.poe_send_enabled===true&&
        receipt.selection_id===this.#receipts[1].selection_id,'ATTACHMENT_COMPLETION_ROUTE_SUBMIT_PERMIT_INVALID');
      this.#submitPermit=true;
    }
    this.#receipts.push(receipt);await this.#rpc('receipt',{receipt});this.#taken=false;this.#step++;
    if(this.#step===5){
      let reply;
      for(let attempt=0;attempt<25;attempt++){
        reply=await this.#rpc('status');if(reply.state==='RECORDED')break;
        await this.#pause();
      }
      pageRequire(reply.state==='RECORDED'&&reply.completion_intent==='RECORDED'&&reply.submit_attempted===true&&
        reply.prepared_files===0&&reply.buffered_bytes===0,'ATTACHMENT_COMPLETION_ROUTE_RECORD_UNCONFIRMED');
      await this.#close('ATTACHMENT_COMPLETION_ROUTE_RECORDED','RECORDED');
    }
    return this.status();
  });}
}
