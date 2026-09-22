import test from 'node:test';
import assert from 'node:assert/strict';
import {createVideoDocumentReader} from '../extension/poe-video-document.mjs';
import {poeVideoDom} from '../extension/poe-video-dom.mjs';
import {VIDEO_ENTRY,validVideoIdentityTarget} from '../extension/poe-video-start-target.mjs';
import {VideoPageWorkflow} from '../extension/poe-video-workflow.mjs';
import {fixture as nativeFixture} from './video_native_fixture.mjs';
import {fixture} from './video_document_fixture.mjs';

async function waitFor(predicate){
  for(let n=0;n<50;n++){if(predicate())return;await new Promise(resolve=>setImmediate(resolve));}
  assert.fail('synthetic operation did not reach expected boundary');
}
const reject=(promise,code)=>assert.rejects(promise,error=>error.code===code);

test('construction performs no I/O and exposes only two fixed read-only operations',()=>{
  const f=fixture();assert.deepEqual(f.calls,[]);assert.deepEqual(Object.keys(f.reader),['guard','readParameters']);
  assert.ok(Object.isFrozen(f.reader));
  assert.throws(()=>createVideoDocumentReader({chromeAPI:{}}),error=>error.code==='POE_VIDEO_DOCUMENT_CONFIGURATION_INVALID');
});

test('serialized real inspector runs only in the frozen main document and produces a bound guard',async()=>{
  const f=fixture(),before=f.dom.document.body.innerHTML;
  assert.deepEqual(await f.run(),{tab_id:17,document_id:'synthetic-document',url:VIDEO_ENTRY,blocked:false,
    observed_at_ms:150000,empty_draft:true,attachment_count:0,message_count:0});
  assert.deepEqual(f.calls,['permission','tab1','inject','tab2']);
  assert.deepEqual(f.spec,{target:{tabId:17,documentIds:['synthetic-document']},world:'ISOLATED',func:poeVideoDom,args:['guard',{}]});
  assert.equal(f.dom.document.body.innerHTML,before);assert.equal(f.dom.input.value,'');
});

test('actual parameter reader preserves current values and cannot claim they were set or cost-capped',async()=>{
  const f=fixture({panel:true}),before=f.dom.document.body.innerHTML;
  const value=await f.parameters();
  assert.deepEqual(value.generation,{task:'Auto',resolution:'1080p',aspect_ratio:'16:9'});
  assert.equal(value.matches_supported_generation,false);assert.equal(value.parameters_applied,false);assert.equal(value.cost_bound_verified,false);
  assert.deepEqual(f.spec.args,['parameters-read',{}]);assert.equal(f.dom.document.body.innerHTML,before);
});

test('invalid or extended contexts and targets fail before inspecting permission or a page',async()=>{
  for(const patch of [{script:'SYNTHETIC'},{question:'not needed for this read'},
    {target:{tab_id:17}},{target:null},{deadline_ms:'180000'},{deadline_ms:NaN}]){
    const f=fixture();Object.assign(f.context,patch);
    await reject(f.run(),'POE_VIDEO_DOCUMENT_CONTEXT_INVALID');assert.deepEqual(f.calls,[]);
  }
  for(const patch of [{tab_id:true},{tab_id:0},{tab_id:1.5},{tab_id:Number.MAX_SAFE_INTEGER+1},
    {document_id:'doc\n'},{extension_id:'z'.repeat(32)},{browser_instance:'other'},
    {source_sha256:[]},{command_id:''},{extra:1}]){
    const f=fixture();Object.assign(f.target,patch);assert.equal(validVideoIdentityTarget(f.target),false);
    await reject(f.run(),'POE_VIDEO_DOCUMENT_CONTEXT_INVALID');assert.deepEqual(f.calls,[]);
  }
  const f=fixture();await reject(f.reader.guard(f.context,{aborted:false}),'POE_VIDEO_DOCUMENT_CONTEXT_INVALID');
});

test('bad clocks or deadlines are stopped before any browser access',async()=>{
  for(const [key,value] of [['now',-1],['now',NaN],['now',1.1],['mono',NaN],['mono',-1]]){
    const f=fixture();f[key]=value;await reject(f.run(),'POE_VIDEO_DOCUMENT_CLOCK_INVALID');assert.deepEqual(f.calls,[]);
  }
  for(const deadline of [150000,149999,1050001]){
    const f=fixture();f.context.deadline_ms=deadline;await reject(f.run(),'POE_VIDEO_DOCUMENT_EXPIRED');assert.deepEqual(f.calls,[]);
  }
});

test('missing or malformed permission never falls back to activeTab or requests permission',async()=>{
  for(const value of [false,undefined,'true',1,{}]){
    const f=fixture();f.permission=value;
    await reject(f.run(),'DEV_POE_PERMISSION_REQUIRED');assert.deepEqual(f.calls,['permission']);
  }
});

