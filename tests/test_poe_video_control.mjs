import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {VIDEO_ACTION,VIDEO_ENTRY,VIDEO_STARTED,validVideoStartTarget,validVideoStartCommand,startVideoCommand}
  from '../extension/poe-video-start-target.mjs';
import {createDevOperations,validDevCommand,ExtensionDevControl} from '../extension/extension-dev-control.mjs';

function fixture(){
  const f={now:10000,calls:[],permission:true,gets:0,identityCalls:0};
  f.target={task_id:'1'.repeat(32),request_sha256:'2'.repeat(64),grant_id:'3'.repeat(32),case_id:'4'.repeat(32),
    run_id:'5'.repeat(32),command_id:randomUUID(),browser_instance:randomUUID(),extension_id:'a'.repeat(32),
    source_sha256:'6'.repeat(64),tab_id:17,document_id:'synthetic-document'};
  f.command={id:f.target.command_id,action:VIDEO_ACTION,boot_id:randomUUID(),deadline_ms:100000,
    params:{url:VIDEO_ENTRY,intake_id:'7'.repeat(32),plan_sha256:'8'.repeat(64),target:f.target}};
  f.current={instance_id:f.target.browser_instance,boot_id:f.command.boot_id,extension_id:f.target.extension_id};
  f.tab={id:17,url:VIDEO_ENTRY,status:'complete',incognito:false};
  f.api={runtime:{id:f.target.extension_id},permissions:{contains:async permissions=>{
    assert.deepEqual(permissions,{origins:['https://poe.com/*']});return f.permission;
  }},tabs:{get:async id=>{f.gets++;assert.equal(id,17);return f.tab;}}};
  f.video={startBoundVideo:async command=>{f.calls.push(command);return {ok:true,code:VIDEO_STARTED};}};
  f.identity=()=>{f.identityCalls++;return f.current;};
  f.start=(overrides={})=>startVideoCommand({chromeAPI:f.api,video:f.video,identity:f.identity,
    command:f.command,clock:()=>f.now,...overrides});
  return f;
}

test('fixed video command preserves exact target identity and is distinct from text',()=>{
  const f=fixture();
  assert.ok(validVideoStartTarget(f.command.params));assert.ok(validVideoStartCommand(f.command,f.command.boot_id,f.now));
  assert.ok(validDevCommand(f.command,f.command.boot_id,f.now));
  assert.equal(validDevCommand({...f.command,action:'connect-owner-text'},f.command.boot_id,f.now),false);
});

test('other bot, chat, query, fragment, path suffix or injected script cannot become a video command',()=>{
  const f=fixture();
  for(const url of ['https://poe.com/GPT-5.4-Nano','https://poe.com/chat/synthetic1234',VIDEO_ENTRY+'?x=1',
    VIDEO_ENTRY+'#x',VIDEO_ENTRY+'/', 'chrome-extension://'+'a'.repeat(32)+'/popup.html']){
    assert.equal(validVideoStartTarget({...f.command.params,url}),false);
  }
  assert.equal(validVideoStartTarget({...f.command.params,script:'SYNTHETIC_NOT_EXECUTED'}),false);
});

test('data validator rejects coercible ids, newlines, extra fields and unsafe numeric targets',()=>{
  const f=fixture();
  for(const patch of [{tab_id:true},{tab_id:0},{tab_id:Number.MAX_SAFE_INTEGER+1},{tab_id:'17'},
    {task_id:f.target.task_id+'\n'},{document_id:'document\r'},{document_id:''},
    {command_id:[f.target.command_id]},{browser_instance:null},{source_sha256:'x'},
    {extra:true},{extension_id:'z'.repeat(32)}]){
    assert.equal(validVideoStartTarget({...f.command.params,target:{...f.target,...patch}}),false,JSON.stringify(patch));
  }
});

test('outer command must match the frozen command id and precise boot and deadline',()=>{
  const f=fixture();
  for(const patch of [{id:randomUUID()},{boot_id:randomUUID()},{deadline_ms:f.now},{deadline_ms:f.now+120001},
    {deadline_ms:true},{deadline_ms:NaN},{deadline_ms:10000.5},{extra:'value'}]){
    assert.equal(validVideoStartCommand({...f.command,...patch},f.command.boot_id,f.now),false);
  }
});

test('fixed operation calls only the supplied dedicated client with an independent frozen copy',async()=>{
  const f=fixture();assert.deepEqual(await f.start(),{ok:true,code:VIDEO_STARTED});
  assert.equal(f.calls.length,1);assert.deepEqual(f.calls[0],f.command);assert.notEqual(f.calls[0],f.command);
  f.calls[0].params.target.task_id='9'.repeat(32);assert.equal(f.target.task_id,'1'.repeat(32));
});

test('missing client remains unavailable without permission, tab or text fallback',async()=>{
  const f=fixture();let touched=0;
  f.api.permissions.contains=async()=>{touched++;return true;};
  assert.equal((await f.start({video:undefined})).code,'POE_VIDEO_AUTOSTART_UNAVAILABLE');
  assert.equal((await f.start({identity:undefined})).code,'POE_VIDEO_AUTOSTART_UNAVAILABLE');
  assert.equal(touched,0);assert.equal(f.gets,0);assert.equal(f.calls.length,0);
});

test('actual extension, original instance and boot are checked before any page access',async()=>{
  for(const key of ['instance_id','boot_id','extension_id']){
    const f=fixture();f.current[key]='changed';
    assert.equal((await f.start()).code,'POE_VIDEO_START_CLIENT_CHANGED');assert.equal(f.gets,0);assert.equal(f.calls.length,0);
  }
  const f=fixture();f.api.runtime.id='b'.repeat(32);
  assert.equal((await f.start()).code,'POE_VIDEO_START_CLIENT_CHANGED');assert.equal(f.calls.length,0);
});

