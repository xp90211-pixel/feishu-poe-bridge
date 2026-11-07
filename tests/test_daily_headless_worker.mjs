import test from 'node:test';
import assert from 'node:assert/strict';
import {installHeadlessWorker} from '../extension/daily-headless-worker.mjs';

function fixture({paused=false}={}){
  const events=[],handlers={},session={dailyHeadlessPaused:paused},local={};
  const event=name=>({addListener:fn=>{events.push('listen:'+name);(handlers[name]??=[]).push(fn);}});
  const api={runtime:{onStartup:event('startup'),onInstalled:event('installed'),
    connectNative:()=>{throw new Error('unexpected native call');}},alarms:{onAlarm:event('alarm'),
      create:async(name,options)=>{events.push({alarm:name,...options});}},
    storage:{session:{get:async key=>{events.push('get');return {[key]:session[key]};},
      set:async value=>Object.assign(session,value)},local:{set:async value=>Object.assign(local,value)}}};
  let restored=0,remembered=0;
  class Controller{constructor(options){this.options=options;}
    async restore(){assert.equal(this.options.otherBusy(),false);restored++;}}
  const remember=async()=>{remembered++;};
  const maintenance={ready:async()=>true,installed:async()=>{}};
  return {api,events,handlers,session,local,Controller,remember,maintenance,get restored(){return restored;},get remembered(){return remembered;}};
}

test('headful install registers all wake events synchronously without a business consumer',async()=>{
  const f=fixture();const worker=installHeadlessWorker(f.api,'Chrome/153',f);
  assert.deepEqual(f.events,['listen:startup','listen:installed','listen:alarm']);
  f.handlers.startup[0]();f.handlers.installed[0]();f.handlers.alarm[0]({name:'daily-service-reconnect-v1'});
  await worker.start();
  assert.equal(f.restored,0);assert.equal(f.remembered,0);assert.deepEqual(f.local,{});
});

test('cold headless startup registers before async state and coalesces startup and install events',async()=>{
  const f=fixture();let release;
  f.api.storage.session.get=()=>{f.events.push('get');return new Promise(resolve=>{release=resolve;});};
  const worker=installHeadlessWorker(f.api,'Mozilla HeadlessChrome/153',f);
  assert.deepEqual(f.events,['listen:startup','listen:installed','listen:alarm','get']);
  f.handlers.startup[0]();f.handlers.installed[0]();const finished=worker.start();
  assert.equal(f.events.filter(x=>x==='get').length,1);assert.equal(f.restored,0);
  release({dailyHeadlessPaused:false});await finished;
  assert.equal(f.remembered,1);assert.equal(f.restored,1);
  assert.equal(f.local.dailyServiceV1.enabled,true);
  f.handlers.alarm[0]({name:'unrelated'});assert.equal(f.restored,1);
  f.handlers.alarm[0]({name:'daily-service-reconnect-v1'});assert.equal(f.restored,2);
});

test('a saved login pause survives worker restart and alarm without another check',async()=>{
  const f=fixture({paused:true});const worker=installHeadlessWorker(f.api,'HeadlessChrome/153',f);
  await worker.start();f.handlers.alarm[0]({name:'daily-service-reconnect-v1'});await worker.start();
  assert.equal(f.remembered,0);assert.equal(f.restored,0);assert.deepEqual(f.local,{});
});

test('unknown bootstrap is retained and no event retries or starts the consumer',async()=>{
  const f=fixture();let attempts=0;
  f.remember=async()=>{attempts++;throw new Error('changed window');};
  const worker=installHeadlessWorker(f.api,'HeadlessChrome/153',f);await worker.start();
  f.handlers.startup[0]();f.handlers.alarm[0]({name:'daily-service-reconnect-v1'});await worker.start();
  assert.equal(attempts,1);assert.equal(f.restored,0);assert.equal(f.session.dailyHeadlessPaused,true);
  assert.equal(f.local.dailyLastStatus.code,'DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED');
  assert.equal(f.local.dailyLastStatus.stage,'bootstrap');
});

test('cold startup waits for the launch tab without claiming tasks or latching a login pause',async()=>{
  const f=fixture();let pending=true,attempts=0;
  f.remember=async()=>{attempts++;if(pending)throw Object.assign(new Error(),{code:'DAILY_HEADLESS_BOOTSTRAP_PENDING'});};
  const worker=installHeadlessWorker(f.api,'HeadlessChrome/153',f);await worker.start();
  assert.equal(f.restored,0);assert.equal(f.session.dailyHeadlessPaused,false);
  assert.equal(f.local.dailyServiceV1,undefined);
  assert.equal(f.local.dailyLastStatus.code,'DAILY_HEADLESS_BOOTSTRAP_PENDING');
  assert.equal(f.events.some(e=>e.alarm==='daily-service-reconnect-v1'&&e.periodInMinutes===1),true);
  pending=false;f.handlers.alarm[0]({name:'daily-service-reconnect-v1'});await worker.start();
  assert.equal(attempts,2);assert.equal(f.restored,1);assert.equal(f.local.dailyServiceV1.enabled,true);
});

test('a pending blank followed by changed ownership stops permanently before Native',async()=>{
  const f=fixture();let code='DAILY_HEADLESS_BOOTSTRAP_PENDING';
  f.remember=async()=>{throw Object.assign(new Error(),{code});};
  const worker=installHeadlessWorker(f.api,'HeadlessChrome/153',f);await worker.start();
  code='DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED';await worker.start();
  assert.equal(f.session.dailyHeadlessPaused,true);assert.equal(f.restored,0);
  assert.equal(f.local.dailyLastStatus.state,'STOPPED');
});

test('failure to schedule a bootstrap recheck is reported and does not start Native',async()=>{
  const f=fixture();f.remember=async()=>{throw Object.assign(new Error(),{code:'DAILY_HEADLESS_BOOTSTRAP_PENDING'});};
  f.api.alarms.create=async()=>{throw new Error('alarm unavailable');};
  const worker=installHeadlessWorker(f.api,'HeadlessChrome/153',f);await worker.start();
  assert.equal(f.session.dailyHeadlessPaused,true);assert.equal(f.restored,0);
  assert.equal(f.local.dailyLastStatus.stage,'bootstrap-recheck');
});
