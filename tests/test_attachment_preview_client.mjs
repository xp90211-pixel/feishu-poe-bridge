import test from 'node:test';
import assert from 'node:assert/strict';
import {fixture,encode,until} from './attachment_preview_fixture.mjs';

const code=s=>({code:`ATTACHMENT_CLIENT_${s}`});
function clean(f) {
  assert.equal(f.port.disconnects,1);assert.equal(f.port.onMessage.listeners.size,0);
  assert.equal(f.port.onDisconnect.listeners.size,0);assert.equal(f.time.timers.size,0);
  assert.equal(f.client.status().buffered_bytes,0);assert.equal(f.client.status().poe_send_enabled,false);
}
async function rejects(f,expected) {
  await assert.rejects(f.client.start(f.job),expected&&code(expected));clean(f);
}
const phase=(q,stage)=>q.action===stage||(stage==='chunk'&&q.action==='frame'&&q.frame_seq===1)||
  (stage==='end'&&q.action==='frame'&&q.frame_seq===2);

test('one bound port reassembles original Unicode bytes and transfers the entire batch once',async()=>{
  const f=await fixture([encode('\ufeff'+'界🙂\r\n'.repeat(4000)),encode('第二个文件。')]);
  assert.equal((await f.client.start(f.job)).state,'READY');
  const files=f.client.takeFiles();assert.deepEqual(files.map(v=>v.bytes),f.contents);
  assert.deepEqual(f.port.requests.map(v=>v.seq),f.port.requests.map((_,i)=>i+1));
  assert.equal(new Set(f.port.requests.map(v=>v.nonce)).size,f.port.requests.length);
  assert.equal(f.port.requests.filter(v=>v.action==='start').length,1);
  for(const request of f.port.requests.slice(1)) {
    assert.equal(request.session,'f'.repeat(32));assert.equal(request.run_id,'a'.repeat(32));
    assert.ok(['start','frame','status'].includes(request.action));
    if(request.action==='frame'){assert.equal(request.task_id,f.job.task_id);assert.equal(request.document_id,f.job.document_id);}
  }
  f.client.cancel();clean(f);assert.deepEqual(files.map(v=>v.bytes),f.contents);
  assert.throws(()=>f.client.takeFiles());
});
test('maximum three-file 128 KiB batch remains within Native frame and request limits',async()=>{
  const f=await fixture([encode('a'.repeat(65536)),encode('b'.repeat(65535)),encode('c')]);
  await f.client.start(f.job);assert.deepEqual(f.client.takeFiles().map(v=>v.bytes),f.contents);
  assert.ok(f.port.requests.length<64);f.client.cancel();clean(f);
});
test('invalid jobs, paths, foreign targets and extra fields never reach the supplied port',async()=>{
  for(const patch of [{task_id:'bad'},{tab_id:0},{tab_id:'12'},{document_id:'a/b'},
    {target_url:'https://poe.com/OtherBot'},{target_url:'https://poe.com/GPT-5.4-Nano?q=1'},
    {history_sha256:'x'},{path:'private.txt'}]) {
    const f=await fixture();Object.assign(f.job,patch);await rejects(f,'JOB_INVALID');assert.equal(f.port.requests.length,0);
  }
});
test('unavailable or mismatched trusted context stops before hello and sanitizes callback errors',async()=>{
  const f=await fixture();f.context.document_id='changed';await rejects(f,'DOCUMENT_CHANGED');
  const g=await fixture(undefined,{readContext:()=>{throw Object.assign(new Error('private'),{code:'ATTACHMENT_CLIENT_PRIVATE'});}});
  await rejects(g,'CONTEXT_UNAVAILABLE');assert.equal(g.port.requests.length,0);
});
test('hello requires the exact version, nonce, sequence, mode, capability and disabled send flag',async()=>{
  for(const patch of [{v:4},{v:true},{seq:2},{nonce:'wrong'},{ok:'true'},{mode:'browser_text'},
    {poe_send_enabled:true},{session:'invalid'},{run_id:'invalid'},{capabilities:[]},{extra:true}]) {
    const f=await fixture();f.port.hook=(q,r)=>{if(q.action==='hello')Object.assign(r,patch);};
    await rejects(f);assert.equal(f.port.requests.length,1);
  }
});
test('non-JSON, deeply nested, oversized, getter and surrogate responses are rejected without executing getters',async()=>{
  let accessed=0;
  const getter={};Object.defineProperty(getter,'value',{enumerable:true,get:()=>{accessed++;return 'private';}});
  const cycle={};cycle.self=cycle;
  for(const value of [null,[],{a:NaN},{a:1n},{a:'\ud800'},{a:'x'.repeat(32769)},
    {a:'界'.repeat(12000)},getter,cycle,{a:()=>{}},new Date()]) {
    const f=await fixture();f.port.hook=()=>{f.port.onMessage.emit(value);return false;};await rejects(f);
  }
  assert.equal(accessed,0);
});
test('host diagnostic payloads fail closed without displaying remote details',async()=>{
  const f=await fixture();f.port.hook=(_q,r)=>{f.port.onMessage.emit({...r,ok:false,code:'PRIVATE_TEXT',details:'not surfaced'});return false;};
  await rejects(f,'HOST_REJECTED');assert.equal(f.client.status().code,'ATTACHMENT_CLIENT_HOST_REJECTED');
});
test('invalid or reused client nonces stop before posting and callback diagnostics are not trusted',async()=>{
  const invalid=await fixture(undefined,{nonce:()=> 'invalid'});await rejects(invalid,'NONCE_INVALID');
  assert.equal(invalid.port.requests.length,0);
  const duplicate=await fixture(undefined,{nonce:()=> '11111111-1111-1111-1111-111111111111'});
  await rejects(duplicate,'NONCE_INVALID');assert.equal(duplicate.port.requests.length,1);
  const callback=await fixture(undefined,{nonce:()=>{throw Object.assign(new Error('private'),{code:'ATTACHMENT_CLIENT_PRIVATE'});}});
  await rejects(callback,'FAILED');assert.equal(callback.port.requests.length,0);
});
test('expired, oversized and malformed offers cannot start byte requests',async()=>{
  for(const patch of [{deadline_ms:1000},{deadline_ms:31001},{deadline_ms:1001.5},{manifest_sha256:'x'},
    {transfer_id:'x'},{context_id:'x'},{format:'other'},{file_key:'private'}]) {
    const f=await fixture();Object.assign(f.offer,patch);await rejects(f,'OFFER_INVALID');
    assert.deepEqual(f.port.requests.map(q=>q.action),['hello','start']);
  }
});
test('foreign, corrupted, repeated or incomplete inner frames discard all bytes',async()=>{
  for(const change of [frames=>frames[1].context_id='1'.repeat(64),frames=>frames[1].transfer_id='1'.repeat(32),
    frames=>frames[1].seq=0,frames=>frames[1].data='YmFk',frames=>frames[2].manifest_sha256='0'.repeat(64),
    frames=>frames.splice(1,1),frames=>frames[1].path='private']) {
    const f=await fixture();change(f.frames);await rejects(f,'TRANSFER_FAILED');assert.throws(()=>f.client.takeFiles());
  }
});
test('a repeated outer response, including after readiness, cannot expose a batch',async()=>{
  const f=await fixture();f.port.hook=(_q,r)=>{f.port.onMessage.emit(r);f.port.onMessage.emit(r);return false;};
  await rejects(f,'RESPONSE_MISMATCH');assert.equal(f.port.requests.length,1);
  const g=await fixture();await g.client.start(g.job);
  g.port.onMessage.emit({v:5,ok:true,mode:'attachment_repository_preview',poe_send_enabled:false,seq:1,nonce:'stale'});
  clean(g);assert.throws(()=>g.client.takeFiles());
});
test('a post failure rejects pending work, disconnects and never retries',async()=>{
  const f=await fixture();f.port.hook=()=>{throw new Error('private transport details');};await rejects(f,'POST_FAILED');
  f.time.advance(60000);assert.equal(f.port.requests.length,1);clean(f);
});
test('lost hello, offer, chunk, end or final status times out without resending',async()=>{
  for(const stage of ['hello','start','chunk','end','status']) {
    const f=await fixture();f.port.hook=q=>!phase(q,stage);
    const result=assert.rejects(f.client.start(f.job),code('REQUEST_TIMEOUT'));
    await until(()=>f.port.requests.some(q=>phase(q,stage)));const count=f.port.requests.length;
    f.time.advance(5000);await result;clean(f);f.time.advance(60000);assert.equal(f.port.requests.length,count);
  }
});
test('disconnect during every transfer phase or after end invalidates the whole batch',async()=>{
  for(const stage of ['hello','start','chunk','end','status']) {
    const f=await fixture();f.port.hook=q=>{if(phase(q,stage)){f.port.onDisconnect.emit();return false;}};
    await rejects(f,'DISCONNECTED');
  }
  const f=await fixture();await f.client.start(f.job);f.port.onDisconnect.emit();clean(f);
  assert.throws(()=>f.client.takeFiles(),code('DISCONNECTED'));
});
test('cancellation during pending requests removes all listeners and timers exactly once',async()=>{
  for(const stage of ['hello','start','chunk','end','status']) {
    const f=await fixture();f.port.hook=q=>!phase(q,stage);
    const result=assert.rejects(f.client.start(f.job),code('CANCELLED'));
    await until(()=>f.port.requests.some(q=>phase(q,stage)));f.client.cancel();f.client.cancel();await result;clean(f);
  }
});
test('cancelling while WebCrypto is in progress cannot resurrect a receiver or send the next request',async()=>{
  const f=await fixture();const original=crypto.subtle.digest;let release,entered=false;
  crypto.subtle.digest=async function(...args){entered=true;await new Promise(resolve=>{release=resolve;});return original.apply(this,args);};
  try {
    const result=assert.rejects(f.client.start(f.job),code('CANCELLED'));
    await until(()=>entered);const count=f.port.requests.length;f.client.cancel();release();await result;
    assert.equal(f.port.requests.length,count);clean(f);
  } finally{crypto.subtle.digest=original;}
});
test('tab, document, URL or history changes during a request prevent the next frame',async()=>{
  for(const patch of [{tab_id:13},{document_id:'other'},{target_url:'https://poe.com/chat/12345678'},
    {history_sha256:'0'.repeat(64)}]) {
    const f=await fixture();f.port.hook=q=>{if(q.action==='frame')Object.assign(f.context,patch);};
    await rejects(f,'DOCUMENT_CHANGED');assert.equal(f.port.requests.filter(q=>q.action==='frame').length,1);
  }
});
test('idle document changes clear completed but untaken bytes without waiting for another request',async()=>{
  const f=await fixture();await f.client.start(f.job);assert.ok(f.client.status().buffered_bytes>0);
  f.context.document_id='changed';f.time.advance(250);clean(f);
  assert.equal(f.client.status().code,'ATTACHMENT_CLIENT_DOCUMENT_CHANGED');
});
test('wall deadline, monotonic deadline and clock rollback are checked even when timers did not run',async()=>{
  for(const advance of [t=>t.advance(30000,{fire:false}),t=>t.advance(30000,{wall:false,fire:false}),t=>t.wall--,t=>t.mono--]) {
    const f=await fixture();await f.client.start(f.job);advance(f.time);
    assert.throws(()=>f.client.takeFiles());clean(f);
  }
});
test('mutating caller job or delivered response objects cannot alter the frozen request',async()=>{
  const f=await fixture();f.port.hook=(q,r)=>{
    if(q.action==='hello') {
      f.port.onMessage.emit(r);r.session='0'.repeat(32);f.job.task_id='0'.repeat(32);return false;
    }
  };
  await f.client.start(f.job);assert.equal(f.port.requests[1].task_id,'c'.repeat(32));
  assert.equal(f.port.requests[1].session,'f'.repeat(32));f.client.cancel();clean(f);
});
test('duplicate start never opens a second task and taking bytes twice never produces another copy',async()=>{
  const f=await fixture();f.port.hook=()=>false;
  const pending=assert.rejects(f.client.start(f.job),code('ALREADY_STARTED'));
  await assert.rejects(f.client.start(f.job),code('ALREADY_STARTED'));await pending;clean(f);assert.equal(f.port.requests.length,1);
  const g=await fixture();await g.client.start(g.job);const files=g.client.takeFiles();
  assert.throws(()=>g.client.takeFiles(),code('BATCH_NOT_READY'));clean(g);assert.deepEqual(files.map(v=>v.bytes),g.contents);
});
test('end bytes are not ready until the same Host confirms its active zero-buffer state',async()=>{
  for(const patch of [{state:'CLOSED'},{active:false},{buffered_bytes:1},{code:'PRIVATE_TEXT'},{recovered_tasks:-1},{extra:1}]) {
    const f=await fixture();f.port.hook=(q,r)=>{if(q.action==='status')Object.assign(r.status,patch);};
    await rejects(f,'HOST_NOT_READY');assert.throws(()=>f.client.takeFiles());
  }
});
