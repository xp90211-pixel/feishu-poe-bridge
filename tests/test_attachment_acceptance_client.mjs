import test from 'node:test';
import assert from 'node:assert/strict';
import {AttachmentAcceptanceClient} from '../extension/attachment-acceptance-client.mjs';
import {AttachmentRefreshClient} from '../extension/attachment-refresh-client.mjs';
import {readDailyPopupDiagnostics} from '../extension/daily-popup-diagnostics.mjs';
import {AttachmentAcceptanceJournal,ACCEPTANCE_DIAGNOSTIC_KEY,ACCEPTANCE_PROBE_KEY} from '../extension/attachment-acceptance-journal.mjs';
import {pageError} from '../extension/attachment-page-protocol.mjs';
import {readFileSync} from 'node:fs';
import {backgroundFixture} from './background_fixture.mjs';
import {runInNewContext} from 'node:vm';
import {completionBrowserFixture} from './attachment_completion_browser_fixture.mjs';

const VERSION=JSON.parse(readFileSync(new URL('../extension/manifest.json',import.meta.url),'utf8')).version;
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function memoryStorage(){
  const data={};
  return {async setAccessLevel(){},async set(value){Object.assign(data,structuredClone(value));},
    async get(key){return Object.hasOwn(data,key)?{[key]:structuredClone(data[key])}:{};}};
}


test('Native development command reserves the background against popup starts',async()=>{
  const f=backgroundFixture();f.dev.busy=true;
  for(const action of ['connect-poe-text','start-attachment-acceptance','start-pdf-acceptance','start-png-acceptance','attachment-page-selftest','connect-browser-mock'])
    assert.equal((await f.send(action)).code,'DEV_COMMAND_BUSY');
  assert.equal(f.queries,0);assert.equal(f.connects,0);assert.equal(f.selftests,0);
});

test('pending popup tab lookup prevents Native reload before a business port exists',async()=>{
  const f=backgroundFixture();f.holdQuery=true;
  const pending=f.send('connect-poe-text');await tick();
  assert.equal(f.devOperations.otherBusy(),true);
  await f.settle();await pending;await tick();
  assert.equal(f.devOperations.otherBusy(),false);
});

test('background blocks attachment start while either legacy selector is still running',async()=>{
  for(const action of ['start-selection-observation','start-selection-retest']){
    const f=backgroundFixture();
    const selection=f.send(action,{confirmed:true,...(action.endsWith('retest')?{reviewConfirmed:true}:{})});
    await tick();
    try {
      assert.equal(f.selectors.length,1);
      assert.equal((await f.send('start-attachment-acceptance')).code,'STOP_OTHER_EXECUTOR_FIRST');
      assert.equal(f.connects,0);assert.equal(f.queries,0);
    } finally {await f.settle();await selection;}
  }
});

test('background running selector also excludes another selector, self-test and text executor',async()=>{
  const f=backgroundFixture(),selection=f.send('start-selection-observation',{confirmed:true});
  await tick();
  try {
    for(const action of ['start-selection-observation','start-selection-retest','attachment-page-selftest','connect-poe-text']){
      const fields=action==='start-selection-observation'?{confirmed:true}:
        action==='start-selection-retest'?{confirmed:true,reviewConfirmed:true}:{};
      let result;
      const pending=f.send(action,fields).then(value=>{result=value;});
      await tick();
      assert.equal(result?.code,'STOP_OTHER_EXECUTOR_FIRST',action);
      await pending;
    }
    assert.equal(f.selectors.length,1);assert.equal(f.selftests,0);assert.equal(f.connects,0);
  } finally {await f.settle();await selection;}
});

test('background releases selector exclusion after either completion or failure',async()=>{
  for(const fail of [false,true]){
    const f=backgroundFixture(),selection=f.send('start-selection-observation',{confirmed:true});
    await tick();
    if(fail)f.selectors[0].reject(new Error('synthetic failure'));else f.selectors[0].resolve({ok:true});
    await selection;
    try {
      assert.equal((await f.send('start-attachment-acceptance')).state,'RUNNING');
      assert.equal(f.connects,1);
    } finally {await f.settle();}
  }
});

test('background attachment lookup excludes both legacy selectors before opening its Native port',async()=>{
  const f=backgroundFixture();f.holdQuery=true;
  const start=f.send('start-attachment-acceptance');await tick();
  try {
    for(const action of ['start-selection-observation','start-selection-retest']){
      assert.equal((await f.send(action,{confirmed:true,reviewConfirmed:true})).code,'STOP_OTHER_EXECUTOR_FIRST');
    }
    assert.equal(f.selectors.length,0);assert.equal(f.connects,0);
  } finally {await f.settle();await start;}
});

