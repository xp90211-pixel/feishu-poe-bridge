// Inactive preview: the caller supplies an already-owned test port and trusted
// synchronous document observation. This module never opens Chrome or uploads.
import {AttachmentReceiver} from './attachment-transfer.mjs';
import {PreparedAttachmentFiles} from './attachment-files.mjs';

const MODE='attachment_repository_preview', FORMAT='attachment_bytes_v1';
const BASE=['v','ok','mode','poe_send_enabled','nonce','seq'];
const CONTEXT=['tab_id','document_id','target_url','history_sha256'];
const hex=(s,n)=>typeof s==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(s);
const uuid=s=>typeof s==='string'&&/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(s);
const integer=(v,min,max)=>Number.isSafeInteger(v)&&v>=min&&v<=max;
const exact=(o,keys)=>o!==null&&typeof o==='object'&&!Array.isArray(o)&&
  Object.getPrototypeOf(o)===Object.prototype&&Object.keys(o).length===keys.length&&keys.every(k=>Object.hasOwn(o,k));
const localErrors=new WeakSet();
const error=code=>{const e=Object.assign(new Error(code),{code});localErrors.add(e);return e;};
const require=(ok,code)=>{if(!ok)throw error(code);};

// Native messages are parsed JSON objects. Also reject getters, non-JSON values,
// excessive depth/size and mutable caller aliases in synthetic transports.
function messageCopy(value) {
  let size=0;
  const add=n=>{size+=n;require(size<=32768,'ATTACHMENT_CLIENT_FRAME_TOO_LARGE');};
  const string=s=>{
    require(!/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(s),
      'ATTACHMENT_CLIENT_JSON_INVALID');
    require(s.length<=32768,'ATTACHMENT_CLIENT_FRAME_TOO_LARGE');
    add(new TextEncoder().encode(JSON.stringify(s)).length);return s;
  };
  const copy=(v,depth)=>{
    require(depth<=8,'ATTACHMENT_CLIENT_JSON_INVALID');
    if(typeof v==='string')return string(v);
    if(v===null||typeof v==='boolean'||(typeof v==='number'&&Number.isFinite(v))){add(JSON.stringify(v).length);return v;}
    require(v!==null&&typeof v==='object'&&Object.getOwnPropertySymbols(v).length===0,
      'ATTACHMENT_CLIENT_JSON_INVALID');
    const array=Array.isArray(v);
    require(Object.getPrototypeOf(v)===(array?Array.prototype:Object.prototype),'ATTACHMENT_CLIENT_JSON_INVALID');
    const descriptors=Object.getOwnPropertyDescriptors(v),keys=Object.keys(descriptors).filter(k=>!(array&&k==='length'));
    require(keys.length<=(array?128:32),'ATTACHMENT_CLIENT_JSON_INVALID');
    if(array)require(v.length===keys.length&&keys.every((k,i)=>k===String(i)),'ATTACHMENT_CLIENT_JSON_INVALID');
    add(2+Math.max(0,keys.length-1));
    const entries=keys.map(k=>{
      const d=descriptors[k];require(d.enumerable&&Object.hasOwn(d,'value'),'ATTACHMENT_CLIENT_JSON_INVALID');
      if(!array){string(k);add(1);}
      return [k,copy(d.value,depth+1)];
    });
    return array?entries.map(e=>e[1]):Object.fromEntries(entries);
  };
  return copy(value,0);
}

function validContext(o) {
  return exact(o,CONTEXT)&&integer(o.tab_id,1,2147483647)&&typeof o.document_id==='string'&&
    /^[a-zA-Z0-9-]{1,80}$/.test(o.document_id)&&typeof o.target_url==='string'&&
    (o.target_url==='https://poe.com/GPT-5.4-Nano'||/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(o.target_url))&&
    hex(o.history_sha256,64);
}

