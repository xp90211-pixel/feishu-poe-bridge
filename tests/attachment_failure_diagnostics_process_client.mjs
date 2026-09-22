// Synthetic DOM, shipped bundle, and the real registered Native framed pipe.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import readline from 'node:readline';
import {completionBrowserFixture} from './attachment_completion_browser_fixture.mjs';
import {postAnswer} from './attachment_completion_fixture.mjs';
import {AttachmentCompletionBrowserClient} from '../extension/attachment-completion-browser-client.mjs';
import {Signal} from './attachment_preview_fixture.mjs';

const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
const input=JSON.parse((await lines[Symbol.asyncIterator]().next()).value);lines.close();
const invalid=['wrong_task','wrong_document','wrong_context','wrong_transfer','wrong_stage','wrong_session','unknown_code','extra_payload','unnegotiated'];
const scenarios=['selection','missing_file','ordinary','lost_failure_ack','dropped_failure','success','lost_answer_ack',
  'duplicate_failure','late_after_success','legacy_success','lost_submit_ack',
  'interrupted_before_submit','interrupted_after_submit',...invalid];
assert.ok(scenarios.includes(input.scenario));
let candidate,manifest,offer;
const f=await completionBrowserFixture({post:dom=>{
  postAnswer(dom,manifest.files,candidate.question,'SYNTHETIC42');
  if(input.scenario==='missing_file')dom.postedUser.querySelector('[class^="Attachments_attachments__"]').firstElementChild.remove();
  if(input.scenario==='interrupted_after_submit')interrupt(dom);
}});
function interrupt(dom){
  const event=new dom.window.Event('keydown',{bubbles:true});
  Object.defineProperty(event,'isTrusted',{value:true});dom.input.dispatchEvent(event);
}
if(['selection','lost_failure_ack','dropped_failure','duplicate_failure',...invalid].includes(input.scenario))
  f.native.input.addEventListener('change',()=>{
    for(const node of f.document.querySelectorAll('[class*="FileInfo_metadata__"]'))node.lastChild.textContent=' · unknown';
  });
if(input.scenario==='ordinary')f.native.setSetterHook(()=>{
  throw Object.assign(new Error('private webpage text MUST NOT leave the page'),{code:'POE_FILE_SELECTION_BYTES_CHANGED'});
});
const child=spawn(input.python,['-X','utf8','-W','error::ResourceWarning','tests/attachment_acceptance_native_process.py',input.root],
  {stdio:['pipe','pipe','pipe'],windowsHide:true});
let buffer=Buffer.alloc(0),stderr='',pending=null,lastPage=null,firstFailure=null;
const requests=[],replies=[];
const exited=new Promise((resolve,reject)=>{child.once('error',reject);child.once('exit',resolve);});
// exit does not imply that buffered stdout/stderr have finished closing.
const closed=new Promise(resolve=>child.once('close',(code,signal)=>resolve({code,signal})));
child.stderr.on('data',data=>{stderr+=data.toString('utf8');});
const port={onMessage:new Signal(),onDisconnect:new Signal(),disconnects:0,
  postMessage(request){
    assert.equal(pending,null);request=structuredClone(request);
    if(request.action==='hello'&&['unnegotiated','legacy_success'].includes(input.scenario))request.capabilities.pop();
    if(request.action==='browser_failure'){
      const changes={wrong_task:()=>{request.task_id='0'.repeat(32);},
        wrong_document:()=>{request.request.document_id='wrong-document';},
        wrong_context:()=>{request.request.context_id='0'.repeat(64);},
        wrong_transfer:()=>{request.request.transfer_id='0'.repeat(32);},
        wrong_stage:()=>{request.request.native_requests=1;},
        wrong_session:()=>{request.session='0'.repeat(32);},
        unknown_code:()=>{request.request.code='POE_ARBITRARY_PRIVATE_TEXT';},
        extra_payload:()=>{request.request.message='<script>private page content</script>';}};
      changes[input.scenario]?.();
    }
    requests.push(structuredClone(request));
    if(request.action==='browser_failure'&&input.scenario==='dropped_failure'){
      queueMicrotask(()=>this.onDisconnect.emit());return;
    }
    pending=request;
    const packet=value=>{const body=Buffer.from(JSON.stringify(value)),header=Buffer.alloc(4);
      assert.ok(body.length<=32768);header.writeUInt32LE(body.length);return Buffer.concat([header,body]);};
    let data=packet(request);
    if(request.action==='browser_failure'&&input.scenario==='duplicate_failure'||
       request.action==='answer_complete'&&input.scenario==='late_after_success'){
      const duplicate={...request,action:'browser_failure',seq:request.seq+1,nonce:crypto.randomUUID(),
        request:request.action==='browser_failure'?{...request.request,code:'POE_FILE_SELECTION_BYTES_CHANGED'}:
          {format:'attachment_browser_failure_v1',
            ...Object.fromEntries(['transfer_id','context_id','manifest_sha256','deadline_ms'].map(k=>[k,offer[k]])),
            tab_id:f.job.tab_id,document_id:f.job.document_id,code:'ATTACHMENT_PAGE_FAILED',phase:'OBSERVING',
            native_requests:4,submit_attempted:true,completion_intent:'NOT_REQUESTED'}};
      requests.push(structuredClone(duplicate));data=Buffer.concat([data,packet(duplicate)]);
    }
    child.stdin.write(data);
  },
  disconnect(){this.disconnects++;child.stdin.end();this.onDisconnect.emit();}};
