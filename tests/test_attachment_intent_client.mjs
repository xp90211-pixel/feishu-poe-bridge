import test from 'node:test';
import assert from 'node:assert/strict';
import {parseHTML} from 'linkedom';
import {AttachmentReceiver} from '../extension/attachment-transfer.mjs';
import {AttachmentIntentClient} from '../extension/attachment-intent-client.mjs';
import {poeAttachmentDom} from '../extension/poe-attachment-dom.mjs';
import {fixture,encode,until,Signal} from './attachment_preview_fixture.mjs';

const empty=()=>({mode:'poe_attachment_ui_inspection',poe_send_enabled:false,upload_verified:false,
  file_bytes_verified:false,context_verified:false,ok:true,code:'POE_ATTACHMENT_UI_EMPTY',
  draft_state:'empty',visible_files:0,exact_metadata_match:true,send_control_enabled:false});
const code=s=>({code:`ATTACHMENT_INTENT_${s}`});
async function setup(options={},contents=[encode('海星73。\r\n')]) {
  const f=await fixture(contents),receiver=new AttachmentReceiver(f.offer,{clock:()=>f.time.wall,
    schedule:f.time.schedule,unschedule:f.time.unschedule});
  for(const frame of f.frames)await receiver.accept(frame);
  const batch=receiver.takeBatch();let inspections=0;
  const port={onMessage:new Signal(),onDisconnect:new Signal(),requests:[],disconnects:0,hook:null,
    postMessage(request){this.requests.push(request);this.hook?.(request);},
    disconnect(){this.disconnects++;this.onDisconnect.emit();}};
  const receipt=()=>({ok:true,code:'ATTACHMENT_UPLOAD_INTENT_RECORDED',intent_id:'a'.repeat(32),
    context_id:f.offer.context_id,manifest_sha256:f.offer.manifest_sha256,deadline_ms:f.offer.deadline_ms,
    file_selection_enabled:false,poe_send_enabled:false,upload_verified:false});
  const client=new AttachmentIntentClient({port,offer:f.offer,context:f.context,readContext:()=>({...f.context}),
    inspectEmpty:()=>{inspections++;return empty();},clock:()=>f.time.wall,monotonic:()=>f.time.mono,
    schedule:f.time.schedule,unschedule:f.time.unschedule,...options});
  return {...f,client,port,batch,receipt,get inspections(){return inspections;}};
}
function clean(f,state,intent) {
  const s=f.client.status();assert.equal(s.state,state);if(intent)assert.equal(s.intent_state,intent);
  assert.equal(s.prepared_files,0);assert.equal(s.buffered_bytes,0);
  assert.equal(s.file_selection_enabled,false);assert.equal(s.poe_send_enabled,false);assert.equal(s.upload_verified,false);
  assert.equal(f.port.disconnects,1);assert.equal(f.port.onMessage.listeners.size,0);
  assert.equal(f.port.onDisconnect.listeners.size,0);assert.equal(f.time.timers.size,0);
  assert.ok(f.batch.files.every(file=>file.bytes.every(b=>b===0)));
}
async function waiting(f) {
  const running=f.client.run(f.batch);running.catch(()=>{});
  await until(()=>f.port.requests.length===1);assert.equal(f.client.status().prepared_files,f.batch.files.length);
  assert.equal(f.client.status().intent_state,'UNKNOWN');return {running};
}

test('verified three Files are retained until correlated receipt and released without exposing them',async()=>{
  const f=await setup({},[encode('\ufeff海星73\r\n'),encode('第二份'),encode('third')]);
  const {running}=await waiting(f),request=f.port.requests[0];
  assert.equal(request.prepared_files,3);assert.equal(request.prepared_bytes,f.batch.manifest.total_bytes);
  assert.equal(request.manifest_sha256,f.offer.manifest_sha256);assert.deepEqual(request.ui,empty());
  assert.equal(request.files,undefined);assert.equal(request.prepared_state,'FILES_READY');
  assert.ok(Object.isFrozen(request)&&Object.isFrozen(request.ui));
  f.port.onMessage.emit(f.receipt());assert.equal((await running).ok,true);
  assert.equal(f.inspections,2);clean(f,'RECORDED','RECORDED');
  assert.equal(f.client.takeFiles,undefined);assert.equal(f.client.takePreparedFiles,undefined);
  f.client.cancel();f.port.onMessage.emit(f.receipt());clean(f,'RECORDED','RECORDED');
});

