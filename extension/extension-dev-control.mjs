// Opt-in development control over Native Messaging; no arbitrary scripts or business retries.
import {ATTACHMENT_START_PROFILES,validAttachmentStartTarget} from './attachment-start-target.mjs';
import {DEFAULT_TEXT_BOT,textChannel,isTextChatUrl} from './poe-text-channels.mjs';
import {REFRESH_ACTION,validRefreshParams} from './attachment-refresh-browser.mjs';
import {VIDEO_ACTION,VIDEO_STARTED,validVideoStartCommand,startVideoCommand} from './poe-video-start-target.mjs';
import {VIDEO_PROBE_ACTION,validVideoProbeCommand,validVideoProbeResult,inspectVideoPage} from './poe-video-page-probe.mjs';
import {readDailyPopupDiagnostics} from './daily-popup-diagnostics.mjs';
import {DAILY_WINDOW_DIAGNOSTIC,readDailyWindowDiagnostic,validDailyWindowDiagnostic} from './daily-window.mjs';
import {DAILY_GROUP_DIAGNOSTIC,readDailyGroupDiagnostic,validDailyGroupDiagnostic} from './daily-group.mjs';
const HOST='com.feishu_poe.bridge';
const KEY='projectDevControlV1',SEEN='projectDevCommandsV1',ALARM='project-dev-reconnect-v1';
const UUID=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const VERSION=/^\d{1,3}(?:\.\d{1,3}){2}$/;
export const POE_ORIGIN={origins:['https://poe.com/*']};
const POE=/^https:\/\/poe\.com\/(?:GPT-5\.4-Nano|chat\/[a-zA-Z0-9]{8,64})$/;
const exact=(value,keys)=>value&&typeof value==='object'&&!Array.isArray(value)&&
  Object.keys(value).length===keys.length&&keys.every(key=>Object.hasOwn(value,key));
const failure=code=>Object.assign(new Error(code),{code});
const safe=code=>typeof code==='string'&&/^[A-Z][A-Z0-9_]{0,63}$/.test(code)?code:'DEV_OPERATION_FAILED';
const validDailyDiagnostic=(value,now)=>exact(value,['ok','code','recorded_at_ms','tab_id','owned_tab_id'])&&
  value.ok===true&&safe(value.code)===value.code&&Number.isSafeInteger(value.recorded_at_ms)&&
  value.recorded_at_ms>=0&&value.recorded_at_ms<=now&&['tab_id','owned_tab_id'].every(k=>
    value[k]===null||Number.isSafeInteger(value[k])&&value[k]>0&&value[k]<2147483648);

export function validDevCommand(command,bootId,now){
  if(!exact(command,['id','action','boot_id','deadline_ms','params'])||!UUID.test(command.id)||
     command.boot_id!==bootId||!Number.isSafeInteger(command.deadline_ms)||
     command.deadline_ms<=now||command.deadline_ms>now+120000)return false;
  const p=command.params;
  if(command.action===VIDEO_PROBE_ACTION)return validVideoProbeCommand(command,bootId,now);
  if(command.action===VIDEO_ACTION)return validVideoStartCommand(command,bootId,now);
  if(command.action===REFRESH_ACTION)return validRefreshParams(p);
  if(typeof command.action==='string'&&Object.hasOwn(ATTACHMENT_START_PROFILES,command.action))return validAttachmentStartTarget(p);
  if(command.action==='connect-owner-text'){
    const channel=textChannel(p?.bot_id??DEFAULT_TEXT_BOT);
    return exact(p,['tab_id','url',...(Object.hasOwn(p??{},'bot_id')?['bot_id']:[])])&&!!channel&&
      Number.isInteger(p.tab_id)&&p.tab_id>0&&p.tab_id<2147483648&&
      (p.url===channel.url||isTextChatUrl(p.url));
  }
  if(command.action==='reload')return exact(p,['expected_version'])&&typeof p.expected_version==='string'&&VERSION.test(p.expected_version);
  return ['probe','read-daily-diagnostic',DAILY_WINDOW_DIAGNOSTIC,DAILY_GROUP_DIAGNOSTIC,'stop-owner-text','enable-daily-service','stop-daily-service'].includes(command.action)&&exact(p,[]);
}

