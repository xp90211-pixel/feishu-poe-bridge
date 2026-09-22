import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {createDevOperations} from '../extension/extension-dev-control.mjs';
import {VIDEO_ACTION,VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';
import {backgroundFixture} from './background_fixture.mjs';
const VERSION=JSON.parse(readFileSync(new URL('../extension/manifest.json',import.meta.url),'utf8')).version;
const tick=()=>new Promise(resolve=>setImmediate(resolve));

test('background wires one dedicated video adapter to both fixed control execution and ACK lifecycle',()=>{
  const f=backgroundFixture();
  assert.equal(f.pageOptions.chromeAPI,f.api);assert.equal(f.videoOptions.page.candidateAdapter,true);
  assert.equal(f.devOperations.video,f.video);assert.equal(f.devOptions.video,f.video);
  assert.equal(f.devOperations.identity,f.videoOptions.identity);assert.equal(f.connects,0);assert.equal(f.video.starts.length,0);
});

test('background reports current control and common version without claiming video success',async()=>{
  const f=backgroundFixture(),r=await f.devOptions.report();
  assert.equal(r.control_version,7);assert.equal(r.manifest_version,VERSION);assert.equal(r.background_version,VERSION);
  assert.equal(r.business_busy,false);assert.equal(r.poe_permission,false);assert.equal(r.owner_state,'stopped');
  assert.deepEqual(Object.keys(r).sort(),['manifest_version','background_version','control_version','poe_permission','business_busy','owner_state','owner_code'].sort());
  f.video.busy=true;assert.equal((await f.devOptions.report()).business_busy,true);
});

test('the original control instance and boot identity are read at call time',()=>{
  const f=backgroundFixture();f.dev.instanceId=randomUUID();f.dev.bootId=randomUUID();f.api.runtime.id='a'.repeat(32);
  const one=f.videoOptions.identity();assert.equal(one.instance_id,f.dev.instanceId);assert.equal(one.boot_id,f.dev.bootId);
  assert.equal(one.extension_id,f.api.runtime.id);f.dev.bootId=randomUUID();assert.notEqual(f.videoOptions.identity().boot_id,one.boot_id);
});

test('a video reservation blocks all existing popup starts before queries, file selection or Native connection',async()=>{
  const f=backgroundFixture();f.video.busy=true;
  for(const action of ['connect-browser-mock','connect-poe-test','resume-poe-test','connect-poe-text','resume-poe-text',
    'start-attachment-acceptance','start-pdf-acceptance','start-png-acceptance','start-selection-observation','start-selection-retest','attachment-page-selftest']){
    assert.equal((await f.send(action,{confirmed:true,reviewConfirmed:true})).code,'STOP_OTHER_EXECUTOR_FIRST');
  }
  assert.equal(f.connects,0);assert.equal(f.queries,0);assert.equal(f.selftests,0);assert.equal(f.selectors.length,0);
});

test('read-only existing text status remains available while video is reserved',async()=>{
  const f=backgroundFixture();f.video.busy=true;
  assert.equal((await f.send('poe-text-status')).state,'stopped');assert.equal((await f.send('poe-test-status')).state,'stopped');
  assert.equal((await f.send('connect-owner-video')).code,'ACTION_NOT_IMPLEMENTED');assert.equal(f.video.starts.length,0);
});

test('Native reload, owner stop and other starts cannot run during video or unresolved-page reservation',async()=>{
  const f=backgroundFixture();f.video.busy=true;const execute=createDevOperations(f.devOperations);
  for(const [action,params] of [['reload',{expected_version:'1.0.0'}],['stop-owner-text',{}],
    ['connect-owner-text',{tab_id:12,url:'https://poe.com/GPT-5.4-Nano'}]]){
    const r=await execute({id:randomUUID(),boot_id:randomUUID(),action,params,deadline_ms:Date.now()+90000});
    assert.equal(r.code,'STOP_OTHER_EXECUTOR_FIRST');
  }
  assert.equal(f.videoOptions.otherBusy(),false,'the current video must not detect itself as another executor');
});

test('each legacy business client separately prevents a video start',()=>{
  const f=backgroundFixture();assert.equal(f.clients.length,3);
  for(const client of f.clients){client.port={};assert.equal(f.videoOptions.otherBusy(),true);client.port=null;}
  assert.equal(f.videoOptions.otherBusy(),false);
});

test('pending popup lookup reserves against video before a text port exists',async()=>{
  const f=backgroundFixture();f.holdQuery=true;const pending=f.send('connect-poe-text');await tick();
  assert.equal(f.videoOptions.otherBusy(),true);assert.equal(f.devOperations.otherBusy(),true);
  await f.settle();await pending;await tick();assert.equal(f.videoOptions.otherBusy(),true,'the text client now owns its port');
  f.clients[2].port=null;assert.equal(f.videoOptions.otherBusy(),false);
});

test('running attachment and file-selection operations are visible to the video exclusion check',async()=>{
  for(const action of ['start-attachment-acceptance','start-selection-observation']){
    const f=backgroundFixture();const pending=f.send(action,action==='start-selection-observation'?{confirmed:true}:{});await tick();
    assert.equal(f.videoOptions.otherBusy(),true);await f.settle();await pending;await tick();assert.equal(f.videoOptions.otherBusy(),false);
  }
});

test('fixed Native video dispatch uses the registered instance and current identity',async()=>{
  const f=backgroundFixture();f.api.runtime.id='a'.repeat(32);f.permission=true;f.dev.instanceId=randomUUID();f.dev.bootId=randomUUID();
  f.api.tabs.get=async id=>({id,url:VIDEO_ENTRY,status:'complete',incognito:false});
  const id=randomUUID(),target={task_id:'1'.repeat(32),request_sha256:'2'.repeat(64),grant_id:'3'.repeat(32),case_id:'4'.repeat(32),
    run_id:'5'.repeat(32),command_id:id,browser_instance:f.dev.instanceId,extension_id:f.api.runtime.id,
    source_sha256:'6'.repeat(64),tab_id:17,document_id:'synthetic-document'};
  const command={id,boot_id:f.dev.bootId,action:VIDEO_ACTION,deadline_ms:Date.now()+90000,
    params:{url:VIDEO_ENTRY,intake_id:'7'.repeat(32),plan_sha256:'8'.repeat(64),target}};
  const r=await createDevOperations(f.devOperations)(command);assert.equal(r.code,'POE_VIDEO_START_ACCEPTED');
  assert.equal(f.video.starts.length,1);assert.equal(f.video.starts[0].params.target.document_id,'synthetic-document');
  assert.equal(f.connects,0,'the stub workflow performs no actual Native handshake');
});

test('video Native connector uses the existing fixed host and installs lastError consumption',()=>{
  const f=backgroundFixture();let host,handler;
  f.api.runtime.connectNative=value=>{host=value;return {onDisconnect:{addListener:fn=>{handler=fn;}}};};
  let reads=0;Object.defineProperty(f.api.runtime,'lastError',{get(){reads++;return {message:'synthetic detail'};}});
  f.videoOptions.nativeOptions.connect();assert.equal(host,'com.feishu_poe.bridge');handler();assert.equal(reads,1);
});

test('source version changed consistently without expanding permissions or popup start surface',()=>{
  const root=new URL('../',import.meta.url),manifest=JSON.parse(readFileSync(new URL('extension/manifest.json',root),'utf8'));
  const pkg=JSON.parse(readFileSync(new URL('package.json',root),'utf8')),lock=JSON.parse(readFileSync(new URL('package-lock.json',root),'utf8'));
  assert.match(manifest.version,/^\d+\.\d+\.\d+$/);
  assert.equal(manifest.version_name,manifest.version+' 待验收候选版');
  assert.equal(pkg.version,'1.0.0-candidate');assert.equal(lock.version,pkg.version);
  assert.equal(lock.packages[''].version,pkg.version);assert.equal(manifest.externally_connectable,undefined);
  assert.equal(manifest.web_accessible_resources,undefined);assert.deepEqual(manifest.optional_host_permissions,['https://poe.com/*']);
});
