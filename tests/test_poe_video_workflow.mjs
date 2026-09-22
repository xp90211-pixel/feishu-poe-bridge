import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {VideoPageWorkflow} from '../extension/poe-video-workflow.mjs';
import {VIDEO_STARTED,VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';
import {fixture,flush} from './video_native_fixture.mjs';

const accepted={ok:true,code:VIDEO_STARTED};
async function until(f,predicate){
  for(let n=0;n<30&&!predicate();n++)await flush();
  assert.ok(predicate(),JSON.stringify(f.flow.status()));
}
function setup(t){
  const f=fixture();f.actions=[];f.contexts=[];f.otherBusy=false;
  f.identity={instance_id:f.target.browser_instance,boot_id:f.command.boot_id,extension_id:f.target.extension_id};
  f.page={};
  for(const method of ['guard','prepare','writeDraft','submit','observe'])f.page[method]=async(context,signal)=>{
    assert.equal(signal.aborted,false);f.actions.push(method);f.contexts.push(structuredClone(context));
    assert.equal(context.target.document_id,'synthetic-document');
    if(method==='guard')return {tab_id:17,document_id:'synthetic-document',url:VIDEO_ENTRY,blocked:false,
      observed_at_ms:f.now,empty_draft:true,attachment_count:0,message_count:0};
    return f.observation({prepare:'prepare',writeDraft:'submit_intent',submit:'submitted',observe:'observe'}[method]);
  };
  f.flow=new VideoPageWorkflow({nativeOptions:{connect:()=>{f.connects++;return f.port;},requestTimeout:1000,nonce:randomUUID},
    page:f.page,identity:()=>f.identity,otherBusy:()=>f.otherBusy,clock:()=>f.now,monotonic:()=>f.mono,
    schedule:(fn,ms)=>{f.timers.set(++f.timer,{fn,ms});return f.timer;},cancel:id=>f.timers.delete(id)});
  f.start=()=>f.flow.startBoundVideo(f.command);
  f.ack=()=>f.flow.acknowledgeStart(f.command,accepted);
  f.begin=async()=>{assert.deepEqual(await f.start(),accepted);assert.equal(f.ack().ok,true);};
  f.observing=async()=>{await f.begin();await until(f,()=>f.flow.status().state==='OBSERVING');};
  f.tick=async()=>{f.advance(5000);f.fire(5000);await flush();await flush();};
  t.after(async()=>{f.flow.stop();await flush();assert.equal(f.timers.size,0);});
  return f;
}

test('workflow constructor and malformed starts never read pages or connect Native',async t=>{
  const f=setup(t);assert.deepEqual(f.actions,[]);assert.equal(f.connects,0);
  assert.equal((await f.flow.startBoundVideo({...f.command,id:randomUUID()})).ok,false);
  assert.deepEqual(f.actions,[]);assert.equal(f.connects,0);
});

test('the exact blank document is checked before Native hello and no mutation precedes control ACK',async t=>{
  const f=setup(t);const post=f.port.postMessage;f.port.postMessage=request=>{
    if(request.action==='hello')assert.deepEqual(f.actions,['guard']);post(request);
  };
  assert.deepEqual(await f.start(),accepted);await flush();
  assert.deepEqual(f.actions,['guard']);assert.deepEqual(f.frames.map(r=>r.action),['hello']);
  assert.equal(f.flow.status().waiting_for_control_ack,true);assert.equal(f.flow.busy,true);
  assert.equal(f.flow.status().video_submission_allowed,false);
});

test('wrong tab, document, URL, draft, history, files and blocked guard stop before Native claim',async t=>{
  for(const patch of [{tab_id:18},{document_id:'different'},{url:'https://poe.com/GPT-5.4-Nano'},
    {empty_draft:false},{message_count:1},{attachment_count:1},{blocked:true},{observed_at_ms:0},{extra:true}]){
    const f=setup(t),guard=f.page.guard;f.page.guard=async(...args)=>({...await guard(...args),...patch});
    assert.equal((await f.start()).code,'POE_VIDEO_PAGE_GUARD_REJECTED');
    assert.equal(f.connects,0);assert.equal(f.flow.busy,false);
  }
});

test('client identity or competing business executor prevents even read-only startup',async t=>{
  for(const change of [f=>{f.identity.boot_id=randomUUID();},f=>{f.otherBusy=true;}]){
    const f=setup(t);change(f);assert.equal((await f.start()).ok,false);
    assert.deepEqual(f.actions,[]);assert.equal(f.connects,0);
  }
});

test('navigation or identity change during a guard cannot open the Native port',async t=>{
  const f=setup(t),guard=f.page.guard;f.page.guard=async(...args)=>{
    const result=await guard(...args);f.identity.instance_id=randomUUID();return result;
  };
  assert.equal((await f.start()).code,'POE_VIDEO_START_CLIENT_CHANGED');assert.equal(f.connects,0);
});

test('an unavailable cost bound from the real Native contract stops before draft or preparation',async t=>{
  const f=setup(t);f.transform=()=>({v:14,mode:'poe_owner_video',ok:false,code:'POE_VIDEO_COST_BOUND_UNAVAILABLE',
    video_submission_allowed:false,file_selection_enabled:false,automatic_retry:false});
  assert.equal((await f.start()).code,'POE_VIDEO_COST_BOUND_UNAVAILABLE');
  assert.deepEqual(f.actions,['guard']);assert.equal(f.flow.status().state,'FAILED');
});

test('missing or lost control ACK closes the original Native client without writing a draft',async t=>{
  const f=setup(t);await f.start();f.fire(8000);await f.flow.waitForIdle();
  assert.equal(f.flow.status().code,'POE_VIDEO_CONTROL_ACK_UNCONFIRMED');
  assert.deepEqual(f.actions,['guard']);assert.equal(f.disconnects,1);
  assert.equal((await f.start()).code,'DEV_COMMAND_ALREADY_CONSUMED');assert.equal(f.connects,1);
  const g=setup(t);await g.start();g.flow.rejectStart(g.command.id);await g.flow.waitForIdle();
  assert.deepEqual(g.actions,['guard']);assert.equal(g.flow.busy,false);
});

test('wrong or repeated ACK does not trigger the page workflow',async t=>{
  const f=setup(t);await f.start();
  for(const [command,result] of [[{...f.command,id:randomUUID()},accepted],[f.command,{ok:false,code:'FAIL'}],
    [f.command,{...accepted,extra:true}]])assert.equal(f.flow.acknowledgeStart(command,result).ok,false);
  assert.deepEqual(f.actions,['guard']);assert.equal(f.ack().ok,true);assert.equal(f.ack().ok,false);
  await until(f,()=>f.flow.status().state==='OBSERVING');assert.equal(f.actions.filter(v=>v==='submit').length,1);
});

test('a valid ACK drives one draft and submit, with Native intent persisted before the page call',async t=>{
  const f=setup(t),submit=f.page.submit;f.page.submit=async(...args)=>{
    assert.deepEqual(f.frames.map(r=>r.action),['hello','prepare','submit_intent']);return submit(...args);
  };
  await f.observing();
  assert.deepEqual(f.actions,['guard','prepare','writeDraft','submit']);
  assert.deepEqual(f.frames.map(r=>r.action),['hello','prepare','submit_intent','submitted']);
  for(const context of f.contexts){assert.deepEqual(context.target,f.target);assert.equal(Object.hasOwn(context,'permit'),false);}
  await f.tick();assert.equal(f.actions.filter(v=>v==='observe').length,1);
  assert.equal(f.frames.at(-1).action,'observe');assert.equal(f.flow.status().video_completion_verified,false);
});

test('Native disconnect while waiting for ACK cannot start a page preparation',async t=>{
  const f=setup(t);await f.start();f.port.onDisconnect.fire();
  assert.equal(f.ack().code,'POE_VIDEO_NATIVE_DISCONNECTED');assert.deepEqual(f.actions,['guard']);
});

test('failed parameter preparation leaves the draft untouched and never asks for an intent',async t=>{
  const f=setup(t);f.page.prepare=async()=>{f.actions.push('prepare');throw Object.assign(new Error('private fixture'),{code:'POE_VIDEO_PARAMETERS_UNVERIFIED'});};
  await f.begin();await f.flow.waitForIdle();
  assert.equal(f.flow.status().code,'POE_VIDEO_PARAMETERS_UNVERIFIED');assert.deepEqual(f.actions,['guard','prepare']);
  assert.deepEqual(f.frames.map(r=>r.action),['hello']);
});

test('wrong draft question or document fails before a submit-intent frame',async t=>{
  for(const patch of [{question:'DIFFERENT SYNTHETIC'},{document_id:'different-document'}]){
    const f=setup(t),write=f.page.writeDraft;f.page.writeDraft=async(...args)=>({...await write(...args),...patch});
    await f.begin();await f.flow.waitForIdle();
    assert.equal(f.frames.some(r=>r.action==='submit_intent'),false);assert.equal(f.actions.includes('submit'),false);
    assert.equal(f.flow.status().draft_cleanup,'NOT_REQUESTED');
  }
});

test('lost permit response preserves review and cannot call page submit',async t=>{
  const f=setup(t);f.drop='submit_intent';await f.begin();
  await until(f,()=>f.frames.some(r=>r.action==='submit_intent'));f.fire(1000);await f.flow.waitForIdle();
  assert.equal(f.flow.status().state,'NEEDS_REVIEW');assert.equal(f.actions.includes('submit'),false);
  assert.equal((await f.start()).code,'DEV_COMMAND_ALREADY_CONSUMED');
});

test('a lost page-submit return remains uncertain, reserves the page until settled, and never clicks again',async t=>{
  const f=setup(t);let settle,signal;
  f.page.submit=async(context,current)=>{f.actions.push('submit');signal=current;return new Promise(resolve=>{settle=resolve;});};
  await f.begin();await until(f,()=>f.actions.includes('submit'));f.fire(10000);
  await until(f,()=>f.flow.status().state==='NEEDS_REVIEW');
  assert.equal(signal.aborted,true);assert.equal(f.flow.busy,true);assert.equal(f.flow.status().page_operation_pending,true);
  assert.equal((await f.flow.startBoundVideo({...f.command})).code,'POE_VIDEO_WORKFLOW_BUSY');
  assert.equal(f.frames.some(r=>r.action==='submitted'),false);
  settle(f.observation('submitted'));await f.flow.waitForIdle();
  assert.equal(f.flow.busy,false);assert.equal(f.actions.filter(v=>v==='submit').length,1);
  assert.equal(f.frames.some(r=>r.action==='submitted'),false);
});

test('lost persisted submitted receipt stops before video observation and does not reuse the permit',async t=>{
  const f=setup(t);f.drop='submitted';await f.begin();
  await until(f,()=>f.frames.some(r=>r.action==='submitted'));f.fire(1000);await f.flow.waitForIdle();
  assert.equal(f.flow.status().state,'NEEDS_REVIEW');assert.equal(f.actions.filter(v=>v==='submit').length,1);
  assert.equal(f.actions.includes('observe'),false);assert.equal(f.frames.filter(r=>r.action==='submitted').length,1);
});

test('video completion without a verified profile remains a review, not a generated result',async t=>{
  const f=setup(t);await f.observing();const peer=f.peer;
  f.peer=request=>request.action==='observe'?{...peer(request),ok:false,result:{state:'NEEDS_REVIEW',
    code:'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED',automatic_retry:false,video_completion_verified:false,
    server_cancellation_verified:false,usage_restored:false}}:peer(request);
  await f.tick();await f.flow.waitForIdle();
  assert.equal(f.flow.status().code,'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED');
  assert.equal(f.flow.status().state,'NEEDS_REVIEW');assert.equal(f.flow.status().video_completion_verified,false);
  assert.equal(f.actions.filter(v=>v==='submit').length,1);
});

test('observation of a different original question cannot produce another Native observation',async t=>{
  const f=setup(t),observe=f.page.observe;f.page.observe=async(...args)=>({...await observe(...args),poe_user_message_id:'message-22'});
  await f.observing();await f.tick();await f.flow.waitForIdle();
  assert.equal(f.flow.status().code,'POE_VIDEO_QUESTION_CHANGED');assert.equal(f.frames.some(r=>r.action==='observe'),false);
});

test('control expiry after acceptance cannot authorize a late ACK',async t=>{
  const f=setup(t);await f.start();f.advance(30000);
  assert.equal(f.ack().code,'POE_VIDEO_WORKFLOW_EXPIRED');assert.deepEqual(f.actions,['guard']);
});

test('the original business lease continues after an on-time ACK but cannot be extended',async t=>{
  const f=setup(t);await f.observing();
  for(let n=0;n<7;n++)await f.tick();
  assert.equal(f.now>f.command.deadline_ms,true);assert.equal(f.flow.status().state,'OBSERVING');
  f.advance(15000);f.fire(5000);await f.flow.waitForIdle();
  assert.equal(f.flow.status().state,'NEEDS_REVIEW');assert.equal(f.actions.filter(v=>v==='submit').length,1);
});

test('wall or monotonic clock regression aborts before another page action',async t=>{
  for(const change of [f=>{f.now--;},f=>{f.mono--;}]){
    const f=setup(t);await f.start();change(f);assert.equal(f.ack().code,'POE_VIDEO_WORKFLOW_CLOCK_REGRESSED');
    assert.deepEqual(f.actions,['guard']);
  }
});

test('stopping during a pending page guard holds the reservation until that original call settles',async t=>{
  const f=setup(t);let settle,signal;
  f.page.guard=async(context,current)=>{signal=current;return new Promise(resolve=>{settle=resolve;});};
  const opening=f.start();await flush();f.flow.stop();assert.equal(signal.aborted,true);assert.equal(f.flow.busy,true);
  assert.equal((await opening).ok,false);assert.equal(f.connects,0);
  settle({});await f.flow.waitForIdle();assert.equal(f.flow.busy,false);assert.equal(f.connects,0);
});

test('stop while awaiting an intent reply clears timers and prevents later page submission',async t=>{
  const f=setup(t);f.drop='submit_intent';await f.begin();await until(f,()=>f.frames.some(r=>r.action==='submit_intent'));
  f.flow.stop();await f.flow.waitForIdle();assert.equal(f.flow.status().state,'NEEDS_REVIEW');
  assert.equal(f.actions.includes('submit'),false);assert.equal(f.timers.size,0);
});

test('a second command cannot interrupt a busy original workflow',async t=>{
  const f=setup(t);await f.start();const other=structuredClone(f.command);other.id=randomUUID();other.params.target.command_id=other.id;
  assert.equal((await f.flow.startBoundVideo(other)).code,'POE_VIDEO_WORKFLOW_BUSY');
  assert.equal(f.flow.rejectStart(other.id).code,'POE_VIDEO_CONTROL_ACK_REJECTED');
  assert.equal(f.flow.status().waiting_for_control_ack,true);assert.equal(f.connects,1);
});
