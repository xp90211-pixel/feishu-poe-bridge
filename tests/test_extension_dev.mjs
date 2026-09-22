import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {ExtensionDevControl,createDevOperations,validDevCommand} from '../extension/extension-dev-control.mjs';

const flush=async()=>{for(let i=0;i<12;i++)await new Promise(resolve=>setImmediate(resolve));};
function fixture(){
  const f={data:{},messages:[],commands:[],calls:[],timers:new Map(),alarms:new Map(),active:true,
    reloads:0,connects:0,now:Date.now(),dropAck:false,storageFail:false};
  let timerId=0;
  const event=()=>{const handlers=[];return {addListener:fn=>handlers.push(fn),fire:value=>handlers.forEach(fn=>fn(value))};};
  f.api={storage:{local:{async get(key){return structuredClone({[key]:f.data[key]});},async set(value){
    if(f.storageFail)throw new Error('storage failed');Object.assign(f.data,structuredClone(value));
  }}},alarms:{onAlarm:event(),async get(name){return f.alarms.get(name);},
    async create(name,value){f.alarms.set(name,value);},async clear(name){f.alarms.delete(name);}},
  runtime:{onStartup:event(),onInstalled:event(),reload(){f.reloads++;},connectNative(){
    f.connects++;
    const port={onMessage:event(),onDisconnect:event(),disconnect(){},postMessage(request){
      f.messages.push(request);
      const reply={v:10,ok:true,mode:'project_extension_dev',nonce:request.nonce};
      if(request.action==='poll')Object.assign(reply,{active:f.active,command:f.commands.shift()??null});
      if(request.action==='ack'&&f.dropAck)return;
      queueMicrotask(()=>port.onMessage.fire(reply));
    }};f.port=port;return port;
  }}};
  f.ctrl=new ExtensionDevControl({chromeAPI:f.api,report:async()=>({}),clock:()=>f.now,nonce:randomUUID,
    schedule:(fn,ms)=>{f.timers.set(++timerId,{fn,ms});return timerId;},cancel:id=>f.timers.delete(id),
    execute:async command=>{
      assert.ok(f.data.projectDevCommandsV1.some(record=>record.id===command.id),'intent must precede operation');
      f.calls.push(command);
      return {ok:true,code:command.action==='reload'?'DEV_RELOAD_READY':'DEV_PROBE_OK'};
    }});
  f.command=(action='probe',params={})=>({id:randomUUID(),action,params,boot_id:f.ctrl.bootId,deadline_ms:f.now+90000});
  f.advance=async(ms=1000)=>{
    const entry=[...f.timers].find(([,timer])=>timer.ms===ms);assert.ok(entry,`missing timer ${ms}`);
    f.timers.delete(entry[0]);entry[1].fn();await flush();
  };
  f.ready=async()=>{await f.ctrl.enable();await flush();};
  return f;
}

test('development control is off by default and disabled worker startup performs no Native connection',async()=>{
  const f=fixture();f.ctrl.install();await flush();
  assert.equal(f.connects,0);assert.equal(f.alarms.size,0);assert.equal(f.calls.length,0);
});

test('one-time opt-in survives startup and recreates its alarm, without starting a business executor',async()=>{
  const f=fixture();await f.ready();
  const id=f.data.projectDevControlV1.instance_id;
  f.ctrl.disconnect('TEST_DISCONNECT');f.alarms.clear();
  await f.ctrl.wake();await flush();
  assert.equal(f.connects,2);assert.equal(f.alarms.size,1);assert.equal(f.calls.length,0);
  assert.equal(f.ctrl.instanceId,id);
});

test('no local session closes the port and defers reconnect to the alarm',async()=>{
  const f=fixture();f.active=false;await f.ready();
  assert.equal(f.ctrl.port,null);assert.equal(f.timers.size,0);assert.equal(f.calls.length,0);
  assert.equal(f.ctrl.code,'DEV_WAITING_FOR_LOCAL_SESSION');
});

