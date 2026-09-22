// Inactive one-shot coordinator. Its caller supplies the owned, already-bound
// intent channel after byte transfer, never a page-controlled messaging channel.
// The current receipt only acknowledges a journal entry. No File handoff, file
// chooser, DOM mutation, reconnect, upload or send operation exists here.
import {PreparedAttachmentFiles} from './attachment-files.mjs';

const CONTEXT=['tab_id','document_id','target_url','history_sha256'];
const OFFER=['format','transfer_id','context_id','deadline_ms','manifest_sha256'];
const RECEIPT=['ok','code','intent_id','context_id','manifest_sha256','deadline_ms',
  'file_selection_enabled','poe_send_enabled','upload_verified'];
const EMPTY_UI={mode:'poe_attachment_ui_inspection',poe_send_enabled:false,upload_verified:false,
  file_bytes_verified:false,context_verified:false,ok:true,code:'POE_ATTACHMENT_UI_EMPTY',
  draft_state:'empty',visible_files:0,exact_metadata_match:true,send_control_enabled:false};
const terminal=state=>['RECORDED','FAILED','CANCELLED'].includes(state);
const integer=(v,min,max=Number.MAX_SAFE_INTEGER)=>Number.isSafeInteger(v)&&v>=min&&v<=max;
const hex=(v,n)=>typeof v==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(v);
const errors=new WeakSet();
const error=code=>{const e=Object.assign(new Error(code),{code});errors.add(e);return e;};
const require=(ok,code)=>{if(!ok)throw error(code);};
const diagnostic=e=>errors.has(e)?e.code:'ATTACHMENT_INTENT_CLIENT_FAILED';

// These contracts contain scalar fields only. Snapshot descriptors rather than
// running getters or retaining caller aliases, including synthetic transports.
function record(value,keys,code) {
  require(value!==null&&typeof value==='object'&&Object.getPrototypeOf(value)===Object.prototype,code);
  const d=Object.getOwnPropertyDescriptors(value);
  require(Reflect.ownKeys(d).length===keys.length&&keys.every(k=>Object.hasOwn(d,k)&&
    d[k].enumerable&&Object.hasOwn(d[k],'value')),code);
  const result=Object.fromEntries(keys.map(k=>[k,d[k].value]));
  require(Object.values(result).every(v=>typeof v==='boolean'||typeof v==='number'||
    (typeof v==='string'&&v.length<=512)),code);
  return result;
}
function contextCopy(value) {
  const code='ATTACHMENT_INTENT_CONTEXT_INVALID',o=record(value,CONTEXT,code);
  require(integer(o.tab_id,1,2147483647)&&typeof o.document_id==='string'&&
    /^[a-zA-Z0-9-]{1,80}$/.test(o.document_id)&&typeof o.target_url==='string'&&
    (o.target_url==='https://poe.com/GPT-5.4-Nano'||/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(o.target_url))&&
    hex(o.history_sha256,64),code);
  return o;
}

