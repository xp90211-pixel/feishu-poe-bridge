import test from 'node:test';
import assert from 'node:assert/strict';
import {AttachmentAcceptanceClient} from '../extension/attachment-acceptance-client.mjs';
import {AttachmentCompletionBrowserClient} from '../extension/attachment-completion-browser-client.mjs';
import {validPngStartTarget,ATTACHMENT_START_PROFILES} from '../extension/attachment-start-target.mjs';
import {createDevOperations,validDevCommand} from '../extension/extension-dev-control.mjs';
import {Signal} from './attachment_preview_fixture.mjs';

const target=()=>({tab_id:17,url:'https://poe.com/GPT-5.4-Nano',task_id:'a'.repeat(32),
  case_id:'b'.repeat(32),case_sha256:'c'.repeat(64)});
const command=(action='connect-png-attachment')=>({id:'11111111-1111-1111-1111-111111111111',boot_id:'22222222-2222-2222-2222-222222222222',
  action,deadline_ms:2000,params:target()});
function fixture(){
  const f={now:1000,connects:0,queries:0,gets:[],runs:[],other:false,permission:true,options:null};
  f.tab={id:17,url:target().url,status:'complete',incognito:false};
  f.api={tabs:{get:async id=>{f.gets.push(id);return f.tab;},query:async()=>{f.queries++;throw Error('No foreground fallback');}},
    permissions:{contains:async()=>f.permission}};
  f.journal={save:async()=>{},read:async()=>null};
  f.client=new AttachmentAcceptanceClient({chromeAPI:f.api,journal:f.journal,clock:()=>f.now,
    otherActive:()=>f.other,connect:()=>{f.connects++;return {disconnect(){}};},workflowFactory:options=>{
      f.options=options;
      const operation=new Promise(resolve=>{f.resolve=resolve;});
      return {run:id=>{f.runs.push(id);return operation;},status:()=>({state:'ACTIVE'}),
        cancel:async()=>f.resolve({state:'CANCELLED',code:'CANCELLED'})};
    }});
  f.owner={port:null,start:()=>{throw Error('No text fallback');}};
  f.dev=createDevOperations({chromeAPI:f.api,ownerText:f.owner,attachment:f.client,otherBusy:()=>f.other,clock:()=>f.now});
  return f;
}

