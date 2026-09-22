import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import readline from 'node:readline';
import {completionBrowserFixture} from './attachment_completion_browser_fixture.mjs';
import {postAnswer} from './attachment_completion_fixture.mjs';
import {prependCollapsedThinking} from './attachment_answer_fixture.mjs';
import {AttachmentCompletionBrowserClient} from '../extension/attachment-completion-browser-client.mjs';
import {Signal} from './attachment_preview_fixture.mjs';

const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
const payload=JSON.parse((await lines[Symbol.asyncIterator]().next()).value);lines.close();
assert.ok(['success','slow_answer','lost_answer_ack','lost_submit_permit','missing_file','changed_document','click_throws','rounded64',
  'rounded_batch','rounded_pdf64','rounded_pdf64_corrupt','rounded_pdf1933','rounded_pdf1933_corrupt',
  'rounded_pdf1805','rounded_pdf1805_corrupt',
  'collapsed_thinking','expanded_thinking'].includes(payload.scenario));
const rounded=['rounded64','rounded_batch','rounded_pdf64','rounded_pdf64_corrupt',
  'rounded_pdf1933','rounded_pdf1933_corrupt','rounded_pdf1805','rounded_pdf1805_corrupt'].includes(payload.scenario);
const roundBoundary=doc=>{for(const n of doc.querySelectorAll('[class*="FileInfo_metadata__"]')) {
  if(n.textContent==='TXT · 65536 byte')n.lastChild.textContent=' · 66 kB';
  else if(n.textContent==='TXT · 32768 byte')n.lastChild.textContent=' · 33 kB';
  else if(n.textContent==='PDF · 65536 byte')n.lastChild.textContent=' · 66 kB';
  else if(['PDF · 1805 byte','PDF · 1933 byte'].includes(n.textContent))n.lastChild.textContent=' · 2 kB';
}};
let candidate,manifest;
const f=await completionBrowserFixture({delayAnswer:payload.scenario==='slow_answer'?5200:0,
  post:dom=>{
    postAnswer(dom,manifest.files,candidate.question,payload.answer??'海星73');
    if(['collapsed_thinking','expanded_thinking'].includes(payload.scenario)) {
      const thinking=prependCollapsedThinking(dom.postedAssistant.querySelector('[class^="Prose_prose__"]'));
      thinking.header.click=()=>{throw Error('Thinking must not be expanded');};
      if(payload.scenario==='expanded_thinking')thinking.root.insertAdjacentHTML('beforeend','<div>synthetic reasoning body</div>');
    }
    if(rounded)roundBoundary(dom.document);
    if(payload.scenario==='missing_file')dom.postedUser.querySelector('[class^="Attachments_attachments__"]').firstElementChild.remove();
    if(payload.scenario==='click_throws')throw Error('synthetic effect then throw');
  }});
if(rounded)f.native.input.addEventListener('change',()=>roundBoundary(document));
if(['rounded_pdf64_corrupt','rounded_pdf1933_corrupt','rounded_pdf1805_corrupt'].includes(payload.scenario))f.native.setSetterHook((_input,list)=>{
  list.values[0]=new File(['X'.repeat(list.values[0].size)],list.values[0].name,{type:'application/pdf',lastModified:0});
});
let documentChanged=false;
if(payload.scenario==='changed_document')f.setHook(async(details,execute)=>{
  const result=await execute();
  if(details.args?.[0]?.receipt?.format==='attachment_question_submit_permit_v2')documentChanged=true;
  if(documentChanged)result[0].documentId='replacement';return result;
});
assert.ok(payload.acceptance===undefined||typeof payload.acceptance==='boolean');
const nativeEntry=payload.acceptance===true?'tests/attachment_acceptance_native_process.py':'tests/attachment_completion_native_process.py';
const child=spawn(payload.python,['-X','utf8','-W','error::ResourceWarning',nativeEntry,payload.root],
  {stdio:['pipe','pipe','pipe'],windowsHide:true});
