import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {validVideoQuestion} from '../extension/poe-video-wire.mjs';
import {VideoPageWorkflow} from '../extension/poe-video-workflow.mjs';
import {VIDEO_STARTED} from '../extension/poe-video-start-target.mjs';
import {fixture} from './video_draft_fixture.mjs';
import {fixture as nativeFixture} from './video_native_fixture.mjs';


const reject=(promise,code)=>assert.rejects(promise,error=>error.code===code);
async function waitFor(predicate){
  for(let n=0;n<60;n++){if(predicate())return;await new Promise(resolve=>setImmediate(resolve));}
  assert.fail('synthetic draft boundary was not reached');
}

test('a single exact draft follows fresh parameter preparation and uses no submit action',async()=>{
  const f=fixture();await f.prepare();const value=await f.write();
  assert.equal(value.question,f.context.question);assert.deepEqual(value.generation,f.context.generation);
  assert.equal(value.tab_id,17);assert.equal(value.document_id,'synthetic-document');assert.equal(value.observed_at_ms,150000);
  assert.equal(Object.hasOwn(value,'empty_draft'),false);assert.equal(f.draftSets,1);assert.equal(f.inputEvents,1);
  assert.equal(f.keyEvents,0);assert.equal(f.submitClicks,0);assert.equal(f.page.status().state,'DRAFT_READY');
  assert.deepEqual(f.actions.slice(-3),['guard','draft-write','draft-read']);assert.equal(f.page.status().draft_cleanup,'NOT_REQUESTED');
});

test('without matching parameter preparation no draft write can access Chrome',async()=>{
  const f=fixture();await reject(f.write(),'POE_VIDEO_DRAFT_PREPARATION_REQUIRED');assert.deepEqual(f.calls,[]);
  await f.prepare();const before=f.calls.length;
  for(const patch of [{question:'different'},{deadline_ms:179999},{generation:{...f.context.generation,resolution:'4K'}},
    {target:{...f.target,command_id:randomUUID()}},{extra:1}]){
    await reject(f.page.writeDraft({...f.context,...patch},f.abort.signal),'POE_VIDEO_DRAFT_PREPARATION_REQUIRED');
    assert.equal(f.calls.length,before);
  }
});

test('a second preparation cannot replace a prepared but unconsumed original question',async()=>{
  const f=fixture();await f.prepare();const before=f.calls.length;
  await reject(f.page.prepare({...f.context,target:{...f.target,command_id:randomUUID()}},f.abort.signal),'POE_VIDEO_PREVIOUS_PREPARATION_PENDING');
  assert.equal(f.calls.length,before);await f.write();assert.equal(f.draftSets,1);
});

test('same-command repeat writes and failed writes remain consumed rather than becoming retries',async()=>{
  const ready=fixture();await ready.prepare();await ready.write();const before=ready.calls.length;
  await reject(ready.write(),'POE_VIDEO_DRAFT_PREPARATION_REQUIRED');assert.equal(ready.calls.length,before);assert.equal(ready.draftSets,1);
  const failed=fixture();await failed.prepare();failed.permission=false;
  await reject(failed.write(),'DEV_POE_PERMISSION_REQUIRED');failed.permission=true;
  await reject(failed.write(),'POE_VIDEO_DRAFT_PREPARATION_REQUIRED');assert.equal(failed.draftSets,0);
});

test('existing user input is never cleared or overwritten',async()=>{
  const f=fixture();await f.prepare();f.dom.input.value='Existing synthetic user draft';
  await reject(f.write(),'POE_VIDEO_DRAFT_NOT_EMPTY');assert.equal(f.dom.input.value,'Existing synthetic user draft');
  assert.equal(f.draftSets,0);assert.equal(f.inputEvents,0);
});