test('background refuses foreign popup senders without reserving a selector or attachment run',async()=>{
  const f=backgroundFixture();
  for(const action of ['start-selection-observation','start-attachment-acceptance','start-pdf-acceptance']){
    assert.equal((await f.send(action,{confirmed:true},{id:'different',url:'https://poe.com/'})).code,'SENDER_REJECTED');
  }
  assert.equal(f.selectors.length,0);assert.equal(f.connects,0);
  try {assert.equal((await f.send('start-attachment-acceptance')).state,'RUNNING');}
  finally {await f.settle();}
});
function fixture(){
  let resolve,reject,queryResolve;
  const operation=new Promise((yes,no)=>{resolve=yes;reject=no;});
  const f={connects:0,runs:0,cancels:0,disconnects:0,other:false,
    tabs:[{id:12,url:'https://poe.com/GPT-5.4-Nano',status:'complete'}]};
  const port={disconnect(){f.disconnects++;}};
  const work={run(id){assert.equal(id,12);f.runs++;return operation;},status(){return {state:'ACTIVE'};},
    async cancel(){f.cancels++;reject(Object.assign(new Error(),{code:'ATTACHMENT_PAGE_CLIENT_CANCELLED'}));}};
  const api={storage:{local:memoryStorage()},tabs:{query:async options=>{
    assert.deepEqual(options,{active:true,lastFocusedWindow:true});
    if(f.holdQuery)return new Promise(resolve=>{queryResolve=resolve;});return f.tabs;
  }}};
  const options={chromeAPI:api,connect:()=>{f.connects++;return port;},otherActive:()=>f.other,
    workflowFactory:({port:p,chromeAPI:a})=>{assert.equal(p,port);assert.equal(a,api);return work;}};
  Object.assign(f,{options,work,resolve,reject,releaseQuery:()=>queryResolve(f.tabs)});
  f.client=new AttachmentAcceptanceClient(options);return f;
}

