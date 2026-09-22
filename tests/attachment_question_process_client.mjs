import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import readline from 'node:readline';
import {AttachmentReceiver} from '../extension/attachment-transfer.mjs';
import {AttachmentSelectionFlow} from '../extension/attachment-selection-flow.mjs';
import {AttachmentQuestionSubmitter} from '../extension/attachment-question-submitter.mjs';
import {AttachmentQuestionPreparer} from '../extension/attachment-question-preparer.mjs';
import {FileInputTransfer} from '../extension/file-input-transfer.mjs';
import {nativeSelectionFixture} from './attachment_selection_fixture.mjs';
import {preparationFixture} from './attachment_preparation_fixture.mjs';

const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
const payload=JSON.parse((await lines[Symbol.asyncIterator]().next()).value);lines.close();
assert.ok(['success','lost_permit','edited_draft','click_throws','changed_parameters'].includes(payload.scenario));
const f=await preparationFixture({files:[]});f.strip.remove();f.input.value='';f.send.disabled=true;
f.wrapper.setAttribute('data-replicated-value','');
const native=nativeSelectionFixture(f.document),platform=new FileInputTransfer(native.realm);
const child=spawn(payload.python,['-X','utf8','-W','error::ResourceWarning','tests/attachment_question_native_process.py',payload.root],
  {stdio:['pipe','pipe','pipe'],windowsHide:true});
let buffer=Buffer.alloc(0),stderr='',pending=null,seq=0,session=null,runId=null;
const counts={intent:0,selection_permit:0,selection_result:0,question_submit:0};
child.stderr.on('data',data=>stderr+=data.toString('utf8'));
const exited=new Promise((resolve,reject)=>{child.once('error',reject);child.once('exit',code=>resolve(code));});
function rejectPending(error) {if(pending){clearTimeout(pending.timer);pending.reject(error);pending=null;}}
child.stdout.on('end',()=>rejectPending(Error('synthetic Native ended')));
child.stdout.on('data',data=>{
  buffer=Buffer.concat([buffer,data]);
  while(buffer.length>=4) {
    const length=buffer.readUInt32LE(0);assert.ok(length>0&&length<=32768);
    if(buffer.length<length+4)return;
    const reply=JSON.parse(buffer.subarray(4,length+4).toString('utf8'));buffer=buffer.subarray(length+4);
    assert.ok(pending);const current=pending;pending=null;clearTimeout(current.timer);
    if(!reply.ok){current.reject(Error(reply.code));continue;}
    assert.equal(reply.seq,current.request.seq);assert.equal(reply.nonce,current.request.nonce);
    assert.equal(reply.v,8);assert.equal(reply.mode,'attachment_question_submit_preview');
    assert.equal(reply.poe_send_enabled,false);assert.equal(reply.file_selection_enabled,false);
    if(current.request.action==='question_submit'&&payload.scenario==='lost_permit'){
      current.reject(Error('synthetic permit lost after commit'));continue;
    }
    if(current.request.action==='question_submit'&&payload.scenario==='edited_draft')f.input.value='external draft';
    current.resolve(reply);
  }
});
function rpc(action,extra={}) {
  assert.equal(pending,null);if(Object.hasOwn(counts,action))counts[action]++;
  const request={v:8,action,seq:++seq,nonce:crypto.randomUUID(),...(action==='hello'?{}:{session,run_id:runId}),...extra};
  return new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>rejectPending(Error('synthetic RPC timeout')),8000);
    pending={request,resolve,reject,timer};
    const body=Buffer.from(JSON.stringify(request)),header=Buffer.alloc(4);header.writeUInt32LE(body.length);
    assert.ok(body.length<=32768);child.stdin.write(Buffer.concat([header,body]));
  });
}
let flow,gate,preparer;
try {
  const capabilities=['attachment_bytes_v1','attachment_upload_intent_v1','attachment_file_selection_v1','attachment_question_submit_v2'];
  const hello=await rpc('hello',{capabilities});session=hello.session;runId=hello.run_id;
  assert.deepEqual(hello.capabilities,capabilities);
  const candidate=(await rpc('candidate')).candidate;assert.deepEqual(candidate.history,[]);
  const started=await rpc('start',{task_id:candidate.task_id,tab_id:12,document_id:'synthetic-document',
    target_url:candidate.target_url,history_sha256:candidate.history_sha256});
  const {offer,job}=started,context=Object.fromEntries(['tab_id','document_id','target_url','history_sha256'].map(k=>[k,job[k]]));
  const receiver=new AttachmentReceiver(offer);let manifest;
  for(let frame_seq=0;frame_seq<20;frame_seq++) {
    const frame=(await rpc('frame',{task_id:job.task_id,transfer_id:offer.transfer_id,context_id:offer.context_id,
      tab_id:context.tab_id,document_id:context.document_id,frame_seq})).frame;
    if(frame.kind==='begin')manifest=structuredClone(frame.manifest);
    await receiver.accept(frame);if(frame.kind==='end')break;
  }
  let selectionReceipt;
  flow=new AttachmentSelectionFlow({offer,context,doc:f.document,platform,readContext:()=>({...context}),
    exchange:async(action,request)=>{
      const reply=await rpc(action,{task_id:job.task_id,request});
      if(action==='selection_result')selectionReceipt=reply.receipt;
      return reply.permit??reply.receipt;
    }});
  const selected=await flow.run(receiver.takeBatch());assert.equal(selected.state,'RECORDED');
  preparer=new AttachmentQuestionPreparer({context,manifest,selectionReceipt,
    job:Object.fromEntries(['task_id','question','parameters','parameter_version'].map(k=>[k,job[k]])),
    readContext:()=>({...context}),doc:f.document});
  const prepared=await preparer.prepare();assert.deepEqual(prepared.parameters,job.parameters);
  const preparation=payload.scenario==='changed_parameters'?{
    read:()=>({...preparer.read(),parameter_version:job.parameter_version+1}),release:()=>preparer.release(),cancel:()=>preparer.cancel()
  }:preparer;
  gate=new AttachmentQuestionSubmitter({context,manifest,selectionReceipt,question:job.question,preparation,
    readContext:()=>({...context}),doc:f.document,
    exchange:async request=>(await rpc('question_submit',{task_id:job.task_id,request})).permit,
    click:button=>{f.clickCount++;button.click();if(payload.scenario==='click_throws')throw Error('synthetic uncertain click');}});
  let result;try{result=await gate.submit();}catch{result=gate.status();}
  await assert.rejects(gate.submit());assert.equal(counts.question_submit,1);
  child.stdin.end();const exit=await exited;assert.equal(exit,payload.scenario==='changed_parameters'?2:0,stderr);
  assert.equal(stderr,'');assert.equal(buffer.length,0);
  process.stdout.write(JSON.stringify({state:result.state,code:result.code,intent_state:result.intent_state,
    submit_attempted:result.submit_attempted,clicks:f.clickCount,counts,assignments:native.assignments,
    events:native.events.map(e=>e.type),files:native.input.files.length,bytes:manifest.total_bytes,
    buffered_bytes:flow.status().buffered_bytes,prepared_files:flow.status().prepared_files,
    preparation:prepared,preparation_actions:f.counts,
    native_exit:exit,real_poe_used:false,upload_verified:false,answer_observed:false})+'\n');
}finally{
  gate?.cancel();preparer?.release();flow?.cancel();rejectPending(Error('synthetic test ended'));
  if(child.exitCode===null)child.kill();await exited;
}