test('invalid text, controls and unpaired surrogates are refused in both data and DOM contracts',async()=>{
  for(const question of ['', '  ', 'x'.repeat(2001), '\x00', '\x7f', '\ud800', '\udfff', 8]){
    assert.equal(validVideoQuestion(question),false);
    const f=fixture();await reject(f.page.prepare({...f.context,question},f.abort.signal),'POE_VIDEO_PAGE_PREPARATION_CONTEXT_INVALID');
    assert.deepEqual(f.calls,[]);
    assert.equal(f.action('draft-write',{question,deadline_ms:f.now+5000}).code,'POE_VIDEO_DOM_ACTION_REJECTED');
    assert.equal(f.draftSets,0);
  }
  assert.equal(validVideoQuestion('雪山\t🌲\nSynthetic'),true);
});

test('Unicode, newlines and markup stay literal textarea data and are read back exactly',async()=>{
  const f=fixture();f.context.question='雪山🌲\n<img src=x onerror="synthetic()">\n第二行\tplain';
  await f.prepare();const value=await f.write();assert.equal(value.question,f.context.question);
  assert.equal(f.dom.document.querySelector('img'),null);assert.equal(f.dom.input.value,f.context.question);
  assert.equal(f.inputEvents,1);assert.equal(f.keyEvents,0);assert.equal(f.submitClicks,0);
});

test('a missing or throwing textarea setter has no fallback and no repeated write',async()=>{
  for(const missing of [true,false]){
    const f=fixture();await f.prepare();
    if(missing)delete f.scope.HTMLTextAreaElement;
    else{class BrokenTextarea {} Object.defineProperty(BrokenTextarea.prototype,'value',{set(){f.draftSets++;throw Error('SYNTHETIC DETAIL');}});f.scope.HTMLTextAreaElement=BrokenTextarea;}
    await reject(f.write(),missing?'POE_VIDEO_DRAFT_SETTER_UNAVAILABLE':'POE_VIDEO_DOM_INSPECTION_FAILED');
    assert.equal(f.inputEvents,0);await reject(f.write(),'POE_VIDEO_DRAFT_PREPARATION_REQUIRED');
    assert.equal(f.draftSets,missing?0:1);
  }
});

test('textarea assignment alone is insufficient when the controlled composer has not settled',async()=>{
  const f=fixture();await f.prepare();f.onInput=()=>{};
  await reject(f.write(),'POE_VIDEO_DRAFT_UNSETTLED');assert.equal(f.draftSets,1);assert.equal(f.dom.input.value,f.context.question);
  assert.equal(f.dom.send.disabled,true);assert.equal(f.page.status().draft_cleanup,'NOT_REQUESTED');
});

test('different readback, unexpected mirror nodes or disabled send stop without replacing the draft',async()=>{
  for(const mode of ['value','mirror','send']){
    const f=fixture();await f.prepare();const original=f.onInput;
    f.onInput=()=>{original();
      if(mode==='value')f.dom.input.value='Different synthetic content';
      if(mode==='mirror')f.dom.input.parentElement.lastElementChild.innerHTML='<span>Unknown</span>';
      if(mode==='send')f.dom.send.disabled=true;
    };
    await reject(f.write(),mode==='value'?'POE_VIDEO_DRAFT_MISMATCH':mode==='mirror'?'POE_VIDEO_ATTACHMENT_STATE_UNVERIFIED':'POE_VIDEO_SEND_CONTROL_UNVERIFIED');
    assert.equal(f.draftSets,1);assert.equal(f.submitClicks,0);assert.equal(f.page.status().state,'FAILED');
  }
});

test('new files, history or a dialog during input cannot be counted as an empty prepared composer',async()=>{
  for(const mode of ['file','history','dialog']){
    const f=fixture();await f.prepare();const original=f.onInput;
    f.onInput=()=>{original();
      if(mode==='file')Object.defineProperty(f.dom.file,'files',{value:{length:1,item:()=>({})}});
      if(mode==='history')f.dom.add('<div id="message-11">Synthetic message</div>');
      if(mode==='dialog')f.dom.add('<div role="dialog">Synthetic modal</div>');
    };
    await reject(f.write(),mode==='file'?'POE_VIDEO_NATIVE_FILES_UNVERIFIED':mode==='history'?'POE_VIDEO_BLANK_PAGE_REQUIRED':'POE_VIDEO_PAGE_BLOCKED');
    assert.equal(f.draftSets,1);assert.equal(f.submitClicks,0);
  }
});