test('constructing the popup controller performs no connection or page operation',()=>{
  const f=fixture();assert.equal(f.connects,0);assert.equal(f.runs,0);assert.equal(f.client.status().state,'IDLE');
});
test('one deliberate start returns promptly and records completion without retry',async()=>{
  const f=fixture();assert.equal((await f.client.start()).state,'RUNNING');
  assert.equal(f.connects,1);assert.equal(f.runs,1);
  f.resolve({state:'RECORDED',code:'ATTACHMENT_PAGE_CLIENT_RECORDED'});await tick();
  assert.equal(f.client.status().state,'RECORDED');assert.equal(f.client.status().poe_send_enabled,false);
  assert.equal((await f.client.start()).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');assert.equal(f.connects,1);
});
test('an old chat or loading tab never opens a Native port',async()=>{
  for(const tab of [{id:12,url:'https://poe.com/chat/synthetic1234',status:'complete'},
    {id:12,url:'https://poe.com/GPT-5.4-Nano',status:'loading'}]){
    const f=fixture();f.tabs=[tab];assert.equal((await f.client.start()).code,'OPEN_EMPTY_NANO_PAGE_REQUIRED');
    assert.equal(f.connects,0);
  }
});
test('another active executor blocks before tab query or connection',async()=>{
  const f=fixture();f.other=true;assert.equal((await f.client.start()).code,'STOP_OTHER_EXECUTOR_FIRST');
  assert.equal(f.connects,0);assert.equal(f.runs,0);
});
test('starting another executor during tab lookup is caught before connection',async()=>{
  const f=fixture();f.holdQuery=true;const start=f.client.start();await tick();
  f.other=true;f.releaseQuery();assert.equal((await start).code,'STOP_OTHER_EXECUTOR_FIRST');assert.equal(f.connects,0);
});
test('concurrent clicks own only one pending lookup and Native connection',async()=>{
  const f=fixture();f.holdQuery=true;const start=f.client.start();await tick();
  assert.equal((await f.client.start()).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');
  f.releaseQuery();await start;assert.equal(f.connects,1);assert.equal(f.runs,1);
  await f.client.stop();
});
test('stopping during lookup prevents a later connection',async()=>{
  const f=fixture();f.holdQuery=true;const start=f.client.start();await tick();
  await f.client.stop();f.releaseQuery();await start;
  assert.equal(f.connects,0);assert.equal(f.runs,0);assert.equal(f.client.status().state,'CANCELLED');
});
test('failed or uncertain workflow remains closed to another start',async()=>{
  const f=fixture();await f.client.start();
  const error=pageError('ATTACHMENT_PAGE_CLIENT_DISCONNECTED');error.message='private detail';f.reject(error);await tick();
  assert.equal(f.client.status().code,'ATTACHMENT_PAGE_CLIENT_DISCONNECTED');
  assert.equal((await f.client.start()).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');
  assert.equal(f.connects,1);assert.doesNotMatch(JSON.stringify(f.client.status()),/private detail/);
});
test('no queued candidate permits a later deliberate check without repeating a task',async()=>{
  const f=fixture();await f.client.start();f.resolve({state:'EMPTY',code:'ATTACHMENT_PAGE_CLIENT_NO_TASK'});await tick();
  assert.equal(f.client.status().state,'EMPTY');await f.client.start();assert.equal(f.connects,2);assert.equal(f.runs,2);await tick();
});
test('untrusted exception text or a spoofed code is kept out of diagnostics',async()=>{
  const f=fixture();await f.client.start();
  f.reject(Object.assign(new Error('private detail'),{code:'ATTACHMENT_PAGE_CLIENT_DISCONNECTED'}));await tick();
  assert.equal(f.client.status().code,'ATTACHMENT_PAGE_FAILED');assert.doesNotMatch(JSON.stringify(f.client.status()),/private/);
});
test('stop cancels the owning workflow and a late result cannot overwrite cancellation',async()=>{
  const f=fixture();await f.client.start();await f.client.stop();await tick();
  assert.equal(f.cancels,1);assert.equal(f.client.status().state,'CANCELLED');assert.equal(f.client.status().poe_send_enabled,false);
  assert.equal((await f.client.start()).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');
});
test('stopping after completion preserves the recorded answer status',async()=>{
  const f=fixture();await f.client.start();f.resolve({state:'RECORDED',code:'ATTACHMENT_PAGE_CLIENT_RECORDED'});await tick();
  assert.equal((await f.client.stop()).state,'RECORDED');assert.equal(f.cancels,0);
});
test('a constructor failure closes the already opened Native port',async()=>{
  const f=fixture();f.options.workflowFactory=()=>{throw new Error('private constructor detail');};
  const client=new AttachmentAcceptanceClient(f.options);assert.equal((await client.start()).state,'FAILED');
  assert.equal(f.connects,1);assert.equal(f.disconnects,1);assert.equal(f.runs,0);
  assert.doesNotMatch(JSON.stringify(client.status()),/private/);
});
test('a later constructor failure after EMPTY closes the new port instead of cancelling the old workflow',async()=>{
  const f=fixture();const factory=f.options.workflowFactory;let created=0;
  f.options.workflowFactory=options=>{if(++created===2)throw new Error('synthetic constructor failure');return factory(options);};
  const client=new AttachmentAcceptanceClient(f.options);await client.start();
  f.resolve({state:'EMPTY',code:'ATTACHMENT_PAGE_CLIENT_NO_TASK'});await tick();
  assert.equal((await client.start()).state,'FAILED');assert.equal(f.connects,2);assert.equal(f.disconnects,1);assert.equal(f.cancels,0);
});

function durableFixture(){
  const f=fixture(),data={};let gets=0,sets=0;
  const storage={
    async setAccessLevel(value){assert.deepEqual(value,{accessLevel:'TRUSTED_CONTEXTS'});},
    async get(key){gets++;return Object.hasOwn(data,key)?{[key]:structuredClone(data[key])}:{};},
    async set(value){sets++;Object.assign(data,structuredClone(value));}
  };
  f.options.chromeAPI.storage={local:storage};f.client=new AttachmentAcceptanceClient(f.options);
  return Object.assign(f,{data,storage,storageCounts:()=>({gets,sets})});
}

test('after worker restart a failed last run retains its fixed cause without connecting or exposing exception text',async()=>{
  const f=durableFixture();await f.client.start();
  const error=pageError('POE_PARAMETERS_CONTROLS_CHANGED');error.message='private content';f.reject(error);await tick();
  const restored=new AttachmentAcceptanceClient(f.options);
  const result=await restored.statusForPopup();
  assert.equal(result.state,'FAILED');assert.equal(result.code,'POE_PARAMETERS_CONTROLS_CHANGED');
  assert.equal(result.diagnostic_source,'saved_last_run');assert.equal(result.diagnostic_only,true);
  assert.equal(result.poe_send_enabled,false);assert.equal(result.automatic_retry,false);
  assert.equal(f.connects,1);assert.equal(f.runs,1);assert.doesNotMatch(JSON.stringify(f.data),/private content/);
});

test('interrupted worker restores a review status instead of claiming the task never started',async()=>{
  const f=durableFixture();await f.client.start();
  try {
    const restored=new AttachmentAcceptanceClient(f.options),result=await restored.statusForPopup();
    assert.equal(result.state,'NEEDS_REVIEW');assert.equal(result.code,'ATTACHMENT_ACCEPTANCE_INTERRUPTED');
    assert.equal(result.recorded_state,'STARTING');assert.equal(result.poe_send_enabled,false);
    assert.equal(f.connects,1);assert.equal(f.runs,1);
  }finally{await f.client.stop();}
});

test('completed diagnostics survive worker restart but never enable another send',async()=>{
  const f=durableFixture();await f.client.start();
  f.resolve({state:'RECORDED',code:'ATTACHMENT_PAGE_CLIENT_RECORDED'});await tick();
  const result=await new AttachmentAcceptanceClient(f.options).statusForPopup();
  assert.equal(result.state,'RECORDED');assert.equal(result.poe_send_enabled,false);assert.equal(result.diagnostic_only,true);
  assert.equal(f.runs,1);assert.equal(f.connects,1);
});

test('initial diagnostic write failure stops before any Native or page operation',async()=>{
  const f=durableFixture();f.storage.set=async()=>{throw new Error('private storage detail');};
  const result=await f.client.start();
  assert.equal(result.state,'FAILED');assert.equal(result.code,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
  assert.equal(f.connects,0);assert.equal(f.runs,0);
  assert.equal((await f.client.start()).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');
  assert.doesNotMatch(JSON.stringify(result),/private storage/);
});

test('unverifiable diagnostic write is not permission to begin a workflow',async()=>{
  const f=durableFixture();f.storage.set=async()=>{};
  assert.equal((await f.client.start()).code,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
  assert.equal(f.connects,0);assert.equal(f.runs,0);
});

test('diagnostic reader refuses corrupt or injected records without emitting their content',async()=>{
  const f=durableFixture();f.data[ACCEPTANCE_DIAGNOSTIC_KEY]={format:'attachment_acceptance_diagnostic_v1',
    updated_ms:Date.now(),status:{state:'RUNNING',code:'private token',workflow:null,question:'private question'}};
  const result=await f.client.statusForPopup();
  assert.equal(result.code,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');assert.equal(result.state,'NEEDS_REVIEW');
  assert.doesNotMatch(JSON.stringify(result),/private token|private question/);assert.equal(f.connects,0);
});

test('diagnostic record contains only bounded codes and state, never arbitrary workflow data',async()=>{
  const f=durableFixture(),journal=new AttachmentAcceptanceJournal({storage:f.storage});
  await journal.save({state:'FAILED',code:'ATTACHMENT_PAGE_FAILED',question:'private question',
    workflow:{state:'FAILED',code:'POE_PARAMETERS_CONTROLS_CHANGED',page_cleanup:'CONFIRMED',file:'private file',
      route:{state:'FAILED',code:'POE_PARAMETERS_CONTROLS_CHANGED',page_state:'FAILED',cleanup:'CONFIRMED',answer:'private answer'}}});
  const record=await journal.read();
  assert.equal(record.status.workflow.route.code,'POE_PARAMETERS_CONTROLS_CHANGED');
  assert.doesNotMatch(JSON.stringify(record),/private|question|answer|file/);
});

test('serialized diagnostic writes retain cancellation after a slow earlier write',async()=>{
  const f=durableFixture(),journal=new AttachmentAcceptanceJournal({storage:f.storage});
  let release;const original=f.storage.set;let calls=0;
  f.storage.set=async value=>{if(++calls===1)await new Promise(resolve=>{release=resolve;});await original(value);};
  const first=journal.save({state:'STARTING',code:'ATTACHMENT_ACCEPTANCE_STARTING'});await tick();
  const last=journal.save({state:'CANCELLED',code:'ATTACHMENT_ACCEPTANCE_CANCELLED'});
  release();await Promise.all([first,last]);
  assert.equal((await journal.read()).status.state,'CANCELLED');assert.equal(calls,2);
});

test('stopping during the initial diagnostic write prevents a late Native connection',async()=>{
  const f=durableFixture();let release;const original=f.storage.set;let calls=0;
  f.storage.set=async value=>{if(++calls===1)await new Promise(resolve=>{release=resolve;});await original(value);};
  const starting=f.client.start();await tick();
  const stopping=f.client.stop();release();await Promise.all([starting,stopping]);
  assert.equal(f.connects,0);assert.equal(f.runs,0);
  assert.equal((await new AttachmentAcceptanceClient(f.options).statusForPopup()).state,'CANCELLED');
});

test('a fresh diagnostic read does not save, connect or create an execution record',async()=>{
  const f=durableFixture();const result=await f.client.statusForPopup();
  assert.equal(result.code,'ATTACHMENT_ACCEPTANCE_NOT_STARTED');assert.equal(result.state,'IDLE');
  assert.deepEqual(f.storageCounts(),{gets:1,sets:0});assert.equal(f.connects,0);
});

test('storage object-key reordering does not invalidate an otherwise identical diagnostic record',async()=>{
  const f=durableFixture();
  const reorder=value=>value&&typeof value==='object'?Array.isArray(value)?value.map(reorder):
    Object.fromEntries(Object.keys(value).sort().map(key=>[key,reorder(value[key])])):value;
  f.storage.set=async value=>Object.assign(f.data,reorder(value));
  try {
    assert.equal((await f.client.start()).state,'RUNNING');
    const result=await new AttachmentAcceptanceClient(f.options).statusForPopup();
    assert.equal(result.state,'NEEDS_REVIEW');assert.equal(result.code,'ATTACHMENT_ACCEPTANCE_INTERRUPTED');
    assert.equal(f.connects,1);assert.equal(f.runs,1);
  }finally{await f.client.stop();}
});

test('an in-memory start wins over an older pending diagnostic status read',async()=>{
  const f=fixture();let release;
  const journal={read:()=>new Promise(resolve=>{release=resolve;}),save:async()=>{}};
  const client=new AttachmentAcceptanceClient({...f.options,journal});
  const reading=client.statusForPopup();await client.start();release(null);
  assert.equal((await reading).state,'RUNNING');await client.stop();
});

test('real page-bundle preparation failure survives a controller restart with no question submit request',async()=>{
  const f=await completionBrowserFixture(),memory=durableFixture();
  f.chromeAPI.tabs.query=async()=>[{id:f.job.tab_id,url:f.job.target_url,status:'complete'}];
  f.chromeAPI.storage={local:memory.storage};
  f.checkbox.disabled=true;
  const options={chromeAPI:f.chromeAPI,connect:()=>f.port,workflowFactory:()=>f.client};
  const owner=new AttachmentAcceptanceClient(options);
  try {
    assert.equal((await owner.start()).state,'RUNNING');
    for(let i=0;i<200&&owner.status().state==='RUNNING';i++)await new Promise(resolve=>setTimeout(resolve,10));
    assert.equal(owner.status().state,'FAILED');
    assert.equal(owner.status().code,'POE_PARAMETERS_CONTROL_DISABLED');
    const restored=await new AttachmentAcceptanceClient(options).statusForPopup();
    assert.equal(restored.code,'POE_PARAMETERS_CONTROL_DISABLED');
    assert.equal(restored.workflow.route.code,'POE_PARAMETERS_CONTROL_DISABLED');
    assert.equal(f.port.requests.filter(r=>r.action==='selection_result').length,1);
    assert.equal(f.port.requests.filter(r=>r.action==='question_submit').length,0);
    assert.equal(f.counts.send,0);assert.equal(f.input.value,'');
  }finally{await f.dispose();}
});

test('missing diagnostic storage refuses Native execution and cannot report not started after restart',async()=>{
  const f=fixture();delete f.options.chromeAPI.storage;
  const owner=new AttachmentAcceptanceClient(f.options);
  assert.equal((await owner.start()).code,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
  assert.equal(f.connects,0);assert.equal(f.runs,0);
  assert.equal((await new AttachmentAcceptanceClient(f.options).statusForPopup()).code,
    'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
});

test('runtime check proves storage without creating a workflow or overwriting last-run diagnostics',async()=>{
  const f=durableFixture();await f.client.start();f.reject(pageError('POE_PARAMETERS_CONTROL_DISABLED'));await tick();
  const before=structuredClone(f.data[ACCEPTANCE_DIAGNOSTIC_KEY]);
  const owner=new AttachmentAcceptanceClient(f.options),connections=f.connects;
  const result=await owner.runtimeInfo();
  assert.equal(result.ok,true);assert.equal(result.code,'ATTACHMENT_RUNTIME_READY');
  assert.equal(result.client_version,VERSION);assert.equal(result.storage_verified,true);
  assert.equal(result.poe_send_enabled,false);assert.equal(result.file_selection_enabled,false);
  assert.equal(f.connects,connections);assert.equal(f.runs,1);
  assert.deepEqual(f.data[ACCEPTANCE_DIAGNOSTIC_KEY],before);
  assert.equal((await owner.statusForPopup()).code,'POE_PARAMETERS_CONTROL_DISABLED');
});

test('an unverified storage probe stops with a fixed code and never connects',async()=>{
  const f=durableFixture();f.storage.set=async()=>{};
  const result=await f.client.runtimeInfo();
  assert.equal(result.ok,false);assert.equal(result.code,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
  assert.equal(result.storage_verified,false);assert.equal(f.connects,0);assert.equal(f.runs,0);
});

test('background runtime identity checks never query a tab or connect Native and reject foreign callers',async()=>{
  const f=backgroundFixture(),result=await f.send('attachment-runtime-info');
  assert.equal(result.ok,true);assert.equal(result.code,'ATTACHMENT_RUNTIME_READY');
  for(const key of ['manifest_version','background_version','client_version'])assert.equal(result[key],VERSION);
  assert.equal(result.extension_id,'synthetic-extension');assert.equal(result.storage_verified,true);
  assert.equal(f.connects,0);assert.equal(f.queries,0);assert.equal(f.works.length,0);
  assert.equal((await f.send('attachment-runtime-info',{extra:true})).code,'INVALID_REQUEST');
  assert.equal((await f.send('attachment-runtime-info',{}, {id:'foreign',url:'https://poe.com/'})).code,'SENDER_REJECTED');
});

test('a running workflow refuses a diagnostic probe without disturbing its previous record',async()=>{
  const f=durableFixture();await f.client.start();const before=structuredClone(f.data);
  try {
    const result=await f.client.runtimeInfo();assert.equal(result.code,'ATTACHMENT_RUNTIME_BUSY');
    assert.deepEqual(f.data,before);assert.equal(f.connects,1);assert.equal(f.runs,1);
  }finally{await f.client.stop();}
});

function popupRuntimeFixture({reply,respond,hold=false,diagnosticAPI={},timers={setTimeout,clearTimeout}}={}){
  const html=readFileSync(new URL('./legacy-extension/popup.html',import.meta.url),'utf8');
  const elements=Object.fromEntries([...html.matchAll(/<[^>]+id="([^"]+)"[^>]*>/g)].map(([tag,id])=>{
    const handlers={};return [id,{disabled:tag.includes('disabled'),textContent:'',handlers,
      addEventListener(type,handler){handlers[type]=handler;}}];
  }));
  let release;const pending=hold?new Promise(resolve=>{release=resolve;}):null;
  const f={elements,calls:[],reply:reply??{ok:true,code:'ATTACHMENT_RUNTIME_READY',mode:'attachment_runtime_diagnostic',
    manifest_version:VERSION,background_version:VERSION,client_version:VERSION,extension_id:'synthetic-extension',
    diagnostic_version:'attachment_acceptance_diagnostic_v1',storage_verified:true,poe_send_enabled:false,file_selection_enabled:false},
    release:()=>release?.()};
  const chrome={...diagnosticAPI,runtime:{id:'synthetic-extension',sendMessage:async request=>{
    f.calls.push(request.action);
    if(request.action==='attachment-runtime-info'){if(pending)await pending;return structuredClone(f.reply);}
    if(respond)return respond(request.action);
    return {ok:true,state:'RUNNING',code:'ATTACHMENT_ACCEPTANCE_RUNNING'};
  }}};
  const source=readFileSync(new URL('./legacy-extension/popup.js',import.meta.url),'utf8').replace(/^import .+;\r?$/gm,'');
  runInNewContext(source,{chrome,...timers,readDailyPopupDiagnostics,document:{getElementById:id=>{
    assert.ok(elements[id],`actual popup has ${id}`);return elements[id];
  }}});
  f.click=id=>elements[id].handlers.click();return f;
}

test('daily popup reads old worker diagnostics without restarting or changing the service',async()=>{
  const reads=[],saved={code:'DAILY_NATIVE_DISCONNECTED',at:1789891200000,state:'STOPPED',ok:false,
    completed:4,task_active:false,question:'must not appear'};
  const current={ok:true,state:'RUNNING',code:'DAILY_READY',enabled:true,completed:1,task_active:false};
  const f=popupRuntimeFixture({respond:()=>current,diagnosticAPI:{
    storage:{local:{async get(key){reads.push(key);return {[key]:saved};}}},
    alarms:{async get(name){reads.push(name);return {name,scheduledTime:1789891500000,periodInMinutes:1};}},
  }});
  await tick();assert.deepEqual(reads,[]);
  await f.click('daily-status');
  const value=JSON.parse(f.elements['daily-result'].textContent),{diagnostics,...status}=value;
  assert.deepEqual(status,current);
  assert.equal(diagnostics.last_status.value.code,'DAILY_NATIVE_DISCONNECTED');
  assert.equal(diagnostics.reconnect_alarm.state,'PRESENT');
  assert.equal(JSON.stringify(value).includes('must not appear'),false);
  assert.deepEqual(reads,['dailyLastStatus','daily-service-reconnect-v1']);
  assert.deepEqual(f.calls,['attachment-runtime-info','daily-status']);
  assert.equal(saved.question,'must not appear');
});

test('daily popup preserves stored diagnostics when the current worker cannot respond',async()=>{
  const f=popupRuntimeFixture({respond:()=>{throw Error('not exposed');},diagnosticAPI:{
    storage:{local:{async get(){return {dailyLastStatus:{code:'DAILY_NATIVE_TIMEOUT',at:1789891200000}};}}},
    alarms:{async get(){return undefined;}},
  }});
  await tick();await f.click('daily-status');
  const value=JSON.parse(f.elements['daily-result'].textContent);
  assert.equal(value.code,'DAILY_SERVICE_UNAVAILABLE');
  assert.equal(value.diagnostics.last_status.value.code,'DAILY_NATIVE_TIMEOUT');
  assert.equal(value.diagnostics.reconnect_alarm.state,'ABSENT');
});

test('popup loads safely and identifies code without any execution request',async()=>{
  const f=popupRuntimeFixture();assert.equal(f.elements['start-attachment-acceptance'].disabled,true);
  await tick();assert.equal(f.elements['start-attachment-acceptance'].disabled,false);
  assert.ok(f.elements['loaded-code'].textContent.includes(VERSION));
  assert.deepEqual(f.calls,['attachment-runtime-info']);
});

test('matching manifest alone cannot enable execution with old background or controller code',async()=>{
  for(const mismatch of ['background_version','client_version']){
    const f=popupRuntimeFixture({hold:true});f.reply[mismatch]='0.6.13';f.release();await tick();
    assert.equal(f.elements['start-attachment-acceptance'].disabled,true);
    await f.click('start-attachment-acceptance');
    assert.equal(f.calls.includes('start-attachment-acceptance'),false);
    assert.equal(JSON.parse(f.elements['attachment-result'].textContent).code,'ATTACHMENT_RUNTIME_VERSION_MISMATCH');
  }
});

test('old background without the runtime action cannot enable attachment execution',async()=>{
  const f=popupRuntimeFixture({reply:{ok:false,code:'ACTION_NOT_IMPLEMENTED'}});await tick();
  await f.click('start-attachment-acceptance');
  assert.equal(f.elements['start-attachment-acceptance'].disabled,true);
  assert.equal(f.calls.includes('start-attachment-acceptance'),false);
});

test('popup rechecks diagnostic storage immediately before one start and refuses a changed result',async()=>{
  const f=popupRuntimeFixture();await tick();f.reply.storage_verified=false;f.reply.ok=false;
  await f.click('start-attachment-acceptance');
  assert.equal(f.calls.filter(x=>x==='attachment-runtime-info').length,2);
  assert.equal(f.calls.includes('start-attachment-acceptance'),false);
  assert.equal(JSON.parse(f.elements['attachment-result'].textContent).code,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
});

test('concurrent popup clicks share the preflight and dispatch only one attachment start',async()=>{
  const f=popupRuntimeFixture({hold:true});
  const first=f.click('start-attachment-acceptance'),second=f.click('start-attachment-acceptance');
  f.release();await Promise.all([first,second]);await tick();
  assert.equal(f.calls.filter(x=>x==='attachment-runtime-info').length,1);
  assert.equal(f.calls.filter(x=>x==='start-attachment-acceptance').length,1);
  assert.equal(f.elements['start-attachment-acceptance'].disabled,true);
});

test('PNG, PDF and TXT buttons share the pending guard and dispatch only the first selected format',async()=>{
  const actions=['start-png-acceptance','start-pdf-acceptance','start-attachment-acceptance'];
  for(const first of actions){
    const f=popupRuntimeFixture({hold:true}),pending=f.click(first),others=actions.filter(action=>action!==first);
    const blocked=others.map(action=>f.click(action));f.release();await Promise.all([pending,...blocked]);await tick();
    assert.equal(f.calls.filter(action=>action===first).length,1);
    for(const action of others)assert.equal(f.calls.includes(action),false);
    for(const action of actions)assert.equal(f.elements[action].disabled,true);
  }
});

test('manual check during popup initialization displays code details without another probe',async()=>{
  const f=popupRuntimeFixture({hold:true}),checking=f.click('attachment-runtime-info');
  f.release();await checking;
  assert.equal(JSON.parse(f.elements['runtime-result'].textContent).code,'ATTACHMENT_RUNTIME_READY');
  assert.deepEqual(f.calls,['attachment-runtime-info']);
});

test('a hung runtime response times out without dispatching an execution and a late reply cannot enable it',async()=>{
  let expire;
  const f=popupRuntimeFixture({hold:true,timers:{setTimeout:fn=>{expire=fn;return 1;},clearTimeout(){}}});
  const check=f.click('attachment-runtime-info');expire();await check;
  assert.equal(JSON.parse(f.elements['runtime-result'].textContent).ok,false);
  assert.equal(f.elements['start-attachment-acceptance'].disabled,true);
  f.release();await tick();
  assert.equal(f.elements['start-attachment-acceptance'].disabled,true);
  assert.deepEqual(f.calls,['attachment-runtime-info']);
});

test('attachment and text diagnostics remain separate when the text response arrives last',async()=>{
  const pending=new Map();
  const f=popupRuntimeFixture({respond:action=>new Promise(resolve=>pending.set(action,resolve))});
  await tick();
  const text=f.click('poe-text-status'),attachment=f.click('attachment-acceptance-status');
  const attachmentResult={ok:false,mode:'synthetic_attachment_acceptance',code:'ATTACHMENT_PAGE_CLIENT_NO_TASK',
    recorded_at_ms:1788925428000};
  const textResult={ok:false,mode:'poe_owner_text',code:'NOT_CONNECTED'};
  pending.get('attachment-acceptance-status')(attachmentResult);await attachment;
  pending.get('poe-text-status')(textResult);await text;
  assert.deepEqual(JSON.parse(f.elements['attachment-result'].textContent),attachmentResult);
  assert.deepEqual(JSON.parse(f.elements['text-result'].textContent),textResult);
  assert.deepEqual(f.calls,['attachment-runtime-info','poe-text-status','attachment-acceptance-status']);
});

test('late attachment start response cannot overwrite a newer terminal status',async()=>{
  const pending=new Map();
  const f=popupRuntimeFixture({respond:action=>new Promise(resolve=>pending.set(action,resolve))});
  await tick();
  const start=f.click('start-attachment-acceptance');await tick();
  assert.ok(pending.has('start-attachment-acceptance'));
  const status=f.click('attachment-acceptance-status');
  pending.get('attachment-acceptance-status')({ok:false,state:'FAILED',code:'POE_PAGE_BLOCKED'});await status;
  pending.get('start-attachment-acceptance')({ok:true,state:'RUNNING',code:'ATTACHMENT_ACCEPTANCE_RUNNING'});await start;
  assert.equal(JSON.parse(f.elements['attachment-result'].textContent).code,'POE_PAGE_BLOCKED');
  assert.equal(f.calls.filter(action=>action==='start-attachment-acceptance').length,1);
});

test('late text connection rejection cannot erase a newer diagnostic',async()=>{
  let rejectConnect;
  const result={ok:false,mode:'poe_owner_text',code:'NOT_CONNECTED'};
  const f=popupRuntimeFixture({respond:action=>action==='connect-poe-text'?
    new Promise((resolve,reject)=>{rejectConnect=reject;}):result});
  await tick();
  const connect=f.click('connect-poe-text');await f.click('poe-text-status');
  rejectConnect(new Error('synthetic delayed disconnect'));await connect;
  assert.deepEqual(JSON.parse(f.elements['text-result'].textContent),result);
});

test('runtime checks preserve attachment results and cannot re-enable a dispatched start',async()=>{
  const f=popupRuntimeFixture();await tick();
  await f.click('start-attachment-acceptance');await f.click('attachment-acceptance-status');
  const attachment=f.elements['attachment-result'].textContent;
  await f.click('attachment-runtime-info');
  assert.equal(f.elements['attachment-result'].textContent,attachment);
  assert.equal(JSON.parse(f.elements['runtime-result'].textContent).code,'ATTACHMENT_RUNTIME_READY');
  assert.equal(f.elements['start-attachment-acceptance'].disabled,true);
  await f.click('start-attachment-acceptance');
  assert.equal(f.calls.filter(action=>action==='start-attachment-acceptance').length,1);
});

test('mutating the storage probe object cannot turn a changed nonce into a successful check',async()=>{
  const f=durableFixture();
  f.storage.set=async value=>{
    value[ACCEPTANCE_PROBE_KEY].nonce='changed';Object.assign(f.data,structuredClone(value));
  };
  assert.equal((await f.client.runtimeInfo()).code,'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
  assert.equal(f.connects,0);assert.equal(f.runs,0);
});
