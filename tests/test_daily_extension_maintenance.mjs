import test from 'node:test';
import assert from 'node:assert/strict';
import {createMaintenanceRuntime,MAINTENANCE_CAPABILITY} from '../extension/daily-extension-maintenance.mjs';
import {DailyNativeClient} from '../extension/daily-client.mjs';
import {installHeadlessWorker} from '../extension/daily-headless-worker.mjs';

const request='1'.repeat(32),oldWorker='2'.repeat(32),newWorker='3'.repeat(32),run='4'.repeat(32);
function fixture(){
  const local={},session={dailyHeadlessBootstrap:{window_id:7,tab_id:8}},requests=[];
  let reloads=0;
  const windows=[{id:7,type:'normal',incognito:false,tabs:[{id:8,windowId:7,url:'about:blank',incognito:false}]}];
  const area=data=>({get:async key=>({[key]:structuredClone(data[key])}),set:async value=>Object.assign(data,structuredClone(value)),
    remove:async key=>{delete data[key];}});
  const api={runtime:{id:'a'.repeat(32),reload:()=>{reloads++;}},windows:{getAll:async()=>structuredClone(windows)},
    storage:{local:area(local),session:area(session)}};
  const client={headless:true,job:null,imageActive:false,runId:run,running:true,loginPaused:false,
    async request(action,fields){requests.push({action,...fields});return {request_id:request,
      reload_permitted:action==='maintenance_begin',reload_verified:action==='maintenance_observe'};}};
  const offer={state:'ARMED',request_id:request,previous_worker_id:oldWorker,expected_build:'new-build',
    extension_id:api.runtime.id,gateway_run_id:run};
  return {api,local,session,windows,client,offer,requests,get reloads(){return reloads;},
    old:createMaintenanceRuntime(api,{workerId:oldWorker,build:'old-build'}),
    next:createMaintenanceRuntime(api,{workerId:newWorker,build:'new-build'})};
}

test('hold and wrong identity cannot call reload, inspect a page, or send a question',async()=>{
  const f=fixture();
  assert.equal(await f.old.handle(f.client,{...f.offer,state:'HELD'}),true);
  for(const changed of [{extension_id:'b'.repeat(32)},{gateway_run_id:'f'.repeat(32)}])
    await assert.rejects(f.old.handle(f.client,{...f.offer,...changed}),/INSTANCE_CHANGED/);
  assert.equal(f.reloads,0);assert.deepEqual(f.requests,[]);
});

test('reload requires exact blank bootstrap and persists intent before the API call',async()=>{
  const f=fixture();
  f.api.runtime.reload=()=>{
    assert.equal(f.local.dailyExtensionMaintenance.state,'RELOAD_REQUESTED');
    assert.equal(f.requests.length,1);assert.equal(f.client.running,false);
  };
  await f.old.handle(f.client,f.offer);
  assert.equal(f.client.loginPaused,false);
  await assert.rejects(f.old.handle(f.client,f.offer),/RELOAD_UNCERTAIN/);
  assert.equal(f.requests.length,1);
});

test('foreign window, draft page or bootstrap change blocks before asking for a reload permit',async()=>{
  for(const change of [f=>f.windows.push({...f.windows[0],id:9}),
    f=>{f.windows[0].tabs[0].url='https://poe.com/';},
    f=>{f.windows[0].tabs[0].pendingUrl='https://poe.com/';},
    f=>{f.session.dailyHeadlessBootstrap.tab_id=9;}]){
    const f=fixture();change(f);
    await assert.rejects(f.old.handle(f.client,f.offer),/BLANK_REQUIRED/);
    assert.equal(f.reloads,0);assert.deepEqual(f.requests,[]);
  }
});

