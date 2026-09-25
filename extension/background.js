import {DailyController} from './daily-controller.mjs';

// Production has one controller. Historical adapters live only in test fixtures;
// the Native executor lock still arbitrates with the dedicated installation.
export function installDailyBackground(api,{Controller=DailyController}={}) {
  const daily=new Controller({chromeAPI:api,otherBusy:()=>false,
    connect:()=>api.runtime.connectNative('com.feishu_poe.bridge')});
  daily.install();
  api.runtime.onMessage.addListener((request,sender,sendResponse)=>{
    if(sender.id!==api.runtime.id || sender.url!==api.runtime.getURL('popup.html')){
      sendResponse({ok:false,code:'SENDER_REJECTED'});return false;
    }
    const method={'daily-enable':'enable','daily-disable':'disable','daily-status':'status'}[request?.action];
    if(!request || Array.isArray(request) || typeof request!=='object'
      || Object.keys(request).length!==1 || !['enable','disable','status'].includes(method)){
      sendResponse({ok:false,code:'INVALID_REQUEST'});return false;
    }
    void(async()=>{
      try{sendResponse(await daily[method]());}
      catch(error){sendResponse({ok:false,code:/^[A-Z][A-Z0-9_]{0,95}$/.test(error?.code??'')
        ?error.code:'DAILY_SERVICE_UNAVAILABLE'});}
    })();
    return true;
  });
  return daily;
}

if(typeof chrome!=='undefined')installDailyBackground(chrome);
