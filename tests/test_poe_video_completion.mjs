import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash,randomUUID} from 'node:crypto';
import {fixture,flush} from './video_native_fixture.mjs';
import {VideoPageWorkflow} from '../extension/poe-video-workflow.mjs';
import {VIDEO_STARTED,VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';

const outbox=f=>createHash('sha256').update('poe-video-completed-v1:'+f.target.task_id).digest('hex').slice(0,40);
function completedReply(f,reply){return {...reply,video_completion_verified:true,result:{
  state:'COMPLETED',code:'POE_VIDEO_COMPLETED',outbox_id:outbox(f),page_url:'https://poe.com/chat/SyntheticOmni01',
  video_completion_verified:true,already_committed:false,automatic_retry:false,usage_restored:false}};}
const completedObservation=f=>f.observation('observe',{video_count:1,completion_marker_visible:true});
function completionPeer(f){f.transform=(reply,request)=>request.action==='observe'?completedReply(f,reply):reply;}
function disconnectAfterReply(f,edit=value=>value){
  const post=f.port.postMessage.bind(f.port);
  f.port.postMessage=request=>{
    if(request.action!=='observe')return post(request);
    f.frames.push(structuredClone(request));
    f.port.onMessage.fire(edit(completedReply(f,f.peer(request))));
    f.port.onDisconnect.fire();
  };
}

test('one validated original task receipt completes and releases client resources',async()=>{
  const f=fixture();completionPeer(f);await f.posted();f.advance(5000);
  const value=await f.client.observe(completedObservation(f));
  assert.equal(value.outbox_id,outbox(f));assert.equal(value.page_url,'https://poe.com/chat/SyntheticOmni01');
  assert.equal(f.client.state,'COMPLETED');assert.equal(f.client.status().video_completion_verified,true);
  assert.equal(f.client.busy,false);assert.equal(f.timers.size,0);
  assert.equal(f.port.onMessage.size,0);assert.equal(f.port.onDisconnect.size,0);
  assert.deepEqual(f.frames.map(v=>v.action),['hello','prepare','submit_intent','submitted','observe']);
});

test('complete response immediately followed by disconnect is validated before disposal',async()=>{
  const f=fixture();await f.posted();f.advance(5000);disconnectAfterReply(f);
  assert.equal((await f.client.observe(completedObservation(f))).state,'COMPLETED');
  assert.equal(f.client.status().video_completion_verified,true);assert.equal(f.timers.size,0);
  assert.equal(f.connects,1);assert.equal(f.frames.filter(v=>v.action==='submit_intent').length,1);
});

test('disconnect without a response stays uncertain and never reconnects',async()=>{
  const f=fixture();await f.posted();f.advance(5000);f.drop='observe';
  const pending=f.client.observe(completedObservation(f));f.port.onDisconnect.fire();
  await assert.rejects(pending);assert.equal(f.client.state,'NEEDS_REVIEW');
  assert.equal(f.client.status().video_completion_verified,false);assert.equal(f.timers.size,0);
  await assert.rejects(f.open());assert.equal(f.connects,1);
});

test('malformed terminal response followed by disconnect does not become success',async()=>{
  const f=fixture();await f.posted();f.advance(5000);
  disconnectAfterReply(f,reply=>({...reply,result:{...reply.result,outbox_id:'0'.repeat(40)}}));
  await assert.rejects(f.client.observe(completedObservation(f)));
  assert.equal(f.client.state,'NEEDS_REVIEW');assert.equal(f.client.status().video_completion_verified,false);
  assert.equal(f.timers.size,0);assert.equal(f.port.onMessage.size,0);
});

for(const [name,change] of [
  ['different original chat',reply=>{reply.result.page_url='https://poe.com/chat/OtherOmni01';}],
  ['body or CDN URL',reply=>{reply.result.page_url='https://cdn.example.com/video.mp4';}],
  ['public share URL',reply=>{reply.result.page_url='https://poe.com/s/SyntheticShare01';}],
  ['different task outbox',reply=>{reply.result.outbox_id='f'.repeat(40);}],
  ['missing outbox',reply=>{delete reply.result.outbox_id;}],
  ['extra completion evidence',reply=>{reply.result.profile_verified=true;}],
  ['completion flag mismatch',reply=>{reply.video_completion_verified=false;}],
  ['false result completion',reply=>{reply.result.video_completion_verified=false;}],
  ['self-reported duplicate',reply=>{reply.result.already_committed=true;}],
  ['usage refund',reply=>{reply.result.usage_restored=true;}],
  ['retry permission',reply=>{reply.result.automatic_retry=true;}],
  ['submission permission',reply=>{reply.video_submission_allowed=true;}],
  ['wrong native session',reply=>{reply.native_session='e'.repeat(32);}],
])test('terminal receipt rejects '+name,async()=>{
  const f=fixture();await f.posted();f.advance(5000);
  f.transform=(reply,request)=>{if(request.action!=='observe')return reply;
    const value=completedReply(f,reply);change(value);return value;};
  await assert.rejects(f.client.observe(completedObservation(f)));
  assert.equal(f.client.state,'NEEDS_REVIEW');assert.equal(f.client.status().video_completion_verified,false);
  assert.equal(f.connects,1);assert.equal(f.frames.filter(v=>v.action==='submitted').length,1);
});

for(const changes of [{video_count:0},{completion_marker_visible:false},{blocked:true}])
test('terminal receipt cannot override the actual observation '+JSON.stringify(changes),async()=>{
  const f=fixture();completionPeer(f);await f.posted();f.advance(5000);
  await assert.rejects(f.client.observe({...completedObservation(f),...changes}));
  assert.equal(f.client.status().video_completion_verified,false);assert.equal(f.client.state,'NEEDS_REVIEW');
});

test('completion is only valid for observe, never for posting the original question',async()=>{
  const f=fixture();await f.intent();f.transform=(reply,request)=>request.action==='submitted'?completedReply(f,reply):reply;
  await assert.rejects(f.client.submitted(f.observation('submitted')));
  assert.equal(f.client.state,'NEEDS_REVIEW');assert.equal(f.client.status().video_completion_verified,false);
});

test('stopping or receiving late events cannot overwrite validated completion or resend',async()=>{
  const f=fixture();completionPeer(f);await f.posted();f.advance(5000);await f.client.observe(completedObservation(f));
  const frames=f.frames.length;
  assert.equal((await f.client.stop()).state,'COMPLETED');assert.equal(f.client.close().state,'COMPLETED');
  f.port.onDisconnect.fire();f.port.onMessage.fire({garbage:true});f.advance(100000);
  assert.equal(f.client.state,'COMPLETED');assert.equal(f.client.status().video_completion_verified,true);
  await assert.rejects(f.client.observe(completedObservation(f)));await assert.rejects(f.open());
  assert.equal(f.frames.length,frames);assert.equal(f.timers.size,0);assert.equal(f.connects,1);
});

async function until(f,predicate){for(let n=0;n<60&&!predicate();n++)await flush();assert.ok(predicate(),JSON.stringify(f.flow.status()));}
function workflow(t){
  const f=fixture();f.actions=[];f.identity={instance_id:f.target.browser_instance,boot_id:f.command.boot_id,extension_id:f.target.extension_id};
  const page={};
  for(const method of ['guard','prepare','writeDraft','submit','observe'])page[method]=async(context,signal)=>{
    assert.equal(signal.aborted,false);f.actions.push(method);
    assert.equal(context.target.document_id,f.target.document_id);
    if(method==='guard')return {tab_id:17,document_id:'synthetic-document',url:VIDEO_ENTRY,blocked:false,
      observed_at_ms:f.now,empty_draft:true,attachment_count:0,message_count:0};
    return method==='observe'?completedObservation(f):f.observation({prepare:'prepare',writeDraft:'submit_intent',submit:'submitted'}[method]);
  };
  f.flow=new VideoPageWorkflow({page,identity:()=>f.identity,nativeOptions:{connect:()=>{f.connects++;return f.port;},nonce:randomUUID},
    clock:()=>f.now,monotonic:()=>f.mono,schedule:(fn,ms)=>{f.timers.set(++f.timer,{fn,ms});return f.timer;},cancel:id=>f.timers.delete(id)});
  f.begin=async()=>{assert.deepEqual(await f.flow.startBoundVideo(f.command),{ok:true,code:VIDEO_STARTED});
    assert.equal(f.flow.acknowledgeStart(f.command,{ok:true,code:VIDEO_STARTED}).ok,true);
    await until(f,()=>f.flow.status().state==='OBSERVING');};
  f.tick=async()=>{f.advance(5000);f.fire(5000);await flush();await flush();};
  t.after(async()=>{f.flow.stop();await flush();assert.equal(f.timers.size,0);});
  return f;
}

test('workflow exits observation on one validated receipt and leaves the original page intact',async t=>{
  const f=workflow(t);completionPeer(f);await f.begin();await f.tick();await until(f,()=>!f.flow.busy);
  const status=await f.flow.waitForIdle();assert.equal(status.state,'COMPLETED');assert.equal(status.video_completion_verified,true);
  assert.equal(status.page_operation_pending,false);assert.equal(status.draft_cleanup,'NOT_REQUESTED');
  assert.deepEqual(f.actions,['guard','prepare','writeDraft','submit','observe']);assert.equal(f.timers.size,0);
  assert.equal(f.flow.stop().state,'COMPLETED');assert.equal(f.frames.filter(v=>v.action==='submitted').length,1);
});

test('workflow accepts terminal response then disconnect without a failed cleanup message',async t=>{
  const f=workflow(t);await f.begin();disconnectAfterReply(f);await f.tick();await until(f,()=>!f.flow.busy);
  assert.equal(f.flow.status().state,'COMPLETED');assert.equal(f.flow.status().video_completion_verified,true);
  assert.equal(f.frames.filter(v=>v.action==='stop').length,0);
});

test('workflow changed identity after Host completion preserves local uncertainty without another submit',async t=>{
  const f=workflow(t);await f.begin();
  f.transform=(reply,request)=>{if(request.action!=='observe')return reply;
    f.identity={...f.identity,boot_id:randomUUID()};return completedReply(f,reply);};
  await f.tick();await until(f,()=>!f.flow.busy);
  assert.equal(f.flow.status().state,'NEEDS_REVIEW');assert.equal(f.flow.status().video_completion_verified,false);
  assert.equal(f.frames.filter(v=>v.action==='submitted').length,1);assert.equal(f.actions.filter(v=>v==='submit').length,1);
});