test('missing existing website permission never requests a new one',async()=>{
  const f=fixture();f.permission=false;
  assert.equal((await f.start()).code,'DEV_POE_PERMISSION_REQUIRED');assert.equal(f.gets,0);assert.equal(f.calls.length,0);
});

test('identity change or deadline reached while checking permission stops before tab access',async()=>{
  for(const kind of ['identity','deadline']){
    const f=fixture();f.api.permissions.contains=async()=>{
      if(kind==='identity')f.current.boot_id=randomUUID();else f.now=f.command.deadline_ms;
      return true;
    };
    assert.equal((await f.start()).code,kind==='identity'?'POE_VIDEO_START_CLIENT_CHANGED':'DEV_COMMAND_EXPIRED');
    assert.equal(f.gets,0);assert.equal(f.calls.length,0);
  }
});

test('navigating, loading, incognito or a different tab cannot start video',async()=>{
  for(const patch of [{url:VIDEO_ENTRY+'/'},{pendingUrl:VIDEO_ENTRY},{incognito:true},{status:'loading'},{id:18}]){
    const f=fixture();f.tab={...f.tab,...patch};
    assert.equal((await f.start()).code,'DEV_POE_TAB_CHANGED');assert.equal(f.calls.length,0);
  }
});

test('tab lookup errors are reduced to fixed codes with no leaked exception text',async()=>{
  const f=fixture();f.api.tabs.get=async()=>{throw new Error('SYNTHETIC PRIVATE DETAIL');};
  assert.deepEqual(await f.start(),{ok:false,code:'POE_VIDEO_START_FAILED'});assert.equal(f.calls.length,0);
});

test('identity or deadline changes during tab lookup stop before Native client invocation',async()=>{
  for(const kind of ['identity','deadline']){
    const f=fixture();f.api.tabs.get=async()=>{
      if(kind==='identity')f.current.instance_id=randomUUID();else f.now=f.command.deadline_ms;
      return f.tab;
    };
    assert.equal((await f.start()).code,kind==='identity'?'POE_VIDEO_START_CLIENT_CHANGED':'DEV_COMMAND_EXPIRED');
    assert.equal(f.calls.length,0);
  }
});

test('unrecognized success, truthy booleans and extra payload cannot be acknowledged as started',async()=>{
  for(const value of [{ok:true,code:'POE_VIDEO_COMPLETED'},{ok:1,code:VIDEO_STARTED},{ok:false,code:VIDEO_STARTED},
    {ok:true,code:VIDEO_STARTED,link:'https://poe.com/chat/synthetic1234'},{ok:false,code:'SYNTHETIC_STOP\n'}]){
    const f=fixture();f.video.startBoundVideo=async()=>value;
    assert.equal((await f.start()).code,'POE_VIDEO_START_RESULT_INVALID');
  }
});

test('client startup identity loss yields a failure receipt, never a replacement invocation',async()=>{
  const f=fixture();f.video.startBoundVideo=async command=>{
    f.calls.push(command);f.current.boot_id=randomUUID();return {ok:true,code:VIDEO_STARTED};
  };
  assert.equal((await f.start()).code,'POE_VIDEO_START_CLIENT_CHANGED');assert.equal(f.calls.length,1);
});

test('common operation arbiter blocks video while any other executor or owner text port is active',async()=>{
  for(const kind of ['other','text']){
    const f=fixture();const run=createDevOperations({chromeAPI:f.api,ownerText:{port:kind==='text'?{}:null},
      video:f.video,identity:f.identity,otherBusy:()=>kind==='other',clock:()=>f.now});
    assert.equal((await run(f.command)).code,kind==='other'?'STOP_OTHER_EXECUTOR_FIRST':'DEV_EXECUTOR_BUSY');
    assert.equal(f.calls.length,0);
  }
});

test('common operation registry passes video to its dedicated fixed route',async()=>{
  const f=fixture();const run=createDevOperations({chromeAPI:f.api,ownerText:{port:null},
    video:f.video,identity:f.identity,otherBusy:()=>false,clock:()=>f.now});
  assert.deepEqual(await run(f.command),{ok:true,code:VIDEO_STARTED});assert.equal(f.calls.length,1);
});

test('video command is journaled once before route execution and cannot be consumed twice',async()=>{
  const f=fixture(),data={};f.api.storage={local:{get:async key=>({[key]:data[key]}),
    set:async value=>Object.assign(data,structuredClone(value))}};
  const control=new ExtensionDevControl({chromeAPI:f.api,report:async()=>({}),execute:async()=>{},clock:()=>f.now,
    nonce:()=>f.command.boot_id});
  await control.consume(f.command);
  assert.equal(data.projectDevCommandsV1[0].id,f.command.id);
  await assert.rejects(control.consume(f.command),{code:'DEV_COMMAND_ALREADY_CONSUMED'});
  assert.equal(data.projectDevCommandsV1.length,1);assert.equal(f.calls.length,0);
});

test('failed durable video command journal stops consumption',async()=>{
  const f=fixture();f.api.storage={local:{get:async()=>({}),set:async()=>{throw new Error('SYNTHETIC_STORAGE_FAILURE');}}};
  const control=new ExtensionDevControl({chromeAPI:f.api,report:async()=>({}),execute:async()=>{},clock:()=>f.now,
    nonce:()=>f.command.boot_id});
  await assert.rejects(control.consume(f.command),/SYNTHETIC_STORAGE_FAILURE/);assert.equal(f.calls.length,0);
});
