import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {fixture as documentFixture} from './video_document_fixture.mjs';
import {VIDEO_PROBE_ACTION,VIDEO_PROBE_OK,VIDEO_PROBE_VERSION,validVideoProbeCommand,validVideoProbeParams,
  validVideoProbeResult,inspectVideoPage,poeVideoProbeIdentityDom} from '../extension/poe-video-page-probe.mjs';
import {validDevCommand,createDevOperations,ExtensionDevControl} from '../extension/extension-dev-control.mjs';

function fixture({panel=false}={}){
  const f=documentFixture({panel});
  f.now=150000;f.mono=100;
  const p=f.params={inspection_id:randomUUID(),browser_instance:randomUUID(),boot_id:randomUUID(),extension_id:'a'.repeat(32),
    source_sha256:'a'.repeat(64),source_version:VIDEO_PROBE_VERSION,regression_run_id:randomUUID(),tab_id:17,
    url:f.tab.url,phase:panel?'parameters':'blank',document_id:panel?'synthetic-document':null};
  f.command={id:p.inspection_id,action:VIDEO_PROBE_ACTION,boot_id:p.boot_id,deadline_ms:180000,params:p};
  f.current={instance_id:p.browser_instance,boot_id:p.boot_id,extension_id:p.extension_id};
  f.api.runtime.getManifest=()=>({version:VIDEO_PROBE_VERSION});
  f.dom.add('<ul data-pdl-sidebar-menu><li><a href="/settings" aria-label="Settings">Settings</a></li><li data-pdl-sidebar-menu-item><button data-pdl-sidebar-menu-button data-state="closed" aria-label="Synthetic owner"><div data-pdl-avatar><img alt="Synthetic owner"></div><span>Synthetic owner</span></button></li></ul>');
  class SyntheticFileList {get length(){return f.fileCount??0;}item(){return null;}}
  class SyntheticInput {get files(){return f.nativeFiles;}}
  f.nativeFiles=new SyntheticFileList();
  Object.assign(f.scope,{HTMLInputElement:SyntheticInput,FileList:SyntheticFileList});
  f.identity=()=>f.current;
  f.read=()=>inspectVideoPage({chromeAPI:f.api,identity:f.identity,command:f.command,clock:()=>f.now,monotonic:()=>f.mono});
  return f;
}

test('existing result uses a fixed production content bundle and pins the actual document',async()=>{
  const f=fixture();delete f.params.source_sha256;delete f.params.regression_run_id;
  Object.assign(f.params,{phase:'result',url:'https://poe.com/chat/synthetic1234',question_id:'message-101',
    answer_id:'message-102',question:'existing video',document_id:null});
  f.tab.url=f.params.url;
  const seen=[];
  f.api.scripting.executeScript=async spec=>{
    seen.push(spec);assert.equal(spec.world,'ISOLATED');
    if(seen.length>1)assert.deepEqual(spec.target,{tabId:17,documentIds:['actual-document']});
    const result=seen.length===3?{ok:true,code:'DAILY_VIDEO_EXISTING_RESULT_READ',bytes:40000,chunks:3,
      declared_size:40000,width:640,height:360,duration:3.008,mime:'video/mp4',byob:true,complete:true}:{url:f.tab.url};
    return [{frameId:0,documentId:'actual-document',result}];
  };
  const result=await f.read();assert.equal(result.ok,true,result.code);assert.equal(result.observation.bytes,40000);
  assert.deepEqual(seen[1].files,['daily-page-bundle.js']);
  assert.deepEqual(seen[2].args[0],{url:f.params.url,question_id:'message-101',answer_id:'message-102',question:'existing video'});
  for(const extra of [{fetch_url:'https://example.invalid/'},{task_id:'fake'},{script:'arbitrary'}])
    assert.equal(validVideoProbeParams({...f.params,...extra}),false);
  assert.equal(validVideoProbeResult({...result,observation:{...result.observation,byob:false}},f.command,f.now),false);
});

