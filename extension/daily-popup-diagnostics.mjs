// Popup-only reads: no worker restart, Native connection, storage write or alarm change.
const KEY='dailyLastStatus', ALARM='daily-service-reconnect-v1';
const CODE=/^[A-Z][A-Z0-9_]{0,95}$/;
const timestamp=value=>typeof value==='number'&&Number.isFinite(value)&&value>=0&&value<=8640000000000000;

function lastStatus(data){
  const value=data?.[KEY];
  if(value===undefined)return {state:'MISSING',value:null};
  if(!value||typeof value!=='object'||Array.isArray(value)||!CODE.test(value.code??'')||
     typeof value.code!=='string'||!Number.isSafeInteger(value.at)||!timestamp(value.at))
    return {state:'INVALID',value:null};
  const result={code:value.code,at:value.at};
  for(const [key,valid] of Object.entries({
    state:v=>['RUNNING','STOPPED'].includes(v),ok:v=>typeof v==='boolean',
    completed:v=>Number.isSafeInteger(v)&&v>=0,task_active:v=>typeof v==='boolean',
  }))if(Object.hasOwn(value,key)){
    if(!valid(value[key]))return {state:'INVALID',value:null};
    result[key]=value[key];
  }
  return {state:'PRESENT',value:result};
}

function alarmStatus(value){
  if(value===undefined)return {state:'ABSENT',value:null};
  if(!value||value.name!==ALARM||!timestamp(value.scheduledTime)||
     (value.periodInMinutes!==undefined&&(!Number.isFinite(value.periodInMinutes)||value.periodInMinutes<=0)))
    return {state:'INVALID',value:null};
  return {state:'PRESENT',value:{scheduled_at_ms:value.scheduledTime,period_minutes:value.periodInMinutes??null}};
}

async function read(operation,project,timeoutMs){
  let timer;
  try{
    return await Promise.race([
      (async()=>{try{return project(await operation());}catch{return {state:'READ_FAILED',value:null};}})(),
      new Promise(resolve=>{timer=setTimeout(()=>resolve({state:'READ_TIMEOUT',value:null}),timeoutMs);}),
    ]);
  }finally{clearTimeout(timer);}
}

export async function readDailyPopupDiagnostics(chromeAPI,{clock=()=>Date.now(),timeoutMs=3000}={}){
  const observed_at_ms=clock();
  const [last_status,reconnect_alarm]=await Promise.all([
    read(()=>chromeAPI.storage.local.get(KEY),lastStatus,timeoutMs),
    read(()=>chromeAPI.alarms.get(ALARM),alarmStatus,timeoutMs),
  ]);
  return {version:'daily_popup_diagnostic_v1',observed_at_ms,last_status,reconnect_alarm};
}
