// Inactive background router. All injection targets include the original
// documentId; there is no tab-only fallback, reload, navigation or reconnect.
import {ATTACHMENT_PAGE_VERSION,ATTACHMENT_SELECTION_PAGE_VERSION,pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

export function attachmentPageCall(request) {
  const endpoint=globalThis.__feishuPoeAttachmentPageV1;
  if(!endpoint||endpoint.version!=='attachment_page_preview_v1'||typeof endpoint.dispatch!=='function')
    throw new Error('ATTACHMENT_PAGE_ENDPOINT_UNAVAILABLE');
  return endpoint.dispatch(request);
}
export function attachmentSelectionPageCall(request) {
  const endpoint=globalThis.__feishuPoeAttachmentSelectionPageV1;
  if(!endpoint||endpoint.version!=='attachment_selection_page_preview_v1'||typeof endpoint.dispatch!=='function')
    throw new Error('ATTACHMENT_PAGE_ENDPOINT_UNAVAILABLE');
  return endpoint.dispatch(request);
}
const terminal=state=>['RECORDED','FAILED','CANCELLED'].includes(state);
const STATES=['NEW','STARTING','RECEIVING','PREPARING','WAITING_INTENT','RECORDED','FAILED','CANCELLED'];
const BASE=['v','version','channel','seq','ok','state','code','buffered_bytes','prepared_files','intent_available',
  'intent_state','file_selection_enabled','poe_send_enabled','upload_verified'];
const UI={mode:'poe_attachment_ui_inspection',poe_send_enabled:false,upload_verified:false,file_bytes_verified:false,
  context_verified:false,ok:true,code:'POE_ATTACHMENT_UI_EMPTY',draft_state:'empty',visible_files:0,
  exact_metadata_match:true,send_control_enabled:false};

export class AttachmentPageRouter {
  #api;#job;#offer;#context;#channel;#seq=0;#busy=false;#installed=false;#state='NEW';#code='ATTACHMENT_ROUTE_NOT_STARTED';
  #clock;#mono;#schedule;#unschedule;#current;#onClose;#watch=null;#pending=new Set();#closing=null;
  #wall;#monotonic;#wallEnd;#monoEnd;#pageState='NEW';#cleanup='NOT_REQUESTED';#manifest;#intentTaken=false;
  #selectionPreview;#version;#call;#bundle;#step=0;#receipt=null;
  constructor({chromeAPI,job,offer,current=()=>true,onClose=()=>{},channel=crypto.randomUUID().replaceAll('-',''),
    clock=()=>Date.now(),monotonic=()=>performance.now(),schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id),selectionPreview=false}) {
    pageRequire(typeof selectionPreview==='boolean','ATTACHMENT_ROUTE_OPTIONS_INVALID');
    this.#selectionPreview=selectionPreview;this.#version=selectionPreview?ATTACHMENT_SELECTION_PAGE_VERSION:ATTACHMENT_PAGE_VERSION;
    this.#call=selectionPreview?attachmentSelectionPageCall:attachmentPageCall;
    this.#bundle=selectionPreview?'attachment-selection-bundle.js':'attachment-page-bundle.js';
    pageRequire(chromeAPI&&typeof chromeAPI.tabs?.get==='function'&&typeof chromeAPI.scripting?.executeScript==='function'&&
      [current,onClose,clock,monotonic,schedule,unschedule].every(f=>typeof f==='function')&&pageHex(channel,32),
      'ATTACHMENT_ROUTE_OPTIONS_INVALID');
    this.#api=chromeAPI;this.#job=pageCopy(job);this.#offer=pageCopy(offer);this.#channel=channel;
    this.#context=pageContext(Object.fromEntries(['tab_id','document_id','target_url','history_sha256'].map(k=>[k,this.#job[k]])));
    pageRequire(pageExact(this.#job,['task_id','question','history',...Object.keys(this.#context)])&&pageHex(this.#job.task_id,32)&&
      pageExact(this.#offer,['format','transfer_id','context_id','deadline_ms','manifest_sha256'])&&
      this.#offer.format==='attachment_bytes_v1'&&pageHex(this.#offer.transfer_id,32)&&pageHex(this.#offer.context_id,64)&&
      pageHex(this.#offer.manifest_sha256,64)&&Number.isSafeInteger(this.#offer.deadline_ms),'ATTACHMENT_ROUTE_BINDING_INVALID');
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;this.#current=current;this.#onClose=onClose;
  }
  status(){return {state:this.#state,code:this.#code,page_state:this.#pageState,cleanup:this.#cleanup,
    file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};}
  #target(){return {tabId:this.#context.tab_id,documentIds:[this.#context.document_id]};}
  #time() {
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>0&&Number.isFinite(mono)&&mono>=0,'ATTACHMENT_ROUTE_CLOCK_INVALID');
    pageRequire(wall>=this.#wall&&mono>=this.#monotonic,'ATTACHMENT_ROUTE_CLOCK_CHANGED');this.#wall=wall;this.#monotonic=mono;
    pageRequire(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_ROUTE_EXPIRED');
  }
  #check() {
    pageRequire(!terminal(this.#state)&&this.#state!=='NEW',this.#code);this.#time();
    pageRequire(this.#current()===true,'ATTACHMENT_ROUTE_OWNER_STOPPED');this.#time();
    pageRequire(!terminal(this.#state),this.#code);
  }
  #watchNext() {
    this.#watch=this.#schedule(()=>{
      this.#watch=null;
      try{this.#check();this.#watchNext();}catch(e){void this.#close(pageDiagnostic(e));}
    },250);
  }
  async #wait(operation,cleanup=false) {
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;if(!cleanup)this.#pending.add(reject);});
    const timer=this.#schedule(()=>rejectPending(pageError('ATTACHMENT_ROUTE_TIMEOUT')),5000);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#pending.delete(rejectPending);this.#unschedule(timer);}
  }
  #result(results) {
    pageRequire(Array.isArray(results)&&results.length===1,'ATTACHMENT_ROUTE_TARGET_MISMATCH');
    const result=pageCopy(results[0]);
    pageRequire(pageExact(result,['frameId','documentId','result'])&&result.frameId===0&&
      result.documentId===this.#context.document_id,'ATTACHMENT_ROUTE_TARGET_MISMATCH');return result.result;
  }
  async #tab() {
    this.#check();const tab=await this.#wait(this.#api.tabs.get(this.#context.tab_id));this.#check();
    pageRequire(tab&&tab.id===this.#context.tab_id&&tab.url===this.#context.target_url&&tab.status==='complete',
      'ATTACHMENT_ROUTE_TAB_CHANGED');
  }
  #validate(reply,seq,extra=[]) {
    pageRequire(pageExact(reply,[...BASE,...extra])&&reply.v===1&&reply.version===this.#version&&
      reply.channel===this.#channel&&reply.seq===seq&&typeof reply.ok==='boolean'&&STATES.includes(reply.state)&&
      typeof reply.code==='string'&&/^ATTACHMENT_PAGE_[A-Z_]{1,70}$/.test(reply.code)&&
      Number.isSafeInteger(reply.buffered_bytes)&&reply.buffered_bytes>=0&&reply.buffered_bytes<=262144&&
      Number.isSafeInteger(reply.prepared_files)&&reply.prepared_files>=0&&reply.prepared_files<=3&&
      typeof reply.intent_available==='boolean'&&['NOT_REQUESTED','UNKNOWN','RECORDED'].includes(reply.intent_state)&&
      reply.file_selection_enabled===false&&reply.poe_send_enabled===false&&reply.upload_verified===false,
      'ATTACHMENT_ROUTE_RESPONSE_INVALID');
    this.#pageState=reply.state;return reply;
  }
  async #rpc(action,fields={}) {
    await this.#tab();pageRequire(this.#seq<128,'ATTACHMENT_ROUTE_REQUEST_LIMIT');
    const seq=++this.#seq,request={v:1,action,channel:this.#channel,seq,...fields};
    const result=await this.#wait(this.#api.scripting.executeScript({target:this.#target(),world:'ISOLATED',
      func:this.#call,args:[request]}));
    this.#check();const reply=this.#result(result);
    const extra=action==='take_intent'&&reply.ok===true?(reply.available===true?['available','request']:['available']):[];
    this.#validate(reply,seq,extra);pageRequire(reply.ok===true,'ATTACHMENT_ROUTE_PAGE_REJECTED');
    await this.#tab();return reply;
  }
  async #cleanupPage() {
    if(!this.#installed)return;
    this.#cleanup='UNCONFIRMED';
    try {
      const seq=++this.#seq;
      const result=await this.#wait(this.#api.scripting.executeScript({target:this.#target(),world:'ISOLATED',
        func:this.#call,args:[{v:1,action:'cancel',channel:this.#channel,seq}]}),true);
      const reply=this.#validate(this.#result(result),seq);
      if(['FAILED','CANCELLED','RECORDED'].includes(reply.state)&&reply.buffered_bytes===0&&reply.prepared_files===0)
        this.#cleanup='CONFIRMED';
    } catch{/* Never inject into a replacement document just to obtain an acknowledgement. */}
  }
  #close(code,state='FAILED') {
    if(this.#closing)return this.#closing;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    for(const reject of this.#pending)reject(pageError(code));this.#pending.clear();
    // Reserve the close promise before callbacks run: disconnecting Native can
    // synchronously notify this same router and request cancellation again.
    let finish;
    this.#closing=new Promise(resolve=>{finish=resolve;});
    void (async()=>{
      if(state==='RECORDED')this.#cleanup='CONFIRMED';else await this.#cleanupPage();
      try{Promise.resolve(this.#onClose()).catch(()=>{});}catch{/* Host close is verified separately. */}
      finish(this.status());
    })();return this.#closing;
  }
  cancel(){return this.#close('ATTACHMENT_ROUTE_CANCELLED','CANCELLED');}
  async #operation(action) {
    let own=false;
    try {
      pageRequire(!this.#busy&&!terminal(this.#state),'ATTACHMENT_ROUTE_OPERATION_CLOSED');
      this.#busy=true;own=true;return await action();
    } catch(e){await this.#close(pageDiagnostic(e));throw pageError(this.#code);}
    finally{if(own)this.#busy=false;}
  }
  start() {return this.#operation(async()=>{
    pageRequire(this.#state==='NEW','ATTACHMENT_ROUTE_ALREADY_STARTED');
    this.#wall=this.#clock();this.#monotonic=this.#mono();
    this.#wallEnd=Math.min(this.#offer.deadline_ms,this.#wall+30000);
    this.#monoEnd=this.#monotonic+Math.min(30000,this.#offer.deadline_ms-this.#wall);
    this.#state='INSTALLING';this.#code='ATTACHMENT_ROUTE_INSTALLING';this.#watchNext();await this.#tab();
    // Set before awaiting: an injection error can still have installed the endpoint.
    this.#installed=true;
    const results=await this.#wait(this.#api.scripting.executeScript({target:this.#target(),world:'ISOLATED',files:[this.#bundle]}));
    this.#check();const installed=this.#result(results);
    pageRequire(pageExact(installed,['ok','version','poe_send_enabled','file_selection_enabled'])&&installed.ok===true&&
      installed.version===this.#version&&installed.poe_send_enabled===false&&installed.file_selection_enabled===false,
      'ATTACHMENT_ROUTE_INSTALL_FAILED');
    const reply=await this.#rpc('start',{offer:this.#offer,job:this.#job});
    pageRequire(reply.state==='RECEIVING','ATTACHMENT_ROUTE_PAGE_REJECTED');
    this.#state='RECEIVING';this.#code='ATTACHMENT_ROUTE_RECEIVING';return reply;
  });}
  accept(frame) {return this.#operation(async()=>{
    pageRequire(this.#state==='RECEIVING','ATTACHMENT_ROUTE_TRANSFER_CLOSED');
    const snapshot=pageCopy(frame),reply=await this.#rpc('frame',{frame:snapshot});
    if(snapshot.kind==='begin')this.#manifest=snapshot.manifest;
    if(snapshot.kind==='end'){this.#state='WAITING_INTENT';this.#code='ATTACHMENT_ROUTE_WAITING_INTENT';}
    return reply;
  });}
  pullIntent() {return this.#operation(async()=>{
    pageRequire(this.#state==='WAITING_INTENT'&&!this.#intentTaken,'ATTACHMENT_ROUTE_INTENT_CLOSED');
    const reply=await this.#rpc('take_intent');
    pageRequire(typeof reply.available==='boolean','ATTACHMENT_ROUTE_RESPONSE_INVALID');
    if(!reply.available)return null;
    const envelope=reply.request,r=this.#selectionPreview?envelope.request:envelope;
    if(this.#selectionPreview) {
      pageRequire(pageExact(envelope,['action','request'])&&envelope.action===['intent','selection_permit','selection_result'][this.#step],
        'ATTACHMENT_ROUTE_SELECTION_ORDER_INVALID');
      if(this.#step>0) {
        const common=['format','intent_id','context_id','manifest_sha256','deadline_ms',...Object.keys(this.#context)];
        pageRequire(pageExact(r,[...common,...(this.#step===1?['request_id']:['selection_id','result'])])&&
          r.format===(this.#step===1?'attachment_file_selection_request_v1':'attachment_file_selection_result_v1')&&
          r.intent_id===this.#receipt.intent_id&&r.context_id===this.#offer.context_id&&
          r.manifest_sha256===this.#offer.manifest_sha256&&r.deadline_ms===this.#offer.deadline_ms&&
          Object.keys(this.#context).every(k=>r[k]===this.#context[k])&&
          (this.#step===1?pageHex(r.request_id,32):r.selection_id===this.#receipt.selection_id),
          'ATTACHMENT_ROUTE_SELECTION_BINDING_INVALID');
        this.#intentTaken=true;return pageCopy(envelope);
      }
    }
    const expected={format:'attachment_upload_intent_request_v1',request_id:r?.request_id,
      transfer_id:this.#offer.transfer_id,context_id:this.#offer.context_id,manifest_sha256:this.#offer.manifest_sha256,
      prepared_state:'FILES_READY',prepared_files:this.#manifest?.files.length,prepared_bytes:this.#manifest?.total_bytes,...this.#context,ui:UI};
    pageRequire(pageHex(r?.request_id,32)&&pageExact(r,Object.keys(expected))&&
      Object.keys(expected).every(k=>k==='ui'?pageExact(r.ui,Object.keys(UI))&&Object.keys(UI).every(n=>r.ui[n]===UI[n]):r[k]===expected[k]),
      'ATTACHMENT_ROUTE_INTENT_INVALID');
    this.#intentTaken=true;return pageCopy(this.#selectionPreview?envelope:r);
  });}
  receipt(value) {return this.#operation(async()=>{
    pageRequire(this.#intentTaken&&this.#state==='WAITING_INTENT','ATTACHMENT_ROUTE_RECEIPT_UNEXPECTED');
    const reply=await this.#rpc('receipt',{receipt:pageCopy(value)});
    if(this.#selectionPreview&&this.#step<2) {
      pageRequire(reply.state==='WAITING_INTENT'&&reply.intent_state==='RECORDED', 'ATTACHMENT_ROUTE_RECEIPT_FAILED');
      this.#receipt=pageCopy(value);this.#step++;this.#intentTaken=false;return this.status();
    }
    pageRequire(reply.state==='RECORDED'&&reply.intent_state==='RECORDED'&&reply.prepared_files===0&&reply.buffered_bytes===0,
      'ATTACHMENT_ROUTE_RECEIPT_FAILED');
    await this.#close('ATTACHMENT_ROUTE_RECORDED','RECORDED');return this.status();
  });}
}
