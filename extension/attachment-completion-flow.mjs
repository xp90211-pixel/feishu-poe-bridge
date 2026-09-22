// Explicit, inactive v9 page workflow. A trusted original-document owner supplies
// the Native exchange; importing this module installs nothing and sends nothing.
import {AttachmentSelectionFlow} from './attachment-selection-flow.mjs';
import {AttachmentQuestionPreparer} from './attachment-question-preparer.mjs';
import {AttachmentQuestionSubmitter} from './attachment-question-submitter.mjs';
import {AttachmentAnswerCollector} from './attachment-answer-collector.mjs';
import {isOwnedPoeParameterEvent} from './poe-text-dom.mjs';
import {attachmentCanonical,attachmentManifestValid} from './attachment-transfer.mjs';
import {pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

const ENTRY='https://poe.com/GPT-5.4-Nano',CHAT=/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/;
const HISTORY='4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945';
const ACTIONS=['intent','selection_permit','selection_result','question_submit','answer_complete'];
const terminal=state=>['RECORDED','NEEDS_REVIEW','CANCELLED'].includes(state);
const same=(a,b)=>attachmentCanonical(pageCopy(a))===attachmentCanonical(b);

export class AttachmentCompletionFlow {
  #options;#offer;#context;#manifest;#job;#doc;#main;#read;#exchange;#click;#selection;#preparer;#gate;#collector;
  #clock;#mono;#schedule;#unschedule;#watch=null;#lastWall;#lastMono;#monoEnd;#wallEnd;#chat=null;#listener;
  #state='NEW';#phase='NOT_STARTED';#code='ATTACHMENT_COMPLETION_NOT_STARTED';#step=0;#receipt=null;
  constructor({offer,context,manifest,job,readContext,exchange,doc=globalThis.document,platform,
    fileConstructor=globalThis.File,click=button=>button.click(),clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id)}) {
    pageRequire([readContext,exchange,click,clock,monotonic,schedule,unschedule].every(f=>typeof f==='function')&&
      doc?.querySelectorAll&&doc.defaultView?.addEventListener,'ATTACHMENT_COMPLETION_OPTIONS_INVALID');
    this.#offer=pageCopy(offer);this.#context=pageContext(pageCopy(context));this.#manifest=pageCopy(manifest);this.#job=pageCopy(job);
    const j=this.#job,p=j.parameters;
    pageRequire(attachmentManifestValid(this.#manifest)&&pageExact(j,['task_id','question','parameters','parameter_version'])&&
      pageHex(j.task_id,32)&&typeof j.question==='string'&&j.question.trim()&&Array.from(j.question).length<=2000&&
      !/[\x00-\x08\x0b-\x1f\x7f]/.test(j.question)&&pageExact(p,['web_search','verbosity','reasoning_effort'])&&
      typeof p.web_search==='boolean'&&['low','medium','high'].includes(p.verbosity)&&
      ['none','low','medium','high','xhigh'].includes(p.reasoning_effort)&&Number.isInteger(j.parameter_version)&&
      j.parameter_version>0&&j.parameter_version<=2147483647,'ATTACHMENT_COMPLETION_JOB_INVALID');
    pageRequire(this.#context.target_url===ENTRY&&this.#context.history_sha256===HISTORY,'ATTACHMENT_COMPLETION_FIRST_TURN_REQUIRED');
    this.#doc=doc;this.#read=readContext;this.#exchange=exchange;this.#click=click;
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;
    this.#options={doc,clock,monotonic,schedule,unschedule,readContext:()=>{this.#guard();return {...this.#context};}};
    // Construct before the caller hands off byte buffers. Each child validates
    // its own evidence; this owner retains one deadline across all five steps.
    this.#selection=new AttachmentSelectionFlow({...this.#options,offer:this.#offer,context:this.#context,platform,fileConstructor,
      exchange:(action,request,signal)=>this.#request(action,request,signal)});
  }
  status(){
    const selected=this.#selection.status(),gate=this.#gate?.status(),answer=this.#collector?.status();
    return {state:this.#state,code:this.#code,phase:this.#phase,native_requests:this.#step,
      intent_state:selected.intent_state,selection_attempted:selected.selection_attempted,
      submit_attempted:gate?.submit_attempted||false,completion_intent:answer?.completion_intent||'NOT_REQUESTED',
      buffered_bytes:selected.buffered_bytes,prepared_files:selected.prepared_files,
      manual_review_required:this.#state!=='RECORDED',poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};
  }
  #end(state,code){
    if(terminal(this.#state))return;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    if(this.#listener)for(const type of ['input','change','pointerdown','keydown','pagehide','beforeunload'])
      this.#doc.defaultView.removeEventListener(type,this.#listener,true);
    this.#collector?.cancel();this.#gate?.cancel();this.#preparer?.cancel();this.#selection.cancel();
  }
  cancel(){this.#end('CANCELLED','ATTACHMENT_COMPLETION_CANCELLED');return this.status();}
  #guard(){
    pageRequire(this.#state==='ACTIVE',this.#code);
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>=this.#lastWall&&Number.isFinite(mono)&&mono>=this.#lastMono,
      'ATTACHMENT_COMPLETION_CLOCK_CHANGED');this.#lastWall=wall;this.#lastMono=mono;
    pageRequire(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_COMPLETION_EXPIRED');
    pageRequire(same(pageContext(pageCopy(this.#read())),this.#context)&&document===this.#doc&&
      this.#doc.querySelectorAll('main').length===1&&this.#doc.querySelector('main')===this.#main,
      'ATTACHMENT_COMPLETION_DOCUMENT_CHANGED');
    const url=location.href;
    if(!['CLICK_ATTEMPTED','OBSERVING'].includes(this.#phase))pageRequire(url===ENTRY,'ATTACHMENT_COMPLETION_PAGE_CHANGED');
    else {
      pageRequire(url===ENTRY&&this.#chat===null||CHAT.test(url),'ATTACHMENT_COMPLETION_PAGE_CHANGED');
      if(CHAT.test(url)){pageRequire(this.#chat===null||this.#chat===url,'ATTACHMENT_COMPLETION_PAGE_CHANGED');this.#chat=url;}
    }
  }
  #watchNext(){this.#watch=this.#schedule(()=>{this.#watch=null;
    try{this.#guard();this.#watchNext();}catch(e){this.#end('NEEDS_REVIEW',pageDiagnostic(e));}},200);}
  async #request(action,request,signal){
    this.#guard();pageRequire(ACTIONS[this.#step]===action,'ATTACHMENT_COMPLETION_ACTION_ORDER');this.#step++;
    const result=await this.#exchange(action,pageCopy(request),signal);
    // The answer collector separately validates the durable terminal receipt.
    // A page change during that final acknowledgement cannot cause a retry.
    if(action!=='answer_complete')this.#guard();
    if(action==='selection_result')this.#receipt=pageCopy(result);
    return result;
  }
  async run(batch){
    pageRequire(this.#state==='NEW','ATTACHMENT_COMPLETION_ALREADY_STARTED');
    try {
      this.#state='ACTIVE';this.#phase='SELECTING';this.#code='ATTACHMENT_COMPLETION_RUNNING';
      this.#lastWall=this.#clock();this.#lastMono=this.#mono();
      this.#wallEnd=Math.min(this.#offer.deadline_ms,this.#lastWall+30000);
      this.#monoEnd=this.#lastMono+Math.min(30000,this.#offer.deadline_ms-this.#lastWall);
      this.#main=this.#doc.querySelector('main');
      // Selection consumes and clears owned receiver buffers even when its first
      // context check fails. Do not reject the handoff before that cleanup path.
      const selecting=this.#selection.run(batch);this.#watchNext();
      this.#listener=e=>{
        if(e.type==='pagehide'||e.type==='beforeunload')this.cancel();
        else if(e.isTrusted&&!isOwnedPoeParameterEvent(e,this.#job,this.#doc))
          // Preserve the original UI intervention before child cancellation can
          // replace it. Explicit cancel() retains its separate generic result.
          this.#end('CANCELLED','ATTACHMENT_COMPLETION_USER_INTERACTION');
      };
      for(const type of ['input','change','pointerdown','keydown','pagehide','beforeunload'])
        this.#doc.defaultView.addEventListener(type,this.#listener,true);
      const selected=await selecting;this.#guard();pageRequire(selected.state==='RECORDED','ATTACHMENT_COMPLETION_SELECTION_FAILED');
      this.#phase='PREPARING';
      this.#preparer=new AttachmentQuestionPreparer({...this.#options,context:this.#context,manifest:this.#manifest,
        selectionReceipt:this.#receipt,job:this.#job});
      await this.#preparer.prepare();this.#guard();this.#phase='SUBMITTING';
      this.#gate=new AttachmentQuestionSubmitter({...this.#options,context:this.#context,manifest:this.#manifest,
        selectionReceipt:this.#receipt,question:this.#job.question,preparation:this.#preparer,
        exchange:(request,signal)=>this.#request('question_submit',request,signal),
        click:button=>{this.#guard();this.#phase='CLICK_ATTEMPTED';this.#click(button);}});
      await this.#gate.submit();this.#guard();this.#phase='OBSERVING';
      this.#collector=new AttachmentAnswerCollector({...this.#options,ticket:this.#gate.takeObservation(),
        exchange:(request,signal)=>this.#request('answer_complete',request,signal)});
      const answer=await this.#collector.collect();
      pageRequire(this.#state==='ACTIVE'&&answer.state==='RECORDED','ATTACHMENT_COMPLETION_ANSWER_UNRECORDED');
      this.#end('RECORDED','ATTACHMENT_COMPLETION_RECORDED');return this.status();
    }catch(e){this.#end('NEEDS_REVIEW',pageDiagnostic(e));throw pageError(this.#code);}
  }
}
