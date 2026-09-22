// Explicit v3 owner-only Poe test client. No automatic retry or reconnection.
const HEX = /^[0-9a-f]{32}$/;
const DOC = /^[a-zA-Z0-9-]{1,80}$/;
const ENTRY = 'https://poe.com/GPT-5.4-Nano';
const QUESTION = '3+5 等于几？只回复数字，不要联网搜索。';
const envelope = ['v','ok','nonce','seq','mode','poe_send_enabled'];
const exact = (v, keys) => v && typeof v === 'object' && !Array.isArray(v) &&
  Object.keys(v).length === keys.length && keys.every(k=>Object.hasOwn(v,k));
const error = code => Object.assign(new Error(code),{code});
const safeCode = code => typeof code === 'string' && /^[A-Z][A-Z0-9_]{0,63}$/.test(code) ? code : 'POE_EXECUTION_FAILED';
export function validPoeJob(job, now) {
  return exact(job,['mode','task_id','lease','deadline_ms','bot_id','entry_url','question']) &&
    job.mode === 'poe_text_test' && typeof job.task_id === 'string' && HEX.test(job.task_id) &&
    typeof job.lease === 'string' && HEX.test(job.lease) && job.bot_id === 'GPT-5.4-Nano' &&
    job.entry_url === ENTRY && job.question === QUESTION && Number.isSafeInteger(job.deadline_ms) &&
    now < job.deadline_ms && job.deadline_ms <= now+185000;
}
export class PoeTextClient {
  constructor({connect,invoke,nonce=()=>crypto.randomUUID(),clock=()=>Date.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),cancel=id=>clearTimeout(id),pause=ms=>new Promise(r=>setTimeout(r,ms))}) {
    Object.assign(this,{connect,invoke,nonce,clock,schedule,cancel,pause});
    this.port=null; this.pending=null; this.timer=null; this.generation=0; this.sequence=0;
    this.session=null; this.runId=null; this.documentId=null; this.tabId=null; this.job=null;
    this.state='stopped'; this.code='NOT_CONNECTED'; this.completed=0; this.claimAction='claim';
  }
  status() { return {ok:['ready','completed'].includes(this.state),state:this.state,code:this.code,
    mode:'poe_text_test',poe_send_enabled:true,completed:this.completed}; }
  stop(code='STOPPED') {
    ++this.generation;
    const port=this.port; this.port=null;
    if(this.timer!==null) this.cancel(this.timer);
    this.timer=null;
    if(this.pending) { this.cancel(this.pending.timer); this.pending.reject(error(code)); this.pending=null; }
    if(this.job && this.documentId) {
      try {Promise.resolve(this.invoke(this.tabId,this.documentId,'cancel',{task_id:this.job.task_id,question:QUESTION})).catch(()=>{});} catch {}
    }
    this.job=null; this.session=null; this.runId=null;
    this.state=code==='POE_TEST_COMPLETE'?'completed':code==='STOPPED'?'stopped':'failed';
    this.code=safeCode(code);
    if(port) { try { port.disconnect(); } catch {} }
    return this.status();
  }
  async start(tabId,{resumeUnsubmitted=false}={}) {
    if(this.port) return this.status();
    if(!Number.isInteger(tabId)||tabId<1) return this.stop('OPEN_BLANK_POE_TEST_TAB');
    const generation=++this.generation;
    this.tabId=tabId; this.documentId=null; this.sequence=0; this.completed=0;
    this.claimAction=resumeUnsubmitted===true?'resume_unsubmitted':'claim';
    this.state='connecting'; this.code='CONNECTING';
    try {
      const port=this.connect(); this.port=port;
      port.onMessage.addListener(reply=>{if(this.port===port)this.receive(reply);});
      port.onDisconnect.addListener(()=>{if(this.port===port)this.stop('HOST_DISCONNECTED');});
      const reply=await this.request('hello');
      if(generation!==this.generation)return this.status();
      if(!exact(reply,[...envelope,'session','run_id'])||!HEX.test(reply.session)||!HEX.test(reply.run_id))throw error('INVALID_HOST_RESPONSE');
      this.session=reply.session; this.runId=reply.run_id;
      this.state='ready'; this.code='POE_TEST_READY';
      this.timer=this.schedule(()=>{if(generation===this.generation)this.step();},0);
      return this.status();
    } catch(e) { return generation===this.generation?this.stop(safeCode(e.code)):this.status(); }
  }
  request(action,body={}) {
    if(!this.port||this.pending)return Promise.reject(error('REQUEST_NOT_READY'));
    const nonce=this.nonce(),seq=++this.sequence;
    const message={v:3,action,nonce,seq,...(action==='hello'?{}:{session:this.session,run_id:this.runId}),...body};
    return new Promise((resolve,reject)=>{
      const timer=this.schedule(()=>this.stop('HOST_REQUEST_TIMED_OUT'),10000);
      this.pending={nonce,seq,timer,resolve,reject};
      try {this.port.postMessage(message);} catch {this.stop('HOST_DISCONNECTED');}
    });
  }
  receive(reply) {
    const p=this.pending;
    if(!p||!reply||reply.v!==3||reply.nonce!==p.nonce||reply.seq!==p.seq||reply.mode!=='poe_text_test'||
      reply.poe_send_enabled!==true||typeof reply.ok!=='boolean') {this.stop('INVALID_HOST_RESPONSE');return;}
    this.cancel(p.timer); this.pending=null;
    if(reply.ok)p.resolve(reply);else p.reject(error(safeCode(reply.code)));
  }
  async step() {
    this.timer=null;
    if(!this.port||this.state!=='ready')return;
    const generation=this.generation;
    try {
      const action=this.claimAction;
      const reply=await this.request(action);
      if(generation!==this.generation)return;
      if(!exact(reply,[...envelope,'job']))throw error('INVALID_HOST_RESPONSE');
      if(reply.job===null) {
        if(action==='resume_unsubmitted')throw error('POE_RESUME_NOT_AVAILABLE');
        this.timer=this.schedule(()=>{if(generation===this.generation)this.step();},1000);return;
      }
      if(!validPoeJob(reply.job,this.clock()))throw error('INVALID_POE_JOB');
      this.job=reply.job;
      await this.execute(reply.job,generation);
      if(generation!==this.generation)return;
      this.job=null; ++this.completed; this.stop('POE_TEST_COMPLETE');
    } catch(e) {if(generation===this.generation)this.stop(safeCode(e.code));}
  }
  async execute(job,generation) {
    const current=()=>{
      if(generation!==this.generation||!this.port)throw error('POE_STOPPED');
      if(this.clock()>=job.deadline_ms-2000)throw error('POE_ANSWER_TIMED_OUT');
    };
    const base={task_id:job.task_id,lease:job.lease};
    const dom=async(action,more={})=>{
      current();
      const value=await this.invoke(this.tabId,this.documentId,action,{task_id:job.task_id,question:job.question,...more});
      current();
      if(!value||typeof value.documentId!=='string'||!DOC.test(value.documentId)||this.documentId!==null&&value.documentId!==this.documentId)throw error('POE_DOCUMENT_CHANGED');
      if(value.result?.ok!==true)throw error(safeCode(value.result?.code));
      this.documentId=value.documentId;
      return value.result;
    };
    const host=async(action,more,keys)=>{
      current();
      const response=await this.request(action,{...base,document_id:this.documentId,...more});
      current();
      if(!exact(response,[...envelope,...keys]))throw error('INVALID_HOST_RESPONSE');
      return response;
    };
    const context=await dom('inspect');
    if(context.entry_url!==ENTRY||context.empty_chat!==true||context.empty_draft!==true)throw error('POE_PREPARE_CHANGED');
    const prepared=await host('prepare',{tab_id:this.tabId,entry_url:ENTRY,empty_chat:true,empty_draft:true},['prepared']);
    if(prepared.prepared!==true)throw error('INVALID_HOST_RESPONSE');
    await dom('fill');
    let ready=null;
    for(let i=0;i<10;i++) {
      ready=await dom('ready');
      if(ready.entry_url!==ENTRY||ready.question!==QUESTION)throw error('POE_DRAFT_MISMATCH');
      if(ready.send_enabled===true)break;
      await this.pause(250);
    }
    if(ready?.send_enabled!==true)throw error('POE_SEND_NOT_ENABLED');
    const intent=await host('submit_intent',{entry_url:ENTRY,question:QUESTION},['permit']);
    if(!HEX.test(intent.permit))throw error('INVALID_HOST_RESPONSE');
    const sent=await dom('submit',{permit:intent.permit});
    if(sent.clicked!==true)throw error('POE_SUBMISSION_UNKNOWN');
    let submitted=null,stable=null;
    while(true) {
      const proof=await dom('observe');
      if(proof.submitted===true) {
        if(!submitted) {
          const ack=await host('submitted',{chat_url:proof.chat_url,user_message_id:proof.user_message_id},['submitted']);
          if(ack.submitted!==true)throw error('INVALID_HOST_RESPONSE');
          submitted={chat_url:proof.chat_url,user_message_id:proof.user_message_id};
        } else if(submitted.chat_url!==proof.chat_url||submitted.user_message_id!==proof.user_message_id)throw error('POE_ANSWER_ASSOCIATION_REJECTED');
        if(proof.complete===true) {
          const key=JSON.stringify([proof.chat_url,proof.user_message_id,proof.assistant_message_id,proof.answer,proof.data_complete]);
          if(stable?.key===key&&this.clock()-stable.at>=1000) {
            const done=await host('complete',{...submitted,assistant_message_id:proof.assistant_message_id,
              answer:proof.answer,data_complete:proof.data_complete},['completed']);
            if(done.completed!==true)throw error('INVALID_HOST_RESPONSE');
            return;
          }
          if(stable?.key!==key)stable={key,at:this.clock()};
        }else stable=null;
      }else {if(submitted)throw error('POE_SUBMISSION_EVIDENCE_LOST');stable=null;}
      await this.pause(500);
    }
  }
}
