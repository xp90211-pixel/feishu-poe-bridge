// v9 workflow; the caller owns one already-open port. Registered use is bound by
// the Native acceptance entry to one frozen synthetic case and owner policy.
import {AttachmentCompletionPageRouter} from './attachment-completion-router.mjs';
import {poeTextDom} from './poe-text-dom.mjs';
import {attachmentCanonical} from './attachment-transfer.mjs';
import {pageCopy,pageContext,pageExact,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';
import {FAILURE_CAPABILITY,browserFailureRequest,failureReceiptMatches} from './attachment-failure-contract.mjs';

const MODE='attachment_answer_completion_preview',CAPABILITIES=['attachment_bytes_v1','attachment_upload_intent_v1','attachment_file_selection_v1','attachment_question_submit_v2','attachment_answer_complete_v1'];
const BASE=['v','ok','mode','poe_send_enabled','file_selection_enabled','seq','nonce'];
const ACCEPTANCE_ERRORS=new Set(['ATTACHMENT_ACCEPTANCE_CASE_INVALID','ATTACHMENT_ACCEPTANCE_CASE_EXPIRED',
  'ATTACHMENT_ACCEPTANCE_CASE_CHANGED','ATTACHMENT_ACCEPTANCE_GATEWAY_REQUIRED','ATTACHMENT_ACCEPTANCE_POLICY_CHANGED',
  'ATTACHMENT_ACCEPTANCE_OWNER_REQUIRED','ATTACHMENT_ACCEPTANCE_EXISTING_BUDGET_REQUIRED','ATTACHMENT_ACCEPTANCE_RECORD_CHANGED',
  'ATTACHMENT_ACCEPTANCE_CASE_CONSUMED','ATTACHMENT_SYNTHETIC_CASE_MISMATCH','ATTACHMENT_FIRST_TURN_REQUIRED',
  'POE_TEXT_POLICY_INVALID_OR_EXPIRED','ATTACHMENT_STORE_SCHEMA_UNSUPPORTED',
  'ATTACHMENT_UPLOAD_GRANT_EXPIRED','ATTACHMENT_UPLOAD_GRANT_INVALID',
  'ATTACHMENT_BATCH_EXPIRED','ATTACHMENT_GATEWAY_STALE','ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH',
  'FILE_PDF_PARSER_REQUIRED','FILE_PDF_PARSER_VERSION']);
export class AttachmentCompletionBrowserClient {
  #port;#api;#nonce;#clock;#mono;#schedule;#unschedule;#state='NEW';#code='ATTACHMENT_PAGE_CLIENT_NOT_STARTED';
  #session;#run;#seq=0;#nonces=new Set();#pending=null;#waiters=new Set();#router;#closing=null;#message;#disconnect;
  #wall;#monotonic;#wallEnd;#monoEnd;
  #version=9;#mode=MODE;#capabilities=[...CAPABILITIES];#terminalReply=false;
  #expectedTaskId=null;
  #failureReceipt='NOT_OBTAINED';
  constructor({port,chromeAPI,nonce=()=>crypto.randomUUID(),clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id),fileProfile='txt_v1',expectedTaskId=null}) {
    pageRequire(['txt_v1','pdf_single_v1','png_single_v1'].includes(fileProfile),'ATTACHMENT_PAGE_CLIENT_OPTIONS_INVALID');
    pageRequire(expectedTaskId===null||pageHex(expectedTaskId,32),
      'ATTACHMENT_START_TARGET_INVALID');
    this.#expectedTaskId=expectedTaskId;
    if(fileProfile==='pdf_single_v1'){
      this.#version=11;this.#capabilities=['attachment_pdf_bytes_v1',...CAPABILITIES.slice(1)];
    }
    if(fileProfile==='png_single_v1'){
      this.#version=12;this.#capabilities=['attachment_png_bytes_v1',...CAPABILITIES.slice(1)];
    }
    this.#capabilities.push(FAILURE_CAPABILITY);
    pageRequire(port&&typeof port.postMessage==='function'&&typeof port.disconnect==='function'&&
      ['onMessage','onDisconnect'].every(k=>typeof port[k]?.addListener==='function'&&typeof port[k]?.removeListener==='function')&&
      typeof chromeAPI?.tabs?.get==='function'&&typeof chromeAPI?.scripting?.executeScript==='function',
      'ATTACHMENT_PAGE_CLIENT_OPTIONS_INVALID');
    this.#port=port;this.#api=chromeAPI;this.#nonce=nonce;this.#clock=clock;this.#mono=monotonic;
    this.#schedule=schedule;this.#unschedule=unschedule;
    this.#message=value=>this.#receive(value);this.#disconnect=()=>{void this.#stop('ATTACHMENT_PAGE_CLIENT_DISCONNECTED');};
  }
  status(){return {state:this.#state,code:this.#code,mode:this.#mode,file_selection_enabled:false,poe_send_enabled:false,
    upload_verified:false,browser_failure_receipt:this.#failureReceipt,
    page_cleanup:this.#router?.status().cleanup||'NOT_REQUESTED',route:this.#router?.status()||null};}
  #check() {
    pageRequire(this.#state==='ACTIVE'&&(this.#port||this.#terminalReply),this.#code);
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>0&&Number.isFinite(mono)&&mono>=0,'ATTACHMENT_PAGE_CLIENT_CLOCK_INVALID');
    pageRequire(wall>=this.#wall&&mono>=this.#monotonic,'ATTACHMENT_PAGE_CLIENT_CLOCK_CHANGED');this.#wall=wall;this.#monotonic=mono;
    pageRequire(wall<this.#wallEnd&&mono<this.#monoEnd,'ATTACHMENT_PAGE_CLIENT_EXPIRED');
  }
  #closePort() {
    const port=this.#port;this.#port=null;
    if(this.#pending){const pending=this.#pending;this.#pending=null;pending.reject(pageError(this.#code));}
    if(port) {
      try{port.onMessage.removeListener(this.#message);}catch{}
      try{port.onDisconnect.removeListener(this.#disconnect);}catch{}
      try{port.disconnect();}catch{}
    }
  }
  #stop(code,state='FAILED') {
    if(this.#closing)return this.#closing;
    if(['RECORDED','EMPTY'].includes(this.#state))return Promise.resolve(this.status());
    code=this.#router?.failure()?.code||code;
    this.#state=state;this.#code=code;
    let finish;this.#closing=new Promise(resolve=>{finish=resolve;});
    for(const reject of this.#waiters)reject(pageError(code));this.#waiters.clear();this.#closePort();
    void (async()=>{if(this.#router)await this.#router.cancel();finish(this.status());})();return this.#closing;
  }
  cancel(){return this.#stop('ATTACHMENT_PAGE_CLIENT_CANCELLED','CANCELLED');}
  async #bounded(operation,timeout=5000) {
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>rejectPending(pageError('ATTACHMENT_PAGE_CLIENT_TIMEOUT')),timeout);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#waiters.delete(rejectPending);this.#unschedule(timer);}
  }
  async #pause() {
    let timer;
    try{await this.#bounded(new Promise(resolve=>{timer=this.#schedule(resolve,200);}));}
    finally{this.#unschedule(timer);}
  }
  async #request(action,fields={}) {
    this.#check();pageRequire(this.#port&&!this.#terminalReply&&!this.#pending&&this.#seq<128,'ATTACHMENT_PAGE_CLIENT_REQUEST_INVALID');
    const nonce=this.#nonce();pageRequire(typeof nonce==='string'&&/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(nonce)&&
      !this.#nonces.has(nonce),'ATTACHMENT_PAGE_CLIENT_NONCE_INVALID');
    this.#nonces.add(nonce);const seq=++this.#seq;
    const request={v:this.#version,action,seq,nonce,...(action==='hello'?{}:{session:this.#session,run_id:this.#run}),...fields};
    const timeout=action==='browser_failure'?Math.max(1,Math.min(5000,fields.request.deadline_ms-this.#clock(),
      this.#wallEnd-this.#clock(),this.#monoEnd-this.#mono())):5000;
    const result=await this.#bounded(new Promise((resolve,reject)=>{
      this.#pending={action,nonce,seq,resolve,reject};
      try{this.#port.postMessage(request);}catch{reject(pageError('ATTACHMENT_PAGE_CLIENT_POST_FAILED'));}
    }),timeout);
    this.#check();return result;
  }
  #receive(input) {
    if(!this.#port)return;
    try {
      this.#check();const reply=pageCopy(input),pending=this.#pending;
      pageRequire(reply.v===this.#version&&reply.mode===this.#mode&&reply.poe_send_enabled===false&&reply.file_selection_enabled===false,
        'ATTACHMENT_PAGE_CLIENT_RESPONSE_INVALID');
      if(reply.ok===false&&pageExact(reply,['v','ok','mode','poe_send_enabled','file_selection_enabled','code'])&&
        ACCEPTANCE_ERRORS.has(reply.code))throw pageError(reply.code);
      pageRequire(reply.ok!==false,'ATTACHMENT_PAGE_CLIENT_HOST_REJECTED');
      pageRequire(pending&&reply.ok===true&&reply.nonce===pending.nonce&&reply.seq===pending.seq,
        'ATTACHMENT_PAGE_CLIENT_RESPONSE_MISMATCH');
      const extras={hello:['session','run_id','capabilities'],candidate:['candidate'],start:['offer','job'],frame:['frame'],
        intent:['receipt'],selection_permit:['permit'],selection_result:['receipt'],question_submit:['permit'],answer_complete:['receipt'],
        browser_failure:['receipt'],status:['status']}[pending.action];
      pageRequire(pageExact(reply,[...BASE,...extras]),'ATTACHMENT_PAGE_CLIENT_RESPONSE_INVALID');
      if(pending.action==='hello')pageRequire(pageHex(reply.session,32)&&pageHex(reply.run_id,32)&&
        attachmentCanonical(reply.capabilities)===attachmentCanonical(this.#capabilities),'ATTACHMENT_PAGE_CLIENT_CAPABILITY_INVALID');
      this.#pending=null;
      if(['answer_complete','browser_failure'].includes(pending.action)){
        // The host closes after its final committed receipt. Detach before
        // forwarding it to the page so an expected EOF cannot cancel it.
        this.#terminalReply=true;this.#closePort();
      }
      pending.resolve(reply);
    } catch(e){void this.#stop(pageDiagnostic(e));}
  }
  async #reportFailure(observation,taskId,offer,context){
    if(this.#failureReceipt!=='NOT_OBTAINED')return;
    this.#failureReceipt='NOT_SENT';
    try{
      this.#check();
      if(!this.#port||this.#pending||this.#terminalReply)return;
      if(this.#clock()>=offer.deadline_ms)return;
      const request=browserFailureRequest(observation,offer,context);
      this.#failureReceipt='UNKNOWN'; // One attempt only, including post/ack uncertainty.
      const reply=await this.#request('browser_failure',{task_id:taskId,request});
      if(await failureReceiptMatches(reply.receipt,request))this.#failureReceipt='RECORDED';
    }catch{/* Original page cause survives. Never reconnect or repeat the report. */}
  }
  async #document(candidate,tabId) {
    const tab=await this.#bounded(this.#api.tabs.get(tabId));this.#check();
    pageRequire(tab?.id===tabId&&tab.url===candidate.target_url&&tab.status==='complete','ATTACHMENT_PAGE_CLIENT_TAB_CHANGED');
    const results=await this.#bounded(this.#api.scripting.executeScript({target:{tabId,frameIds:[0]},world:'ISOLATED',
      func:poeTextDom,args:['inspect',{task_id:candidate.task_id,question:candidate.question,history:candidate.history,target_url:candidate.target_url}]}));
    this.#check();pageRequire(Array.isArray(results)&&results.length===1,'ATTACHMENT_PAGE_CLIENT_INSPECTION_INVALID');
    const result=pageCopy(results[0]);
    pageRequire(pageExact(result,['frameId','documentId','result'])&&result.frameId===0&&result.result.ok===true&&
      pageExact(result.result,['ok','target_url','history_hash','empty_draft'])&&result.result.target_url===candidate.target_url&&
      result.result.history_hash===candidate.history_sha256&&result.result.empty_draft===true,'ATTACHMENT_PAGE_CLIENT_HISTORY_UNVERIFIED');
    const context=pageContext({tab_id:tabId,document_id:result.documentId,target_url:candidate.target_url,history_sha256:candidate.history_sha256});
    const again=await this.#bounded(this.#api.tabs.get(tabId));this.#check();
    pageRequire(again?.id===tabId&&again.url===candidate.target_url&&again.status==='complete','ATTACHMENT_PAGE_CLIENT_TAB_CHANGED');return context;
  }
  async run(tabId) {
    pageRequire(this.#state==='NEW'&&Number.isInteger(tabId)&&tabId>0&&tabId<=2147483647,'ATTACHMENT_PAGE_CLIENT_ALREADY_STARTED');
    try {
      this.#state='ACTIVE';this.#code='ATTACHMENT_PAGE_CLIENT_RUNNING';
      this.#wall=this.#clock();this.#monotonic=this.#mono();this.#wallEnd=this.#wall+30000;this.#monoEnd=this.#monotonic+30000;
      this.#port.onMessage.addListener(this.#message);this.#port.onDisconnect.addListener(this.#disconnect);
      const hello=await this.#request('hello',{capabilities:this.#capabilities});this.#session=hello.session;this.#run=hello.run_id;
      const candidate=(await this.#request('candidate')).candidate;
      if(this.#expectedTaskId!==null)pageRequire(candidate?.task_id===this.#expectedTaskId,'ATTACHMENT_START_TASK_CHANGED');
      if(candidate===null){this.#state='EMPTY';this.#code='ATTACHMENT_PAGE_CLIENT_NO_TASK';this.#closePort();return this.status();}
      pageRequire(pageExact(candidate,['task_id','question','history','target_url','history_sha256','parameters','parameter_version'])&&pageHex(candidate.task_id,32)&&
        typeof candidate.question==='string'&&candidate.question.trim()&&Array.from(candidate.question).length<=2000&&
        Array.isArray(candidate.history)&&candidate.history.length===0&&candidate.target_url==='https://poe.com/GPT-5.4-Nano'&&
        pageExact(candidate.parameters,['web_search','verbosity','reasoning_effort'])&&typeof candidate.parameters.web_search==='boolean'&&
        ['low','medium','high'].includes(candidate.parameters.verbosity)&&['none','low','medium','high','xhigh'].includes(candidate.parameters.reasoning_effort)&&
        Number.isInteger(candidate.parameter_version)&&candidate.parameter_version>0&&candidate.parameter_version<=2147483647,
        'ATTACHMENT_PAGE_CLIENT_CANDIDATE_INVALID');
      const context=await this.#document(candidate,tabId);
      const start=await this.#request('start',{task_id:candidate.task_id,...context});
      pageRequire(start.offer?.format===this.#capabilities[0],'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH');
      pageRequire(attachmentCanonical(start.job)===attachmentCanonical({...candidate,tab_id:tabId,document_id:context.document_id}),
        'ATTACHMENT_PAGE_CLIENT_JOB_CHANGED');
      this.#router=new AttachmentCompletionPageRouter({chromeAPI:this.#api,job:start.job,offer:start.offer,current:()=>{this.#check();return true;},
        onFailure:observation=>this.#reportFailure(observation,candidate.task_id,start.offer,context),
        onClose:()=>this.#closePort(),clock:this.#clock,monotonic:this.#mono,schedule:this.#schedule,unschedule:this.#unschedule});
      await this.#bounded(this.#router.start());this.#check();let ended=false;
      for(let seq=0;seq<=12;seq++) {
        const frame=(await this.#request('frame',{task_id:candidate.task_id,transfer_id:start.offer.transfer_id,
          context_id:start.offer.context_id,tab_id:tabId,document_id:context.document_id,frame_seq:seq})).frame;
        await this.#bounded(this.#router.accept(frame));this.#check();
        if(frame.kind==='end'){ended=true;break;}
      }
      pageRequire(ended,'ATTACHMENT_PAGE_CLIENT_TRANSFER_INCOMPLETE');
      for(let step=0;step<5;step++) {
      let intent;
      for(let attempt=0;attempt<150;attempt++) {
        intent=await this.#bounded(this.#router.pullIntent());this.#check();if(intent)break;await this.#pause();
      }
      pageRequire(intent,'ATTACHMENT_PAGE_CLIENT_INTENT_TIMEOUT');
      const {action,request}=intent;
      pageRequire(action===['intent','selection_permit','selection_result','question_submit','answer_complete'][step],'ATTACHMENT_PAGE_CLIENT_SELECTION_ORDER_INVALID');
      const response=await this.#request(action,{task_id:candidate.task_id,request});
      const receipt=['selection_permit','question_submit'].includes(action)?response.permit:response.receipt;
      await this.#bounded(this.#router.receipt(receipt));
      }
      pageRequire(this.#router.status().state==='RECORDED','ATTACHMENT_PAGE_CLIENT_RECEIPT_FAILED');
      this.#state='RECORDED';this.#code='ATTACHMENT_PAGE_CLIENT_RECORDED';return this.status();
    } catch(e) {
      const code=pageDiagnostic(e);await this.#stop(code);throw pageError(this.#state==='RECORDED'?code:this.#code);
    }
  }
}