let buffer=Buffer.alloc(0),stderr='',pending=null,lastPage=null,lastReply=null;
const chunkSizes=[];
const counts={intent:0,selection_permit:0,selection_result:0,question_submit:0,answer_complete:0};
const exited=new Promise((resolve,reject)=>{child.once('error',reject);child.once('exit',code=>resolve(code));});
child.stderr.on('data',data=>stderr+=data.toString('utf8'));
const port={onMessage:new Signal(),onDisconnect:new Signal(),disconnects:0,
  postMessage(request){
    assert.equal(pending,null);pending=request;if(Object.hasOwn(counts,request.action))counts[request.action]++;
    const body=Buffer.from(JSON.stringify(request)),header=Buffer.alloc(4);assert.ok(body.length<=32768);
    header.writeUInt32LE(body.length);child.stdin.write(Buffer.concat([header,body]));
  },disconnect(){this.disconnects++;child.stdin.end();this.onDisconnect.emit();}};
child.stdout.on('end',()=>port.onDisconnect.emit());
child.stdout.on('data',data=>{
  buffer=Buffer.concat([buffer,data]);
  while(buffer.length>=4){
    const size=buffer.readUInt32LE(0);assert.ok(size>0&&size<=32768);if(buffer.length<size+4)return;
    const reply=JSON.parse(buffer.subarray(4,size+4).toString('utf8'));buffer=buffer.subarray(size+4);
    lastReply=reply;
    assert.ok(pending);const request=pending;pending=null;
    if(request.action==='candidate')candidate=reply.candidate;
    if(reply.frame?.kind==='begin')manifest=structuredClone(reply.frame.manifest);
    if(reply.frame?.kind==='chunk')chunkSizes.push(reply.frame.size);
    if(request.action==='answer_complete'&&payload.scenario==='lost_answer_ack'||
       request.action==='question_submit'&&payload.scenario==='lost_submit_permit'){
      port.onDisconnect.emit();continue;
    }
    port.onMessage.emit(reply);
  }
});
const api={tabs:f.chromeAPI.tabs,scripting:{executeScript:async details=>{
  const result=await f.chromeAPI.scripting.executeScript(details);
  if(result[0]?.result?.version==='attachment_completion_page_preview_v1'&&Object.hasOwn(result[0].result,'state'))
    lastPage=structuredClone(result[0].result);
  return result;
}}};
const client=new AttachmentCompletionBrowserClient({port,chromeAPI:api,fileProfile:payload.file_profile??'txt_v1',
  expectedTaskId:payload.expected_task_id??null});
try {
  let result;try{result=await client.run(f.job.tab_id);}catch{result=client.status();}
  await assert.rejects(client.run(f.job.tab_id));
  child.stdin.end();const exit=await exited;
  assert.equal(exit,0,JSON.stringify({stderr,result,lastReply,counts}));assert.equal(stderr,'');assert.equal(buffer.length,0);
  assert.ok(lastPage);assert.equal(port.disconnects,1);assert.equal(port.onMessage.listeners.size,0);assert.equal(port.onDisconnect.listeners.size,0);
  for(const call of f.calls.slice(1))assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
  assert.equal(f.timers.size,0);
  process.stdout.write(JSON.stringify({state:result.state,code:result.code,page_cleanup:result.page_cleanup,
    page_state:lastPage.state,phase:lastPage.phase,completion_intent:lastPage.completion_intent,
    submit_attempted:lastPage.submit_attempted,counts,assignments:f.native.assignments,
    events:f.native.events.map(e=>e.type),files:f.native.input.files.length,bytes:manifest.total_bytes,chunk_sizes:chunkSizes,
    clicks:f.counts.send,preparation_actions:f.counts,buffered_bytes:lastPage.buffered_bytes,
    prepared_files:lastPage.prepared_files,native_exit:exit,original_document_targets:true,
    real_poe_used:false,real_feishu_used:false,upload_verified:false})+'\n');
}finally{
  await client.cancel();await f.dispose();if(child.exitCode===null)child.kill();await exited;
}
