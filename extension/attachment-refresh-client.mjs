import {inspectAttachmentRefresh,validRefreshJob,validRefreshParams,REFRESH_ACTION,REFRESH_MODE,REFRESH_CAPABILITY,REFRESH_PAGE_CODE} from './attachment-refresh-browser.mjs';
const exact=(v,keys)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k));
const failure=code=>Object.assign(new Error(code),{code});
const safe=code=>typeof code==='string'&&/^[A-Z][A-Z0-9_]{0,63}$/.test(code)?code:'ATTACHMENT_REFRESH_CLIENT_FAILED';
const base=['v','ok','mode','nonce','seq','poe_send_enabled','file_selection_enabled'];

export class AttachmentRefreshClient{
  constructor({chromeAPI,connect,inspect=inspectAttachmentRefresh,clock=()=>Date.now(),nonce=()=>crypto.randomUUID(),
    schedule=(fn,ms)=>setTimeout(fn,ms),cancel=id=>clearTimeout(id)}){
    Object.assign(this,{chromeAPI,connect,inspect,clock,nonce,schedule,cancel});
    this.busy=false;this.port=null;this.pending=null;this.sequence=0;this.generation=0;
  }
  disconnect(code){
    ++this.generation;
    const port=this.port;this.port=null;
    if(this.pending){this.cancel(this.pending.timer);this.pending.reject(failure(code));this.pending=null;}
    if(port){try{port.disconnect();}catch{}}
  }
  request(action,body){
    if(!this.port||this.pending)return Promise.reject(failure('ATTACHMENT_REFRESH_REQUEST_NOT_READY'));
    const nonce=this.nonce(),seq=++this.sequence;
    return new Promise((resolve,reject)=>{
      const timer=this.schedule(()=>this.disconnect('ATTACHMENT_REFRESH_HOST_TIMED_OUT'),10000);
      this.pending={nonce,seq,timer,resolve,reject};
      try{this.port.postMessage({v:13,action,nonce,seq,...body});}
      catch{this.disconnect('ATTACHMENT_REFRESH_HOST_DISCONNECTED');}
    });
  }
  receive(value){
    const p=this.pending;
    if(!p||!value||value.v!==13||value.mode!==REFRESH_MODE||value.nonce!==p.nonce||value.seq!==p.seq||
      typeof value.ok!=='boolean'||value.poe_send_enabled!==false||value.file_selection_enabled!==false){
      this.disconnect('ATTACHMENT_REFRESH_INVALID_HOST_RESPONSE');return;
    }
    this.cancel(p.timer);this.pending=null;
    if(value.ok)p.resolve(value);else p.reject(failure(safe(value.code)));
  }
  async inspectBound(command){
    if(this.busy)return {ok:false,code:'ATTACHMENT_REFRESH_BUSY'};
    if(!command||command.action!==REFRESH_ACTION||!validRefreshParams(command.params)||typeof command.id!=='string'||
      !(/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/).test(command.id)||
      !Number.isSafeInteger(command.deadline_ms)||command.deadline_ms<=this.clock()||command.deadline_ms>this.clock()+120000)
      return {ok:false,code:'ATTACHMENT_REFRESH_INVALID_COMMAND'};
    this.busy=true;this.sequence=0;
    const generation=++this.generation;
    let deadline=command.deadline_ms,timer=null;
    const current=()=>{if(generation!==this.generation||!this.port)throw failure('ATTACHMENT_REFRESH_HOST_DISCONNECTED');
      if(this.clock()>=deadline)throw failure('ATTACHMENT_REFRESH_EXPIRED');};
    try{
      const port=this.connect();this.port=port;
      port.onDisconnect.addListener(()=>{if(this.port===port)this.disconnect('ATTACHMENT_REFRESH_HOST_DISCONNECTED');});
      port.onMessage.addListener(value=>{if(this.port===port)this.receive(value);});
      current();
      const p=command.params;
      const hello=await this.request('hello',{capabilities:[REFRESH_CAPABILITY],refresh_id:p.refresh_id,
        origin_task_id:p.origin_task_id,command_id:command.id});
      current();
      if(!exact(hello,[...base,'session','job'])||typeof hello.session!=='string'||!(/^[0-9a-f]{32}$/).test(hello.session)||
        !validRefreshJob(hello.job,command,this.clock()))throw failure('ATTACHMENT_REFRESH_INVALID_HOST_RESPONSE');
      deadline=Math.min(deadline,hello.job.expires_ms);
      const observation=await Promise.race([this.inspect(this.chromeAPI,hello.job,current),
        new Promise((_,reject)=>{timer=this.schedule(()=>reject(failure('ATTACHMENT_REFRESH_INSPECTION_TIMED_OUT')),
          Math.min(18000,Math.max(0,deadline-this.clock())));})]);
      current();
      if(timer!==null)this.cancel(timer);timer=null;
      const result=await this.request('observe',{session:hello.session,observation});
      // A valid final reply may be immediately followed by the short host's exit.
      if(this.clock()>=deadline)throw failure('ATTACHMENT_REFRESH_EXPIRED');
      if(!exact(result,[...base,'code'])||result.code!==REFRESH_PAGE_CODE)throw failure('ATTACHMENT_REFRESH_INVALID_HOST_RESPONSE');
      return {ok:true,code:REFRESH_PAGE_CODE};
    }catch(error){return {ok:false,code:safe(error.code)};}
    finally{
      if(timer!==null)this.cancel(timer);
      this.disconnect('ATTACHMENT_REFRESH_FINISHED');this.busy=false;
    }
  }
}
