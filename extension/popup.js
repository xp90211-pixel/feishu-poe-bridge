import {readDailyPopupDiagnostics} from './daily-popup-diagnostics.mjs';

export function installDailyPopup(doc,api) {
  doc.getElementById('extension-id').textContent=api.runtime.id;
  let request=0;
  for(const action of ['daily-enable','daily-disable','daily-status','daily-permission']){
    doc.getElementById(action).addEventListener('click',async()=>{
      const current=++request,output=doc.getElementById('daily-result');output.textContent='正在处理…';
      let result;
      try{
        if(action==='daily-permission'){
          const granted=await api.permissions.request({origins:['https://poe.com/*']});
          result={ok:granted,code:granted?'DAILY_POE_PERMISSION_GRANTED':'DAILY_POE_PERMISSION_REQUIRED'};
        }else{
          result=await api.runtime.sendMessage({action});
          if(action==='daily-status')result={...result,diagnostics:await readDailyPopupDiagnostics(api)};
        }
      }catch{result={ok:false,code:'DAILY_SERVICE_UNAVAILABLE'};}
      if(current===request)output.textContent=JSON.stringify(result,null,2);
    });
  }
}

if(typeof document!=='undefined')installDailyPopup(document,chrome);