export class AttachmentIntentClient {
  #port;#offer;#context;#readContext;#inspect;#id;#clock;#mono;#schedule;#unschedule;#interval;#timeout;
  #prepared;#state='NEW';#code='ATTACHMENT_INTENT_NOT_STARTED';#intent='NOT_REQUESTED';
  #lastWall;#lastMono;#wallEnd;#monoEnd;#watch=null;#pending=null;#message;#disconnected;
  #abort=new AbortController();
  constructor({port,offer,context,readContext,inspectEmpty,requestId=()=>crypto.randomUUID().replaceAll('-',''),
    fileConstructor=globalThis.File,clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id),pollInterval=250,operationTimeout=5000}) {
    require(port&&typeof port.postMessage==='function'&&typeof port.disconnect==='function'&&
      ['onMessage','onDisconnect'].every(k=>typeof port[k]?.addListener==='function'&&typeof port[k]?.removeListener==='function'),
      'ATTACHMENT_INTENT_PORT_INVALID');
    require([readContext,inspectEmpty,requestId,clock,monotonic,schedule,unschedule].every(f=>typeof f==='function')&&
      integer(pollInterval,20,1000)&&integer(operationTimeout,50,30000),'ATTACHMENT_INTENT_OPTIONS_INVALID');
    const copy=record(offer,OFFER,'ATTACHMENT_INTENT_OFFER_INVALID');
    require(copy.format==='attachment_bytes_v1'&&hex(copy.transfer_id,32)&&hex(copy.context_id,64)&&
      hex(copy.manifest_sha256,64)&&integer(copy.deadline_ms,1),'ATTACHMENT_INTENT_OFFER_INVALID');
    this.#offer=copy;this.#context=contextCopy(context);this.#port=port;this.#readContext=readContext;
    this.#inspect=inspectEmpty;this.#id=requestId;this.#clock=clock;this.#mono=monotonic;
    this.#schedule=schedule;this.#unschedule=unschedule;this.#interval=pollInterval;this.#timeout=operationTimeout;
    this.#prepared=new PreparedAttachmentFiles({offer:copy,fileConstructor,check:()=>{this.#check();return true;}});
    this.#message=value=>this.#receive(value);
    this.#disconnected=()=>this.#stop('ATTACHMENT_INTENT_DISCONNECTED');
  }
  status() {
    const files=this.#prepared.status();
    return {ok:this.#state==='RECORDED',state:this.#state,code:this.#code,mode:'attachment_intent_preview',
      intent_state:this.#intent,file_selection_enabled:false,poe_send_enabled:false,upload_verified:false,
      prepared_files:files.prepared_files,buffered_bytes:files.buffered_bytes};
  }
  #stop(code,state='FAILED') {
    if(terminal(this.#state))return;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    this.#abort.abort();this.#prepared.cancel();
    const pending=this.#pending;this.#pending=null;
    if(pending){this.#unschedule(pending.timer);pending.reject(error(code));}
    const port=this.#port;this.#port=null;
    if(port) {
      try{port.onMessage.removeListener(this.#message);}catch{/* Already closed. */}
      try{port.onDisconnect.removeListener(this.#disconnected);}catch{/* Already closed. */}
      try{port.disconnect();}catch{/* Closing locally is not proof of Host cleanup. */}
    }
  }
  cancel(){this.#stop('ATTACHMENT_INTENT_CANCELLED','CANCELLED');return this.status();}
  #time() {
    const wall=this.#clock(),mono=this.#mono();
    require(integer(wall,1)&&Number.isFinite(mono)&&mono>=0,'ATTACHMENT_INTENT_CLOCK_INVALID');
    require(wall>=this.#lastWall&&mono>=this.#lastMono,'ATTACHMENT_INTENT_CLOCK_CHANGED');
    this.#lastWall=wall;this.#lastMono=mono;
    require(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_INTENT_EXPIRED');
  }
  #check() {
    require(this.#port&&!terminal(this.#state)&&this.#state!=='NEW',this.#code);
    this.#time();
    let current;
    try{current=contextCopy(this.#readContext());}catch{throw error('ATTACHMENT_INTENT_CONTEXT_UNAVAILABLE');}
    require(CONTEXT.every(k=>current[k]===this.#context[k]),'ATTACHMENT_INTENT_DOCUMENT_CHANGED');
    // A trusted observer may deliver a queued disconnect while being called.
    require(this.#port&&!terminal(this.#state),this.#code);
    // Its observation can also take time; fence the action after it returns.
    this.#time();
  }
  #watchNext() {
    this.#watch=this.#schedule(()=>{
      this.#watch=null;
      try{this.#check();this.#watchNext();}catch(e){this.#stop(diagnostic(e));}
    },this.#interval);
  }
  #await(kind,begin) {
    return new Promise((resolve,reject)=>{
      try {
        this.#check();require(!this.#pending,'ATTACHMENT_INTENT_OPERATION_ACTIVE');
        const pending={kind,resolve,reject,timer:this.#schedule(()=>this.#stop('ATTACHMENT_INTENT_TIMEOUT'),this.#timeout)};
        this.#pending=pending;
        const complete=value=>{
          if(this.#pending!==pending)return;
          this.#unschedule(pending.timer);this.#pending=null;resolve(value);
        };
        const fail=()=>{if(this.#pending===pending)this.#stop('ATTACHMENT_INTENT_OPERATION_FAILED');};
        begin(complete,fail);
      } catch(e){this.#stop(diagnostic(e));reject(error(this.#code));}
    });
  }
  async #inspectEmpty() {
    const observed=await this.#await('inspection',(complete,fail)=>{
      // Adapter receives only readonly arguments and an abort signal, no Files.
      Promise.resolve(this.#inspect(Object.freeze({target_url:this.#context.target_url,manifest:null}),this.#abort.signal))
        .then(value=>{
          try{complete(record(value,Object.keys(EMPTY_UI),'ATTACHMENT_INTENT_UI_INVALID'));}
          catch{fail();}
        },fail);
    });
    this.#check();
    require(Object.keys(EMPTY_UI).every(k=>observed[k]===EMPTY_UI[k]),'ATTACHMENT_INTENT_UI_NOT_EMPTY');
    return observed;
  }
  #receive(input) {
    if(!this.#port)return;
    try {
      this.#check();
      require(this.#state==='AWAITING_RECEIPT'&&this.#pending?.kind==='receipt','ATTACHMENT_INTENT_UNEXPECTED_RECEIPT');
      const r=record(input,RECEIPT,'ATTACHMENT_INTENT_RECEIPT_INVALID');
      require(r.ok===true&&r.code==='ATTACHMENT_UPLOAD_INTENT_RECORDED'&&hex(r.intent_id,32)&&
        r.context_id===this.#offer.context_id&&r.manifest_sha256===this.#offer.manifest_sha256&&
        r.deadline_ms===this.#offer.deadline_ms&&r.file_selection_enabled===false&&
        r.poe_send_enabled===false&&r.upload_verified===false,'ATTACHMENT_INTENT_RECEIPT_INVALID');
      const pending=this.#pending;this.#pending=null;this.#unschedule(pending.timer);
      this.#intent='RECORDED';pending.resolve();
    } catch(e){this.#stop(diagnostic(e));}
  }
  async run(batch) {
    try {
      require(this.#state==='NEW','ATTACHMENT_INTENT_ALREADY_STARTED');
      this.#state='PREPARING_FILES';this.#code='ATTACHMENT_INTENT_PREPARING_FILES';
      this.#lastWall=this.#clock();this.#lastMono=this.#mono();
      this.#wallEnd=Math.min(this.#offer.deadline_ms,this.#lastWall+30000);
      this.#monoEnd=this.#lastMono+Math.min(30000,this.#offer.deadline_ms-this.#lastWall);
      this.#port.onMessage.addListener(this.#message);this.#port.onDisconnect.addListener(this.#disconnected);
      // prepare() takes ownership of recognized source buffers synchronously,
      // even if the first lifetime check rejects an expired/changed context.
      const preparation=this.#prepared.prepare(batch);
      // Attach a rejection handler before a synchronous supervisor can fail.
      const prepared=preparation.then(()=>({ok:true}),()=>({ok:false}));
      this.#watchNext();
      const outcome=await this.#await('preparation',complete=>{prepared.then(complete);});
      this.#check();require(outcome.ok,'ATTACHMENT_INTENT_FILES_FAILED');
      const manifest=this.#prepared.manifest();
      this.#state='INSPECTING';this.#code='ATTACHMENT_INTENT_INSPECTING';
      const ui=await this.#inspectEmpty();this.#check();
      const id=this.#id();require(hex(id,32),'ATTACHMENT_INTENT_REQUEST_ID_INVALID');
      const request={format:'attachment_upload_intent_request_v1',request_id:id,
        transfer_id:this.#offer.transfer_id,context_id:this.#offer.context_id,manifest_sha256:this.#offer.manifest_sha256,
        prepared_state:'FILES_READY',prepared_files:manifest.files.length,prepared_bytes:manifest.total_bytes,
        ...this.#context,ui:Object.freeze(ui)};
      this.#check();
      this.#state='AWAITING_RECEIPT';this.#code='ATTACHMENT_INTENT_WAITING_RECEIPT';
      await this.#await('receipt',()=>{
        // An exception from postMessage does not prove that Host did not commit.
        this.#intent='UNKNOWN';this.#port.postMessage(Object.freeze(request));
      });
      this.#check();this.#state='RECHECKING';this.#code='ATTACHMENT_INTENT_RECHECKING';
      await this.#inspectEmpty();this.#check();
      // This receipt is deliberately terminal. A future action-capable protocol
      // needs a separate, explicit integration; true flags here are rejected.
      this.#stop('ATTACHMENT_INTENT_RECORDED_SELECTION_DISABLED','RECORDED');return this.status();
    } catch(e) {
      this.#stop(diagnostic(e));
      throw error(terminal(this.#state)&&this.#state!=='RECORDED'?this.#code:diagnostic(e));
    }
  }
}
