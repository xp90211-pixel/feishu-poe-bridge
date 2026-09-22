import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {VideoNativeClient} from '../extension/poe-video-native-client.mjs';
import {validateVideoHello} from '../extension/poe-video-wire.mjs';
import {fixture,examples,flush} from './video_native_fixture.mjs';

test('Python frozen request bytes validate across integer, decimal, exponent and signed zero spellings',async()=>{
  for(const example of examples){const f=fixture(example);const value=await validateVideoHello(example,f.command.params,f.now);
    assert.deepEqual(value.request,example.request);}
  assert.notEqual(examples[1].request.request_sha256,examples[2].request.request_sha256);
});

test('changed original bytes, parsed payload or reference cannot reuse a frozen digest',async()=>{
  for(const kind of ['bytes','parsed','task']){
    const f=fixture(),hello=structuredClone(f.hello);
    if(kind==='bytes')hello.request_json+=' ';
    if(kind==='parsed')hello.request.payload.question+=' changed';
    if(kind==='task')f.command.params.target.task_id='a'.repeat(32);
    await assert.rejects(validateVideoHello(hello,f.command.params,f.now));
  }
});

test('constructor performs no connection and an invalid command never opens a port',async()=>{
  const f=fixture();assert.equal(f.connects,0);
  await assert.rejects(f.client.open({...f.command,id:randomUUID()}));assert.equal(f.connects,0);
});

test('a valid one-use hello binds the original Native session without granting submission',async()=>{
  const f=fixture();const hello=await f.open();assert.equal(f.connects,1);assert.equal(f.client.state,'CLAIMED');
  assert.deepEqual(hello,f.hello);assert.equal(f.client.status().video_submission_allowed,false);
  assert.deepEqual(f.frames.map(frame=>frame.action),['hello']);assert.equal(f.frames[0].native_session,null);
  hello.request.payload.question='detached';assert.notEqual(f.client.job.request.payload.question,'detached');
  await f.client.stop();assert.equal(f.client.state,'CLOSED');assert.equal(f.timers.size,0);
  assert.equal(f.port.onMessage.size,0);assert.equal(f.port.onDisconnect.size,0);
});

test('sequential typed messages preserve original ids, one permit and observation bounds',async()=>{
  const f=fixture();await f.posted();f.advance(5000);await f.client.observe(f.observation('observe'));
  assert.deepEqual(f.frames.map(v=>v.action),['hello','prepare','submit_intent','submitted','observe']);
  assert.deepEqual(f.frames.map(v=>v.seq),[1,2,3,4,5]);assert.equal(new Set(f.frames.map(v=>v.nonce)).size,5);
  assert.equal(f.frames[3].payload.permit,'c'.repeat(32));
  for(const frame of f.frames){assert.equal(frame.task_id,f.target.task_id);assert.equal(frame.command_id,f.command.id);
    assert.equal(frame.request_sha256,f.target.request_sha256);assert.equal(frame.browser_instance,f.target.browser_instance);}
  assert.equal(f.client.status().video_completion_verified,false);await f.client.stop();assert.equal(f.client.state,'NEEDS_REVIEW');
});

test('reconnect is rejected after both successful close and a failed first connection',async()=>{
  const f=fixture();await f.open();await f.client.stop();await assert.rejects(f.open(),{code:'POE_VIDEO_NATIVE_RECONNECT_REJECTED'});
  assert.equal(f.connects,1);
  const g=fixture();g.client.connect=()=>{g.connects++;throw new Error('SYNTHETIC DETAIL');};
  await assert.rejects(g.open(),{code:'POE_VIDEO_CLIENT_FAILED'});
  await assert.rejects(g.open(),{code:'POE_VIDEO_NATIVE_RECONNECT_REJECTED'});assert.equal(g.connects,1);
});

test('Native fixed rejection closes once and preserves its first diagnostic',async()=>{
  const f=fixture();f.transform=()=>({v:14,mode:'poe_owner_video',ok:false,code:'POE_VIDEO_COST_BOUND_UNAVAILABLE',
    video_submission_allowed:false,file_selection_enabled:false,automatic_retry:false});
  await assert.rejects(f.open(),{code:'POE_VIDEO_COST_BOUND_UNAVAILABLE'});
  f.client.close('LATER_ERROR');assert.equal(f.client.code,'POE_VIDEO_COST_BOUND_UNAVAILABLE');assert.equal(f.disconnects,1);
});