export class AttachmentPreviewClient {
  #port;#context;#nonce;#clock;#mono;#schedule;#unschedule;#timeout;#interval;
  #state='NEW';#code='NOT_STARTED';#job;#session;#run;#offer;#receiver;
  #sequence=0;#nonces=new Set();#pending=null;#watch=null;#onMessage;#onDisconnect;
  #lastWall;#lastMono;#wallEnd;#monoEnd;
  #preparation;#File;
  constructor({port,readContext,nonce=()=>crypto.randomUUID(),clock=()=>Date.now(),
    monotonic=()=>performance.now(),schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id),
    requestTimeout=5000,pollInterval=250,fileConstructor=globalThis.File}) {
    require(port&&typeof port.postMessage==='function'&&typeof port.disconnect==='function'&&
      ['onMessage','onDisconnect'].every(k=>typeof port[k]?.addListener==='function'&&typeof port[k]?.removeListener==='function'),
      'ATTACHMENT_CLIENT_PORT_INVALID');
    require([readContext,nonce,clock,monotonic,schedule,unschedule].every(f=>typeof f==='function')&&
      integer(requestTimeout,50,30000)&&integer(pollInterval,20,1000),'ATTACHMENT_CLIENT_OPTIONS_INVALID');
    this.#port=port;this.#context=readContext;this.#nonce=nonce;this.#clock=clock;this.#mono=monotonic;
    this.#schedule=schedule;this.#unschedule=unschedule;this.#timeout=requestTimeout;this.#interval=pollInterval;
    this.#File=fileConstructor;
    this.#onMessage=message=>this.#receive(message);
    this.#onDisconnect=()=>this.#stop('ATTACHMENT_CLIENT_DISCONNECTED');
  }
  status(){return {ok:['READY','FILES_READY'].includes(this.#state),state:this.#state,code:this.#code,mode:MODE,
    poe_send_enabled:false,buffered_bytes:(this.#receiver?.bufferedBytes||0)+(this.#preparation?.status().buffered_bytes||0)};}
  #stop(code,state='FAILED') {
    if(['FAILED','CANCELLED'].includes(this.#state))return;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    this.#receiver?.cancel();
    this.#preparation?.cancel();
    const pending=this.#pending;this.#pending=null;
    if(pending){this.#unschedule(pending.timer);pending.reject(error(code));}
    const port=this.#port;this.#port=null;
    if(port) {
      try{port.onMessage.removeListener(this.#onMessage);}catch{/* Already disconnected. */}
      try{port.onDisconnect.removeListener(this.#onDisconnect);}catch{/* Already disconnected. */}
      try{port.disconnect();}catch{/* Host cleanup must be verified separately. */}
    }
  }
  cancel(){this.#stop('ATTACHMENT_CLIENT_CANCELLED','CANCELLED');return this.status();}
  #fail(code){this.#stop(code);throw error(this.#code);}
  #check() {
    require(this.#port&&!['NEW','FAILED','CANCELLED'].includes(this.#state),this.#code);
    const wall=this.#clock(),mono=this.#mono();
    require(integer(wall,1,Number.MAX_SAFE_INTEGER)&&Number.isFinite(mono)&&mono>=0,
      'ATTACHMENT_CLIENT_CLOCK_INVALID');
    require(wall>=this.#lastWall&&mono>=this.#lastMono,'ATTACHMENT_CLIENT_CLOCK_CHANGED');
    this.#lastWall=wall;this.#lastMono=mono;
    require(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_CLIENT_EXPIRED');
    let current;
    try{current=messageCopy(this.#context());}catch{throw error('ATTACHMENT_CLIENT_CONTEXT_UNAVAILABLE');}
    require(validContext(current)&&CONTEXT.every(k=>current[k]===this.#job[k]),'ATTACHMENT_CLIENT_DOCUMENT_CHANGED');
    return {wall,mono};
  }
  #watchNext() {
    this.#watch=this.#schedule(()=>{
      this.#watch=null;
      try{this.#check();this.#watchNext();}
      catch(e){this.#stop(this.#localCode(e));}
    },this.#interval);
  }
  #localCode(e) {
    // Only locally generated diagnostics can be exposed. Host error text is discarded.
    return localErrors.has(e)?e.code:'ATTACHMENT_CLIENT_FAILED';
  }
  #receive(input) {
    if(!this.#port)return;
    try {
      this.#check();
      const reply=messageCopy(input),pending=this.#pending;
      require(reply&&reply.v===5&&reply.mode===MODE&&reply.poe_send_enabled===false,
        'ATTACHMENT_CLIENT_RESPONSE_INVALID');
      if(reply.ok===false)throw error('ATTACHMENT_CLIENT_HOST_REJECTED');
      require(pending&&reply.ok===true&&reply.nonce===pending.nonce&&reply.seq===pending.seq,
        'ATTACHMENT_CLIENT_RESPONSE_MISMATCH');
      const extra={hello:['session','run_id','capabilities'],start:['offer'],frame:['frame'],status:['status']}[pending.action];
      require(exact(reply,[...BASE,...extra]),'ATTACHMENT_CLIENT_RESPONSE_INVALID');
      if(pending.action==='hello')require(hex(reply.session,32)&&hex(reply.run_id,32)&&
        Array.isArray(reply.capabilities)&&reply.capabilities.length===1&&reply.capabilities[0]===FORMAT,
        'ATTACHMENT_CLIENT_CAPABILITY_INVALID');
      if(pending.action==='status')require(exact(reply.status,['state','code','recovered_tasks','active','buffered_bytes'])&&
        reply.status.state==='OPEN'&&reply.status.code==='ATTACHMENT_HOST_READY'&&reply.status.active===true&&
        reply.status.buffered_bytes===0&&integer(reply.status.recovered_tasks,0,Number.MAX_SAFE_INTEGER),
        'ATTACHMENT_CLIENT_HOST_NOT_READY');
      this.#unschedule(pending.timer);this.#pending=null;pending.resolve(reply);
    } catch(e){this.#stop(this.#localCode(e));}
  }
  #request(action,fields={}) {
    try {
      this.#check();require(!this.#pending&&this.#sequence<64,'ATTACHMENT_CLIENT_REQUEST_INVALID');
      const nonce=this.#nonce();require(uuid(nonce)&&!this.#nonces.has(nonce),'ATTACHMENT_CLIENT_NONCE_INVALID');
      this.#nonces.add(nonce);const seq=++this.#sequence;
      const request={v:5,action,seq,nonce,...(action==='hello'?{}:{session:this.#session,run_id:this.#run}),...fields};
      return new Promise((resolve,reject)=>{
        const timer=this.#schedule(()=>this.#stop('ATTACHMENT_CLIENT_REQUEST_TIMEOUT'),this.#timeout);
        this.#pending={action,nonce,seq,resolve,reject,timer};
        try{this.#port.postMessage(request);}catch{this.#stop('ATTACHMENT_CLIENT_POST_FAILED');}
      });
    } catch(e){this.#stop(this.#localCode(e));return Promise.reject(error(this.#code));}
  }
  async start(input) {
    try {
      require(this.#state==='NEW','ATTACHMENT_CLIENT_ALREADY_STARTED');
      const job=messageCopy(input);
      require(exact(job,['task_id',...CONTEXT])&&hex(job.task_id,32)&&
        validContext(Object.fromEntries(CONTEXT.map(k=>[k,job[k]]))),'ATTACHMENT_CLIENT_JOB_INVALID');
      this.#job=job;this.#state='CONNECTING';this.#code='ATTACHMENT_CLIENT_CONNECTING';
      this.#lastWall=this.#clock();this.#lastMono=this.#mono();
      this.#wallEnd=this.#lastWall+30000;this.#monoEnd=this.#lastMono+30000;this.#check();
      this.#port.onMessage.addListener(this.#onMessage);this.#port.onDisconnect.addListener(this.#onDisconnect);
      this.#watchNext();
      const greeting=await this.#request('hello',{capabilities:[FORMAT]});this.#check();
      this.#session=greeting.session;this.#run=greeting.run_id;
      const response=await this.#request('start',this.#job);const now=this.#check();
      require(response.offer?.format===FORMAT,'ATTACHMENT_CLIENT_OFFER_INVALID');
      try{this.#receiver=new AttachmentReceiver(response.offer,{clock:this.#clock,schedule:this.#schedule,unschedule:this.#unschedule});}
      catch{throw error('ATTACHMENT_CLIENT_OFFER_INVALID');}
      this.#offer=response.offer;
      this.#wallEnd=Math.min(this.#wallEnd,this.#offer.deadline_ms);
      this.#monoEnd=Math.min(this.#monoEnd,now.mono+this.#offer.deadline_ms-now.wall);
      this.#state='RECEIVING';this.#code='ATTACHMENT_CLIENT_RECEIVING';
      for(let frame_seq=0;frame_seq<=12;frame_seq++) {
        const response=await this.#request('frame',{task_id:this.#job.task_id,transfer_id:this.#offer.transfer_id,
          context_id:this.#offer.context_id,tab_id:this.#job.tab_id,document_id:this.#job.document_id,frame_seq});
        this.#check();
        try{await this.#receiver.accept(response.frame);}catch{throw error('ATTACHMENT_CLIENT_TRANSFER_FAILED');}
        this.#check();
        if(this.#receiver.state==='DONE')break;
        require(this.#receiver.state==='RECEIVING','ATTACHMENT_CLIENT_TRANSFER_FAILED');
      }
      require(this.#receiver.state==='DONE','ATTACHMENT_CLIENT_TRANSFER_FAILED');
      await this.#request('status');this.#check();
      this.#state='READY';this.#code='ATTACHMENT_CLIENT_BYTES_READY';return this.status();
    } catch(e){this.#stop(this.#localCode(e));throw error(this.#code);}
  }
  takeFiles() {
    try {
      this.#check();require(this.#state==='READY','ATTACHMENT_CLIENT_BATCH_NOT_READY');
      const files=this.#receiver.takeFiles();this.#state='TAKEN';this.#code='ATTACHMENT_CLIENT_BYTES_TAKEN';
      // Ownership passes once. These bytes are not evidence of permission to
      // upload; future UI integration needs a separate final authority check.
      return files;
    } catch(e){return this.#fail(this.#localCode(e));}
  }
  async prepareFiles() {
    try {
      this.#check();require(this.#state==='READY','ATTACHMENT_CLIENT_BATCH_NOT_READY');
      this.#state='PREPARING_FILES';this.#code='ATTACHMENT_CLIENT_PREPARING_FILES';
      await this.#request('status');this.#check();
      this.#preparation=new PreparedAttachmentFiles({offer:this.#offer,fileConstructor:this.#File,
        check:()=>{this.#check();return true;}});
      await this.#preparation.prepare(this.#receiver.takeBatch());this.#check();
      // A ready File is still not upload authority. Confirm the owned Host
      // and document again after all async conversions, then retain watch.
      await this.#request('status');this.#check();
      this.#state='FILES_READY';this.#code='ATTACHMENT_CLIENT_FILES_READY';return this.status();
    } catch(e) {
      this.#stop(localErrors.has(e)?e.code:'ATTACHMENT_CLIENT_FILE_PREPARATION_FAILED');
      throw error(this.#code);
    }
  }
  takePreparedFiles() {
    try {
      this.#check();require(this.#state==='FILES_READY','ATTACHMENT_CLIENT_FILES_NOT_READY');
      const files=this.#preparation.takeFiles();this.#state='FILES_TAKEN';this.#code='ATTACHMENT_CLIENT_FILES_TAKEN';
      return files;
    } catch(e){return this.#fail(this.#localCode(e));}
  }
}
