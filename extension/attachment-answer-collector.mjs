// Inactive first-turn collector. It only reads the original document and sends
// one completion record over the supplied Native exchange; no page mutation.
import {claimQuestionObservation} from './attachment-question-submitter.mjs';
import {poeAttachmentAnswerDom} from './poe-attachment-answer-dom.mjs';
import {attachmentCanonical,attachmentDigest} from './attachment-transfer.mjs';
import {pageCopy,pageContext,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

const ENTRY='https://poe.com/GPT-5.4-Nano',CHAT=/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/;
const same=(a,b,code)=>pageRequire(attachmentCanonical(pageCopy(a))===attachmentCanonical(b),code);
const digest=value=>attachmentDigest(new TextEncoder().encode(value));
const priorOf=ui=>Object.fromEntries(['user_message_id','assistant_message_id','answer'].map(k=>[k,ui[k]]));

export class AttachmentAnswerCollector {
  #ticket;#read;#exchange;#inspect;#clock;#mono;#schedule;#unschedule;#id;
  #state='NEW';#code='ATTACHMENT_ANSWER_NOT_STARTED';#watch=null;#timers=new Set();#waiters=new Set();
  #abort=new AbortController();#lastWall;#lastMono;#chat=null;#listener;#completeIntent='NOT_REQUESTED';
  constructor({ticket,readContext,exchange,inspect=poeAttachmentAnswerDom,clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id),requestId=()=>crypto.randomUUID().replaceAll('-','')}) {
    pageRequire([readContext,exchange,inspect,clock,monotonic,schedule,unschedule,requestId].every(f=>typeof f==='function'),
      'ATTACHMENT_ANSWER_OPTIONS_INVALID');
    this.#ticket=claimQuestionObservation(ticket);this.#read=readContext;this.#exchange=exchange;this.#inspect=inspect;
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;this.#id=requestId;
    this.#lastWall=this.#ticket.lastWall;this.#lastMono=this.#ticket.lastMono;
  }
  status(){return {state:this.#state,code:this.#code,completion_intent:this.#completeIntent,
    manual_review_required:this.#state!=='RECORDED',poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};}
  #end(state,code) {
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    for(const t of this.#timers)this.#unschedule(t);this.#timers.clear();
    const doc=this.#ticket.document;
    if(this.#listener)for(const name of ['input','change','pointerdown','keydown','pagehide','beforeunload'])
      doc.defaultView.removeEventListener(name,this.#listener,true);
    this.#abort.abort();for(const reject of this.#waiters)reject(pageError(code));this.#waiters.clear();
  }
  cancel(){if(this.#state==='NEW'||this.#state==='ACTIVE')this.#end('NEEDS_REVIEW','ATTACHMENT_ANSWER_CANCELLED');return this.status();}
  #guard() {
    pageRequire(this.#state==='ACTIVE',this.#code);
    const wall=this.#clock(),mono=this.#mono(),t=this.#ticket;
    pageRequire(Number.isSafeInteger(wall)&&wall>=this.#lastWall&&Number.isFinite(mono)&&mono>=this.#lastMono,
      'ATTACHMENT_ANSWER_CLOCK_CHANGED');this.#lastWall=wall;this.#lastMono=mono;
    pageRequire(wall<t.permit.deadline_ms&&mono<t.monoEnd,'ATTACHMENT_ANSWER_EXPIRED');
    same(pageContext(pageCopy(this.#read())),t.context,'ATTACHMENT_ANSWER_DOCUMENT_CHANGED');
    const mains=t.document.querySelectorAll('main'),url=location.href;
    pageRequire(document===t.document&&mains.length===1&&mains[0]===t.main,'ATTACHMENT_ANSWER_DOCUMENT_CHANGED');
    pageRequire(url===ENTRY&&this.#chat===null||CHAT.test(url),'ATTACHMENT_ANSWER_PAGE_CHANGED');
    if(CHAT.test(url)) {pageRequire(this.#chat===null||this.#chat===url,'ATTACHMENT_ANSWER_PAGE_CHANGED');this.#chat=url;}
    return mono;
  }
  #watchNext(){this.#watch=this.#schedule(()=>{this.#watch=null;
    try{this.#guard();this.#watchNext();}catch(e){this.#end('NEEDS_REVIEW',pageDiagnostic(e));}},200);}
  async #wait(operation) {
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>this.#end('NEEDS_REVIEW','ATTACHMENT_ANSWER_TIMEOUT'),5000);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#waiters.delete(rejectPending);this.#unschedule(timer);}
  }
  async #pause() {
    let timer;
    const pending=new Promise(resolve=>{timer=this.#schedule(()=>{this.#timers.delete(timer);resolve();},200);this.#timers.add(timer);});
    await this.#wait(pending);this.#guard();
  }
  #observe(prior) {
    this.#guard();pageRequire(this.#chat!==null,'ATTACHMENT_ANSWER_CHAT_REQUIRED');
    const ui=pageCopy(this.#inspect({chat_url:this.#chat,question:this.#ticket.question,
      manifest:pageCopy(this.#ticket.manifest),prior:prior===null?null:pageCopy(prior)},null,
      this.#ticket.manifest.files.length===1&&this.#ticket.manifest.files[0].mime==='image/png'));this.#guard();
    if(ui.ok!==true)throw pageError(typeof ui.code==='string'?ui.code:'ATTACHMENT_ANSWER_EVIDENCE_INVALID');
    return ui;
  }
  async collect() {
    pageRequire(this.#state==='NEW','ATTACHMENT_ANSWER_ALREADY_STARTED');
    try {
      this.#state='ACTIVE';this.#code='ATTACHMENT_ANSWER_OBSERVING';this.#guard();this.#watchNext();
      this.#listener=e=>{if(e.isTrusted||e.type==='pagehide'||e.type==='beforeunload')this.cancel();};
      for(const name of ['input','change','pointerdown','keydown','pagehide','beforeunload'])
        this.#ticket.document.defaultView.addEventListener(name,this.#listener,true);
      let first=null,firstAt=null,ui=null;
      while(true) {
        this.#guard();
        if(this.#chat!==null) {
          ui=this.#observe(first===null?null:priorOf(first));
          if(ui.complete===true) {
            if(first===null){first=pageCopy(ui);firstAt=this.#mono();}
            else {same(ui,first,'ATTACHMENT_ANSWER_CHANGED');if(this.#mono()-firstAt>=500)break;}
          }else pageRequire(first===null,'ATTACHMENT_ANSWER_COMPLETION_REVERSED');
        }
        await this.#pause();
      }
      const interval=Math.floor(this.#mono()-firstAt);
      pageRequire(interval>=500&&interval<=5000,'ATTACHMENT_ANSWER_STABILITY_INVALID');
      const hash=await this.#wait(digest(attachmentCanonical(first)));this.#guard();
      same(this.#observe(priorOf(first)),first,'ATTACHMENT_ANSWER_CHANGED');
      const id=this.#id();pageRequire(pageHex(id,32),'ATTACHMENT_ANSWER_REQUEST_INVALID');
      const p=this.#ticket.permit;
      const request={format:'attachment_answer_complete_request_v1',request_id:id,
        ...Object.fromEntries(['submit_id','intent_id','selection_id','context_id','manifest_sha256',
          'question_sha256','preparation_sha256','deadline_ms'].map(k=>[k,p[k]])),...pageCopy(this.#ticket.context),
        first_observation_sha256:hash,observation_interval_ms:interval,ui:pageCopy(first)};
      pageRequire(new TextEncoder().encode(attachmentCanonical(request)).length<=30000,'ATTACHMENT_ANSWER_MESSAGE_TOO_LARGE');
      const requestHash=await this.#wait(digest(attachmentCanonical(request)));this.#guard();
      same(this.#observe(priorOf(first)),first,'ATTACHMENT_ANSWER_CHANGED');
      this.#completeIntent='UNKNOWN';
      const receipt=pageCopy(await this.#wait(Promise.resolve(this.#exchange(pageCopy(request),this.#abort.signal))));
      // A correct durable receipt remains evidence even if the page changes or
      // the grant expires while the acknowledgement travels back. Never retry.
      pageRequire(pageHex(receipt.completion_id,32),'ATTACHMENT_ANSWER_RECEIPT_INVALID');
      same(receipt,{format:'attachment_answer_complete_receipt_v1',completion_id:receipt.completion_id,
        submit_id:p.submit_id,request_sha256:requestHash,answer_recorded:true,outbox_recorded:true,
        poe_send_enabled:false,file_selection_enabled:false,upload_verified:false},'ATTACHMENT_ANSWER_RECEIPT_INVALID');
      this.#completeIntent='RECORDED';this.#end('RECORDED','ATTACHMENT_ANSWER_RECORDED');return this.status();
    }catch(e){const code=pageDiagnostic(e);this.#end('NEEDS_REVIEW',code);throw pageError(code);}
  }
}
