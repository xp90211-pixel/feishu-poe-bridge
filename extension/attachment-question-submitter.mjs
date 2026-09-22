// Inactive first-turn submit gate. A trusted caller must prepare the frozen
// question and supply the original v7 selection receipt and Native exchange.
// Importing this module installs no listener. No fill, upload or retry action.
import {poeAttachmentDom,attachmentDraftUiMatches} from './poe-attachment-dom.mjs';
import {attachmentCanonical,attachmentDigest,attachmentManifestValid} from './attachment-transfer.mjs';
import {pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

const attempts=new WeakMap();
const observations=new WeakMap();
const ENTRY='https://poe.com/GPT-5.4-Nano';
const EMPTY_HISTORY='4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945';
const same=(a,b,code)=>pageRequire(attachmentCanonical(pageCopy(a))===attachmentCanonical(b),code);
const digest=value=>attachmentDigest(new TextEncoder().encode(value));

// Opaque, one-use handoff inside the original document. A JSON imitation or
// unsuccessful/unknown click cannot authorize answer collection or another send.
export function claimQuestionObservation(ticket) {
  pageRequire(ticket&&observations.has(ticket),'ATTACHMENT_ANSWER_TICKET_INVALID');
  const result=observations.get(ticket);observations.delete(ticket);return result;
}

export class AttachmentQuestionSubmitter {
  #context;#manifest;#receipt;#question;#read;#exchange;#inspect;#click;#doc;#main;#clock;#mono;#schedule;#unschedule;#id;
  #preparation;#prepared=null;#ownsPreparation=false;
  #state='NEW';#code='ATTACHMENT_QUESTION_NOT_STARTED';#intent='NOT_REQUESTED';#attempted=false;
  #lastWall;#lastMono;#monoEnd;#watch=null;#abort=new AbortController();#waiters=new Set();
  #observation=null;#observationTaken=false;
  constructor({context,manifest,selectionReceipt,question,preparation,readContext,exchange,doc=globalThis.document,
    inspect=poeAttachmentDom,click=button=>HTMLElement.prototype.click.call(button),
    clock=()=>Date.now(),monotonic=()=>performance.now(),schedule=(f,ms)=>setTimeout(f,ms),unschedule=id=>clearTimeout(id),
    requestId=()=>crypto.randomUUID().replaceAll('-','')}) {
    pageRequire([readContext,exchange,inspect,click,clock,monotonic,schedule,unschedule,requestId].every(f=>typeof f==='function')&&
      doc?.querySelectorAll,'ATTACHMENT_QUESTION_OPTIONS_INVALID');
    pageRequire(preparation&&['read','release','cancel'].every(k=>typeof preparation[k]==='function'),
      'ATTACHMENT_QUESTION_PREPARATION_REQUIRED');this.#preparation=preparation;
    this.#context=pageContext(pageCopy(context));this.#manifest=pageCopy(manifest);this.#receipt=pageCopy(selectionReceipt);
    pageRequire(attachmentManifestValid(this.#manifest)&&typeof question==='string'&&question.trim().length>0&&
      Array.from(question).length<=2000&&!/[\x00-\x08\x0b-\x1f\x7f]/.test(question)&&
      Array.from(question).every(c=>c.length!==1||c.charCodeAt(0)<0xd800||c.charCodeAt(0)>0xdfff),
      'ATTACHMENT_QUESTION_OPTIONS_INVALID');
    this.#question=question;
    pageRequire(this.#context.target_url===ENTRY&&this.#context.history_sha256===EMPTY_HISTORY,
      'ATTACHMENT_QUESTION_FIRST_TURN_REQUIRED');
    const r=this.#receipt;
    pageRequire(pageExact(r,['ok','code','intent_id','selection_id','context_id','manifest_sha256','deadline_ms',
      'file_cards_observed','file_selection_enabled','poe_send_enabled','upload_verified'])&&
      pageHex(r.intent_id,32)&&pageHex(r.selection_id,32)&&r.intent_id!==r.selection_id&&
      pageHex(r.context_id,64)&&pageHex(r.manifest_sha256,64)&&Number.isSafeInteger(r.deadline_ms),
      'ATTACHMENT_QUESTION_SELECTION_INVALID');
    same(r,{ok:true,code:'ATTACHMENT_FILE_SELECTION_RECORDED',intent_id:r.intent_id,selection_id:r.selection_id,
      context_id:r.context_id,manifest_sha256:r.manifest_sha256,deadline_ms:r.deadline_ms,
      file_cards_observed:true,file_selection_enabled:false,poe_send_enabled:false,upload_verified:false},
      'ATTACHMENT_QUESTION_SELECTION_INVALID');
    this.#read=readContext;this.#exchange=exchange;this.#inspect=inspect;this.#click=click;this.#doc=doc;
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;this.#id=requestId;
  }
  status() {
    return {state:this.#state,code:this.#code,intent_state:this.#intent,submit_attempted:this.#attempted,
      manual_review_required:this.#state!=='NEW',poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};
  }
  takeObservation() {
    pageRequire(this.#state==='CLICK_ATTEMPTED'&&this.#observation!==null&&!this.#observationTaken,
      'ATTACHMENT_ANSWER_TICKET_UNAVAILABLE');
    this.#observationTaken=true;return this.#observation;
  }
  #end(state,code) {
    this.#state=state;this.#code=code;
    if(this.#ownsPreparation) {
      if(state==='CLICK_ATTEMPTED')this.#preparation.release();else this.#preparation.cancel();
    }
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    this.#abort.abort();for(const reject of this.#waiters)reject(pageError(code));this.#waiters.clear();
  }
  cancel() {
    if(this.#state==='NEW'||this.#state==='ACTIVE')this.#end('NEEDS_REVIEW','ATTACHMENT_QUESTION_CANCELLED');
    return this.status();
  }
  #guard(checkPreparation=true) {
    pageRequire(this.#state==='ACTIVE',this.#code);
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>0&&Number.isFinite(mono)&&mono>=0&&
      wall>=this.#lastWall&&mono>=this.#lastMono,'ATTACHMENT_QUESTION_CLOCK_CHANGED');
    this.#lastWall=wall;this.#lastMono=mono;
    pageRequire(wall<this.#receipt.deadline_ms&&mono<this.#monoEnd,'ATTACHMENT_QUESTION_EXPIRED');
    same(pageContext(pageCopy(this.#read())),this.#context,'ATTACHMENT_QUESTION_DOCUMENT_CHANGED');
    const mains=this.#doc.querySelectorAll('main');
    pageRequire(document===this.#doc&&location.href===ENTRY&&mains.length===1&&mains[0]===this.#main,
      'ATTACHMENT_QUESTION_DOCUMENT_CHANGED');
    pageRequire(!Array.from(this.#main.querySelectorAll('[class]')).some(n=>Array.from(n.classList)
      .some(c=>c.startsWith('ChatMessage_chatMessage__')))&&Array.from(this.#main.querySelectorAll('p'))
      .some(n=>n.textContent.trim()==='New chat'),'ATTACHMENT_QUESTION_HISTORY_CHANGED');
    if(checkPreparation&&this.#prepared!==null)same(this.#preparation.read(),this.#prepared,'ATTACHMENT_QUESTION_PREPARATION_CHANGED');
  }
  #ready() {
    this.#guard();const ui=pageCopy(this.#inspect({target_url:ENTRY,manifest:this.#manifest,expected_question:this.#question}));
    this.#guard();pageRequire(attachmentDraftUiMatches(ui,this.#manifest,true),'ATTACHMENT_QUESTION_DRAFT_MISMATCH');
    return ui;
  }
  #watchNext() {
    this.#watch=this.#schedule(()=>{
      this.#watch=null;
      try{this.#guard();this.#watchNext();}catch(e){this.#end('NEEDS_REVIEW',pageDiagnostic(e));}
    },200);
  }
  async #wait(operation) {
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>this.#end('NEEDS_REVIEW','ATTACHMENT_QUESTION_TIMEOUT'),5000);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#waiters.delete(rejectPending);this.#unschedule(timer);}
  }
  async submit() {
    pageRequire(this.#state==='NEW','ATTACHMENT_QUESTION_ALREADY_STARTED');
    try {
      this.#state='ACTIVE';this.#code='ATTACHMENT_QUESTION_PREPARING';
      const used=attempts.get(this.#doc)??new Set();
      pageRequire(!used.has(this.#receipt.selection_id),'ATTACHMENT_QUESTION_DOCUMENT_ALREADY_USED');
      used.add(this.#receipt.selection_id);attempts.set(this.#doc,used);
      this.#lastWall=this.#clock();this.#lastMono=this.#mono();
      pageRequire(Number.isSafeInteger(this.#lastWall)&&Number.isFinite(this.#lastMono)&&
        this.#receipt.deadline_ms<=this.#lastWall+30000,'ATTACHMENT_QUESTION_DEADLINE_INVALID');
      this.#monoEnd=this.#lastMono+this.#receipt.deadline_ms-this.#lastWall;
      this.#main=this.#doc.querySelector('main');this.#guard();this.#watchNext();
      const manifestHash=await this.#wait(digest(attachmentCanonical(this.#manifest)));this.#guard();
      pageRequire(manifestHash===this.#receipt.manifest_sha256,'ATTACHMENT_QUESTION_MANIFEST_CHANGED');
      const questionHash=await this.#wait(digest(this.#question));this.#guard();
      const prepared=pageCopy(this.#preparation.read());
      pageRequire(pageHex(prepared.task_id,32)&&pageExact(prepared.parameters,['web_search','verbosity','reasoning_effort'])&&
        typeof prepared.parameters.web_search==='boolean'&&['low','medium','high'].includes(prepared.parameters.verbosity)&&
        ['none','low','medium','high','xhigh'].includes(prepared.parameters.reasoning_effort)&&
        Number.isInteger(prepared.parameter_version)&&prepared.parameter_version>0&&prepared.parameter_version<=2147483647,
        'ATTACHMENT_QUESTION_PREPARATION_INVALID');
      same(prepared,{format:'attachment_question_preparation_v1',task_id:prepared.task_id,
        selection_id:this.#receipt.selection_id,manifest_sha256:manifestHash,question_sha256:questionHash,
        deadline_ms:this.#receipt.deadline_ms,parameters:prepared.parameters,parameter_version:prepared.parameter_version,
        panel_closed:true,poe_send_enabled:false,file_selection_enabled:false,upload_verified:false},
        'ATTACHMENT_QUESTION_PREPARATION_INVALID');
      this.#prepared=prepared;this.#ownsPreparation=true;
      const preparationHash=await this.#wait(digest(attachmentCanonical(prepared)));this.#guard();
      const id=this.#id();pageRequire(pageHex(id,32),'ATTACHMENT_QUESTION_REQUEST_INVALID');
      const r=this.#receipt;
      const request={format:'attachment_question_submit_request_v2',request_id:id,
        intent_id:r.intent_id,selection_id:r.selection_id,context_id:r.context_id,
        manifest_sha256:r.manifest_sha256,deadline_ms:r.deadline_ms,...this.#context,
        question_sha256:questionHash,preparation:pageCopy(prepared),ui:this.#ready()};
      const requestHash=await this.#wait(digest(attachmentCanonical(request)));this.#ready();
      this.#intent='UNKNOWN';this.#code='ATTACHMENT_QUESTION_WAITING_INTENT';
      const permit=pageCopy(await this.#wait(Promise.resolve(this.#exchange(pageCopy(request),this.#abort.signal))));
      this.#guard(false);
      pageRequire(pageHex(permit.submit_id,32)&&![r.intent_id,r.selection_id].includes(permit.submit_id),
        'ATTACHMENT_QUESTION_PERMIT_INVALID');
      same(permit,{format:'attachment_question_submit_permit_v2',submit_id:permit.submit_id,
        intent_id:r.intent_id,selection_id:r.selection_id,context_id:r.context_id,manifest_sha256:r.manifest_sha256,
        question_sha256:questionHash,deadline_ms:r.deadline_ms,request_sha256:requestHash,preparation_sha256:preparationHash,max_clicks:1,
        poe_send_enabled:true,file_selection_enabled:false,upload_verified:false},'ATTACHMENT_QUESTION_PERMIT_INVALID');
      this.#intent='RECORDED';this.#ready();
      const buttons=this.#main.querySelectorAll('button[aria-label="Send message"]');
      pageRequire(buttons.length===1,'ATTACHMENT_QUESTION_CONTROL_CHANGED');
      // Latch before the synchronous click: a thrown/unknown click is never retried.
      this.#attempted=true;this.#state='CLICK_ATTEMPTED';
      this.#click(buttons[0]);
      this.#end('CLICK_ATTEMPTED','ATTACHMENT_QUESTION_CLICK_ATTEMPTED');
      this.#observation=Object.freeze({});
      observations.set(this.#observation,{document:this.#doc,main:this.#main,context:pageCopy(this.#context),
        manifest:pageCopy(this.#manifest),question:this.#question,permit:pageCopy(permit),
        monoEnd:this.#monoEnd,lastWall:this.#lastWall,lastMono:this.#lastMono});
      return this.status();
    }catch(e) {
      const code=pageDiagnostic(e);this.#end('NEEDS_REVIEW',code);throw pageError(code);
    }
  }
}
