// Inactive original-document preparation. This module never selects a file or
// sends a question. The caller must supply the committed selection receipt.
import {poeTextDom,isOwnedPoeParameterEvent} from './poe-text-dom.mjs';
import {poeAttachmentDom,attachmentDraftUiMatches} from './poe-attachment-dom.mjs';
import {attachmentCanonical,attachmentDigest,attachmentManifestValid} from './attachment-transfer.mjs';
import {pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

const ENTRY='https://poe.com/GPT-5.4-Nano';
const EMPTY_HISTORY='4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945';
const used=new WeakMap();
const owners=new WeakMap();
const same=(a,b)=>attachmentCanonical(pageCopy(a))===attachmentCanonical(b);
const hash=value=>attachmentDigest(new TextEncoder().encode(value));
const has=(node,prefix)=>Array.from(node.classList??[]).some(c=>c.startsWith(prefix));
const parametersValid=p=>pageExact(p,['web_search','verbosity','reasoning_effort'])&&typeof p.web_search==='boolean'&&
  ['low','medium','high'].includes(p.verbosity)&&['none','low','medium','high','xhigh'].includes(p.reasoning_effort);

export class AttachmentQuestionPreparer {
  #context;#manifest;#receipt;#job;#args;#read;#doc;#clock;#mono;#schedule;#unschedule;#dom;#inspect;
  #state='NEW';#code='ATTACHMENT_PREPARATION_NOT_STARTED';#proof=null;#fillStarted=false;#filled=false;#ownsState=false;
  #main;#input;#wrapper;#strip;#files;#opener;#panel;#mutations;#interaction;
  #lastWall;#lastMono;#monoEnd;#watch=null;#timers=new Set();#waiters=new Set();
  constructor({context,manifest,selectionReceipt,job,readContext,doc=globalThis.document,
    dom=poeTextDom,inspect=poeAttachmentDom,clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(f,ms)=>setTimeout(f,ms),unschedule=id=>clearTimeout(id)}) {
    pageRequire([readContext,dom,inspect,clock,monotonic,schedule,unschedule].every(f=>typeof f==='function')&&
      doc?.querySelectorAll&&doc.defaultView?.MutationObserver,'ATTACHMENT_PREPARATION_OPTIONS_INVALID');
    this.#context=pageContext(pageCopy(context));this.#manifest=pageCopy(manifest);
    this.#receipt=pageCopy(selectionReceipt);this.#job=pageCopy(job);
    const j=this.#job,r=this.#receipt;
    pageRequire(attachmentManifestValid(this.#manifest)&&pageExact(j,['task_id','question','parameters','parameter_version'])&&
      pageHex(j.task_id,32)&&typeof j.question==='string'&&j.question.trim().length>0&&Array.from(j.question).length<=2000&&
      !/[\x00-\x08\x0b-\x1f\x7f]/.test(j.question)&&parametersValid(j.parameters)&&
      Number.isInteger(j.parameter_version)&&j.parameter_version>0&&j.parameter_version<=2147483647,
      'ATTACHMENT_PREPARATION_JOB_INVALID');
    pageRequire(this.#context.target_url===ENTRY&&this.#context.history_sha256===EMPTY_HISTORY,
      'ATTACHMENT_PREPARATION_FIRST_TURN_REQUIRED');
    pageRequire(pageExact(r,['ok','code','intent_id','selection_id','context_id','manifest_sha256','deadline_ms',
      'file_cards_observed','file_selection_enabled','poe_send_enabled','upload_verified'])&&
      pageHex(r.intent_id,32)&&pageHex(r.selection_id,32)&&r.intent_id!==r.selection_id&&
      pageHex(r.context_id,64)&&pageHex(r.manifest_sha256,64)&&Number.isSafeInteger(r.deadline_ms)&&
      same(r,{ok:true,code:'ATTACHMENT_FILE_SELECTION_RECORDED',intent_id:r.intent_id,selection_id:r.selection_id,
        context_id:r.context_id,manifest_sha256:r.manifest_sha256,deadline_ms:r.deadline_ms,file_cards_observed:true,
        file_selection_enabled:false,poe_send_enabled:false,upload_verified:false}),'ATTACHMENT_PREPARATION_SELECTION_INVALID');
    this.#args={...pageCopy(j),target_url:ENTRY,history:[],prepare_only:true};
    this.#read=readContext;this.#doc=doc;this.#clock=clock;this.#mono=monotonic;
    this.#schedule=schedule;this.#unschedule=unschedule;this.#dom=dom;this.#inspect=inspect;
  }
  status() {
    return {state:this.#state,code:this.#code,question_fill_attempted:this.#fillStarted,
      manual_review_required:this.#state==='NEEDS_REVIEW',poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};
  }
  #stop(code,state='NEEDS_REVIEW') {
    if(['NEEDS_REVIEW','RELEASED'].includes(this.#state))return;
    this.#state=state;this.#code=code;
    if(owners.get(this.#doc)===this)owners.delete(this.#doc);
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    for(const id of this.#timers)this.#unschedule(id);this.#timers.clear();
    this.#mutations?.disconnect();
    for(const type of ['click','input','change','pagehide'])this.#doc.defaultView.removeEventListener(type,this.#interaction,true);
    for(const reject of this.#waiters)reject(pageError(code));this.#waiters.clear();
    if(state!=='RELEASED'&&this.#ownsState&&document===this.#doc&&location.href===ENTRY&&
      this.#doc.querySelector('main')===this.#main) {
      // Cancels pending hashes and can close only our own panel. Never clears a
      // user's draft or removes/reselects attachments after an uncertain action.
      try{Promise.resolve(this.#dom('cancel',pageCopy(this.#args))).catch(()=>{});}catch{}
    }
  }
  cancel(){this.#stop('ATTACHMENT_PREPARATION_CANCELLED');return this.status();}
  release(){
    if(this.#state==='ACTIVE')return this.cancel();
    this.#stop('ATTACHMENT_PREPARATION_RELEASED','RELEASED');return this.status();
  }
  #guard() {
    pageRequire(['ACTIVE','PREPARED'].includes(this.#state),this.#code);
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>0&&Number.isFinite(mono)&&mono>=0&&wall>=this.#lastWall&&mono>=this.#lastMono,
      'ATTACHMENT_PREPARATION_CLOCK_CHANGED');
    this.#lastWall=wall;this.#lastMono=mono;
    pageRequire(wall<this.#receipt.deadline_ms&&mono<this.#monoEnd,'ATTACHMENT_PREPARATION_EXPIRED');
    pageRequire(same(pageContext(pageCopy(this.#read())),this.#context)&&document===this.#doc&&location.href===ENTRY&&
      this.#doc.querySelectorAll('main').length===1&&this.#doc.querySelector('main')===this.#main&&
      this.#input?.isConnected&&this.#wrapper?.isConnected&&this.#input.parentElement===this.#wrapper&&
      this.#strip?.isConnected&&this.#strip.parentElement===this.#wrapper&&this.#strip.outerHTML===this.#files,
      'ATTACHMENT_PREPARATION_DOCUMENT_CHANGED');
    pageRequire(!Array.from(this.#main.querySelectorAll('[class]')).some(n=>has(n,'ChatMessage_chatMessage__'))&&
      Array.from(this.#main.querySelectorAll('p')).some(n=>n.textContent.trim()==='New chat'),
      'ATTACHMENT_PREPARATION_HISTORY_CHANGED');
    pageRequire(this.#filled?this.#input.value===this.#job.question:
      this.#input.value===''||this.#fillStarted&&this.#input.value===this.#job.question,'ATTACHMENT_PREPARATION_DRAFT_CHANGED');
    pageRequire(!Array.from(this.#doc.querySelectorAll('iframe')).some(n=>
      /captcha|challenge/i.test((n.getAttribute('src')??'')+' '+(n.getAttribute('title')??''))),
      'ATTACHMENT_PREPARATION_PAGE_BLOCKED');
  }
  #whole(question=false) {
    this.#guard();
    const ui=pageCopy(this.#inspect({target_url:ENTRY,manifest:this.#manifest,...(question?{expected_question:this.#job.question}:{})}));
    pageRequire(attachmentDraftUiMatches(ui,this.#manifest,question),'ATTACHMENT_PREPARATION_DRAFT_UNVERIFIED');
    this.#guard();return ui;
  }
  #changed(records) {
    if(this.#state==='PREPARED'&&records.some(r=>r.target===this.#opener||r.target===this.#panel||
      this.#panel?.contains(r.target)||Array.from(r.addedNodes??[]).some(n=>n.nodeType===1&&
      (n.getAttribute('role')==='dialog'||n.querySelector('[role="dialog"]')))))
      this.#stop('ATTACHMENT_PREPARATION_PARAMETERS_CHANGED');
  }
  #watchNext() {
    this.#watch=this.#schedule(()=>{
      this.#watch=null;
      try{this.#guard();this.#watchNext();}catch(e){this.#stop(pageDiagnostic(e));}
    },200);
  }
  async #wait(operation) {
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>this.#stop('ATTACHMENT_PREPARATION_TIMEOUT'),5000);this.#timers.add(timer);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#waiters.delete(rejectPending);this.#timers.delete(timer);this.#unschedule(timer);}
  }
  async #pause() {
    let timer;
    await this.#wait(new Promise(resolve=>{timer=this.#schedule(()=>{this.#timers.delete(timer);resolve();},100);this.#timers.add(timer);}));
    this.#guard();
  }
  async #call(action,extra={}) {
    this.#guard();
    const result=pageCopy(await this.#wait(Promise.resolve(this.#dom(action,{...pageCopy(this.#args),...extra}))));
    this.#guard();pageRequire(result.ok===true,
      typeof result.code==='string'&&/^POE_[A-Z0-9_]{1,64}$/.test(result.code)?result.code:'ATTACHMENT_PREPARATION_DOM_FAILED');
    return result;
  }
  read() {
    try {
      this.#changed(this.#mutations?.takeRecords()??[]);
      pageRequire(this.#state==='PREPARED',this.#code);this.#whole(true);
      pageRequire(this.#opener?.isConnected&&!this.#opener.disabled&&this.#opener.getAttribute('aria-expanded')!=='true',
        'ATTACHMENT_PREPARATION_PARAMETERS_CHANGED');
      return pageCopy(this.#proof);
    }catch(e){const code=pageDiagnostic(e);this.#stop(code);throw pageError(code);}
  }
  async prepare() {
    pageRequire(this.#state==='NEW','ATTACHMENT_PREPARATION_ALREADY_STARTED');
    try {
      this.#state='ACTIVE';this.#code='ATTACHMENT_PREPARATION_ACTIVE';
      const previous=used.get(this.#doc)??new Set();
      pageRequire(!previous.has(this.#receipt.selection_id),'ATTACHMENT_PREPARATION_ALREADY_USED');
      pageRequire(!owners.has(this.#doc),'ATTACHMENT_PREPARATION_DOCUMENT_BUSY');
      previous.add(this.#receipt.selection_id);used.set(this.#doc,previous);
      owners.set(this.#doc,this);
      this.#lastWall=this.#clock();this.#lastMono=this.#mono();
      pageRequire(this.#receipt.deadline_ms<=this.#lastWall+30000,'ATTACHMENT_PREPARATION_DEADLINE_INVALID');
      this.#monoEnd=this.#lastMono+this.#receipt.deadline_ms-this.#lastWall;
      this.#main=this.#doc.querySelector('main');this.#input=this.#main?.querySelector('textarea[placeholder="Message"]');
      this.#wrapper=this.#input?.parentElement;
      this.#strip=Array.from(this.#wrapper?.children??[]).find(n=>has(n,'ChatMessageInputAttachments_container__'));
      this.#files=this.#strip?.outerHTML;this.#whole();this.#watchNext();
      this.#interaction=e=>{
        if(e.type==='pagehide'||e.isTrusted&&(e.target===this.#input||e.target===this.#opener||this.#panel?.contains(e.target))&&
          !isOwnedPoeParameterEvent(e,this.#job,this.#doc))
          this.#stop('ATTACHMENT_PREPARATION_USER_INTERACTION');
      };
      for(const type of ['click','input','change','pagehide'])this.#doc.defaultView.addEventListener(type,this.#interaction,true);
      this.#mutations=new this.#doc.defaultView.MutationObserver(records=>this.#changed(records));
      this.#mutations.observe(this.#doc.body,{subtree:true,attributes:true,childList:true});
      const manifestHash=await this.#wait(hash(attachmentCanonical(this.#manifest)));this.#guard();
      pageRequire(manifestHash===this.#receipt.manifest_sha256,'ATTACHMENT_PREPARATION_MANIFEST_CHANGED');
      const questionHash=await this.#wait(hash(this.#job.question));this.#guard();
      const initial=await this.#call('inspect');
      pageRequire(initial.history_hash===this.#context.history_sha256&&initial.empty_draft===true,
        'ATTACHMENT_PREPARATION_HISTORY_CHANGED');
      this.#ownsState=true;await this.#call('parameters_open');
      this.#opener=this.#main.querySelector('button[aria-label="Additional input"]');
      let mounted=false;
      for(let i=0;i<20;i++) {const r=await this.#call('parameters_read');if(r.panel_ready===true){mounted=true;break;}await this.#pause();}
      pageRequire(mounted,'ATTACHMENT_PREPARATION_PANEL_TIMEOUT');
      this.#panel=this.#doc.querySelector('.ChatMessageCustomUIButton_customUITopLevelContainer__BFywP')?.closest('[role="dialog"]');
      for(const parameter of ['web_search','verbosity','reasoning_effort'])await this.#call('parameters_set',{parameter});
      let stable=null,verified=false;
      for(let i=0;i<20;i++) {
        const r=await this.#call('parameters_read');
        if(r.verified===true&&r.parameter_version===this.#job.parameter_version&&same(r.parameters,this.#job.parameters)) {
          if(stable===null)stable=this.#mono();
          if(this.#mono()-stable>=500){verified=true;break;}
        }else stable=null;
        await this.#pause();
      }
      pageRequire(verified,'ATTACHMENT_PREPARATION_READBACK_UNSTABLE');
      this.#fillStarted=true;await this.#call('fill');this.#filled=true;
      // The same owned panel is read one last time before its single close.
      await this.#call('ready');
      let closed=false;
      for(let i=0;i<20;i++) {
        const r=await this.#call('prepare_close');
        if(r.prepared===true&&r.closing===false&&r.poe_send_enabled===false&&
          r.parameter_version===this.#job.parameter_version&&same(r.parameters,this.#job.parameters)){closed=true;break;}
        await this.#pause();
      }
      pageRequire(closed,'ATTACHMENT_PREPARATION_PANEL_TIMEOUT');
      this.#whole(true);
      this.#proof={format:'attachment_question_preparation_v1',task_id:this.#job.task_id,
        selection_id:this.#receipt.selection_id,manifest_sha256:manifestHash,question_sha256:questionHash,
        deadline_ms:this.#receipt.deadline_ms,parameters:pageCopy(this.#job.parameters),parameter_version:this.#job.parameter_version,
        panel_closed:true,poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};
      this.#mutations.takeRecords();this.#state='PREPARED';this.#code='ATTACHMENT_QUESTION_PREPARED';
      return this.read();
    }catch(e){const code=pageDiagnostic(e);this.#stop(code);throw pageError(code);}
  }
}