test('lost ACK and tab changes after ACK remain uncertain without a second reload',async()=>{
  for(const after of ['lost-ack','changed-tab']){
    const f=fixture();
    f.client.request=async()=>{
      if(after==='lost-ack')throw new Error('ACK lost');
      f.windows[0].tabs[0].url='https://poe.com/';
      return {request_id:request,reload_permitted:true};
    };
    await assert.rejects(f.old.handle(f.client,f.offer));
    await assert.rejects(f.old.handle(f.client,f.offer),/RELOAD_UNCERTAIN/);
    assert.equal(f.reloads,0);
  }
});

test('a new worker alone is insufficient; a matching update event and build can attest the reload',async()=>{
  const f=fixture();await f.old.handle(f.client,f.offer);assert.equal(f.reloads,1);
  assert.equal(await f.next.ready(),false);
  assert.equal((await f.next.hello()).reloaded_request_id,null);
  await f.next.installed({reason:'install'});assert.equal(await f.next.ready(),false);
  const offer={...f.offer,state:'RELOAD_REQUESTED'};
  await assert.rejects(f.next.handle(f.client,offer,{opening:true}),/NOT_VERIFIED/);
  await f.next.installed({reason:'update'});
  assert.equal(await f.next.ready(),true);
  assert.equal((await f.next.hello()).reloaded_request_id,request);
  assert.equal(await f.next.handle(f.client,offer,{opening:true}),false);
  assert.equal(f.local.dailyExtensionMaintenance.state,'VERIFIED');
  assert.equal(await f.next.handle(f.client,{...offer,state:'VERIFIED'}),true);
  assert.equal(f.reloads,1);
});

test('an update on the original worker or to a different build cannot attest success',async()=>{
  const f=fixture();await f.old.handle(f.client,f.offer);
  await f.old.installed({reason:'update'});
  assert.equal((await f.old.hello()).reloaded_request_id,null);
  const wrong=createMaintenanceRuntime(f.api,{workerId:newWorker,build:'unexpected-build'});
  await wrong.installed({reason:'update'});
  await assert.rejects(wrong.handle(f.client,{...f.offer,state:'RELOAD_REQUESTED'}),/NOT_VERIFIED/);
  assert.equal(f.requests.length,1);
});

test('durable storage failure never calls runtime.reload',async()=>{
  const f=fixture();f.api.storage.local.set=async()=>{throw new Error('storage unavailable');};
  await assert.rejects(f.old.handle(f.client,f.offer),/storage unavailable/);
  assert.equal(f.reloads,0);assert.equal(f.requests.length,0);
});

test('the actual daily client advertises its own worker and holds before login, page work or polling',async()=>{
  const f=fixture();const frames=[];let listener;
  const port={onMessage:{addListener:fn=>{listener=fn;}},onDisconnect:{addListener(){}},disconnect(){},
    postMessage(frame){frames.push(frame);queueMicrotask(()=>listener({v:15,ok:true,seq:frame.seq,
      session:'c'.repeat(32),run_id:run,headless_required:true,result_wait_available:true,
      maintenance:{...f.offer,state:'HELD'},work_pending:false}));}};
  f.api.permissions={contains:async()=>true};
  const client=new DailyNativeClient({chromeAPI:f.api,connect:()=>port,headless:true,maintenance:f.old,
    loginCheck:()=>{throw new Error('login while held');}});
  await client.open();await client.step();client.disconnect();
  assert.equal(frames[0].maintenance.worker_id,oldWorker);
  assert.equal(frames[0].maintenance.capability,MAINTENANCE_CAPABILITY);
  assert.deepEqual(frames.map(x=>x.action),['hello','peek']);assert.equal(f.reloads,0);
});

