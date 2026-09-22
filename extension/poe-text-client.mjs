import {validAttachmentFollowup} from './attachment-followup-contract.mjs';
import {DEFAULT_TEXT_BOT,MULTI_TEXT_CAPABILITY,textChannel,validTextBotIds} from './poe-text-channels.mjs';
const CHAT=/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/;
const HEX=/^[0-9a-f]{32}$/,HASH=/^[0-9a-f]{64}$/,DOC=/^[a-zA-Z0-9-]{1,80}$/,MID=/^message-[1-9][0-9]{0,23}$/;
const envelope=['v','ok','nonce','seq','mode','poe_send_enabled'];
const exact=(v,keys)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k));
const error=code=>Object.assign(new Error(code),{code});
const safe=code=>typeof code==='string'&&/^[A-Z][A-Z0-9_]{0,63}$/.test(code)?code:'POE_EXECUTION_FAILED';
export const validParameters=p=>exact(p,['web_search','verbosity','reasoning_effort'])&&typeof p.web_search==='boolean'&&
  ['low','medium','high'].includes(p.verbosity)&&['none','low','medium','high','xhigh'].includes(p.reasoning_effort);
const parameterKeys=['web_search','verbosity','reasoning_effort'];
const sameParameters=(a,b)=>validParameters(a)&&validParameters(b)&&parameterKeys.every(k=>a[k]===b[k]);
export function validTextJob(job,now,parametersEnabled=false,botIds=[DEFAULT_TEXT_BOT]) {
  if(!validTextBotIds(botIds)||!job||!botIds.includes(job.bot_id))return false;
  if(job&&Object.hasOwn(job,'attachment_followup')) {
    const {attachment_followup,...plain}=job;
    return job.bot_id===DEFAULT_TEXT_BOT&&parametersEnabled&&validTextJob(plain,now,true,botIds)&&validAttachmentFollowup(attachment_followup,plain);
  }
  const profile=textChannel(job.bot_id);
  const hasParameters=parametersEnabled&&profile.parameters;
  if(!exact(job,['mode','task_id','lease','deadline_ms','bot_id','entry_url','target_url','question','history',
    ...(hasParameters?['parameters','parameter_version']:[])])||
    hasParameters&&(!validParameters(job.parameters)||!Number.isInteger(job.parameter_version)||job.parameter_version<1||job.parameter_version>2147483647)||
    job.mode!=='poe_owner_text'||!HEX.test(job.task_id)||!HEX.test(job.lease)||job.entry_url!==profile.url||
    !Number.isSafeInteger(job.deadline_ms)||job.deadline_ms<=now||job.deadline_ms>now+185000||
    typeof job.question!=='string'||!job.question.trim()||Array.from(job.question).length>2000||/[\x00-\x08\x0b-\x1f]/.test(job.question)||
    Array.from(job.question).some(c=>c.length===1&&c.charCodeAt(0)>=0xd800&&c.charCodeAt(0)<=0xdfff)||
    !Array.isArray(job.history)||job.history.length>=10)return false;
  if(job.history.length===0?job.target_url!==profile.url:!CHAT.test(job.target_url))return false;
  const ids=new Set();
  for(const turn of job.history) {
    if(!exact(turn,['user_message_id','assistant_message_id','question_hash','answer_hash'])||!HASH.test(turn.question_hash)||!HASH.test(turn.answer_hash))return false;
    for(const key of ['user_message_id','assistant_message_id']) {
      if(!MID.test(turn[key])||ids.has(turn[key]))return false;ids.add(turn[key]);
    }
  }
  return true;
}
export class OwnerTextClient {
  constructor({connect,invoke,preparePage,nonce=()=>crypto.randomUUID(),clock=()=>Date.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),cancel=id=>clearTimeout(id),pause=ms=>new Promise(r=>setTimeout(r,ms)),parametersEnabled=false,multiModelEnabled=false,attachmentRefreshEnabled=false}) {
    if(typeof parametersEnabled!=='boolean'||typeof multiModelEnabled!=='boolean'||typeof attachmentRefreshEnabled!=='boolean'||
      attachmentRefreshEnabled&&!parametersEnabled)throw error('POE_PARAMETERS_MODE_INVALID');
    this.parametersEnabled=parametersEnabled;
    this.attachmentRefreshEnabled=attachmentRefreshEnabled;this.hostRefreshSupport=false;
    this.multiModelEnabled=multiModelEnabled;this.botIds=[DEFAULT_TEXT_BOT];
    Object.assign(this,{connect,invoke,preparePage,nonce,clock,schedule,cancel,pause});
    this.port=null;this.pending=null;this.timer=null;this.generation=0;this.sequence=0;
    this.session=null;this.runId=null;this.documentId=null;this.tabId=null;this.job=null;
    this.state='stopped';this.code='NOT_CONNECTED';this.completed=0;this.maxMessages=null;this.expiresAt=null;this.claimAction='claim';
  }
  status() {return {ok:['ready','executing','completed'].includes(this.state),state:this.state,code:this.code,mode:'poe_owner_text',
    poe_send_enabled:true,completed:this.completed,max_messages:this.maxMessages,expires_at:this.expiresAt};}
  stop(code='STOPPED') {
    ++this.generation;
    const port=this.port;this.port=null;
    if(this.timer!==null)this.cancel(this.timer);this.timer=null;
    if(this.pending){this.cancel(this.pending.timer);this.pending.reject(error(code));this.pending=null;}
    if(this.job&&this.documentId) {
      try{Promise.resolve(this.invoke(this.tabId,this.documentId,'cancel',this.domArgs(this.job))).catch(()=>{});}catch{}
    }
    this.job=null;this.session=null;this.runId=null;
    this.state=code==='POE_TEXT_MESSAGE_LIMIT_REACHED'?'completed':code==='STOPPED'?'stopped':'failed';this.code=safe(code);
    if(port){try{port.disconnect();}catch{}}
    return this.status();
  }
  async start(tabId,{resumeUnsubmitted=false,expectedBotId=null}={}) {
    if(this.port)return this.status();
    if(!Number.isInteger(tabId)||tabId<1)return this.stop('OPEN_POE_TAB_FIRST');
    if(expectedBotId!==null&&!textChannel(expectedBotId))return this.stop('POE_TEXT_BOT_UNAVAILABLE');
    const generation=++this.generation;
    this.tabId=tabId;this.documentId=null;this.sequence=0;this.completed=0;
    this.claimAction=resumeUnsubmitted===true?'resume_unsubmitted':'claim';this.state='connecting';this.code='CONNECTING';
    try{
      const port=this.connect();this.port=port;
      port.onMessage.addListener(reply=>{if(this.port===port)this.receive(reply);});
      port.onDisconnect.addListener(()=>{if(this.port===port)this.stop('HOST_DISCONNECTED');});
      const capabilities=[...(this.parametersEnabled?['poe_parameters_v1']:[]),...(this.multiModelEnabled?[MULTI_TEXT_CAPABILITY]:[]),
        ...(this.attachmentRefreshEnabled?['poe_attachment_followup_v2']:[])];
      const reply=await this.request('hello',capabilities.length?{capabilities}:{});
      if(generation!==this.generation)return this.status();
      if(this.parametersEnabled&&reply.parameter_support!==true)throw error('POE_TEXT_GATEWAY_UPDATE_REQUIRED');
      if(this.multiModelEnabled&&!validTextBotIds(reply.text_bot_ids))throw error('POE_TEXT_GATEWAY_UPDATE_REQUIRED');
      if(this.attachmentRefreshEnabled&&typeof reply.attachment_refresh_support!=='boolean')throw error('POE_TEXT_GATEWAY_UPDATE_REQUIRED');
      if(!exact(reply,[...envelope,'session','run_id','max_messages','expires_at',...(this.parametersEnabled?['parameter_support']:[]),
        ...(this.multiModelEnabled?['text_bot_ids']:[]),...(this.attachmentRefreshEnabled?['attachment_refresh_support']:[])])||!HEX.test(reply.session)||!HEX.test(reply.run_id)||
        !Number.isInteger(reply.max_messages)||reply.max_messages<1||reply.max_messages>50||
        !Number.isFinite(reply.expires_at)||reply.expires_at*1000<=this.clock())throw error('INVALID_HOST_RESPONSE');
      this.session=reply.session;this.runId=reply.run_id;this.maxMessages=reply.max_messages;this.expiresAt=reply.expires_at;
      this.botIds=this.multiModelEnabled?[...reply.text_bot_ids]:[DEFAULT_TEXT_BOT];
      this.hostRefreshSupport=this.attachmentRefreshEnabled&&reply.attachment_refresh_support;
      if(expectedBotId!==null&&!this.botIds.includes(expectedBotId))throw error('POE_TEXT_BOT_NOT_ENABLED');
      this.state='ready';this.code='POE_TEXT_READY';this.scheduleStep(generation,0);return this.status();
    }catch(e){return generation===this.generation?this.stop(safe(e.code)):this.status();}
  }
  scheduleStep(generation,ms=1000){this.timer=this.schedule(()=>{if(generation===this.generation)this.step();},ms);}
  request(action,body={}) {
    if(!this.port||this.pending)return Promise.reject(error('REQUEST_NOT_READY'));
    const nonce=this.nonce(),seq=++this.sequence;
    return new Promise((resolve,reject)=>{
      const timer=this.schedule(()=>this.stop('HOST_REQUEST_TIMED_OUT'),10000);
      this.pending={nonce,seq,timer,resolve,reject};
      try{this.port.postMessage({v:4,action,nonce,seq,...(action==='hello'?{}:{session:this.session,run_id:this.runId}),...body});}
      catch{this.stop('HOST_DISCONNECTED');}
    });
  }
  receive(reply) {
    const p=this.pending;
    if(!p||!reply||reply.v!==4||reply.nonce!==p.nonce||reply.seq!==p.seq||reply.mode!=='poe_owner_text'||reply.poe_send_enabled!==true||typeof reply.ok!=='boolean') {
      this.stop('INVALID_HOST_RESPONSE');return;
    }
    this.cancel(p.timer);this.pending=null;
    if(reply.ok)p.resolve(reply);else p.reject(error(safe(reply.code)));
  }
  domArgs(job){return {task_id:job.task_id,question:job.question,target_url:job.target_url,history:job.history,
    ...(this.multiModelEnabled?{bot_id:job.bot_id,entry_url:job.entry_url,allowed_bot_ids:[...this.botIds]}:{}),
    ...(job.attachment_followup?{attachment_followup:job.attachment_followup}:{}),
    ...(Object.hasOwn(job,'parameters')?{parameters:job.parameters,parameter_version:job.parameter_version}:{})};}
  async step() {
    this.timer=null;
    if(!this.port||this.state!=='ready')return;
    const generation=this.generation;
    try{
      const action=this.claimAction,reply=await this.request(action);
      if(generation!==this.generation)return;
      if(!exact(reply,[...envelope,'job','available','blocked'])||typeof reply.available!=='boolean'||typeof reply.blocked!=='boolean')throw error('INVALID_HOST_RESPONSE');
      if(reply.job===null) {
        if(action==='resume_unsubmitted')throw error('POE_RESUME_NOT_AVAILABLE');
        if(reply.blocked)throw error('POE_TEXT_REVIEW_REQUIRED');
        if(!reply.available){this.stop('POE_TEXT_MESSAGE_LIMIT_REACHED');return;}
        this.scheduleStep(generation);return;
      }
      if(reply.blocked||!validTextJob(reply.job,this.clock(),this.parametersEnabled,this.botIds))throw error('INVALID_POE_JOB');
      if(reply.job.attachment_followup?.format==='attachment_text_followup_v2'&&
        (!this.attachmentRefreshEnabled||!this.hostRefreshSupport))throw error('POE_TEXT_GATEWAY_UPDATE_REQUIRED');
      this.job=reply.job;this.documentId=null;this.state='executing';this.code='POE_TEXT_EXECUTING';
      await this.execute(reply.job,generation);
      if(generation!==this.generation)return;
      this.job=null;++this.completed;this.claimAction='claim';this.state='ready';this.code='POE_TEXT_READY';this.scheduleStep(generation);
    }catch(e){
      if(generation!==this.generation)return;
      const code=safe(e.code);
      if(this.port&&!this.pending&&this.job) {
        try{await this.request('fail',{task_id:this.job.task_id,lease:this.job.lease,code});}catch{}
      }
      if(generation===this.generation)this.stop(code);
    }
  }
  async execute(job,generation) {
    const hasParameters=Object.hasOwn(job,'parameters');
    const current=()=>{
      if(generation!==this.generation||!this.port)throw error('POE_STOPPED');
      if(this.clock()>=job.deadline_ms-2000)throw error('POE_ANSWER_TIMED_OUT');
    };
    const args=this.domArgs(job),base={task_id:job.task_id,lease:job.lease};
    await this.preparePage(this.tabId,job.target_url,async()=>{
      current();const value=await this.invoke(this.tabId,null,'guard',args);current();return value?.result;
    },current,this.botIds);
    current();
    const dom=async(action,extra={})=>{
      current();const value=await this.invoke(this.tabId,this.documentId,action,{...args,...extra});current();
      if(!value||typeof value.documentId!=='string'||!DOC.test(value.documentId)||this.documentId!==null&&value.documentId!==this.documentId)throw error('POE_DOCUMENT_CHANGED');
      if(value.result?.ok!==true)throw error(safe(value.result?.code));
      this.documentId=value.documentId;return value.result;
    };
    const host=async(action,more,keys)=>{
      current();const reply=await this.request(action,{...base,document_id:this.documentId,...more});current();
      if(!exact(reply,[...envelope,...keys]))throw error('INVALID_HOST_RESPONSE');return reply;
    };
    let context,waitingFor;
    for(let i=0;i<60;i++) {
      try{context=await dom('inspect');break;}catch(e){
        if(!['POE_PAGE_LOADING','POE_PAGE_NOT_VISIBLE'].includes(e.code))throw e;
        // tabs.update(active:true) does not prove the document is visible yet.
        // Only this initial read-only inspection may wait; no page action or
        // submission is retried, and cancellation/deadline checks still apply.
        waitingFor=e.code;
      }
      await this.pause(250);current();
    }
    if(!context)throw error(waitingFor==='POE_PAGE_NOT_VISIBLE'?waitingFor:'POE_PAGE_LOADING_TIMED_OUT');
    if(context.target_url!==job.target_url||context.empty_draft!==true||!HASH.test(context.history_hash))throw error('POE_PREPARE_CHANGED');
    const attachmentEvidence=proof=>{
      if(!job.attachment_followup)return {};
      if(!proof.attachment_evidence||this.documentId!==job.attachment_followup.document_id||this.tabId!==job.attachment_followup.tab_id)
        throw error('POE_ATTACHMENT_FOLLOWUP_EVIDENCE_REQUIRED');
      return {attachment_evidence:proof.attachment_evidence};
    };
    const prepared=await host('prepare',{tab_id:this.tabId,target_url:job.target_url,history_hash:context.history_hash,empty_draft:true,
      ...attachmentEvidence(context)},['prepared']);
    if(prepared.prepared!==true)throw error('INVALID_HOST_RESPONSE');
    const readback=proof=>{
      if(proof.parameter_version!==job.parameter_version||!sameParameters(proof.parameters,job.parameters))throw error('POE_PARAMETERS_READBACK_MISMATCH');
      return {parameters:proof.parameters,parameter_version:proof.parameter_version};
    };
    if(hasParameters) {
      await dom('parameters_open');
      let panel;
      for(let i=0;i<20;i++) {
        panel=await dom('parameters_read');
        if(panel.panel_ready===true)break;await this.pause(250);
      }
      if(panel?.panel_ready!==true)throw error('POE_PARAMETERS_PANEL_UNAVAILABLE');
      for(const parameter of parameterKeys)await dom('parameters_set',{parameter});
      let stableAt=null,verified=null;
      for(let i=0;i<20;i++) {
        const proof=await dom('parameters_read');
        if(proof.verified===true&&sameParameters(proof.parameters,job.parameters)) {
          if(stableAt===null)stableAt=this.clock();
          if(this.clock()-stableAt>=500){verified=readback(proof);break;}
        }else stableAt=null;
        await this.pause(250);
      }
      if(!verified)throw error('POE_PARAMETERS_READBACK_MISMATCH');
      const ack=await host('parameters_checked',verified,['parameters_verified']);
      if(ack.parameters_verified!==true)throw error('INVALID_HOST_RESPONSE');
    }
    await dom('fill');let ready;
    for(let i=0;i<10;i++) {
      ready=await dom('ready');
      if(ready.target_url!==job.target_url||ready.question!==job.question)throw error('POE_DRAFT_MISMATCH');
      if(hasParameters)readback(ready);
      if(ready.send_enabled===true)break;await this.pause(250);
    }
    if(ready?.send_enabled!==true)throw error('POE_SEND_NOT_ENABLED');
    const intent=await host('submit_intent',{target_url:job.target_url,question:job.question,
      ...attachmentEvidence(ready),
      ...(hasParameters?readback(ready):{})},['permit']);
    if(!HEX.test(intent.permit))throw error('INVALID_HOST_RESPONSE');
    let submittedClick=false;
    for(let i=0;i<(hasParameters?12:1);i++) {
      const result=await dom('submit',{permit:intent.permit});
      if(result.clicked===true){submittedClick=true;break;}
      if(!hasParameters||result.clicked!==false||result.closing!==true)throw error('POE_SUBMISSION_UNKNOWN');
      await this.pause(250);
    }
    if(!submittedClick)throw error('POE_PARAMETERS_PANEL_NOT_CLOSED');
    let observed=false,stable=null;
    while(true) {
      const proof=await dom('observe');
      if(proof.submitted===true) {
        observed=true;
        if(!CHAT.test(proof.chat_url)||!MID.test(proof.user_message_id))throw error('POE_ANSWER_ASSOCIATION_REJECTED');
        if(proof.complete===true) {
          const key=JSON.stringify([proof.chat_url,proof.user_message_id,proof.assistant_message_id,proof.answer,proof.data_complete]);
          if(stable?.key===key&&this.clock()-stable.at>=1000) {
            // SUBMIT_INTENT already records the potentially sent question.
            // Persist message IDs only after the completed pair stabilizes.
            const submitted={chat_url:proof.chat_url,user_message_id:proof.user_message_id};
            const ack=await host('submitted',submitted,['submitted']);
            if(ack.submitted!==true)throw error('INVALID_HOST_RESPONSE');
            const done=await host('complete',{...submitted,assistant_message_id:proof.assistant_message_id,answer:proof.answer,data_complete:proof.data_complete},['completed']);
            if(done.completed!==true)throw error('INVALID_HOST_RESPONSE');return;
          }
          if(stable?.key!==key)stable={key,at:this.clock()};
        }else stable=null;
      }else{if(observed)throw error('POE_SUBMISSION_EVIDENCE_LOST');stable=null;}
      await this.pause(500);
    }
  }
}