test('cross-protocol, wrong nonce, wrong session and enlarged envelopes cannot reach the caller',async()=>{
  for(const patch of [{v:1},{nonce:randomUUID()},{seq:true},{native_session:'wrong'},{file_selection_enabled:true},
    {automatic_retry:true},{video_completion_verified:true},{extra:'x'.repeat(40000)}]){
    const f=fixture();f.transform=reply=>({...reply,...patch});
    await assert.rejects(f.open());assert.equal(f.client.port,null);assert.equal(f.frames.length,1);
  }
  const f=fixture();await f.open();f.transform=reply=>({...reply,native_session:'e'.repeat(32)});
  await assert.rejects(f.client.prepare(f.observation('prepare')),{code:'POE_VIDEO_NATIVE_RESPONSE_INVALID'});
});

test('duplicate and unsolicited responses stop the original port rather than issuing another hello',async()=>{
  const f=fixture();const original=f.port.postMessage;
  f.port.postMessage=request=>{original(request);queueMicrotask(()=>f.port.onMessage.fire(f.peer(request)));};
  await assert.rejects(f.open(),{code:'POE_VIDEO_NATIVE_UNEXPECTED_RESPONSE'});assert.equal(f.connects,1);
  const g=fixture();await g.open();g.port.onMessage.fire(g.peer(g.frames[0]));assert.equal(g.client.code,'POE_VIDEO_NATIVE_UNEXPECTED_RESPONSE');
});

test('lost hello response closes locally without claiming remote cancellation or retrying',async()=>{
  const f=fixture();f.drop='hello';const promise=f.open();await flush();f.fire(10000);
  await assert.rejects(promise,{code:'POE_VIDEO_NATIVE_RESPONSE_TIMEOUT'});assert.equal(f.client.state,'FAILED');
  assert.equal(f.frames.length,1);assert.equal(f.timers.size,0);
});

test('lost submit-intent response preserves uncertainty even when no permit was received',async()=>{
  const f=fixture();await f.prepared();f.drop='submit_intent';
  const promise=f.client.submitIntent(f.observation('submit_intent'));await flush();f.fire(10000);
  await assert.rejects(promise,{code:'POE_VIDEO_NATIVE_RESPONSE_TIMEOUT'});
  assert.equal(f.client.state,'NEEDS_REVIEW');assert.equal(f.client.status().submission_intent_attempted,true);
  assert.equal(f.frames.filter(v=>v.action==='submit_intent').length,1);assert.equal(f.timers.size,0);
});

test('lost submitted receipt does not resend the original permit or posted question',async()=>{
  const f=fixture();await f.intent();f.drop='submitted';const promise=f.client.submitted(f.observation('submitted'));
  await flush();f.port.onDisconnect.fire();await assert.rejects(promise,{code:'POE_VIDEO_NATIVE_DISCONNECTED'});
  await assert.rejects(f.client.submitted(f.observation('submitted')));
  assert.equal(f.frames.filter(v=>v.action==='submitted').length,1);assert.equal(f.client.state,'NEEDS_REVIEW');
});

test('document, question, attachments or non-browser location changes stop before posting a frame',async()=>{
  for(const patch of [{document_id:'different'},{attachment_count:1},{generation:{...examples[0].generation,resolution:'1080p'}},{script:'SYNTHETIC'}]){
    const f=fixture();await f.open();await assert.rejects(f.client.prepare(f.observation('prepare',patch)));
    assert.equal(f.frames.length,1);
  }
  const f=fixture();await f.intent();await assert.rejects(f.client.submitted(f.observation('submitted',{location_source:'message_body'})));
  assert.equal(f.frames.length,3);assert.equal(f.client.state,'NEEDS_REVIEW');
});

test('second permit request and repeated posted receipt are not transmitted',async()=>{
  const f=fixture();await f.intent();await assert.rejects(f.client.submitIntent(f.observation('submit_intent')),{code:'POE_VIDEO_CLIENT_PHASE_INVALID'});
  assert.equal(f.frames.filter(v=>v.action==='submit_intent').length,1);
  const g=fixture();await g.posted();await assert.rejects(g.client.submitted(g.observation('submitted')));
  assert.equal(g.frames.filter(v=>v.action==='submitted').length,1);
});