test('existing-result loading is worker-driven and rechecks identity, document and deadline',async()=>{
  for(const mode of ['complete','expired','changed-tab','changed-document','invalid-stage']) {
    const f=fixture();delete f.params.source_sha256;delete f.params.regression_run_id;
    Object.assign(f.params,{phase:'result',url:'https://poe.com/chat/synthetic1234',question_id:'message-101',
      answer_id:'message-102',question:'existing video',document_id:null});f.tab.url=f.params.url;
    let reads=0,waits=0;const targets=[];
    f.api.scripting.executeScript=async spec=>{
      targets.push(spec.target);
      let result={url:f.tab.url};
      if(spec.args?.[0]?.question_id) {
        reads++;
        result=reads<=4?{ok:true,code:'DAILY_VIDEO_EXISTING_RESULT_PENDING',
          loading_stage:mode==='invalid-stage'?'arbitrary':['file_preview','player_mounting','placeholder','media_loading'][reads-1],
          reveal_count:reads>1?1:0}:{ok:true,code:'DAILY_VIDEO_EXISTING_RESULT_READ',bytes:40000,chunks:3,
          declared_size:40000,width:640,height:360,duration:3.008,mime:'video/mp4',byob:true,complete:true,reveal_count:1};
      }
      return [{frameId:0,documentId:mode==='changed-document'&&reads===2?'changed-document':'actual-document',result}];
    };
    const result=await inspectVideoPage({chromeAPI:f.api,identity:f.identity,command:f.command,
      clock:()=>f.now,monotonic:()=>f.mono,pause:async ms=>{
        waits++;f.now+=ms;f.mono+=ms;
        if(mode==='expired')f.now=f.command.deadline_ms;
        if(mode==='changed-tab')f.tab.url='https://poe.com/chat/another1234';
      }});
    if(mode==='complete') {
      assert.equal(result.ok,true,result.code);assert.equal(reads,5);assert.equal(waits,4);
      assert.deepEqual(result.observation.loading_stages,['file_preview','player_mounting','placeholder','media_loading','ready']);
      assert.equal(result.observation.reveal_count,1);
      for(const patch of [{loading_stages:[]},{loading_stages:['ready','placeholder']},
        {loading_stages:['placeholder','placeholder','ready']},{reveal_count:2}])
        assert.equal(validVideoProbeResult({...result,observation:{...result.observation,...patch}},f.command,f.now),false);
    } else {
      assert.equal(result.ok,false,mode);assert.ok(reads<=2,mode);
    }
    for(const target of targets.slice(1))assert.deepEqual(target,{tabId:17,documentIds:['actual-document']});
  }
});