for(const [action,profile] of Object.entries(ATTACHMENT_START_PROFILES)){
const protocol={txt_v1:9,pdf_single_v1:11,png_single_v1:12}[profile];
test(action+' fixed PNG command preserves exact task and tab without active-tab or text fallback',async()=>{
  const f=fixture();const result=await f.dev(command(action));
  assert.deepEqual(result,{ok:true,code:'ATTACHMENT_ACCEPTANCE_RUNNING'});
  assert.deepEqual(f.gets,[17,17]);assert.deepEqual(f.runs,[17]);assert.equal(f.queries,0);
  assert.equal(f.options.expectedTaskId,target().task_id);assert.equal(f.options.fileProfile??'txt_v1',profile);
  await f.client.stop();
});

test(action+' PNG target rejects scripts, extra fields, nonempty-chat URLs and malformed IDs',()=>{
  const c=command(action);assert.equal(validDevCommand(c,c.boot_id,1000),true);
  for(const change of [{script:'anything'},{url:'chrome-extension://id/popup.html'},{url:'https://poe.com/chat/12345678'},
    {tab_id:true},{tab_id:0},{case_id:'b'.repeat(31)},{case_sha256:'C'.repeat(64)}]){
    assert.equal(validPngStartTarget({...target(),...change}),false);
    assert.equal(validDevCommand({...c,params:{...target(),...change}},c.boot_id,1000),false);
  }
});

test(action+' permission or changed page prevents any PNG Native connection',async()=>{
  for(const kind of ['permission','url','incognito','loading','id']){
    const f=fixture();
    if(kind==='permission')f.permission=false;
    else Object.assign(f.tab,{url:kind==='url'?'https://example.org':f.tab.url,
      incognito:kind==='incognito',status:kind==='loading'?'loading':'complete',id:kind==='id'?18:17});
    assert.equal((await f.dev(command(action))).ok,false);assert.equal(f.connects,0);assert.equal(f.queries,0);
  }
});

test(action+' busy owner or another workflow prevents PNG startup',async()=>{
  for(const kind of ['other','owner']){
    const f=fixture();if(kind==='other')f.other=true;else f.owner.port={};
    assert.equal((await f.dev(command(action))).ok,false);assert.equal(f.connects,0);
  }
});

test(action+' duplicate startup while target lookup is pending opens only one port',async()=>{
  const f=fixture();let release;f.api.tabs.get=()=>new Promise(resolve=>{release=()=>resolve(f.tab);});
  const first=f.client.startBoundAttachment(target(),2000,profile);
  assert.equal((await f.client.startBoundAttachment(target(),2000,profile)).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');
  release();assert.equal((await first).state,'RUNNING');assert.equal(f.connects,1);
  await f.client.stop();
});

test(action+' uncertain journal write does not connect or allow another start',async()=>{
  const f=fixture();f.journal.save=async()=>{throw Error('storage unavailable');};
  assert.equal((await f.client.startBoundAttachment(target(),2000,profile)).state,'FAILED');
  assert.equal((await f.client.startBoundAttachment(target(),2000,profile)).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');
  assert.equal(f.connects,0);
});

test(action+' deadline is checked again after durable startup journal write',async()=>{
  const f=fixture();f.journal.save=async()=>{f.now=2000;};
  assert.equal((await f.client.startBoundAttachment(target(),2000,profile)).code,'DEV_COMMAND_EXPIRED');
  assert.equal(f.connects,0);
});

test(action+' caller mutation during asynchronous startup cannot replace the expected task',async()=>{
  const f=fixture(),supplied=target();const run=f.client.startBoundAttachment(supplied,2000,profile);
  supplied.task_id='d'.repeat(32);supplied.tab_id=44;
  await run;assert.equal(f.options.expectedTaskId,target().task_id);assert.deepEqual(f.runs,[17]);
  await f.client.stop();
});

for(const candidate of [null,{task_id:'d'.repeat(32)}])test(action+' wrong or absent Native candidate stops before DOM or lease '+String(candidate===null),async()=>{
  let scripts=0,gets=0;
  const port={onMessage:new Signal(),onDisconnect:new Signal(),requests:[],disconnect(){},postMessage(request){
    this.requests.push(request);
    const payload=request.action==='hello'?{session:'1'.repeat(32),run_id:'2'.repeat(32),capabilities:request.capabilities}:{candidate};
    queueMicrotask(()=>this.onMessage.emit({v:protocol,ok:true,mode:'attachment_answer_completion_preview',
      poe_send_enabled:false,file_selection_enabled:false,seq:request.seq,nonce:request.nonce,...payload}));
  }};
  const client=new AttachmentCompletionBrowserClient({port,fileProfile:profile,expectedTaskId:target().task_id,
    chromeAPI:{tabs:{get:async()=>{gets++;}},scripting:{executeScript:async()=>{scripts++;}}}});
  await assert.rejects(client.run(17),error=>error.code==='ATTACHMENT_START_TASK_CHANGED');
  assert.deepEqual(port.requests.map(r=>r.action),['hello','candidate']);assert.equal(scripts,0);assert.equal(gets,0);
});

}

test('malformed task IDs and unsupported formats fail before Native or DOM',()=>{
  for(const fileProfile of ['txt_v1','pdf_single_v1','png_single_v1'])
    for(const expectedTaskId of ['',true,'a'.repeat(31),'A'.repeat(32)])
      assert.throws(()=>new AttachmentCompletionBrowserClient({fileProfile,expectedTaskId}),
        error=>error.code==='ATTACHMENT_START_TARGET_INVALID');
});
test('unknown format and inherited action names cannot start a client',async()=>{
  const f=fixture();
  for(const profile of ['anything','__proto__',null])
    assert.equal((await f.client.startBoundAttachment(target(),2000,profile)).ok,false);
  for(const action of ['constructor','toString','connect-html-attachment']){
    const c=command(action);assert.equal(validDevCommand(c,c.boot_id,1000),false);
  }
  assert.equal(f.connects,0);
});
test('simultaneous format commands cannot open separate Native ports',async()=>{
  const f=fixture();let release;f.api.tabs.get=()=>new Promise(resolve=>{release=()=>resolve(f.tab);});
  const first=f.client.startBoundAttachment(target(),2000,'txt_v1');
  assert.equal((await f.client.startBoundAttachment(target(),2000,'pdf_single_v1')).code,'ATTACHMENT_ACCEPTANCE_ALREADY_STARTED');
  release();await first;assert.equal(f.connects,1);await f.client.stop();
});
test('legacy PNG entry still binds the requested task',async()=>{
  const f=fixture();await f.client.startBoundPng(target(),2000);
  assert.equal(f.options.expectedTaskId,target().task_id);assert.equal(f.options.fileProfile,'png_single_v1');
  await f.client.stop();
});
