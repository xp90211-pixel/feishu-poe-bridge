import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createVideoPageAdapter} from '../extension/poe-video-document.mjs';
import {VideoPageWorkflow} from '../extension/poe-video-workflow.mjs';
import {VIDEO_STARTED,VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';
import {fixture as draftFixture} from './video_draft_fixture.mjs';
import {fixture as nativeFixture} from './video_native_fixture.mjs';

const CHAT='https://poe.com/chat/SyntheticOmni01';
const reject=(promise,code)=>assert.rejects(promise,error=>error.code===code);
async function waitFor(predicate){
  for(let n=0;n<100;n++){if(predicate())return;await new Promise(resolve=>setImmediate(resolve));}
  assert.fail('synthetic submission boundary was not reached');
}
function fixture(){
  const f=draftFixture();f.timers=new Set();f.progressActions=0;f.advance=ms=>{f.now+=ms;f.mono+=ms;};
  f.schedule=(fn,ms)=>{assert.equal(ms,400);const id=setImmediate(()=>{f.timers.delete(id);f.advance(ms);fn();});f.timers.add(id);return id;};
  f.cancel=id=>{f.timers.delete(id);clearImmediate(id);};
  f.scope.HTMLElement=f.dom.window.HTMLElement;
  const document=f.dom.document,main=document.createElement('main');
  while(document.body.firstChild)main.append(document.body.firstChild);document.body.append(main);f.main=main;
  f.post=()=>{
    f.tab.url=CHAT;f.scope.location.href=CHAT;f.dom.input.value='';f.dom.send.disabled=true;
    f.dom.input.parentElement.lastElementChild.textContent='';f.dom.input.parentElement.parentElement.setAttribute('data-input-is-empty','true');
    const user=document.createElement('div');user.className='ChatMessage_chatMessage__xkgHx';user.id='message-21';user.setAttribute('data-complete','true');
    user.innerHTML='<div class="ChatMessage_rightSideMessageWrapper__r0roB"><div class="Message_selectableText__SQ8WH"></div></div>';
    user.querySelector('.Message_selectableText__SQ8WH').textContent=f.context.question;main.append(user);f.userRow=user;
    const answer=document.createElement('div');answer.className='ChatMessage_chatMessage__xkgHx';answer.id='message-22';
    answer.setAttribute('data-complete','false');answer.innerHTML='<div class="Message_leftSideMessageBubble__VPdk6">Generating synthetic video</div>';
    main.append(answer);f.answerRow=answer;
  };
  f.onSend=()=>f.post();f.dom.send.addEventListener('click',()=>f.onSend());
  f.page=createVideoPageAdapter({chromeAPI:f.api,clock:()=>f.now,monotonic:()=>f.mono,schedule:f.schedule,cancel:f.cancel});
  f.prepare=()=>f.page.prepare(f.context,f.abort.signal);f.write=()=>f.page.writeDraft(f.context,f.abort.signal);
  f.ready=async()=>{await f.prepare();await f.write();};
  f.intent=()=>({permit:'c'.repeat(32),deadline_ms:f.context.deadline_ms,automatic_retry:false});
  f.send=()=>f.page.submit(f.context,f.abort.signal,f.intent());
  f.observe=()=>f.page.observe(f.context,f.abort.signal);return f;
}

test('a valid intent results in one native click and two stable original-question reads',async()=>{
  const f=fixture();await f.ready();const result=await f.send();
  assert.equal(result.location_url,CHAT);assert.equal(result.poe_user_message_id,'message-21');assert.equal(result.observed_at_ms,150400);
  assert.equal(f.submitClicks,1);assert.equal(f.keyEvents,0);assert.equal(f.draftSets,1);assert.equal(f.page.status().state,'SUBMITTED');
  assert.equal(f.page.status().question_reads,2);assert.equal(f.timers.size,0);assert.equal(f.page.busy,false);
  assert.equal(JSON.stringify(f.spec.args).includes('c'.repeat(32)),false);assert.equal(JSON.stringify(f.page.status()).includes('c'.repeat(32)),false);
});

test('missing, malformed or wrong-deadline intent cannot reach Chrome',async()=>{
  const f=fixture();await f.ready();const before=f.calls.length;
  for(const value of [undefined,null,{}, {...f.intent(),permit:'x'}, {...f.intent(),permit:'c'.repeat(32)+'\n'},
    {...f.intent(),deadline_ms:f.context.deadline_ms+1},{...f.intent(),automatic_retry:true},{...f.intent(),extra:true}]){
    await reject(f.page.submit(f.context,f.abort.signal,value),'POE_VIDEO_PAGE_INTENT_REQUIRED');assert.equal(f.calls.length,before);
    assert.equal(f.page.status().submission_consumed,false);
  }
  assert.equal(f.submitClicks,0);
});

test('submit requires the exact prepared question, context and original abort signal',async()=>{
  const f=fixture();await reject(f.send(),'POE_VIDEO_PAGE_ADAPTER_PHASE_INVALID');await f.ready();const before=f.calls.length;
  for(const [context,signal] of [[{...f.context,question:'different'},f.abort.signal],
    [{...f.context,target:{...f.target,command_id:randomUUID()}},f.abort.signal],[f.context,new AbortController().signal]]){
    await reject(f.page.submit(context,signal,f.intent()),'POE_VIDEO_PAGE_ADAPTER_PHASE_INVALID');assert.equal(f.calls.length,before);
  }
});

test('second submissions and writes cannot reuse the consumed draft or permit',async()=>{
  const f=fixture();await f.ready();await f.send();const before=f.calls.length;
  await reject(f.send(),'POE_VIDEO_PAGE_ADAPTER_PHASE_INVALID');await reject(f.write(),'POE_VIDEO_PAGE_ADAPTER_PHASE_INVALID');
  assert.equal(f.calls.length,before);assert.equal(f.submitClicks,1);assert.equal(f.draftSets,1);
});

test('expired parameter evidence stops before the send click despite a valid Host intent',async()=>{
  for(const type of ['wall','mono']){
    const f=fixture();await f.ready();if(type==='wall')f.now+=5001;else f.mono+=5001;
    await reject(f.send(),'POE_VIDEO_DRAFT_PARAMETERS_STALE');assert.equal(f.submitClicks,0);assert.equal(f.page.status().state,'NEEDS_REVIEW');
    assert.equal(f.page.status().submission_consumed,true);await reject(f.send(),'POE_VIDEO_PAGE_ADAPTER_PHASE_INVALID');
  }
});

test('a user-edited draft is preserved and never submitted',async()=>{
  const f=fixture();await f.ready();f.dom.input.value='User edit';
  await reject(f.send(),'POE_VIDEO_DRAFT_MISMATCH');assert.equal(f.dom.input.value,'User edit');assert.equal(f.submitClicks,0);
});

test('the fixed click script rechecks a draft changed after its preceding readback',async()=>{
  const f=fixture();await f.ready();f.before.inject=()=>{if(f.spec.args[0]==='submit-once')f.dom.input.value='Intervening edit';};
  await reject(f.send(),'POE_VIDEO_DRAFT_MISMATCH');assert.equal(f.submitClicks,0);
});

test('native click absence has no Enter, form submit or alternative click fallback',async()=>{
  const f=fixture();await f.ready();delete f.scope.HTMLElement;
  await reject(f.send(),'POE_VIDEO_SUBMIT_METHOD_UNAVAILABLE');assert.equal(f.submitClicks,0);assert.equal(f.keyEvents,0);
  assert.equal(f.page.status().state,'NEEDS_REVIEW');
});

test('a throw after native click preserves an unknown result without another click',async()=>{
  const f=fixture();await f.ready();const click=f.dom.window.HTMLElement.prototype.click;
  class SyntheticElement {} SyntheticElement.prototype.click=function(){click.call(this);throw Error('synthetic private click failure');};
  f.scope.HTMLElement=SyntheticElement;await reject(f.send(),'POE_VIDEO_DOM_INSPECTION_FAILED');assert.equal(f.submitClicks,1);
  await reject(f.send(),'POE_VIDEO_PAGE_ADAPTER_PHASE_INVALID');assert.equal(f.submitClicks,1);assert.equal(f.page.status().state,'NEEDS_REVIEW');
});

test('unexpected modals or a completed user question stop before clicking send',async()=>{
  const modal=fixture();await modal.ready();modal.main.insertAdjacentHTML('beforeend','<div role="dialog">Verify</div>');
  await reject(modal.send(),'POE_VIDEO_PAGE_BLOCKED');assert.equal(modal.submitClicks,0);
  const posted=fixture();await posted.ready();posted.post();posted.tab.url=VIDEO_ENTRY;posted.scope.location.href=VIDEO_ENTRY;
  await reject(posted.send(),'POE_VIDEO_BLANK_PAGE_REQUIRED');assert.equal(posted.submitClicks,0);
});

test('immediate SPA navigation after click is allowed but a new document is never adopted',async()=>{
  const f=fixture();await f.ready();const original=f.api.scripting.executeScript;
  f.api.scripting.executeScript=async spec=>{
    const values=await original(spec);return spec.args[0]==='posted-read'?values.map(value=>({...value,documentId:'replacement-document'})):values;
  };
  await reject(f.send(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');assert.equal(f.submitClicks,1);assert.equal(f.page.status().state,'NEEDS_REVIEW');
});

test('the first question ID must stay stable instead of silently accepting a replacement',async()=>{
  const f=fixture();await f.ready();let reads=0;
  f.before.inject=()=>{if(f.spec.args[0]==='posted-read'&&++reads===2)f.userRow.id='message-23';};
  await reject(f.send(),'POE_VIDEO_QUESTION_CHANGED');assert.equal(reads,2);assert.equal(f.submitClicks,1);
});

test('missing original question uses at most twenty read-only polls with no repeat send',async()=>{
  const f=fixture();await f.ready();f.onSend=()=>{};
  await reject(f.send(),'POE_VIDEO_ORIGINAL_QUESTION_UNCONFIRMED');assert.equal(f.page.status().question_reads,20);
  assert.equal(f.submitClicks,1);assert.equal(f.timers.size,0);assert.equal(f.page.status().state,'NEEDS_REVIEW');
});

test('a timer that fires without actual elapsed time cannot confirm stable evidence',async()=>{
  const f=fixture();await f.ready();f.advance=()=>{};
  await reject(f.send(),'POE_VIDEO_QUESTION_OBSERVATION_TOO_SOON');assert.equal(f.submitClicks,1);assert.equal(f.page.status().question_reads,2);
});

test('polling stops on a nine-second budget even when fewer than twenty reads ran',async()=>{
  const f=fixture();await f.ready();f.onSend=()=>{};f.advance=ms=>{f.now+=ms+1000;f.mono+=ms+1000;};
  await reject(f.send(),'POE_VIDEO_DOCUMENT_EXPIRED');assert.ok(f.page.status().question_reads<20);
  assert.equal(f.submitClicks,1);assert.equal(f.timers.size,0);
});

test('an aborted unresolved click IPC retains busy until its actual settlement',async()=>{
  const f=fixture();await f.ready();let release,entered;const started=new Promise(resolve=>{entered=resolve;});
  const original=f.api.scripting.executeScript;
  f.api.scripting.executeScript=async spec=>{const result=await original(spec);if(spec.args[0]==='submit-once'){
    entered();await new Promise(resolve=>{release=resolve;});}return result;};
  const pending=f.send(),rejected=reject(pending,'POE_VIDEO_DOCUMENT_ABORTED');await started;f.abort.abort();
  await new Promise(resolve=>setImmediate(resolve));assert.equal(f.page.busy,true);assert.equal(f.submitClicks,1);
  await reject(f.send(),'POE_VIDEO_PAGE_ADAPTER_BUSY');release();await rejected;
  assert.equal(f.page.busy,false);assert.equal(f.page.status().state,'NEEDS_REVIEW');assert.equal(f.submitClicks,1);
});

test('abort during the read-only pause removes the timer and does not perform another read',async()=>{
  const f=fixture();await f.ready();f.schedule=(fn,ms)=>setTimeout(fn,ms);
  f.advance=ms=>{f.abort.abort();};
  await reject(f.send(),'POE_VIDEO_DOCUMENT_ABORTED');assert.equal(f.submitClicks,1);assert.equal(f.timers.size,0);
});

test('progress is read-only and requires the original binding plus five elapsed seconds',async()=>{
  const f=fixture();await f.ready();await f.send();f.advance(5000);
  f.answerRow.insertAdjacentHTML('beforeend','<video src="https://cdn.example/synthetic.mp4"></video>');
  const value=await f.observe();assert.equal(value.location_url,CHAT);assert.equal(value.video_count,1);
  assert.equal(value.completion_marker_visible,false);assert.equal(f.page.status().progress_reads,1);assert.equal(f.submitClicks,1);
});

test('premature progress stops instead of advancing the observation counter or resending',async()=>{
  const f=fixture();await f.ready();await f.send();await reject(f.observe(),'POE_VIDEO_OBSERVATION_TOO_SOON');
  assert.equal(f.page.status().progress_reads,0);assert.equal(f.page.status().state,'NEEDS_REVIEW');assert.equal(f.submitClicks,1);
});

test('the original monotonic lease cannot be extended by a slow wall clock',async()=>{
  const f=fixture();await f.ready();await f.send();f.now+=5000;f.mono+=31000;
  await reject(f.observe(),'POE_VIDEO_DOCUMENT_EXPIRED');assert.equal(f.page.status().progress_reads,0);
});

test('another preparation cannot replace an active original adapter run',async()=>{
  const f=fixture();await f.ready();const before=f.calls.length;
  await reject(f.page.prepare({...f.context,target:{...f.target,command_id:randomUUID()}},new AbortController().signal),
    'POE_VIDEO_PREVIOUS_ADAPTER_PENDING');assert.equal(f.calls.length,before);
});

function integrated(){
  const f=fixture(),n=nativeFixture();
  Object.defineProperty(f,'now',{get:()=>n.now,set:value=>{n.now=value;}});
  Object.defineProperty(f,'mono',{get:()=>n.mono,set:value=>{n.mono=value;}});
  f.context={target:n.target,deadline_ms:n.hello.deadline_ms,question:n.hello.request.payload.question,generation:n.hello.generation};
  const workflow=new VideoPageWorkflow({page:f.page,nativeOptions:{connect:()=>{n.connects++;return n.port;}},
    clock:()=>n.now,monotonic:()=>n.mono,schedule:(fn,ms)=>{n.timers.set(++n.timer,{fn,ms});return n.timer;},
    cancel:id=>n.timers.delete(id),identity:()=>({instance_id:n.target.browser_instance,boot_id:n.command.boot_id,extension_id:n.target.extension_id})});
  return {f,n,workflow};
}

test('real workflow and Native client wait for ACK and validated intent before one synthetic page send',async()=>{
  const {f,n,workflow}=integrated();f.onSend=()=>{assert.equal(n.frames.at(-1).action,'submit_intent');f.post();};
  assert.equal((await workflow.startBoundVideo(n.command)).ok,true);assert.equal(f.draftSets,0);assert.equal(f.submitClicks,0);
  workflow.acknowledgeStart(n.command,{ok:true,code:VIDEO_STARTED});await waitFor(()=>workflow.status().state==='OBSERVING');
  assert.deepEqual(n.frames.map(frame=>frame.action),['hello','prepare','submit_intent','submitted']);
  assert.equal(n.frames.at(-1).payload.observation.location_url,CHAT);assert.equal(n.frames.at(-1).payload.permit,'c'.repeat(32));
  assert.equal(f.submitClicks,1);n.advance(5000);n.fire(5000);await waitFor(()=>n.frames.some(frame=>frame.action==='observe'));
  workflow.stop();await workflow.waitForIdle();assert.equal(n.timers.size,0);assert.equal(f.timers.size,0);assert.equal(f.submitClicks,1);
});

test('a Host cost refusal after draft preparation never reaches the page send action',async()=>{
  const {f,n,workflow}=integrated();n.transform=(reply,request)=>request.action==='submit_intent'?{
    ...reply,ok:false,video_submission_allowed:false,result:{state:'CANCELLED',code:'POE_VIDEO_COST_BOUND_UNVERIFIED',automatic_retry:false,
      video_completion_verified:false,server_cancellation_verified:false,usage_restored:false}}:reply;
  await workflow.startBoundVideo(n.command);workflow.acknowledgeStart(n.command,{ok:true,code:VIDEO_STARTED});await workflow.waitForIdle();
  assert.equal(workflow.status().code,'POE_VIDEO_COST_BOUND_UNVERIFIED');assert.equal(f.draftSets,1);assert.equal(f.submitClicks,0);
  assert.equal(n.frames.some(frame=>frame.action==='submitted'),false);assert.equal(n.timers.size,0);
});

test('a lost Host intent response preserves review and cannot authorize a later click',async()=>{
  const {f,n,workflow}=integrated();n.drop='submit_intent';
  await workflow.startBoundVideo(n.command);workflow.acknowledgeStart(n.command,{ok:true,code:VIDEO_STARTED});
  await waitFor(()=>n.frames.some(frame=>frame.action==='submit_intent'));n.fire(10000);await workflow.waitForIdle();
  assert.equal(workflow.status().state,'NEEDS_REVIEW');assert.equal(f.submitClicks,0);assert.equal(n.timers.size,0);
  assert.equal(n.frames.filter(frame=>frame.action==='submit_intent').length,1);
});