test('read-only discovery and bound reads return no generation capability or mutations',async()=>{
  const f=fixture(),html=f.dom.document.toString();
  const specs=[];const execute=f.api.scripting.executeScript;
  f.api.scripting.executeScript=async s=>{specs.push(s);return execute(s);};
  const r=await f.read();assert.equal(r.ok,true);assert.equal(r.code,VIDEO_PROBE_OK);
  assert.deepEqual(specs.map(s=>s.target),[{tabId:17,frameIds:[0]},{tabId:17,documentIds:['synthetic-document']},{tabId:17,documentIds:['synthetic-document']}]);
  assert.ok(specs.every(s=>s.world==='ISOLATED'));assert.deepEqual(f.actions,[undefined,'guard',undefined]);
  assert.equal(r.observation.generation,null);assert.equal(r.observation.login_ui_verified,true);
  assert.equal(r.observation.native_file_count,0);assert.equal(r.observation.video_submission_allowed,false);
  assert.equal(r.observation.cost_bound_verified,false);assert.equal(r.observation.video_completion_verified,false);
  assert.equal(f.dom.document.toString(),html);assert.ok(validVideoProbeResult(r,f.command,f.now));
});
test('already open parameters read real values without changing the defaults',async()=>{
  const f=fixture({panel:true}),before=f.dom.document.toString(),r=await f.read();
  assert.equal(r.ok,true);assert.deepEqual(JSON.parse(JSON.stringify(r.observation.generation)),{task:'Auto',resolution:'1080p',aspect_ratio:'16:9'});
  assert.equal(r.observation.parameters_applied,false);assert.equal(f.dom.document.toString(),before);
});
test('closed panel cannot be inferred as parameter defaults',async()=>{
  const f=fixture();f.params.phase='parameters';f.params.document_id='synthetic-document';
  assert.equal((await f.read()).code,'POE_VIDEO_PARAMETERS_PANEL_UNVERIFIED');
});
test('open panel cannot be represented as a blank closed composer',async()=>{
  const f=fixture({panel:true});f.params.phase='blank';assert.equal((await f.read()).code,'POE_VIDEO_PAGE_BLOCKED');
});
for(const [name,patch] of Object.entries({otherUrl:{url:'https://poe.com/GPT-5.4-Nano'},script:{script:'forbidden'},
  business:{task_id:'a'.repeat(32)},booleanTab:{tab_id:true},missingDocument:{phase:'parameters',document_id:null},
  wrongVersion:{source_version:'0.6.46'},newline:{extension_id:'a'.repeat(32)+'\n'}})){
  test('fixed params reject '+name,()=>{const f=fixture();assert.equal(validVideoProbeParams({...f.params,...patch}),false);});
}
test('command binds inspection id, boot and at most sixty seconds',()=>{
  const f=fixture();assert.ok(validDevCommand(f.command,f.current.boot_id,f.now));
  for(const patch of [{id:randomUUID()},{boot_id:randomUUID()},{deadline_ms:f.now},{deadline_ms:f.now+60001}])
    assert.equal(validVideoProbeCommand({...f.command,...patch},f.current.boot_id,f.now),false);
});
for(const [name,change] of Object.entries({permission:f=>{f.permission=false;},incognito:f=>{f.tab.incognito=true;},
  pendingUrl:f=>{f.tab.pendingUrl=f.tab.url;},otherTab:f=>{f.tab.id=18;},wrongBoot:f=>{f.current.boot_id=randomUUID();}})){
  test('before injection rejects '+name,async()=>{const f=fixture();change(f);assert.equal((await f.read()).ok,false);assert.equal(f.actions,undefined);});
}
test('document changed between discovery and guard has no frame fallback',async()=>{
  const f=fixture();let n=0;const original=f.api.scripting.executeScript;
  f.api.scripting.executeScript=async spec=>{const r=await original(spec);if(++n===2)r[0].documentId='changed-document';return r;};
  assert.equal((await f.read()).code,'POE_VIDEO_PAGE_PROBE_DOCUMENT_CHANGED');assert.equal(n,2);
});
test('same URL with multiple frames is rejected',async()=>{
  const f=fixture();f.results=[{frameId:0,documentId:'synthetic-document',result:{}},{frameId:1,documentId:'other',result:{}}];
  assert.equal((await f.read()).code,'POE_VIDEO_PAGE_PROBE_DOCUMENT_CHANGED');
});
test('native getter and FileList cannot be replaced by an empty plain mirror',async()=>{
  const f=fixture();f.nativeFiles={length:0,item:()=>null};assert.equal((await f.read()).code,'POE_VIDEO_LOGIN_OR_NATIVE_FILES_UNVERIFIED');
});
test('nonempty native list rejects even if document.files mirror is empty',async()=>{
  const f=fixture();f.fileCount=1;assert.equal((await f.read()).code,'POE_VIDEO_LOGIN_OR_NATIVE_FILES_UNVERIFIED');
});
for(const [name,change] of Object.entries({missingMenu:f=>f.dom.document.querySelector('ul').remove(),
  hiddenOwner:f=>{f.dom.document.querySelector('ul').hidden=true;},mismatchedAvatar:f=>f.dom.document.querySelector('img').setAttribute('alt','other'),
  openMenu:f=>f.dom.document.querySelector('[data-pdl-sidebar-menu-button]').setAttribute('data-state','open')})){
  test('login UI rejects '+name,async()=>{const f=fixture();change(f);assert.equal((await f.read()).code,'POE_VIDEO_LOGIN_OR_NATIVE_FILES_UNVERIFIED');});
}
test('draft cannot be read as an empty page',async()=>{
  const f=fixture();f.dom.input.value='Existing draft';assert.equal((await f.read()).code,'POE_VIDEO_DRAFT_NOT_EMPTY');assert.equal(f.dom.input.value,'Existing draft');
});
test('wall clock rollback and monotonic expiry stop later injections',async()=>{
  for(const move of [f=>{f.now-=1;},f=>{f.mono+=30001;}]){
    const f=fixture();f.before.inject=async()=>move(f);assert.equal((await f.read()).ok,false);assert.equal(f.actions.length,1);
  }
});
test('stale independent guard result cannot become fresh after slow final read',async()=>{
  const f=fixture();let n=0;f.before.inject=async()=>{if(++n===3){f.now+=5001;f.mono+=5001;}};
  assert.equal((await f.read()).code,'POE_VIDEO_PAGE_PROBE_RESULT_INVALID');
});
test('promise remains occupied until actual read settles then reports expiration',async()=>{
  const f=fixture();let release;f.before.inject=()=>new Promise(resolve=>{release=resolve;});
  const result=f.read();for(let n=0;n<20&&!release;n++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(typeof release,'function');f.now=180000;f.mono=30100;release();
  assert.equal((await result).code,'DEV_COMMAND_EXPIRED');assert.equal(f.actions.length,1);
});
test('operation rejects either active owner port or another executor',async()=>{
  const f=fixture();
  for(const busy of [true,false]){
    const run=createDevOperations({chromeAPI:f.api,identity:f.identity,ownerText:{port:!busy},otherBusy:()=>busy,clock:()=>f.now});
    assert.equal((await run(f.command)).ok,false);assert.equal(f.actions,undefined);
  }
});
test('typed receipt rejects extra fields, ownership changes, staleness and completion claims',async()=>{
  const f=fixture(),r=await f.read();
  for(const patch of [{document_id:'changed'},{login_ui_verified:false},{native_file_count:true},{read_only:false},
    {video_submission_allowed:true},{cost_bound_verified:true},{video_completion_verified:true},{source_sha256:'b'.repeat(64)},
    {observed_at_ms:f.now-5001},{observed_at_ms:f.now+1},{script:'forbidden'}]){
    const copy=structuredClone(r);Object.assign(copy.observation,patch);
    // First blank discovery allows any valid actual document id; supplied bindings do not.
    if(patch.document_id)f.params.document_id='synthetic-document';
    assert.equal(validVideoProbeResult(copy,f.command,f.now),false,JSON.stringify(patch));
  }
});
test('v10 ACK preserves only this command typed observation, with no video start hook',async()=>{
  const f=fixture(),r=await f.read(),sent=[];
  const controller=new ExtensionDevControl({chromeAPI:{},clock:()=>f.now,report:async()=>({}),execute:async()=>r,
    schedule:()=>0,cancel:()=>{},nonce:()=>randomUUID()});
  controller.bootId=f.params.boot_id;controller.generation=1;controller.consume=async()=>{};
  controller.request=async(action,body)=>{
    sent.push({action,body});return action==='poll'?{v:10,ok:true,nonce:'synthetic',mode:'project_extension_dev',active:true,command:f.command}:
      {v:10,ok:true,nonce:'synthetic',mode:'project_extension_dev'};
  };
  await controller.tick(1);assert.equal(controller.busy,false);
  assert.deepEqual(sent[1].body,{command_id:f.command.id,result:r});
});
