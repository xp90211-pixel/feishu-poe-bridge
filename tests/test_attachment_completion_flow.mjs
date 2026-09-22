import assert from 'node:assert/strict';
import test from 'node:test';
import {AttachmentCompletionFlow} from '../extension/attachment-completion-flow.mjs';
import {flowFixture} from './attachment_completion_flow_fixture.mjs';
import {postAnswer} from './attachment_completion_fixture.mjs';

test('64 KiB composer and posted cards preserve rounded evidence through one complete workflow',async()=>{
  const round=doc=>{for(const node of doc.querySelectorAll('[class*="FileInfo_metadata__"]'))
    if(node.textContent==='TXT · 65536 byte')node.lastChild.textContent=' · 66 kB';};
  const f=await flowFixture({contents:[new Uint8Array(65536).fill(120)],extra:{click:button=>{
    button.click();postAnswer(f,f.manifest.files,f.job.question);round(f.document);
  }}});
  f.upload.addEventListener('change',()=>round(f.document));
  try {
    const result=await f.flow.run(f.receiver.takeBatch());assert.equal(result.state,'RECORDED');
    assert.deepEqual(f.requests.map(r=>r.action),['intent','selection_permit','selection_result','question_submit','answer_complete']);
    assert.equal(f.native.assignments,1);assert.equal(f.counts.send,1);
    assert.equal(f.requests[2].request.result.input_bytes_verified,true);
    for(const i of [3,4]){
      const ui=f.requests[i].request.ui;assert.equal(ui.exact_metadata_match,false);
      assert.equal(ui.rounded_size_files,1);assert.equal(ui.file_bytes_verified,false);assert.equal(ui.upload_verified,false);
    }
    await assert.rejects(f.flow.run({}),/ALREADY_STARTED/);
  }finally{f.dispose();}
});

const actions=['intent','selection_permit','selection_result','question_submit','answer_complete'];
test('native checkbox events survive both preparation and whole-workflow intervention guards',async()=>{
  const f=await flowFixture({nativeCheckboxEvents:true});
  try {
    assert.equal((await f.flow.run(f.receiver.takeBatch())).state,'RECORDED');
    assert.deepEqual(f.requests.map(r=>r.action),actions);
    assert.equal(f.native.assignments,1);assert.equal(f.counts.checkbox,1);assert.equal(f.counts.send,1);
  }finally{f.dispose();}
});

test('trusted pointer input during an owned checkbox operation still cancels the workflow',async()=>{
  const f=await flowFixture({nativeCheckboxEvents:true});
  f.checkbox.addEventListener('click',()=>{
    const event=new f.window.Event('pointerdown',{bubbles:true});Object.defineProperty(event,'isTrusted',{value:true});
    f.checkbox.dispatchEvent(event);
  });
  try {
    await assert.rejects(f.flow.run(f.receiver.takeBatch()),/USER_INTERACTION/);
    assert.equal(f.flow.status().state,'CANCELLED');
    assert.equal(f.requests.some(r=>r.action==='question_submit'),false);assert.equal(f.counts.send,0);
  }finally{f.dispose();}
});
function clean(f){
  assert.equal(f.flow.status().buffered_bytes,0);assert.equal(f.flow.status().prepared_files,0);
  assert.equal(f.flow.status().poe_send_enabled,false);assert.equal(f.flow.status().upload_verified,false);
}
test('one owner connects bytes, parameters, one click and stable answer through five distinct Native steps',async()=>{
  const f=await flowFixture({contents:[new TextEncoder().encode('海星73\n'),new TextEncoder().encode('山雀28\n')]});
  try {
    const result=await f.flow.run(f.receiver.takeBatch());assert.equal(result.state,'RECORDED');
    assert.equal(result.completion_intent,'RECORDED');assert.equal(result.submit_attempted,true);
    assert.deepEqual(f.requests.map(r=>r.action),actions);assert.equal(f.native.assignments,1);assert.equal(f.counts.send,1);
    assert.deepEqual(f.requests[3].request.preparation.parameters,f.job.parameters);
    assert.equal(f.requests[4].request.ui.answer,'海星73');assert.equal(f.requests[4].request.ui.posted_files,2);clean(f);
    await assert.rejects(f.flow.run({}),/ALREADY_STARTED/);assert.equal(f.requests.length,5);
  }finally{f.dispose();}
});