test('wrong extension identity at any asynchronous boundary prevents further work',async()=>{
  const original=fixture();original.api.runtime.id='b'.repeat(32);
  await reject(original.run(),'POE_VIDEO_START_CLIENT_CHANGED');assert.deepEqual(original.calls,[]);
  for(const boundary of ['permission','tab1','inject','tab2']){
    const f=fixture();f.before[boundary]=()=>{f.api.runtime.id='b'.repeat(32);};
    await reject(f.run(),'POE_VIDEO_START_CLIENT_CHANGED');assert.equal(f.calls.at(-1),boundary);
  }
});

test('changed URL, loading, pending navigation and private or ambiguous tabs are refused on both checks',async()=>{
  for(const boundary of ['tab1','tab2'])for(const patch of [{url:VIDEO_ENTRY+'/'},{url:'https://poe.com/GPT-5.4-Nano'},
    {status:'loading'},{pendingUrl:VIDEO_ENTRY},{incognito:true},{incognito:undefined},{id:18}]){
    const f=fixture();f.before[boundary]=()=>{Object.assign(f.tab,patch);};
    await reject(f.run(),'DEV_POE_TAB_CHANGED');assert.equal(f.calls.at(-1),boundary);
    if(boundary==='tab1')assert.equal(f.spec,undefined);
  }
});

test('context mutations while permission is pending cannot retarget the submitted script',async()=>{
  const f=fixture();f.before.permission=()=>{f.context.target.tab_id=18;f.context.target.document_id='another';f.context.deadline_ms=1;};
  const value=await f.run();assert.equal(value.tab_id,17);assert.equal(value.document_id,'synthetic-document');
  assert.deepEqual(f.spec.target,{tabId:17,documentIds:['synthetic-document']});
});