test('actual readonly DOM inspection leaves all controls and draft unchanged',async()=>{
  const {document}=parseHTML('<html><body><main><h2>GPT-5.4-Nano</h2>'+
    '<div class="GrowingTextArea_growWrap__fixture ChatMessageInputContainer_textArea__fixture">'+
    '<textarea placeholder="Message"></textarea></div><button aria-label="Select attachment"></button>'+
    '<button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
  globalThis.document=document;globalThis.location={href:'https://poe.com/GPT-5.4-Nano'};
  globalThis.getComputedStyle=()=>({display:'block',visibility:'visible',opacity:'1'});
  let actions=0;for(const node of document.querySelectorAll('button,input'))node.click=()=>{actions++;};
  const before=document.toString(),f=await setup({inspectEmpty:poeAttachmentDom});
  f.port.hook=()=>f.port.onMessage.emit(f.receipt());await f.client.run(f.batch);
  assert.equal(document.toString(),before);assert.equal(actions,0);clean(f,'RECORDED','RECORDED');
});

test('mutable input aliases and reply changes cannot rewrite the frozen binding',async()=>{
  const f=await setup(),original=f.receipt();
  const running=f.client.run(f.batch);f.batch.manifest.files[0].name='changed.txt';f.batch.manifest.total_bytes=1;
  f.offer.context_id='0'.repeat(64);f.offer.deadline_ms++;
  await until(()=>f.port.requests.length===1);
  assert.equal(f.port.requests[0].context_id,original.context_id);
  assert.notEqual(f.port.requests[0].prepared_bytes,1);
  f.port.onMessage.emit(original);original.file_selection_enabled=true;original.context_id='0'.repeat(64);
  await running;clean(f,'RECORDED','RECORDED');
});

test('repeated invocation while receipt is pending stops both calls without another request',async()=>{
  const f=await setup(),{running}=await waiting(f);
  await assert.rejects(f.client.run(f.batch),code('ALREADY_STARTED'));
  await assert.rejects(running,code('ALREADY_STARTED'));assert.equal(f.port.requests.length,1);clean(f,'FAILED','UNKNOWN');
});

test('completed instance cannot be reused or accept a late duplicate receipt',async()=>{
  const f=await setup();f.port.hook=()=>f.port.onMessage.emit(f.receipt());
  await f.client.run(f.batch);await assert.rejects(f.client.run(f.batch),code('ALREADY_STARTED'));
  f.port.onMessage.emit(f.receipt());assert.equal(f.port.requests.length,1);clean(f,'RECORDED','RECORDED');
});

test('duplicate synchronous receipts fail the active operation and never repeat intent',async()=>{
  const f=await setup();f.port.hook=()=>{f.port.onMessage.emit(f.receipt());f.port.onMessage.emit(f.receipt());};
  await assert.rejects(f.client.run(f.batch),code('UNEXPECTED_RECEIPT'));
  assert.equal(f.port.requests.length,1);clean(f,'FAILED','RECORDED');
});

const invalidReceipts={
  permission:r=>r.file_selection_enabled=true,send:r=>r.poe_send_enabled=true,verified:r=>r.upload_verified=true,
  context:r=>r.context_id='0'.repeat(64),manifest:r=>r.manifest_sha256='0'.repeat(64),
  renewed_deadline:r=>r.deadline_ms++,id:r=>r.intent_id='not-an-id',boolean_coercion:r=>r.file_selection_enabled=0,
  extra:r=>r.files=[],missing:r=>delete r.deadline_ms,host_error:r=>{r.ok=false;r.code='PRIVATE MESSAGE';}
};
for(const [name,change] of Object.entries(invalidReceipts))test(`receipt ${name} is rejected and cannot grant an action`,async()=>{
  const f=await setup(),{running}=await waiting(f),r=f.receipt();change(r);f.port.onMessage.emit(r);
  await assert.rejects(running,code('RECEIPT_INVALID'));clean(f,'FAILED','UNKNOWN');
});

test('receipt getters and hidden fields are rejected without executing getters',async()=>{
  for(const hidden of [false,true]) {
    const f=await setup(),{running}=await waiting(f),r=f.receipt();let accessed=0;
    if(hidden)Object.defineProperty(r,'hidden',{value:true});
    else Object.defineProperty(r,'ok',{enumerable:true,get:()=>{accessed++;return true;}});
    f.port.onMessage.emit(r);await assert.rejects(running,code('RECEIPT_INVALID'));
    assert.equal(accessed,0);clean(f,'FAILED','UNKNOWN');
  }
});

test('empty-page check rejects drafts, controls, unknown data and forged verification before posting',async()=>{
  for(const change of [u=>u.visible_files=1,u=>u.send_control_enabled=true,u=>u.context_verified=true,
    u=>u.ok=1,u=>u.extra='private',u=>u.code='POE_PAGE_BLOCKED']) {
    const f=await setup({inspectEmpty:()=>{const u=empty();change(u);return u;}});
    await assert.rejects(f.client.run(f.batch));assert.equal(f.port.requests.length,0);clean(f,'FAILED','NOT_REQUESTED');
  }
});

for(const field of ['tab_id','document_id','target_url','history_sha256'])test(`changed ${field} while awaiting receipt closes the original operation`,async()=>{
  const f=await setup(),{running}=await waiting(f);
  f.context[field]=field==='tab_id'?13:field==='target_url'?'https://poe.com/chat/synthetic1234':
    field==='history_sha256'?'0'.repeat(64):'new-document';
  f.time.advance(250);await assert.rejects(running,code('DOCUMENT_CHANGED'));
  f.port.onMessage.emit(f.receipt());clean(f,'FAILED','UNKNOWN');
});

test('disconnect before receipt releases Files immediately and ignores a later receipt',async()=>{
  const f=await setup(),{running}=await waiting(f);f.port.onDisconnect.emit();
  await assert.rejects(running,code('DISCONNECTED'));f.port.onMessage.emit(f.receipt());clean(f,'FAILED','UNKNOWN');
});

test('post error is an unknown intent outcome with no retry and no leaked error text',async()=>{
  const f=await setup();f.port.hook=()=>{throw Object.assign(new Error('private pathname'),{code:'PRIVATE_PATH'});};
  await assert.rejects(f.client.run(f.batch),code('CLIENT_FAILED'));
  assert.equal(f.port.requests.length,1);clean(f,'FAILED','UNKNOWN');
});

test('missing receipt times out once and does not renew the original offer',async()=>{
  const f=await setup(),{running}=await waiting(f);f.time.advance(5000);
  await assert.rejects(running,code('TIMEOUT'));assert.equal(f.port.requests.length,1);clean(f,'FAILED','UNKNOWN');
});

test('wall time, monotonic time and backwards time terminate held Files',async()=>{
  for(const mode of ['wall','monotonic','rollback']) {
    const f=await setup({operationTimeout:30000}),{running}=await waiting(f);
    if(mode==='wall')f.time.wall=31000;else if(mode==='monotonic')f.time.mono=30000;else f.time.wall=999;
    f.port.onMessage.emit(f.receipt());
    await assert.rejects(running,code(mode==='rollback'?'CLOCK_CHANGED':'EXPIRED'));clean(f,'FAILED','UNKNOWN');
  }
});

test('slow File readback cancelled before completion cannot restore Files or mutable bytes',async()=>{
  let release,entered=false,readback;
  class SlowFile extends File {
    async arrayBuffer(){readback=await super.arrayBuffer();entered=true;await new Promise(r=>{release=r;});return readback;}
  }
  const f=await setup({fileConstructor:SlowFile}),running=f.client.run(f.batch);running.catch(()=>{});
  await until(()=>entered);f.client.cancel();await assert.rejects(running,code('CANCELLED'));
  clean(f,'CANCELLED','NOT_REQUESTED');release();await until(()=>new Uint8Array(readback).every(b=>b===0));
  assert.equal(f.port.requests.length,0);clean(f,'CANCELLED','NOT_REQUESTED');
});

test('aborted inspection settles the caller even if its adapter never resolves',async()=>{
  let entered=false,signal;
  const f=await setup({inspectEmpty:(_args,s)=>{entered=true;signal=s;return new Promise(()=>{});}});
  const running=f.client.run(f.batch);running.catch(()=>{});await until(()=>entered);
  f.client.cancel();await assert.rejects(running,code('CANCELLED'));assert.equal(signal.aborted,true);
  assert.equal(f.port.requests.length,0);clean(f,'CANCELLED','NOT_REQUESTED');
});

test('late inspection after cancellation cannot post, leak an exception or resurrect File references',async()=>{
  let resolve,entered=false;
  const f=await setup({inspectEmpty:()=>new Promise(r=>{resolve=r;entered=true;})});
  const running=f.client.run(f.batch);running.catch(()=>{});await until(()=>entered);
  f.port.onDisconnect.emit();await assert.rejects(running,code('DISCONNECTED'));
  resolve(empty());await new Promise(r=>setImmediate(r));assert.equal(f.port.requests.length,0);clean(f,'FAILED','NOT_REQUESTED');
});

test('page draft changes after committed receipt keep the known journal outcome and release Files',async()=>{
  let checks=0;const f=await setup({inspectEmpty:()=>{const ui=empty();if(++checks===2)ui.visible_files=1;return ui;}});
  f.port.hook=()=>f.port.onMessage.emit(f.receipt());
  await assert.rejects(f.client.run(f.batch),code('UI_NOT_EMPTY'));clean(f,'FAILED','RECORDED');
});

test('duplicate receipt during post-receipt inspection aborts a pending asynchronous callback',async()=>{
  let checks=0,resolve;
  const f=await setup({inspectEmpty:()=>++checks===1?empty():new Promise(r=>{resolve=r;})});
  const {running}=await waiting(f);f.port.onMessage.emit(f.receipt());await until(()=>checks===2);
  f.port.onMessage.emit(f.receipt());await assert.rejects(running,code('UNEXPECTED_RECEIPT'));
  resolve(empty());await new Promise(r=>setImmediate(r));clean(f,'FAILED','RECORDED');
});

test('document change during awaited preflight prevents posting despite an empty snapshot',async()=>{
  let resolve,entered=false;
  const f=await setup({inspectEmpty:()=>new Promise(r=>{resolve=r;entered=true;})});
  const running=f.client.run(f.batch);running.catch(()=>{});await until(()=>entered);
  f.context.document_id='changed-document';resolve(empty());
  await assert.rejects(running,code('DOCUMENT_CHANGED'));assert.equal(f.port.requests.length,0);clean(f,'FAILED','NOT_REQUESTED');
});

test('reentrant disconnect from a trusted context observer prevents receipt processing',async()=>{
  let f,disconnect=false;f=await setup({readContext:()=>{if(disconnect)f.port.onDisconnect.emit();return {...f.context};}});
  const {running}=await waiting(f);disconnect=true;f.port.onMessage.emit(f.receipt());
  await assert.rejects(running,code('DISCONNECTED'));clean(f,'FAILED','UNKNOWN');
});

test('expired offer at receiver handoff consumes recognized buffers and posts nothing',async()=>{
  const f=await setup();f.time.wall=31000;
  await assert.rejects(f.client.run(f.batch),code('EXPIRED'));assert.equal(f.port.requests.length,0);clean(f,'FAILED','NOT_REQUESTED');
});

test('tampered bytes cannot reach page inspection or intent posting',async()=>{
  const f=await setup();f.batch.files[0].bytes[0]^=1;
  await assert.rejects(f.client.run(f.batch),code('FILES_FAILED'));assert.equal(f.inspections,0);
  assert.equal(f.port.requests.length,0);clean(f,'FAILED','NOT_REQUESTED');
});

test('slow trusted observation crossing the deadline cannot post or report completion',async()=>{
  for(const stage of ['before_post','final_check']) {
    let f,finalChecks=0;
    f=await setup({readContext:()=>{
      const state=f.client.status().state;
      if((stage==='before_post'&&state==='AWAITING_RECEIPT')||
        (stage==='final_check'&&state==='RECHECKING'&&++finalChecks===3))f.time.wall=31000;
      return {...f.context};
    }});
    f.port.hook=()=>f.port.onMessage.emit(f.receipt());
    await assert.rejects(f.client.run(f.batch),code('EXPIRED'));
    assert.equal(f.port.requests.length,stage==='before_post'?0:1);
    clean(f,'FAILED',stage==='before_post'?'NOT_REQUESTED':'RECORDED');
  }
});
