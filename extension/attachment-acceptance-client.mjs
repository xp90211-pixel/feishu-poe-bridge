import {AttachmentCompletionBrowserClient} from './attachment-completion-browser-client.mjs';
import {pageDiagnostic,pageRequire} from './attachment-page-protocol.mjs';
import {AttachmentAcceptanceJournal,restoredAcceptanceDiagnostic} from './attachment-acceptance-journal.mjs';
import {validAttachmentStartTarget} from './attachment-start-target.mjs';

// One deliberate run from the popup or a bound Native command. The case journal remains authoritative
// across service-worker restart; this controller never retries a workflow.
export class AttachmentAcceptanceClient {
  #api;#connect;#other;#factory;#clock;#work=null;#used=false;#generation=0;
  #state='IDLE';#code='ATTACHMENT_ACCEPTANCE_NOT_STARTED';
  #journal;#diagnosticFailed=false;
  constructor({chromeAPI,connect,otherActive=()=>false,clock=()=>Date.now(),workflowFactory=options=>new AttachmentCompletionBrowserClient(options),
    journal=chromeAPI?.storage?.local?new AttachmentAcceptanceJournal({storage:chromeAPI.storage.local}):null}) {
    this.#api=chromeAPI;this.#connect=connect;this.#other=otherActive;this.#factory=workflowFactory;
    this.#journal=journal;this.#clock=clock;
  }
  get busy(){return ['STARTING','RUNNING'].includes(this.#state);}
  status(){return {ok:['RUNNING','RECORDED','EMPTY'].includes(this.#state),state:this.#state,code:this.#code,
    mode:'synthetic_attachment_acceptance',poe_send_enabled:this.#state==='RUNNING',
    automatic_retry:false,workflow:this.#work?.status()||null,
    ...(this.#diagnosticFailed?{diagnostic_code:'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE'}:{})};}
  async runtimeInfo(){
    const base={mode:'attachment_runtime_diagnostic',client_version:'1.0.24',storage_verified:false,
      poe_send_enabled:false,file_selection_enabled:false};
    if(this.busy)return {ok:false,code:'ATTACHMENT_RUNTIME_BUSY',...base};
    try {
      pageRequire(typeof this.#journal?.probe==='function','ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
      return {ok:true,code:'ATTACHMENT_RUNTIME_READY',...base,...await this.#journal.probe()};
    }catch{return {ok:false,code:'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE',...base};}
  }
  async #save(){
    pageRequire(this.#journal,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
    await this.#journal.save(this.status());
  }
  async #saveTerminal(){try{await this.#save();}catch{this.#diagnosticFailed=true;}}
  async statusForPopup(){
    if(this.#state!=='IDLE'||this.#used)return this.status();
    try {
      pageRequire(this.#journal,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
      const saved=await this.#journal.read();
      if(this.#state!=='IDLE'||this.#used)return this.status();
      return saved?restoredAcceptanceDiagnostic(saved):this.status();
    }catch{return {...this.status(),ok:false,state:'NEEDS_REVIEW',code:'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE'};}
  }
  async start({fileProfile='txt_v1'}={}){return this.#start({fileProfile});}
  async startBoundPng(target,deadlineMs){
    return this.startBoundAttachment(target,deadlineMs,'png_single_v1');
  }
  async startBoundAttachment(target,deadlineMs,fileProfile){
    if(!['txt_v1','pdf_single_v1','png_single_v1'].includes(fileProfile)||!validAttachmentStartTarget(target))
      return {ok:false,code:'ATTACHMENT_START_TARGET_INVALID'};
    if(!Number.isSafeInteger(deadlineMs)||deadlineMs<=this.#clock()||deadlineMs>this.#clock()+120000)
      return {ok:false,code:'DEV_COMMAND_EXPIRED'};
    return this.#start({fileProfile,target:structuredClone(target),deadlineMs});
  }
  async #start({fileProfile,target=null,deadlineMs=null}){
    if(!['txt_v1','pdf_single_v1','png_single_v1'].includes(fileProfile))return {ok:false,code:'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH'};
    if(this.busy||this.#used)return {ok:false,code:'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED',state:this.#state};
    if(this.#other())return {ok:false,code:'STOP_OTHER_EXECUTOR_FIRST'};
    const generation=++this.#generation;this.#state='STARTING';this.#code='ATTACHMENT_ACCEPTANCE_STARTING';
    let port=null;
    try {
      const tabs=target?[await this.#api.tabs.get(target.tab_id)]:await this.#api.tabs.query({active:true,lastFocusedWindow:true});
      if(generation!==this.#generation)return this.status();
      const tab=tabs.length===1?tabs[0]:null;
      if(!tab||!Number.isInteger(tab.id)||tab.id<=0||tab.url!=='https://poe.com/GPT-5.4-Nano'||tab.status!=='complete'||
        target&&(tab.id!==target.tab_id||tab.url!==target.url||tab.incognito)){
        this.#state='IDLE';this.#code='OPEN_EMPTY_NANO_PAGE_REQUIRED';return this.status();
      }
      if(this.#other()){this.#state='IDLE';this.#code='STOP_OTHER_EXECUTOR_FIRST';return this.status();}
      this.#used=true;this.#work=null;
      // A worker exit after this write must never look like "not started".
      // A failed or uncertain write stops before opening the Native port.
      await this.#save();
      if(generation!==this.#generation)return this.status();
      if(target)pageRequire(this.#clock()<deadlineMs,'DEV_COMMAND_EXPIRED');
      port=this.#connect();
      this.#work=this.#factory({port,chromeAPI:this.#api,...(fileProfile!=='txt_v1'?{fileProfile}:{}),
        ...(target?{expectedTaskId:target.task_id}:{})});
      this.#state='RUNNING';this.#code='ATTACHMENT_ACCEPTANCE_RUNNING';
      const operation=this.#work.run(tab.id);
      void Promise.resolve(operation).then(async result=>{
        if(generation!==this.#generation)return;
        this.#state=result.state;this.#code=result.code;
        // EMPTY means no candidate was leased or transferred. A future queued
        // case can be started deliberately; failures stay closed for review.
        if(result.state==='EMPTY')this.#used=false;
        await this.#saveTerminal();
      }).catch(async error=>{
        if(generation!==this.#generation)return;
        this.#state='FAILED';this.#code=pageDiagnostic(error);
        await this.#saveTerminal();
      });
      return this.status();
    } catch(error) {
      if(port&&!this.#work)try{port.disconnect();}catch{}
      if(this.#work)try{await this.#work.cancel();}catch{}
      if(generation===this.#generation){this.#state='FAILED';this.#code=pageDiagnostic(error);}
      await this.#saveTerminal();
      return this.status();
    }
  }
  async stop(){
    if(!this.busy)return this.status();
    ++this.#generation;this.#state='CANCELLED';this.#code='ATTACHMENT_ACCEPTANCE_CANCELLED';
    if(this.#work)await this.#work.cancel();
    await this.#saveTerminal();
    return this.status();
  }
}