test('disable stops polling and clears the alarm without changing site permissions',async()=>{
  const f=fixture();await f.ready();await f.ctrl.disable();
  assert.equal(f.data.projectDevControlV1.enabled,false);
  assert.equal(f.ctrl.port,null);assert.equal(f.alarms.size,0);assert.equal(f.timers.size,0);
  await f.ctrl.wake();assert.equal(f.connects,1);
});

test('disabling while a connection is opening prevents a late Native connection',async()=>{
  const f=fixture();f.data.projectDevControlV1={enabled:true,instance_id:randomUUID()};
  let release;f.api.alarms.get=()=>new Promise(resolve=>{release=resolve;});
  const opening=f.ctrl.wake();await flush();await f.ctrl.disable();release(null);await opening;
  assert.equal(f.connects,0);assert.equal(f.alarms.size,0);
});

test('an executing command prevents toggles or a second control connection',async()=>{
  const f=fixture();await f.ready();f.ctrl.busy=true;
  assert.equal((await f.ctrl.enable()).code,'DEV_COMMAND_BUSY');
  assert.equal((await f.ctrl.disable()).code,'DEV_COMMAND_BUSY');
  assert.equal(f.connects,1);
});

test('a command is consumed durably before execution and gets one matching receipt',async()=>{
  const f=fixture();await f.ready();const command=f.command();f.commands.push(command);await f.advance();
  assert.equal(f.calls.length,1);
  assert.equal(f.messages.filter(m=>m.action==='ack'&&m.command_id===command.id).length,1);
  assert.equal(f.ctrl.busy,false);
});

test('a replayed command never invokes the executor twice',async()=>{
  const f=fixture();await f.ready();const command=f.command();f.commands.push(command);await f.advance();
  f.commands.push(command);await f.advance();
  assert.equal(f.calls.length,1);
  assert.equal(f.messages.at(-1).result.code,'DEV_COMMAND_ALREADY_CONSUMED');
});

test('failed durable storage prevents any command effect',async()=>{
  const f=fixture();await f.ready();f.storageFail=true;f.commands.push(f.command());await f.advance();
  assert.equal(f.calls.length,0);assert.equal(f.messages.at(-1).result.ok,false);
});

test('bad, expired, or other-worker commands cannot perform actions',async()=>{
  for(const change of [{action:'eval'}, {boot_id:randomUUID()}, {deadline_ms:0}, {extra:true}]){
    const f=fixture();await f.ready();f.commands.push({...f.command(),...change});await f.advance();
    assert.equal(f.calls.length,0);assert.equal(f.ctrl.port,null);
  }
});

test('wrong Native nonce stops control and never sends a command',async()=>{
  const f=fixture();await f.ready();f.port.onMessage.fire({v:10,ok:true,mode:'project_extension_dev',nonce:randomUUID()});
  assert.equal(f.ctrl.port,null);assert.equal(f.calls.length,0);
});

test('reload waits for Native durable acknowledgement and keeps other operations locked',async()=>{
  const f=fixture();await f.ready();f.commands.push(f.command('reload',{expected_version:'0.6.24'}));
  await f.advance();assert.equal(f.reloads,1);assert.equal(f.ctrl.busy,true);assert.equal(f.ctrl.port,null);
  assert.equal(f.messages.at(-1).result.code,'DEV_RELOAD_READY');
});

test('lost reload acknowledgement does not reload or retry',async()=>{
  const f=fixture();await f.ready();f.dropAck=true;f.commands.push(f.command('reload',{expected_version:'0.6.24'}));
  await f.advance();assert.equal(f.reloads,0);await f.advance(10000);
  assert.equal(f.reloads,0);assert.equal(f.ctrl.port,null);assert.equal(f.calls.length,1);
});

function operations(){
  const f={permission:false,other:false,starts:0,stops:0,gets:0,now:Date.now(),
    tab:{id:17,url:'https://poe.com/GPT-5.4-Nano',incognito:false,status:'complete'}};
  const owner={port:null,job:null,pending:null,state:'stopped',async start(...args){f.starts++;f.startArgs=args;return {ok:true,code:'POE_TEXT_READY'};},stop(){f.stops++;}};
  const api={permissions:{async contains(value){assert.deepEqual(value,{origins:['https://poe.com/*']});return f.permission;}},
    tabs:{async get(){f.gets++;return f.tab;}}};
  f.owner=owner;f.api=api;
  f.run=createDevOperations({chromeAPI:api,ownerText:owner,otherBusy:()=>f.other,clock:()=>f.now});
  f.command=(action='connect-owner-text',params={tab_id:17,url:'https://poe.com/GPT-5.4-Nano'})=>
    ({id:randomUUID(),boot_id:randomUUID(),deadline_ms:f.now+90000,action,params});
  return f;
}

