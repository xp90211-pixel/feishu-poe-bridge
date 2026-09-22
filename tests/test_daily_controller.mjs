import test from 'node:test';
import assert from 'node:assert/strict';
import {DailyController} from '../extension/daily-controller.mjs';
import {backgroundFixture} from './background_fixture.mjs';

const tick=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(){
  const f={data:{},clients:[],busy:false,permission:true,alarm:null};
  const event=()=>({addListener(fn){this.fire=fn;}});
  const chrome={storage:{local:{async get(key){return {[key]:f.data[key]};},async set(data){Object.assign(f.data,data);}}},
    permissions:{contains:async()=>f.permission},alarms:{onAlarm:event(),async create(name){f.alarm=name;},async clear(){f.alarm=null;}},
    runtime:{onStartup:event(),onInstalled:event()}};
  f.controller=new DailyController({chromeAPI:chrome,otherBusy:()=>f.busy,connect(){throw Error('not used');},
    clientFactory:()=>{
      const client={running:false,job:null,code:'DAILY_READY',opens:0,steps:0,
        status(){return {ok:this.running,code:this.code};},
        async open(){this.opens++;this.running=true;},
        async step(){this.steps++;await new Promise(resolve=>{this.release=resolve;});},
        async request(){},async pause(){},disconnect(){this.running=false;this.release?.();},
        async stop(){this.disconnect();this.code='DAILY_STOPPED';}};
      f.clients.push(client);return client;
    }});
  f.chrome=chrome;return f;
}

test('daily startup is opt-in, persistent enable reconnects without another popup',async()=>{
  const f=fixture();f.controller.install();await tick();assert.equal(f.clients.length,0);
  assert.equal((await f.controller.enable()).ok,true);await tick();assert.equal(f.clients.length,1);
  await f.controller.wake();assert.equal(f.clients.length,1);
  f.clients[0].code='DAILY_NATIVE_DISCONNECTED';f.clients[0].disconnect();await tick();
  assert.equal(f.controller.busy,false);assert.equal(f.data.dailyServiceV1.enabled,true);
  f.chrome.alarms.onAlarm.fire({name:f.alarm});await tick();assert.equal(f.clients.length,2);
  await f.controller.disable();await tick();assert.equal(f.data.dailyServiceV1.enabled,false);
});
test('daily stop refuses an active question and preserves the enabled flag',async()=>{
  const f=fixture();await f.controller.enable();await tick();f.clients[0].job={task_id:'active'};
  assert.equal((await f.controller.disable()).code,'DAILY_TASK_ACTIVE');assert.equal(f.data.dailyServiceV1.enabled,true);
  f.clients[0].job=null;await f.controller.disable();await tick();assert.equal(f.controller.busy,false);
});
test('legacy occupation and missing site permission do not opt in daily service',async()=>{
  const f=fixture();f.busy=true;assert.equal((await f.controller.enable()).code,'STOP_OTHER_EXECUTOR_FIRST');
  f.busy=false;f.permission=false;assert.equal((await f.controller.enable()).code,'DAILY_POE_PERMISSION_REQUIRED');
  assert.equal(f.clients.length,0);assert.equal(f.data.dailyServiceV1,undefined);
});
test('storage failure does not leave a permanently busy controller',async()=>{
  const f=fixture();await f.controller.enable();await tick();
  f.chrome.storage.local.set=async()=>{throw Error('private diagnostic must not leak');};
  f.clients[0].disconnect();await tick();assert.equal(f.controller.busy,false);
  assert.equal((await f.controller.status()).code,'DAILY_STATUS_STORAGE_FAILED');
});
test('background daily executor excludes historical popup starts and is sender bound',async()=>{
  const f=backgroundFixture();assert.equal((await f.send('daily-enable')).ok,true);
  assert.equal((await f.send('connect-poe-text')).code,'STOP_OTHER_EXECUTOR_FIRST');
  assert.equal((await f.send('daily-disable',{},{})).code,'SENDER_REJECTED');
  assert.equal((await f.send('daily-disable')).ok,true);
});
