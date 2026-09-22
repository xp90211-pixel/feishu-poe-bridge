import test from 'node:test';
import assert from 'node:assert/strict';
import {readDailyPopupDiagnostics} from '../extension/daily-popup-diagnostics.mjs';

function fixture({last,alarm,error}={}){
  const calls=[];
  const api={storage:{local:{async get(key){calls.push(['storage.get',key]);if(error)throw Error(error);return {[key]:last};}}},
    alarms:{async get(name){calls.push(['alarms.get',name]);return alarm;}}};
  return {api,calls,read:()=>readDailyPopupDiagnostics(api,{clock:()=>1789891800000,timeoutMs:10})};
}

test('missing saved status differs from an absent alarm and only the two fixed reads occur',async()=>{
  const f=fixture(),result=await f.read();
  assert.equal(result.observed_at_ms,1789891800000);
  assert.deepEqual(result.last_status,{state:'MISSING',value:null});
  assert.deepEqual(result.reconnect_alarm,{state:'ABSENT',value:null});
  assert.deepEqual(f.calls,[['storage.get','dailyLastStatus'],['alarms.get','daily-service-reconnect-v1']]);
});

test('saved status and alarm are copied only through the fixed field allowlist',async()=>{
  const last={code:'DAILY_NATIVE_DISCONNECTED',at:1789891200000,state:'STOPPED',ok:false,completed:3,task_active:false,
    mode:'daily_private_topics',answer:'private',file:'private'};
  const alarm={name:'daily-service-reconnect-v1',scheduledTime:1789892000000,periodInMinutes:1,extra:'private'};
  const before=structuredClone({last,alarm}),result=await fixture({last,alarm}).read();
  assert.deepEqual(result.last_status,{state:'PRESENT',value:{code:last.code,at:last.at,state:last.state,ok:false,completed:3,task_active:false}});
  assert.deepEqual(result.reconnect_alarm,{state:'PRESENT',value:{scheduled_at_ms:alarm.scheduledTime,period_minutes:1}});
  assert.equal(JSON.stringify(result).includes('private'),false);
  assert.deepEqual({last,alarm},before);
});

test('malformed or unbounded saved status is reported as invalid without raw details',async()=>{
  const good={code:'DAILY_STOPPED',at:1789891200000};
  for(const last of [null,[],{...good,code:'private message\nTOKEN'}, {...good,at:Infinity},
    {...good,completed:-1},{...good,task_active:'yes'},{...good,state:'unknown'}, {...good,ok:1}])
    assert.deepEqual((await fixture({last}).read()).last_status,{state:'INVALID',value:null});
});

test('wrong alarm, malformed schedule and period cannot appear as a valid reconnect timer',async()=>{
  for(const alarm of [null,{name:'other',scheduledTime:5},{name:'daily-service-reconnect-v1',scheduledTime:NaN},
    {name:'daily-service-reconnect-v1',scheduledTime:5,periodInMinutes:0}])
    assert.deepEqual((await fixture({alarm}).read()).reconnect_alarm,{state:'INVALID',value:null});
});

test('a read error is separate from missing data and does not hide the other read',async()=>{
  const result=await fixture({error:'private exception'}).read();
  assert.deepEqual(result.last_status,{state:'READ_FAILED',value:null});
  assert.deepEqual(result.reconnect_alarm,{state:'ABSENT',value:null});
  assert.equal(JSON.stringify(result).includes('private'),false);
});

test('a hung API read is bounded without clearing, recreating or retrying the alarm',async()=>{
  const f=fixture();f.api.alarms.get=()=>new Promise(()=>{});
  const result=await f.read();
  assert.deepEqual(result.last_status,{state:'MISSING',value:null});
  assert.deepEqual(result.reconnect_alarm,{state:'READ_TIMEOUT',value:null});
});
