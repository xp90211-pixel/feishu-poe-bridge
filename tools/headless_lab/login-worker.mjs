import {RUN_ID,HOST} from './headless-login-config.mjs';
import {checkLogin} from './login-check.mjs';
const KEY='headlessLoginCheck';
let starting=false;
async function run(){
  if(starting||!navigator.userAgent.includes('HeadlessChrome/'))return;
  starting=true;
  if((await chrome.storage.local.get(KEY))[KEY]?.run_id===RUN_ID)return;
  await chrome.storage.local.set({[KEY]:{run_id:RUN_ID,state:'STARTED',at:Date.now()}});
  const port=chrome.runtime.connectNative(HOST),pending=new Map();let sequence=0;
  port.onMessage.addListener(value=>{
    const item=pending.get(value.id);if(!item)return;pending.delete(value.id);clearTimeout(item.timer);
    if(value.ok)item.resolve(value);else item.reject(new Error(value.code??'HEADLESS_LOGIN_HOST_REJECTED'));
  });
  port.onDisconnect.addListener(()=>{
    for(const item of pending.values()){clearTimeout(item.timer);item.reject(new Error('HEADLESS_LOGIN_HOST_DISCONNECTED'));}
    pending.clear();
  });
  const request=(op,extra={})=>new Promise((resolve,reject)=>{
    const id=++sequence,timer=setTimeout(()=>{pending.delete(id);reject(new Error('HEADLESS_LOGIN_HOST_TIMEOUT'));},8000);
    pending.set(id,{resolve,reject,timer});port.postMessage({id,run_id:RUN_ID,op,...extra});
  });
  let before=[];
  try{
    await request('hello',{worker_revision:'headless-login-2'});
    before=await chrome.windows.getAll({populate:true});
    const report=await checkLogin({chromeAPI:chrome});
    await request('finish',{report});
    await chrome.storage.local.set({[KEY]:{run_id:RUN_ID,state:report.ok?'READY':'PAUSED',at:Date.now(),report}});
    port.disconnect();
    for(const original of before){
      const current=await chrome.windows.get(original.id,{populate:true});
      if(original.tabs?.length===1&&original.tabs[0].url==='about:blank'&&current.tabs?.length===1
        &&current.tabs[0].id===original.tabs[0].id&&current.tabs[0].url==='about:blank')await chrome.windows.remove(current.id);
    }
  }catch(error){
    const code=/^HEADLESS_[A-Z_]+$/u.test(error.message??'')?error.message:'HEADLESS_LOGIN_CHECK_FAILED';
    await chrome.storage.local.set({[KEY]:{run_id:RUN_ID,state:'PAUSED',at:Date.now(),code}});
    port.disconnect();
  }
}
chrome.runtime.onStartup.addListener(()=>{void run();});
void run();
