import {DailyNativeClient} from './daily-client.mjs';

const KEY='dailyServiceV1', ALARM='daily-service-reconnect-v1';
const safe=error=>typeof error?.code==='string'&&/^[A-Z][A-Z0-9_]{0,95}$/.test(error.code)?error.code:'DAILY_SERVICE_FAILED';

export class DailyController {
  constructor({chromeAPI,otherBusy,connect,clientFactory=options=>new DailyNativeClient(options)}) {
    this.chrome=chromeAPI;this.otherBusy=otherBusy;this.connect=connect;
    this.clientFactory=clientFactory;
    this.client=null;this.loop=null;this.starting=false;this.code='DAILY_DISABLED';
  }
  get busy(){return Boolean(this.starting||this.loop||this.client?.busy);}
  async enabled(){return (await this.chrome.storage.local.get(KEY))[KEY]?.enabled===true;}
  async status(){return {enabled:await this.enabled(),...(this.client?.status()??{ok:false,state:'STOPPED',code:this.code,mode:'daily_private_topics'})};}
  async enable() {
    if (this.otherBusy()) return {ok:false,code:'STOP_OTHER_EXECUTOR_FIRST'};
    if (!await this.chrome.permissions.contains({origins:['https://poe.com/*']})) return {ok:false,code:'DAILY_POE_PERMISSION_REQUIRED'};
    await this.chrome.storage.local.set({[KEY]:{enabled:true}});
    await this.chrome.alarms.create(ALARM,{periodInMinutes:1});
    void this.wake();
    return {ok:true,code:'DAILY_SERVICE_ENABLED'};
  }
  async disable() {
    // An idle maintenance command never interrupts an active question.
    if (this.client?.job) return {ok:false,code:'DAILY_TASK_ACTIVE'};
    await this.chrome.storage.local.set({[KEY]:{enabled:false}});
    await this.chrome.alarms.clear(ALARM);
    if (this.client) await this.client.stop();
    return {ok:true,code:'DAILY_SERVICE_DISABLED'};
  }
  async wake() {
    if (this.loop||this.starting) return;
    this.starting=true;
    try {
      if (!await this.enabled()||this.otherBusy()) return;
      this.loop=(async()=>{
      const client=this.clientFactory({chromeAPI:this.chrome,connect:this.connect,otherBusy:this.otherBusy});
      this.client=client;
      try {
        await client.open();
        while (client.running&&await this.enabled()) {
          await client.step();
          if (client.running) {
            const heartbeat=await client.request('ping');
            if(client.headless&&heartbeat.headless_stop_requested===true)await client.quiesceHeadless();
            else await client.pause(1000);
          }
        }
      } catch(error) {this.code=safe(error);client.code=this.code;}
      finally {
        client.disconnect();
        this.code=client.code;
        // Keep only a redacted diagnostic. Task, answer and file state stays in
        // the host store; it is never reconstructed from a service-worker flag.
        try {await this.chrome.storage.local.set({dailyLastStatus:{...client.status(),code:client.code,at:Date.now()}});}
        catch {this.code='DAILY_STATUS_STORAGE_FAILED';}
        finally {this.client=null;this.loop=null;}
      }
      })();
      await this.loop;
    } catch(error) {this.code=safe(error);}
    finally {this.starting=false;}
  }
  install() {
    this.chrome.alarms.onAlarm.addListener(alarm=>{if(alarm.name===ALARM)void this.wake();});
    this.chrome.runtime.onStartup.addListener(()=>{void this.restore();});
    this.chrome.runtime.onInstalled.addListener(()=>{void this.restore();});
    void this.restore();
  }
  async restore() {
    try {
      if (await this.enabled()) {
        await this.chrome.alarms.create(ALARM,{periodInMinutes:1});
        void this.wake();
      }
    } catch(error) {this.code=safe(error);}
  }
}