test('stale parameter evidence on either clock stops before any draft action',async()=>{
  for(const key of ['now','mono']){
    const f=fixture();await f.prepare();const before=f.calls.length;f[key]+=5001;
    await reject(f.write(),'POE_VIDEO_DRAFT_PARAMETERS_STALE');assert.equal(f.calls.length,before);assert.equal(f.draftSets,0);
  }
});

test('time spent in parameter preparation is retained in the conservative draft freshness bound',async()=>{
  const f=fixture();f.before.permission=()=>{if(!f.actions)f.mono+=3000;};
  await f.prepare();f.mono+=2001;
  await reject(f.write(),'POE_VIDEO_DRAFT_PARAMETERS_STALE');assert.equal(f.draftSets,0);
});

test('a draft that finishes after the prior parameter evidence expires is not reported ready',async()=>{
  const f=fixture();await f.prepare();
  f.before.permission=()=>{if(f.actions?.at(-1)==='draft-write'){f.now+=5001;f.mono+=5001;}};
  await reject(f.write(),'POE_VIDEO_DRAFT_PARAMETERS_STALE');assert.equal(f.draftSets,1);
  assert.equal(f.dom.input.value,f.context.question);assert.equal(f.submitClicks,0);assert.equal(f.page.status().state,'FAILED');
});

test('frozen context and saved parameter observations cannot be rewritten by the caller',async()=>{
  const f=fixture();const observation=await f.prepare();observation.generation.resolution='4K';
  f.before.permission=()=>{f.context.question='Changed after call';f.context.target.document_id='different';};
  const value=await f.write();assert.equal(value.question,'Synthetic local parameter preparation.');
  assert.equal(value.generation.resolution,'360p');assert.equal(value.document_id,'synthetic-document');
});

test('an already cancelled write stops before browser access',async()=>{
  const f=fixture();await f.prepare();const before=f.calls.length;f.abort.abort();
  await reject(f.write(),'POE_VIDEO_DOCUMENT_ABORTED');assert.equal(f.calls.length,before);assert.equal(f.draftSets,0);
});

test('cancelling an unresolved draft IPC keeps ownership until it settles and cannot undo a late write',async()=>{
  const f=fixture();await f.prepare();let release;
  f.before.inject=()=>{if(f.spec.args[0]==='draft-write')return new Promise(resolve=>{release=resolve;});};
  let settled=false;const pending=f.write();pending.then(()=>settled=true,()=>settled=true);
  await waitFor(()=>typeof release==='function');f.abort.abort();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(settled,false);assert.equal(f.page.busy,true);
  await reject(f.write(),'POE_VIDEO_PAGE_PREPARER_BUSY');release();await reject(pending,'POE_VIDEO_DOCUMENT_ABORTED');
  assert.equal(f.page.busy,false);assert.equal(f.draftSets,1);assert.equal(f.dom.input.value,f.context.question);
  assert.equal(f.actions.at(-1),'draft-write');assert.equal(f.submitClicks,0);assert.equal(f.page.status().draft_cleanup,'NOT_REQUESTED');
});

test('draft scripts delayed past their own deadline cannot write text',async()=>{
  const f=fixture();await f.prepare();f.before.inject=()=>{
    if(f.spec.args[0]==='draft-write')f.scope.Date={now:()=>f.now+5000};
  };
  await reject(f.write(),'POE_VIDEO_DRAFT_ACTION_EXPIRED');assert.equal(f.draftSets,0);assert.equal(f.dom.input.value,'');
});

