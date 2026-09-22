import {DailyController} from './daily-controller.mjs';
import {DailyNativeClient} from './daily-client.mjs';
import {rememberHeadlessBootstrap} from './daily-headless-windows.mjs';

// Native independently verifies the actual Chrome ancestor, Profile and launch.
// The user agent only prevents the manual-login window from starting a consumer.
export function installHeadlessWorker(api,userAgent,{Controller=DailyController,remember=rememberHeadlessBootstrap}={}){
  const isHeadless=/\bHeadlessChrome\//.test(userAgent);
  let blocked=false,ready=false,initializing=null;
  const controller=new Controller({chromeAPI:api,otherBusy:()=>blocked||!ready,
    connect:()=>api.runtime.connectNative('com.feishu_poe.daily_headless'),
    clientFactory:options=>{
      const client=new DailyNativeClient({...options,headless:true});
      const disconnect=client.disconnect.bind(client);
      client.disconnect=()=>{
        if(client.loginPaused){blocked=true;void api.storage.session.set({dailyHeadlessPaused:true});}
        disconnect();
      };
      return client;
    }});

  function start(){
    if(!isHeadless||blocked)return Promise.resolve();
    if(ready)return controller.restore();
    if(initializing)return initializing;
    initializing=(async()=>{
      try{
        blocked=(await api.storage.session.get('dailyHeadlessPaused')).dailyHeadlessPaused===true;
        if(blocked)return;
        await remember(api);
        // The server still requires explicit binding, origin and executor lock.
        await api.storage.local.set({dailyServiceV1:{enabled:true}});
        ready=true;
        await controller.restore();
      }catch(error){
        blocked=true;
        await api.storage.session.set({dailyHeadlessPaused:true});
        await api.storage.local.set({dailyLastStatus:{state:'STOPPED',code:'DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED',at:Date.now()}});
      }finally{initializing=null;}
    })();
    return initializing;
  }
  // Register synchronously even when the extension is installed/reloaded in
  // headful mode. Otherwise the next browser startup cannot wake this worker.
  api.runtime.onStartup.addListener(()=>{void start();});
  api.runtime.onInstalled.addListener(()=>{void start();});
  api.alarms.onAlarm.addListener(alarm=>{if(alarm.name==='daily-service-reconnect-v1')void start();});
  void start();
  return {start};
}

if(typeof chrome!=='undefined')installHeadlessWorker(chrome,navigator.userAgent);