test('missing persistent Poe permission returns an actionable result without querying tabs or requesting permission',async()=>{
  const f=operations();assert.equal((await f.run(f.command())).code,'DEV_POE_PERMISSION_REQUIRED');
  assert.equal(f.gets,0);assert.equal(f.starts,0);
});

test('connect uses the exact approved tab and existing owner executor without resume or quota changes',async()=>{
  const f=operations();f.permission=true;
  assert.equal((await f.run(f.command())).code,'POE_TEXT_READY');assert.deepEqual(f.startArgs,[17]);
});

test('changed URL, another model, private window or loading tab cannot connect',async()=>{
  for(const change of [{id:18},{url:'https://poe.com/OtherBot'},{incognito:true},{status:'loading'}]){
    const f=operations();f.permission=true;Object.assign(f.tab,change);
    assert.equal((await f.run(f.command())).code,'DEV_POE_TAB_CHANGED');assert.equal(f.starts,0);
  }
});

test('slow tab lookup cannot start an expired command',async()=>{
  const f=operations();f.permission=true;f.api.tabs.get=async()=>{f.now+=100000;return f.tab;};
  assert.equal((await f.run(f.command())).code,'DEV_COMMAND_EXPIRED');assert.equal(f.starts,0);
});

test('reload and stop never interrupt busy business work',async()=>{
  const f=operations();f.other=true;
  assert.equal((await f.run(f.command('reload',{expected_version:'0.6.24'}))).code,'STOP_OTHER_EXECUTOR_FIRST');
  f.other=false;f.owner.port={};
  assert.equal((await f.run(f.command('reload',{expected_version:'0.6.24'}))).code,'DEV_EXECUTOR_BUSY');
  f.owner.pending={};
  assert.equal((await f.run(f.command('stop-owner-text',{}))).code,'DEV_EXECUTOR_BUSY');assert.equal(f.stops,0);
});

test('only frozen supported targets and actions pass validation',()=>{
  const f=operations();const command=f.command();
  for(const url of ['chrome://extensions/','https://poe.com/OtherBot','https://poe.com/GPT-5.4-Nano?x=1'])
    assert.equal(validDevCommand({...command,params:{tab_id:17,url}},command.boot_id,f.now),false);
  assert.equal(validDevCommand({...command,action:'permissions-request'},command.boot_id,f.now),false);
});

test('saved daily diagnostic reads only fixed code, time and tab IDs while business is busy',async()=>{
  const f=operations();f.other=true;
  f.api.storage={local:{async get(key){return key==='dailyLastStatus'
    ?{dailyLastStatus:{code:'DAILY_EXECUTOR_TAB_CHANGED',at:123,state:'STOPPED',secret:'never expose'}}
    :{dailyTabId:29};}},session:{async get(){return {dailyOwnedTab:{id:29,url:'never expose'}};}}};
  f.api.alarms={async get(){return undefined;}};
  assert.deepEqual(await f.run(f.command('read-daily-diagnostic',{})),
    {ok:true,code:'DAILY_EXECUTOR_TAB_CHANGED',recorded_at_ms:123,tab_id:29,owned_tab_id:29});
  assert.equal(f.gets,0);assert.equal(f.starts,0);assert.equal(f.stops,0);
  assert.equal(validDevCommand(f.command('read-daily-diagnostic',{script:'anything'}),f.command().boot_id,f.now),false);
});