export class ExtensionDevControl {
  constructor({chromeAPI,report,execute,video=null,clock=()=>Date.now(),nonce=()=>crypto.randomUUID(),
    schedule=(fn,ms)=>setTimeout(fn,ms),cancel=id=>clearTimeout(id)}){
    Object.assign(this,{chromeAPI,report,execute,video,clock,nonce,schedule,cancel});
    this.bootId=nonce();this.instanceId=null;this.port=null;this.pending=null;
    this.timer=null;this.busy=false;this.starting=null;this.generation=0;this.code='DEV_DISABLED';
  }
  async config(){
    const value=(await this.chromeAPI.storage.local.get(KEY))[KEY];
    return exact(value,['enabled','instance_id'])&&typeof value.enabled==='boolean'&&UUID.test(value.instance_id)?value:null;
  }
  async status(){
    const config=await this.config();
    return {ok:true,enabled:config?.enabled===true,instance_id:config?.instance_id??null,
      boot_id:this.bootId,connected:Boolean(this.port),code:this.code,...await this.report()};
  }
  async enable(){
    if(this.busy)return {ok:false,code:'DEV_COMMAND_BUSY'};
    const config=await this.config();
    await this.chromeAPI.storage.local.set({[KEY]:{enabled:true,instance_id:config?.instance_id??this.nonce()}});
    await this.wake();return this.status();
  }
  async disable(){
    if(this.busy)return {ok:false,code:'DEV_COMMAND_BUSY'};
    const config=await this.config();
    if(config)await this.chromeAPI.storage.local.set({[KEY]:{...config,enabled:false}});
    await this.chromeAPI.alarms.clear(ALARM);
    this.disconnect('DEV_DISABLED');return this.status();
  }
  install(){
    const wake=()=>{void this.wake().catch(()=>{this.code='DEV_START_FAILED';});};
    this.chromeAPI.runtime.onStartup.addListener(wake);
    this.chromeAPI.runtime.onInstalled.addListener(wake);
    this.chromeAPI.alarms.onAlarm.addListener(alarm=>{if(alarm.name===ALARM)wake();});
    wake();
  }
  wake(){
    if(this.starting)return this.starting;
    this.starting=this.open().finally(()=>{this.starting=null;});return this.starting;
  }
  async open(){
    if(this.port||this.busy)return;
    const opening=this.generation;
    const config=await this.config();
    if(!config?.enabled)return;
    this.instanceId=config.instance_id;
    // Recreate missing alarms on startup; this form supports Chrome 106+.
    const alarm=await this.chromeAPI.alarms.get(ALARM);
    if(opening!==this.generation)return;
    if(!alarm)await this.chromeAPI.alarms.create(ALARM,{periodInMinutes:1});
    if(opening!==this.generation){
      if(!(await this.config())?.enabled)await this.chromeAPI.alarms.clear(ALARM);
      return;
    }
    const generation=++this.generation;
    try{
      const port=this.chromeAPI.runtime.connectNative(HOST);this.port=port;
      port.onDisconnect.addListener(()=>{
        void this.chromeAPI.runtime.lastError;
        if(this.port===port)this.disconnect('DEV_HOST_DISCONNECTED');
      });
      port.onMessage.addListener(reply=>{
        if(this.port!==port)return;
        const pending=this.pending;
        if(!pending||reply?.v!==10||reply.mode!=='project_extension_dev'||reply.nonce!==pending.nonce||reply.ok!==true){
          this.disconnect('DEV_INVALID_HOST_RESPONSE');return;
        }
        this.cancel(pending.timer);this.pending=null;pending.resolve(reply);
      });
      this.code='DEV_CONNECTED';void this.tick(generation);
    }catch{this.disconnect('DEV_HOST_UNAVAILABLE');}
  }
  disconnect(code){
    ++this.generation;this.code=code;
    if(this.timer!==null)this.cancel(this.timer);this.timer=null;
    const port=this.port;this.port=null;
    if(this.pending){this.cancel(this.pending.timer);this.pending.reject(failure(code));this.pending=null;}
    if(port){try{port.disconnect();}catch{}}
  }
  request(action,body){
    if(!this.port||this.pending)return Promise.reject(failure('DEV_REQUEST_NOT_READY'));
    const nonce=this.nonce();
    return new Promise((resolve,reject)=>{
      const timer=this.schedule(()=>this.disconnect('DEV_HOST_TIMED_OUT'),10000);
      this.pending={nonce,resolve,reject,timer};
      try{this.port.postMessage({v:10,action,nonce,client_id:this.instanceId,boot_id:this.bootId,...body});}
      catch{this.disconnect('DEV_HOST_DISCONNECTED');}
    });
  }
  async consume(command){
    const now=this.clock();
    if(!validDevCommand(command,this.bootId,now))throw failure('DEV_INVALID_COMMAND');
    const records=(await this.chromeAPI.storage.local.get(SEEN))[SEEN]??[];
    if(!Array.isArray(records)||records.some(r=>!exact(r,['id','deadline_ms'])||!UUID.test(r.id)||!Number.isSafeInteger(r.deadline_ms)))
      throw failure('DEV_JOURNAL_INVALID');
    const current=records.filter(r=>r.deadline_ms>=now);
    if(current.some(r=>r.id===command.id))throw failure('DEV_COMMAND_ALREADY_CONSUMED');
    if(current.length>=256)throw failure('DEV_JOURNAL_FULL');
    current.push({id:command.id,deadline_ms:command.deadline_ms});
    await this.chromeAPI.storage.local.set({[SEEN]:current});
    if(this.clock()>=command.deadline_ms)throw failure('DEV_COMMAND_EXPIRED');
  }
  videoHook(method,...args){
    const value=this.video[method](...args);
    if(value&&typeof value.then==='function'){
      // These two workflow hooks are synchronous. Drain a faulty async hook's
      // rejection, but do not interpret it as a delivered acknowledgement.
      void (async()=>{try{await value;}catch{}})();
      throw failure('POE_VIDEO_CONTROL_LIFECYCLE_INVALID');
    }
    return value;
  }
  async tick(generation){
    this.timer=null;
    let videoCommand=null,videoAckDelivered=false,videoFailure='POE_VIDEO_CONTROL_ACK_UNCONFIRMED';
    try{
      const report=await this.report();
      if(generation!==this.generation)return;
      const reply=await this.request('poll',{report});
      if(generation!==this.generation)return;
      if(!exact(reply,['v','ok','nonce','mode','active','command'])||typeof reply.active!=='boolean'||!reply.active&&reply.command!==null)
        throw failure('DEV_INVALID_HOST_RESPONSE');
      if(!reply.active){this.disconnect('DEV_WAITING_FOR_LOCAL_SESSION');return;}
      if(reply.command!==null){
        const command=reply.command;
        if(!validDevCommand(command,this.bootId,this.clock()))throw failure('DEV_INVALID_COMMAND');
        this.busy=true;
        let result;
        try{
          await this.consume(command);
          if(generation!==this.generation)throw failure('DEV_HOST_DISCONNECTED');
          if(command.action===VIDEO_ACTION){
            if(typeof this.video?.acknowledgeStart!=='function'||typeof this.video?.rejectStart!=='function')
              throw failure('POE_VIDEO_CONTROL_LIFECYCLE_UNAVAILABLE');
            // A replay rejected by consume must not stop an already running task.
            videoCommand=structuredClone(command);
          }
          result=await this.execute(command);
          if(command.action===VIDEO_PROBE_ACTION?!validVideoProbeResult(result,command,this.clock()):
            command.action==='read-daily-diagnostic'&&result?.ok===true?!validDailyDiagnostic(result,this.clock()):
            command.action===DAILY_WINDOW_DIAGNOSTIC&&result?.ok===true?!validDailyWindowDiagnostic(result,this.clock()):
            command.action===DAILY_GROUP_DIAGNOSTIC&&result?.ok===true?!validDailyGroupDiagnostic(result,this.clock()):
            !exact(result,['ok','code'])||typeof result.ok!=='boolean'||safe(result.code)!==result.code)
            throw failure('DEV_INVALID_OPERATION_RESULT');
          if(videoCommand&&result.ok&&result.code!==VIDEO_STARTED)throw failure('POE_VIDEO_START_RESULT_INVALID');
        }catch(error){result={ok:false,code:safe(error.code)};}
        if(videoCommand&&!result.ok)videoFailure=result.code;
        if(generation!==this.generation)return;
        const ack=await this.request('ack',{command_id:command.id,result});
        if(generation!==this.generation)return;
        if(!exact(ack,['v','ok','nonce','mode']))throw failure('DEV_INVALID_HOST_RESPONSE');
        if(videoCommand&&result.ok){
          const started=this.videoHook('acknowledgeStart',structuredClone(videoCommand),structuredClone(result));
          if(!exact(started,['ok','code'])||started.ok!==true||started.code!=='POE_VIDEO_WORKFLOW_RUNNING')
            throw failure('POE_VIDEO_CONTROL_ACK_DELIVERY_FAILED');
          videoAckDelivered=true;
        }
        if(command.action==='reload'&&result.ok&&result.code==='DEV_RELOAD_READY'){
          if(this.clock()>=command.deadline_ms)throw failure('DEV_COMMAND_EXPIRED');
          // Native ports keep MV3 workers alive. Release our own keepalive before reload.
          this.disconnect('DEV_RELOADING');
          this.chromeAPI.runtime.reload();return;
        }
      }
      if(generation===this.generation)this.timer=this.schedule(()=>{void this.tick(generation);},1000);
    }catch(error){if(generation===this.generation)this.disconnect(safe(error.code));}
    finally{
      let cleanupUnconfirmed=false;
      if(videoCommand&&!videoAckDelivered){
        try{
          const stopped=this.videoHook('rejectStart',videoCommand.id,videoFailure);
          if(!exact(stopped,['ok','code'])||stopped.ok!==false||safe(stopped.code)!==stopped.code||/[\r\n]/.test(stopped.code))
            throw failure('DEV_VIDEO_CLEANUP_UNCONFIRMED');
        }catch{
          cleanupUnconfirmed=true;this.disconnect('DEV_VIDEO_CLEANUP_UNCONFIRMED');
        }
      }
      if(this.code!=='DEV_RELOADING')this.busy=cleanupUnconfirmed;
    }
  }
}