child.stdout.on('end',()=>port.onDisconnect.emit());
child.stdout.on('data',data=>{
  buffer=Buffer.concat([buffer,data]);
  while(buffer.length>=4){
    const size=buffer.readUInt32LE(0);assert.ok(size>0&&size<=32768);if(buffer.length<size+4)return;
    const reply=JSON.parse(buffer.subarray(4,size+4));buffer=buffer.subarray(size+4);
    assert.ok(pending);const request=pending;pending=null;replies.push(reply);
    if(request.action==='candidate')candidate=reply.candidate;
    if(request.action==='start')offer=reply.offer;
    if(reply.frame?.kind==='begin')manifest=structuredClone(reply.frame.manifest);
    if(request.action==='browser_failure'&&input.scenario==='lost_failure_ack'||
       request.action==='answer_complete'&&input.scenario==='lost_answer_ack'||
       request.action==='question_submit'&&input.scenario==='lost_submit_ack'){
      port.onDisconnect.emit();continue;
    }
    // A wire-only legacy peer adapter lets the same DOM fixture exercise the
    // old capability envelope. The host sees only the original five flags.
    if(request.action==='hello'&&['unnegotiated','legacy_success'].includes(input.scenario))
      reply.capabilities.push('attachment_browser_failure_v1');
    if(request.action==='selection_result'&&input.scenario==='interrupted_before_submit')interrupt(f);
    port.onMessage.emit(reply);
  }
});
const api={tabs:f.chromeAPI.tabs,scripting:{executeScript:async details=>{
  const result=await f.chromeAPI.scripting.executeScript(details),page=result[0]?.result;
  if(page?.version==='attachment_completion_page_preview_v1'&&Object.hasOwn(page,'state')){
    lastPage=structuredClone(page);
    if(!page.ok&&page.state==='FAILED'&&!firstFailure)firstFailure=structuredClone(page);
  }
  return result;
}}};
const client=new AttachmentCompletionBrowserClient({port,chromeAPI:api,fileProfile:input.file_profile});
try{
  try{await client.run(f.job.tab_id);}catch{}
  const before=client.status();await client.cancel();await assert.rejects(client.run(f.job.tab_id));
  assert.deepEqual(client.status(),before);
  child.stdin.end();const nativeExit=await exited,nativeClose=await closed;
  assert.equal(nativeClose.code,nativeExit);assert.equal(nativeClose.signal,null);
  assert.equal(nativeExit,invalid.includes(input.scenario)?2:0,JSON.stringify({stderr,before,replies,requests}));
  assert.equal(stderr,'');assert.equal(buffer.length,0);
  assert.equal(port.disconnects,1);assert.equal(port.onMessage.listeners.size,0);assert.equal(port.onDisconnect.listeners.size,0);
  assert.equal(f.timers.size,0);
  process.stdout.write(JSON.stringify({status:before,first_failure:firstFailure,last_page:lastPage,
    actions:requests.map(r=>r.action),reports:requests.filter(r=>r.action==='browser_failure'),
    assignments:f.native.assignments,clicks:f.counts.send,native_exit:nativeExit,last_native_reply:replies.at(-1),
    hello_capabilities:requests[0].capabilities,
    real_poe_used:false,real_feishu_used:false})+'\n');
}finally{await client.cancel();await f.dispose();if(child.exitCode===null)child.kill();
  try{await exited;}finally{await closed;}}