test('foreign frames, changed document, missing result and extra results cannot become a guard',async()=>{
  for(const results of [[],null,{},[{frameId:0,documentId:'other',result:{}}],
    [{frameId:1,documentId:'synthetic-document',result:{}}],
    [{frameId:0,result:{}}],[{frameId:0,documentId:'synthetic-document',result:{},error:'SYNTHETIC'}],
    [{frameId:0,documentId:'synthetic-document',result:{}},{frameId:0,documentId:'synthetic-document',result:{}}]]){
    const f=fixture();f.results=results;await reject(f.run(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');
    assert.equal(f.calls.at(-1),'inject');
  }
});

test('typed DOM rejection is preserved but arbitrary exception text or result codes are suppressed',async()=>{
  const blocked=fixture();blocked.dom.add('<iframe></iframe>');await reject(blocked.run(),'POE_VIDEO_PAGE_BLOCKED');
  const missing=fixture();Object.defineProperty(missing.dom.file,'files',{value:undefined});
  await reject(missing.run(),'POE_VIDEO_NATIVE_FILES_UNVERIFIED');
  for(const result of [{ok:false,code:'SYNTHETIC_PRIVATE_DETAIL'}, {ok:false,code:'POE_VIDEO_PAGE_BLOCKED\n'},
    {ok:false,code:'POE_VIDEO_PAGE_BLOCKED',text:'unexpected'}]){
    const f=fixture();f.results=[{frameId:0,documentId:'synthetic-document',result}];
    await reject(f.run(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  }
});

test('page data cannot claim authority, completion or new metadata',async()=>{
  for(const patch of [{video_submission_allowed:true},{video_completion_verified:true},{native_file_count_verified:false},
    {attachment_count:'0'},{message_count:1},{empty_draft:false},{blocked:'false'},
    {observed_at_ms:150000},{url:VIDEO_ENTRY+'?x=1'},{model:'GPT-5.4-Nano'}]){
    const f=fixture();const value=poeVideoDom('guard',{});
    f.results=[{frameId:0,documentId:'synthetic-document',result:{...value,...patch}}];
    await reject(f.run(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  }
});

test('parameter evidence validates supported values, declared matches and unverified cost flags',async()=>{
  for(const patch of [{generation:{task:'Auto',resolution:'720P',aspect_ratio:'16:9'}},
    {generation:{task:'Auto',resolution:'360p',aspect_ratio:'16:9',cost:0}},
    {matches_supported_generation:true},{parameters_applied:true},{cost_bound_verified:true}]){
    const f=fixture({panel:true});const value=poeVideoDom('parameters-read',{});
    f.results=[{frameId:0,documentId:'synthetic-document',result:{...value,...patch}}];
    await reject(f.parameters(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  }
  const f=fixture({panel:true});f.dom.document.querySelectorAll('select')[1].options[0].selected=true;
  assert.equal((await f.parameters()).matches_supported_generation,true);
});

test('browser exceptions are not retried or exposed and never trigger a frameId fallback',async()=>{
  for(const boundary of ['permission','tab1','inject','tab2']){
    const f=fixture();f.before[boundary]=()=>{throw Error('SYNTHETIC PRIVATE URL OR DATA');};
    await reject(f.run(),'POE_VIDEO_DOCUMENT_ACCESS_FAILED');assert.equal(f.calls.at(-1),boundary);
    assert.ok(f.calls.filter(value=>value==='inject').length<=1);
  }
});

test('observation time comes from before the script and cannot be refreshed by slow later checks',async()=>{
  const f=fixture();f.before.inject=()=>{f.now+=10;f.mono+=10;};f.before.tab2=()=>{f.now+=15;f.mono+=15;};
  assert.equal((await f.run()).observed_at_ms,150000);
  for(const boundary of ['inject','tab2'])for(const key of ['now','mono']){
    const f=fixture();f.before[boundary]=()=>{f[key]+=5001;};
    await reject(f.run(),'POE_VIDEO_DOCUMENT_OBSERVATION_STALE');
  }
});

test('regressed clocks and expired original wall or monotonic deadlines stop after each await',async()=>{
  for(const boundary of ['permission','tab1','inject','tab2'])for(const key of ['now','mono']){
    const regressed=fixture();regressed.before[boundary]=()=>{regressed[key]--;};
    await reject(regressed.run(),'POE_VIDEO_DOCUMENT_CLOCK_INVALID');assert.equal(regressed.calls.at(-1),boundary);
    const expired=fixture();expired.before[boundary]=()=>{expired[key]+=30000;};
    await reject(expired.run(),'POE_VIDEO_DOCUMENT_EXPIRED');assert.equal(expired.calls.at(-1),boundary);
  }
});

test('an already-aborted signal cannot access the browser and no following IPC runs after abort',async()=>{
  const initial=fixture();initial.abort.abort();await reject(initial.run(),'POE_VIDEO_DOCUMENT_ABORTED');assert.deepEqual(initial.calls,[]);
  for(const boundary of ['permission','tab1','inject','tab2']){
    const f=fixture();f.before[boundary]=()=>f.abort.abort();
    await reject(f.run(),'POE_VIDEO_DOCUMENT_ABORTED');assert.equal(f.calls.at(-1),boundary);
  }
});

test('abort during unresolved Chrome IPC stays pending until that exact request settles',async()=>{
  for(const fails of [false,true]){
    const f=fixture();let release;
    f.before.inject=()=>new Promise((resolve,reject)=>{release=()=>fails?reject(Error('SYNTHETIC')):resolve();});
    let settled=false;const result=f.run();result.then(()=>settled=true,()=>settled=true);
    await waitFor(()=>typeof release==='function');f.abort.abort();await new Promise(resolve=>setImmediate(resolve));
    assert.equal(settled,false);release();await reject(result,'POE_VIDEO_DOCUMENT_ABORTED');
    assert.equal(f.tabs,1);assert.equal(f.calls.filter(value=>value==='inject').length,1);
  }
});

test('the actual workflow retains its reservation until a timed-out document request settles',async()=>{
  const n=nativeFixture(),f=fixture();f.api.runtime.id=n.command.params.target.extension_id;
  const reader=createVideoDocumentReader({chromeAPI:f.api,clock:()=>n.now,monotonic:()=>n.mono});
  let release,mutations=0;
  f.before.inject=()=>new Promise(resolve=>{release=resolve;});
  const page={guard:reader.guard,prepare:async()=>{mutations++;},writeDraft:async()=>{mutations++;},
    submit:async()=>{mutations++;},observe:async()=>{mutations++;}};
  const workflow=new VideoPageWorkflow({nativeOptions:{connect:()=>{n.connects++;return n.port;}},page,identity:()=>({instance_id:n.command.params.target.browser_instance,
    boot_id:n.command.boot_id,extension_id:n.command.params.target.extension_id}),clock:()=>n.now,monotonic:()=>n.mono,
    schedule:(fn,ms)=>{n.timers.set(++n.timer,{fn,ms});return n.timer;},cancel:id=>n.timers.delete(id)});
  const start=workflow.startBoundVideo(n.command);await waitFor(()=>typeof release==='function');
  n.fire(10000);assert.equal((await start).code,'POE_VIDEO_PAGE_OPERATION_UNCONFIRMED');
  assert.equal(workflow.busy,true);assert.equal((await workflow.startBoundVideo(n.command)).code,'POE_VIDEO_WORKFLOW_BUSY');
  assert.equal(n.connects,0);assert.equal(mutations,0);
  release();await workflow.waitForIdle();assert.equal(workflow.busy,false);assert.equal(n.connects,0);
});