test('worker startup allows a control connection before update proof and synchronously registers listeners',async()=>{
  const f=fixture();await f.old.handle(f.client,f.offer);
  const handlers={},events=[];
  const event=name=>({addListener:fn=>{events.push(name);handlers[name]=fn;}});
  Object.assign(f.api.runtime,{onStartup:event('startup'),onInstalled:event('installed')});
  f.api.alarms={onAlarm:event('alarm')};
  let restored=0;
  class Controller{async restore(){restored++;}}
  const worker=installHeadlessWorker(f.api,'HeadlessChrome/153',{Controller,maintenance:f.next,remember:async()=>{}});
  assert.deepEqual(events,['startup','installed','alarm']);
  await worker.start();assert.ok(restored>=1);
  assert.equal((await f.next.hello()).reloaded_request_id,null);
  handlers.installed({reason:'update'});
  for(let i=0;i<12;i++)await Promise.resolve();
  await worker.start();assert.ok(restored>=1);
  assert.equal((await f.next.hello()).reloaded_request_id,request);
});

test('only an exact host cancellation receipt clears a PREPARED journal, never a reload intent',async()=>{
  for(const state of ['PREPARED','RELOAD_REQUESTED','VERIFIED']){
    const f=fixture();f.local.dailyExtensionMaintenance={state,request_id:request,previous_worker_id:oldWorker};
    const cancelled={...f.offer,state:'CANCELLED',recovery_required:true};
    if(state==='PREPARED'){
      assert.equal(await f.next.handle(f.client,cancelled),false);
      assert.equal(f.local.dailyExtensionMaintenance,undefined);
    }else{
      await assert.rejects(f.next.handle(f.client,cancelled),/RECORD_UNCONFIRMED/);
      assert.equal(f.local.dailyExtensionMaintenance.state,state);
    }
    assert.equal(f.reloads,0);assert.deepEqual(f.requests,[]);
  }
});

test('an earlier cancellation is read by its exact nonce even after the host starts another maintenance',async()=>{
  const f=fixture();f.local.dailyExtensionMaintenance={state:'PREPARED',request_id:request,previous_worker_id:oldWorker};
  f.client.request=async(action,fields)=>{
    assert.equal(action,'maintenance_receipt');assert.equal(fields.request_id,request);
    return {request_id:request,state:'CANCELLED',expected_build:'new-build'};
  };
  assert.equal(await f.next.handle(f.client,{...f.offer,state:'HELD',request_id:'9'.repeat(32)}),true);
  assert.equal(f.local.dailyExtensionMaintenance,undefined);
  assert.equal(f.reloads,0);
});

test('missing or mismatched host history cannot discard an unresolved journal',async()=>{
  for(const receipt of [{state:'CANCELLED',request_id:'f'.repeat(32)},
    {state:'CANCELLED',request_id:request},{state:'COMPLETE',request_id:request,expected_build:'wrong-build'}]){
    const f=fixture();f.local.dailyExtensionMaintenance={state:'RELOAD_REQUESTED',request_id:request,previous_worker_id:oldWorker};
    f.client.request=async()=>receipt;
    await assert.rejects(f.next.handle(f.client,null),/RECORD_UNCONFIRMED/);
    assert.equal(f.local.dailyExtensionMaintenance.state,'RELOAD_REQUESTED');assert.equal(f.reloads,0);
  }
});

test('persisted completion can reconcile a lost observation ACK without another reload',async()=>{
  const f=fixture();f.local.dailyExtensionMaintenance={state:'RELOAD_REQUESTED',request_id:request,previous_worker_id:oldWorker};
  f.client.request=async(action,fields)=>{
    assert.equal(action,'maintenance_receipt');assert.equal(fields.request_id,request);
    return {request_id:request,state:'COMPLETE',expected_build:'new-build'};
  };
  assert.equal(await f.next.handle(f.client,null),false);
  assert.equal(f.local.dailyExtensionMaintenance.state,'VERIFIED');assert.equal(f.reloads,0);
});