test('malformed write receipts cannot claim a submitted or completed question',async()=>{
  const f=fixture();await f.prepare();f.before.inject=()=>{
    if(f.spec.args[0]==='draft-write')f.results=[{frameId:0,documentId:'synthetic-document',result:{ok:true,
      code:'POE_VIDEO_DRAFT_WRITE_ATTEMPTED',mutation_attempted:true,file_selection_enabled:false,
      video_submission_allowed:true,video_completion_verified:true}}];
  };
  await reject(f.write(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');assert.equal(f.actions.at(-1),'draft-write');assert.equal(f.submitClicks,0);
});

test('the real workflow prepares and writes only after ACK, and a Native refusal never clicks send',async()=>{
  const n=nativeFixture(),f=fixture();const original=n.peer;
  n.peer=request=>request.action==='submit_intent'?{v:14,mode:'poe_owner_video',ok:false,code:'POE_VIDEO_COST_BOUND_UNVERIFIED',
    video_submission_allowed:false,file_selection_enabled:false,automatic_retry:false}:original(request);
  const page={...f.page,submit:async()=>assert.fail('no page submit'),observe:async()=>assert.fail('no video observation')};
  const flow=new VideoPageWorkflow({nativeOptions:{connect:()=>{n.connects++;return n.port;}},page,
    identity:()=>({instance_id:n.target.browser_instance,boot_id:n.command.boot_id,extension_id:n.target.extension_id}),
    clock:()=>n.now,monotonic:()=>n.mono,schedule:(fn,ms)=>{n.timers.set(++n.timer,{fn,ms});return n.timer;},cancel:id=>n.timers.delete(id)});
  assert.equal((await flow.startBoundVideo(n.command)).ok,true);assert.equal(f.draftSets,0);assert.equal(f.clicks,0);
  assert.equal(flow.acknowledgeStart(n.command,{ok:true,code:VIDEO_STARTED}).ok,true);
  await waitFor(()=>flow.status().state==='NEEDS_REVIEW');await flow.waitForIdle();
  assert.deepEqual(n.frames.map(frame=>frame.action),['hello','prepare','submit_intent']);
  assert.equal(flow.status().code,'POE_VIDEO_COST_BOUND_UNVERIFIED');assert.equal(f.draftSets,1);assert.equal(f.submitClicks,0);
  assert.equal(f.dom.input.value,n.hello.request.payload.question);assert.equal(n.timers.size,0);
});

test('draft observation follows the Host prepared timestamp while keeping older parameter evidence fresh',async()=>{
  const n=nativeFixture(),f=fixture();let preparedAt=null,draftTime=null;
  Object.defineProperty(f,'now',{get:()=>n.now,set:value=>{n.now=value;}});
  Object.defineProperty(f,'mono',{get:()=>n.mono,set:value=>{n.mono=value;}});
  const original=n.peer;
  n.peer=request=>{
    if(request.action==='prepare'){n.advance(25);preparedAt=n.now;}
    if(request.action==='submit_intent'){
      draftTime=request.payload.observation.observed_at_ms;
      // The Host checks this observation against execution.prepared_at, not
      // just a five-second age. Refuse here so the test never calls submit.
      return {v:14,mode:'poe_owner_video',ok:false,
        code:draftTime<preparedAt?'POE_VIDEO_OBSERVATION_STALE':'POE_VIDEO_COST_BOUND_UNVERIFIED',
        video_submission_allowed:false,file_selection_enabled:false,automatic_retry:false};
    }
    return original(request);
  };
  const page={...f.page,submit:async()=>assert.fail('must not send'),observe:async()=>assert.fail('must not observe video')};
  const flow=new VideoPageWorkflow({nativeOptions:{connect:()=>{n.connects++;return n.port;}},page,
    identity:()=>({instance_id:n.target.browser_instance,boot_id:n.command.boot_id,extension_id:n.target.extension_id}),
    clock:()=>n.now,monotonic:()=>n.mono,schedule:(fn,ms)=>{n.timers.set(++n.timer,{fn,ms});return n.timer;},cancel:id=>n.timers.delete(id)});
  assert.equal((await flow.startBoundVideo(n.command)).ok,true);
  assert.equal(flow.acknowledgeStart(n.command,{ok:true,code:VIDEO_STARTED}).ok,true);
  await waitFor(()=>flow.status().state==='NEEDS_REVIEW');await flow.waitForIdle();
  assert.equal(preparedAt,150025);assert.equal(draftTime,150025);
  assert.equal(flow.status().code,'POE_VIDEO_COST_BOUND_UNVERIFIED');
  assert.equal(f.draftSets,1);assert.equal(f.submitClicks,0);assert.equal(n.timers.size,0);
});