for(const action of actions)test(`failure at ${action} stops later operations and cannot restart`,async()=>{
  const f=await flowFixture({hook:current=>{if(current===action)throw Error('private failure');}});
  try {
    await assert.rejects(f.flow.run(f.receiver.takeBatch()));clean(f);
    assert.deepEqual(f.requests.map(r=>r.action),actions.slice(0,actions.indexOf(action)+1));
    assert.equal(f.native.assignments,actions.indexOf(action)>=2?1:0);
    assert.equal(f.counts.send,action==='answer_complete'?1:0);
    assert.equal(JSON.stringify(f.flow.status()).includes('private'),false);
    await assert.rejects(f.flow.run({}),/ALREADY_STARTED/);
  }finally{f.dispose();}
});

test('a wrong final receipt cannot turn an uncertain completion into success',async()=>{
  const f=await flowFixture({hook:(action,result)=>{if(action==='answer_complete')result.request_sha256='0'.repeat(64);}});
  try {
    await assert.rejects(f.flow.run(f.receiver.takeBatch()),/RECEIPT_INVALID/);
    assert.equal(f.flow.status().completion_intent,'UNKNOWN');assert.equal(f.counts.send,1);clean(f);
  }finally{f.dispose();}
});

test('original page navigation before a submit permit prevents the one click',async()=>{
  const f=await flowFixture({hook:action=>{if(action==='question_submit')location.href='https://poe.com/chat/replacement1234';}});
  try {
    await assert.rejects(f.flow.run(f.receiver.takeBatch()),/PAGE_CHANGED/);
    assert.equal(f.counts.send,0);assert.equal(f.requests.length,4);clean(f);
  }finally{f.dispose();}
});

test('lost document after file selection leaves the draft for review and does not fill a question',async()=>{
  const f=await flowFixture({hook:(action,_result,dom)=>{if(action==='selection_result')dom.context.document_id='replacement';}});
  try {
    await assert.rejects(f.flow.run(f.receiver.takeBatch()),/DOCUMENT_CHANGED/);
    assert.equal(f.native.assignments,1);assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);clean(f);
  }finally{f.dispose();}
});

test('cancellation between selection and preparation stops the pending continuation',async()=>{
  let owner;
  const f=await flowFixture({hook:action=>{if(action==='selection_result')owner.cancel();}});owner=f.flow;
  try {
    await assert.rejects(owner.run(f.receiver.takeBatch()),/CANCELLED/);
    assert.equal(f.counts.open,0);assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);clean(f);
  }finally{f.dispose();}
});

test('pagehide after one click immediately stops answer work without touching the submitted conversation',async()=>{
  let dom;
  const f=await flowFixture({extra:{click:button=>{button.click();dom.window.dispatchEvent(new dom.window.Event('pagehide'));}}});dom=f;
  try {
    await assert.rejects(f.flow.run(f.receiver.takeBatch()),/CANCELLED/);
    assert.equal(f.counts.send,1);assert.equal(f.requests.length,4);clean(f);
  }finally{f.dispose();}
});

test('a thrown click remains one attempt and produces no completion request',async()=>{
  const f=await flowFixture({extra:{click:button=>{button.click();throw Error('unknown effect');}}});
  try {
    await assert.rejects(f.flow.run(f.receiver.takeBatch()));assert.equal(f.counts.send,1);
    assert.equal(f.flow.status().submit_attempted,true);assert.equal(f.requests.length,4);clean(f);
  }finally{f.dispose();}
});

test('a slow answer can arrive after the five-second RPC budget while remaining in the original task deadline',async()=>{
  const f=await flowFixture({delayAnswer:5200});
  try {
    assert.equal((await f.flow.run(f.receiver.takeBatch())).state,'RECORDED');
    assert.equal(f.requests.length,5);assert.equal(f.counts.send,1);clean(f);
  }finally{f.dispose();}
});

test('invalid job controls fail before handing off bytes or selecting a file',async()=>{
  const f=await flowFixture();
  try {
    assert.throws(()=>new AttachmentCompletionFlow({...f.options,job:{...f.job,parameters:{...f.job.parameters,web_search:'false'}}}),/JOB_INVALID/);
    assert.equal(f.native.assignments,0);assert.equal(f.requests.length,0);assert.ok(f.receiver.bufferedBytes>0);
  }finally{f.dispose();}
});

test('expired context consumes handed-off original buffers before stopping without file selection',async()=>{
  const f=await flowFixture(),batch=f.receiver.takeBatch();f.context.document_id='replacement';
  try {
    await assert.rejects(f.flow.run(batch));
    assert.ok(batch.files.every(file=>file.bytes.every(value=>value===0)));
    assert.equal(f.native.assignments,0);assert.equal(f.requests.length,0);clean(f);
  }finally{f.dispose();}
});