test('concurrent requests stop before a second in-flight frame can be sent',async()=>{
  const f=fixture();await f.open();f.drop='prepare';const first=f.client.prepare(f.observation('prepare'));
  const second=f.client.prepare(f.observation('prepare'));
  const results=await Promise.allSettled([first,second]);assert.ok(results.every(v=>v.status==='rejected'));
  assert.equal(f.frames.filter(v=>v.action==='prepare').length,1);assert.equal(f.client.state,'FAILED');
});

test('observations require the original posted question and at least five seconds',async()=>{
  const f=fixture();await f.posted();await assert.rejects(f.client.observe(f.observation('observe')),{code:'POE_VIDEO_OBSERVATION_TOO_SOON'});
  assert.equal(f.frames.length,4);
  const g=fixture();await g.posted();g.advance(5000);
  await assert.rejects(g.client.observe(g.observation('observe',{poe_user_message_id:'message-22'})),{code:'POE_VIDEO_QUESTION_CHANGED'});
  assert.equal(g.frames.length,4);
});

test('unverified video completion is retained as review and never exposed as success',async()=>{
  const f=fixture();await f.posted();f.advance(5000);
  f.transform=reply=>({...reply,ok:false,video_submission_allowed:false,result:{state:'NEEDS_REVIEW',
    code:'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED',automatic_retry:false,video_completion_verified:false,
    server_cancellation_verified:false,usage_restored:false}});
  const result=await f.client.observe(f.observation('observe',{video_count:1,completion_marker_visible:true}));
  assert.equal(result.state,'NEEDS_REVIEW');assert.equal(f.client.state,'NEEDS_REVIEW');assert.equal(f.client.port,null);
  assert.equal(f.client.status().video_completion_verified,false);
});

test('a later forged deadline cannot extend the original lease or release another permit',async()=>{
  const f=fixture();await f.prepared();f.transform=reply=>({...reply,result:{...reply.result,deadline_ms:200001}});
  await assert.rejects(f.client.submitIntent(f.observation('submit_intent')));assert.equal(f.client.state,'NEEDS_REVIEW');
});

test('wall-clock regression or the independent monotonic deadline stops further Native traffic',async()=>{
  for(const kind of ['wall','monotonic']){
    const f=fixture();await f.open();if(kind==='wall')f.now--;else f.mono=50100;
    await assert.rejects(f.client.prepare(f.observation('prepare')),
      {code:kind==='wall'?'POE_VIDEO_CLIENT_CLOCK_REGRESSED':'POE_VIDEO_CLIENT_EXPIRED'});
    assert.equal(f.frames.length,1);
  }
});

test('idle timeout and explicit stop during startup clear timers and do not reconnect',async()=>{
  const f=fixture();await f.open();f.fire(20000);assert.equal(f.client.state,'FAILED');assert.equal(f.timers.size,0);
  const g=fixture();g.drop='hello';const pending=g.open();await flush();await g.client.stop();
  await assert.rejects(pending,{code:'POE_VIDEO_CLIENT_STOPPED_BEFORE_READY'});assert.equal(g.connects,1);
});

test('unconfirmed Native cleanup cannot become a confirmed closed task',async()=>{
  const f=fixture();await f.open();f.transform=reply=>({...reply,result:{...reply.result,task_state:'RUNNING',cleanup:'REVIEW_WRITE_FAILED'}});
  const result=await f.client.stop();assert.equal(result.cleanup,'REVIEW_WRITE_FAILED');assert.equal(f.client.state,'NEEDS_REVIEW');
});

test('invalid port objects and invalid timing configuration fail with fixed codes',async()=>{
  assert.throws(()=>new VideoNativeClient({connect:()=>{},requestTimeout:0}),{code:'POE_VIDEO_CLIENT_CONFIGURATION_INVALID'});
  const f=fixture();f.client.connect=()=>({});await assert.rejects(f.open(),{code:'POE_VIDEO_NATIVE_PORT_INVALID'});
});