export function createDevOperations({chromeAPI,ownerText,attachment,attachmentRefresh,video,identity,daily=null,otherBusy,clock=()=>Date.now()}){
  return async command=>{
    if(!validDevCommand(command,command.boot_id,clock()))return {ok:false,code:'DEV_INVALID_COMMAND'};
    if(command.action==='probe')return {ok:true,code:'DEV_PROBE_OK'};
    if(command.action===DAILY_WINDOW_DIAGNOSTIC)return readDailyWindowDiagnostic(chromeAPI,clock);
    if(command.action===DAILY_GROUP_DIAGNOSTIC)return readDailyGroupDiagnostic(chromeAPI,clock);
    if(command.action==='read-daily-diagnostic'){
      const last=(await readDailyPopupDiagnostics(chromeAPI)).last_status;
      if(last.state!=='PRESENT')return {ok:false,code:'DAILY_SAVED_DIAGNOSTIC_UNAVAILABLE'};
      const local=await chromeAPI.storage.local.get('dailyTabId');
      const session=await chromeAPI.storage.session.get('dailyOwnedTab');
      const tab=value=>Number.isSafeInteger(value)&&value>0&&value<2147483648?value:null;
      return {ok:true,code:safe(last.value.code),recorded_at_ms:last.value.at,
        tab_id:tab(local.dailyTabId),owned_tab_id:tab(session.dailyOwnedTab?.id)};
    }
    if(command.action==='stop-daily-service')return daily?daily.disable():{ok:false,code:'DEV_CONTROL_UPGRADE_REQUIRED'};
    if(otherBusy())return {ok:false,code:'STOP_OTHER_EXECUTOR_FIRST'};
    if(command.action==='enable-daily-service')return daily?daily.enable():{ok:false,code:'DEV_CONTROL_UPGRADE_REQUIRED'};
    if(command.action==='reload')return {ok:!ownerText.port,
      code:ownerText.port?'DEV_EXECUTOR_BUSY':'DEV_RELOAD_READY'};
    if(command.action==='stop-owner-text'){
      if(ownerText.job||ownerText.pending||ownerText.state==='executing')return {ok:false,code:'DEV_EXECUTOR_BUSY'};
      ownerText.stop();return {ok:true,code:'DEV_OWNER_TEXT_STOPPED'};
    }
    if(command.action===VIDEO_ACTION){
      if(ownerText.port)return {ok:false,code:'DEV_EXECUTOR_BUSY'};
      return startVideoCommand({chromeAPI,video,identity,command,clock});
    }
    if(command.action===VIDEO_PROBE_ACTION){
      if(ownerText.port)return {ok:false,code:'DEV_EXECUTOR_BUSY'};
      return inspectVideoPage({chromeAPI,identity,command,clock});
    }
    const fileProfile=Object.hasOwn(ATTACHMENT_START_PROFILES,command.action)?ATTACHMENT_START_PROFILES[command.action]:null;
    const refresh=command.action===REFRESH_ACTION;
    if(command.action!=='connect-owner-text'&&!fileProfile&&!refresh)return {ok:false,code:'DEV_INVALID_COMMAND'};
    if(ownerText.port)return {ok:false,code:'DEV_EXECUTOR_BUSY'};
    if(!await chromeAPI.permissions.contains(POE_ORIGIN))return {ok:false,code:'DEV_POE_PERMISSION_REQUIRED'};
    const tab=await chromeAPI.tabs.get(command.params.tab_id);
    if(!tab||tab.id!==command.params.tab_id||tab.url!==command.params.url||
      (fileProfile&&!POE.test(tab.url))||tab.pendingUrl||tab.incognito||tab.status!=='complete')
      return {ok:false,code:'DEV_POE_TAB_CHANGED'};
    if(clock()>=command.deadline_ms)return {ok:false,code:'DEV_COMMAND_EXPIRED'};
    if(refresh){
      if(typeof attachmentRefresh?.inspectBound!=='function')return {ok:false,code:'DEV_CONTROL_UPGRADE_REQUIRED'};
      return attachmentRefresh.inspectBound(structuredClone(command));
    }
    if(fileProfile&&typeof attachment?.startBoundAttachment!=='function')return {ok:false,code:'DEV_CONTROL_UPGRADE_REQUIRED'};
    const result=fileProfile?await attachment.startBoundAttachment(structuredClone(command.params),command.deadline_ms,fileProfile):
      await ownerText.start(tab.id,...(Object.hasOwn(command.params,'bot_id')?[{expectedBotId:command.params.bot_id}]:[]));
    return {ok:result.ok===true,code:safe(result.code)};
  };
}
