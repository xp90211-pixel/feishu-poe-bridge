import {DailyController} from './daily-controller.mjs';
import {DailyNativeClient} from './daily-client.mjs';
import {rememberHeadlessBootstrap} from './daily-headless-windows.mjs';
import {createMaintenanceRuntime} from './daily-extension-maintenance.mjs';

// Native independently verifies the actual Chrome ancestor, Profile and launch.
// The user agent only prevents the manual-login window from starting a consumer.
export function installHeadlessWorker(api,userAgent,{Controller=DailyController,remember=rememberHeadlessBootstrap,
  maintenance=createMaintenanceRuntime(api)}={}){
  const isHeadless=/\bHeadlessChrome\//.test(userAgent);
  let blocked=false,ready=false,initializing=null;
  const controller=new Controller({chromeAPI:api,otherBusy:()=>blocked||!ready,
    connect:()=>api.runtime.connectNative('com.feishu_poe.daily_headless'),
    clientFactory:options=>{
      const client=new DailyNativeClient({...options,headless:true,maintenance});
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
      let stage='session';
      try{
        blocked=(await api.storage.session.get('dailyHeadlessPaused')).dailyHeadlessPaused===true;
        if(blocked)return;
        stage='maintenance';
        if(!await maintenance.ready()){
          await api.storage.local.set({dailyLastStatus:{state:'STOPPED',code:'DAILY_MAINTENANCE_UPDATE_EVENT_REQUIRED',at:Date.now()}});
          // Connect for cancellation/recovery and safe shutdown only. Both
          // client and Host hold business actions until maintenance resolves.
        }
        stage='bootstrap';
        await remember(api);
        // The server still requires explicit binding, origin and executor lock.
        stage='enable';
        await api.storage.local.set({dailyServiceV1:{enabled:true}});
        ready=true;
        stage='connect';
        await controller.restore();
      }catch(error){
        if(stage==='bootstrap'&&error?.code==='DAILY_HEADLESS_BOOTSTRAP_PENDING'){
          // Native has not connected and no task has been claimed. Use the
          // existing persistent wake alarm instead of latching a startup race.
          try{
            await api.alarms.create('daily-service-reconnect-v1',{periodInMinutes:1});
            await api.storage.local.set({dailyLastStatus:{state:'STARTING',code:error.code,stage,at:Date.now()}});
            return;
          }catch{stage='bootstrap-recheck';}
        }
        blocked=true;
        await api.storage.session.set({dailyHeadlessPaused:true});
        await api.storage.local.set({dailyLastStatus:{state:'STOPPED',code:'DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED',stage,at:Date.now()}});
      }finally{initializing=null;}
    })();
    return initializing;
  }
  // Register synchronously even when the extension is installed/reloaded in
  // headful mode. Otherwise the next browser startup cannot wake this worker.
  api.runtime.onStartup.addListener(()=>{void start();});
  api.runtime.onInstalled.addListener(details=>{void(async()=>{
    try{
      await maintenance.installed(details);
      await start();
      // An initial start may have been waiting for this very update event.
      if(!ready&&!blocked)await start();
    }catch{
      blocked=true;
      await api.storage.session.set({dailyHeadlessPaused:true});
      await api.storage.local.set({dailyLastStatus:{state:'STOPPED',code:'DAILY_MAINTENANCE_UPDATE_EVENT_UNCONFIRMED',at:Date.now()}});
    }
  })();});
  api.alarms.onAlarm.addListener(alarm=>{if(alarm.name==='daily-service-reconnect-v1')void start();});
  void start();
  return {start};
}

if(typeof chrome!=='undefined')installHeadlessWorker(chrome,navigator.userAgent);