test('restarted workers can read recovery information but never request a new reload permit',async()=>{
  for(const state of ['HELD','ARMED','VERIFIED','RELOAD_REQUESTED']){
    const f=fixture();const offer={...f.offer,state,recovery_required:true,context_matches:false};
    assert.equal(await f.next.handle(f.client,offer,{opening:true}),false);
    assert.equal(await f.next.handle(f.client,offer),true);
    assert.deepEqual(f.requests,[]);assert.equal(f.reloads,0);
  }
});

test('an update arriving after hello can attest the same context, never an unknown cross-run reload',async()=>{
  const f=fixture();await f.old.handle(f.client,f.offer);
  const offer={...f.offer,state:'RELOAD_REQUESTED',recovery_required:true,context_matches:true};
  assert.equal(await f.next.handle(f.client,offer,{opening:true}),false);
  assert.equal(await f.next.handle(f.client,offer),true);
  assert.equal(f.requests.length,1);
  await f.next.installed({reason:'update'});
  assert.equal(await f.next.handle(f.client,{...offer,context_matches:false}),true);
  assert.equal(f.requests.length,1);
  assert.equal(await f.next.handle(f.client,offer),true);
  assert.equal(f.requests[1].action,'maintenance_observe');
  assert.equal(f.requests[1].maintenance.worker_id,newWorker);
  assert.equal(f.requests[1].maintenance.reloaded_request_id,request);
  assert.equal(f.reloads,1);
});

test('actual client keeps recovery connections control-only and preserves safe-exit priority',async()=>{
  for(const stop of [false,true]){
    const f=fixture(),frames=[];let listener,logins=0,exits=0;
    const port={onMessage:{addListener:fn=>{listener=fn;}},onDisconnect:{addListener(){}},disconnect(){},
      postMessage(frame){frames.push(frame);queueMicrotask(()=>listener({v:15,ok:true,seq:frame.seq,
        session:'c'.repeat(32),run_id:run,headless_required:true,result_wait_available:true,
        headless_stop_requested:stop,maintenance:{...f.offer,state:'ARMED',recovery_required:true,context_matches:false},
        work_pending:true,image_browser_available:true}));}};
    f.api.permissions={contains:async()=>true};
    const client=new DailyNativeClient({chromeAPI:f.api,connect:()=>port,headless:true,maintenance:f.next});
    client.checkHeadlessLogin=async()=>{logins++;};
    client.quiesceHeadless=async()=>{exits++;client.running=false;};
    await client.open();await client.step();client.disconnect();
    assert.equal(logins,stop?0:1);assert.equal(exits,stop?1:0);
    assert.deepEqual(frames.map(x=>x.action),stop?['hello']:['hello','peek']);assert.equal(f.reloads,0);
  }
});

test('actual client checks unresolved local intent before image or video recovery even without host offer',async()=>{
  const f=fixture(),frames=[];let listener;
  f.local.dailyExtensionMaintenance={state:'RELOAD_REQUESTED',request_id:request,previous_worker_id:oldWorker};
  const port={onMessage:{addListener:fn=>{listener=fn;}},onDisconnect:{addListener(){}},disconnect(){},
    postMessage(frame){frames.push(frame);queueMicrotask(()=>listener(frame.action==='hello'
      ?{v:15,ok:true,seq:frame.seq,session:'c'.repeat(32),run_id:run,headless_required:true,
        result_wait_available:true,maintenance:null,image_read:{},link_recovery:{}}
      :{v:15,ok:false,seq:frame.seq,code:'DAILY_MAINTENANCE_AUDIT_REQUIRED'}));}};
  f.api.permissions={contains:async()=>true};
  const client=new DailyNativeClient({chromeAPI:f.api,connect:()=>port,headless:true,maintenance:f.next});
  await assert.rejects(client.open(),/AUDIT_REQUIRED/);client.disconnect();
  assert.deepEqual(frames.map(x=>x.action),['hello','maintenance_receipt']);
  assert.equal(f.local.dailyExtensionMaintenance.state,'RELOAD_REQUESTED');assert.equal(f.reloads,0);
});