test('actual daily diagnostic crosses the controller acknowledgement boundary without losing typed fields',async()=>{
  const f=fixture();await f.ready();
  f.data.dailyLastStatus={code:'DAILY_EXECUTOR_TAB_CHANGED',at:123};f.data.dailyTabId=29;
  f.api.storage.session={async get(){return {};}};
  f.ctrl.execute=createDevOperations({chromeAPI:f.api,otherBusy:()=>true,clock:()=>f.now});
  f.commands.push(f.command('read-daily-diagnostic'));await f.advance();
  assert.deepEqual(f.messages.at(-1).result,{ok:true,code:'DAILY_EXECUTOR_TAB_CHANGED',recorded_at_ms:123,tab_id:29,owned_tab_id:null});
  for(const extra of [{body:'private'},{tab_id:true},{recorded_at_ms:f.now+1}]){
    f.ctrl.execute=async()=>({ok:true,code:'DAILY_EXECUTOR_TAB_CHANGED',recorded_at_ms:123,tab_id:29,owned_tab_id:null,...extra});
    f.commands.push(f.command('read-daily-diagnostic'));await f.advance();
    assert.equal(f.messages.at(-1).result.code,'DEV_INVALID_OPERATION_RESULT');
  }
});

test('window observation uses a fixed read-only command and preserves typed fields through ACK',async()=>{
  const f=fixture();await f.ready();f.data.dailyTabId=29;
  const session={dailyOwnedTab:{id:29},dailyOwnedWindow:{id:8,tab_id:29}};
  f.api.storage.session={async get(key){return {[key]:session[key]};}};
  f.api.tabs={query:async()=>[{id:29,windowId:8,active:true,url:'https://poe.com/private'},
    {id:30,windowId:9,active:true,title:'not exposed'}]};
  f.api.windows={getAll:async()=>[{id:8,type:'normal',state:'minimized',focused:false,incognito:false},
    {id:9,type:'normal',state:'normal',focused:true,incognito:false}]};
  f.ctrl.execute=createDevOperations({chromeAPI:f.api,otherBusy:()=>true,clock:()=>f.now});
  f.commands.push(f.command('read-daily-window'));await f.advance();
  const result=f.messages.at(-1).result;
  assert.equal(result.code,'DAILY_WINDOW_OBSERVED');assert.equal(result.exclusive,true);
  assert.equal(result.focused_tab_id,30);assert.equal(result.window_id,8);
  assert.equal(/private|exposed/.test(JSON.stringify(result)),false);
  assert.equal(validDevCommand(f.command('read-daily-window',{window_id:9}),f.ctrl.bootId,f.now),false);
  f.ctrl.execute=async()=>({...result,url:'private'});
  f.commands.push(f.command('read-daily-window'));await f.advance();
  assert.equal(f.messages.at(-1).result.code,'DEV_INVALID_OPERATION_RESULT');
});

test('group observation crosses the real fixed command and ACK boundary with bounded in-flight metadata',async()=>{
  const f=fixture();await f.ready();f.data.dailyTabId=29;
  f.api.storage.session={async get(){return {};}};
  f.api.tabs={query:async()=>[{id:29,windowId:8,groupId:7,active:false,frozen:false,discarded:false,url:'https://poe.com/private'},
    {id:30,windowId:8,active:true,title:'private'}]};
  f.api.windows={getAll:async()=>[{id:8,focused:true}]};
  f.api.tabGroups={get:async()=>({id:7,windowId:8,collapsed:false})};
  f.ctrl.execute=createDevOperations({chromeAPI:f.api,otherBusy:()=>true,clock:()=>f.now});
  f.commands.push(f.command('read-daily-group'));await f.advance();
  const result=f.messages.at(-1).result;
  assert.equal(result.code,'DAILY_GROUP_OBSERVED');assert.equal(result.current.work_tab_id,30);
  assert.equal(result.current.active,false);assert.equal(result.current.collapsed,false);
  assert.equal(/private|https/.test(JSON.stringify(result)),false);
  assert.equal(validDevCommand(f.command('read-daily-group',{window_id:9}),f.ctrl.bootId,f.now),false);
  f.ctrl.execute=async()=>({...result,current:{...result.current,url:'private'}});
  f.commands.push(f.command('read-daily-group'));await f.advance();
  assert.equal(f.messages.at(-1).result.code,'DEV_INVALID_OPERATION_RESULT');
});
