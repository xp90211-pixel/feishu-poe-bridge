import assert from 'node:assert/strict';
import test from 'node:test';
import {BrowserMockClient, validJob, mockResult} from '../extension/browser-mock.mjs';

const NOW = 1780000000000;
const job = () => ({mode:'browser_mock', task_id:'a'.repeat(32), lease:'b'.repeat(32), deadline_ms:NOW+60000,
  question:'合成测试😊', bot_id:'mock-b', bot_label:'模拟机器人 B', session_tag:'1234abcd', config_version:4});
const envelope = (request, fields) => ({v:2, ok:true, nonce:request.nonce, seq:request.seq, mode:'browser_mock', poe_send_enabled:false, ...fields});
const hello = request => envelope(request, {session:'c'.repeat(32), run_id:'d'.repeat(32)});

function port(handler) {
  const messages = [], disconnects = [], sent = [];
  return {sent, disconnected:0,
    onMessage:{addListener:fn=>messages.push(fn)}, onDisconnect:{addListener:fn=>disconnects.push(fn)},
    emit(reply) { for (const fn of messages) fn(reply); },
    postMessage(request) { sent.push(structuredClone(request)); handler(request, reply=>this.emit(reply)); },
    disconnect() { this.disconnected++; for (const fn of disconnects) fn(); }
  };
}

function fixture(handler, ports) {
  const timers = new Map();
  let timerId=0, nonceId=0, connections=0;
  const native = port(handler);
  const client = new BrowserMockClient({
    connect:()=>{ connections++; return ports ? ports[connections-1] : native; },
    nonce:()=>`00000000-0000-0000-0000-${String(++nonceId).padStart(12,'0')}`,
    clock:()=>NOW, schedule:(fn,ms)=>{ const id=++timerId; timers.set(id,{fn,ms}); return id; },
    cancel:id=>timers.delete(id)
  });
  return {client,native,timers,connections:()=>connections,
    fireTimeout() { const entry=[...timers.values()].find(t=>t.ms===10000); assert.ok(entry); entry.fn(); }
  };
}

test('job accepts only bounded MOCK data and no executable actions or reply routes', () => {
  assert.equal(validJob(job(),NOW),true);
  for (const change of [{mode:'poe'},{bot_id:'real-bot'},{lease:'wrong'},{deadline_ms:NOW},{deadline_ms:NOW+66000},
    {question:'x'.repeat(8001)},{bot_label:'x'.repeat(121)},{config_version:0},{reply_chat_id:'another-chat'},
    {url:'https://poe.com'},{action:'submit'}]) {
    assert.equal(validJob({...job(),...change},NOW),false);
  }
});

test('MOCK rendering preserves code points without running prompt content', () => {
  const question='😊'.repeat(501)+'<script>fetch("https://example.invalid")</script>';
  const result=mockResult({...job(),question});
  assert.ok(result.endsWith('😊'.repeat(500)));
  assert.ok(result.startsWith('[MOCK / 非 Poe 回答]'));
  assert.ok(result.includes('Chrome 扩展'));
});

test('one Native port performs hello, claim and completion without exposing task data in status', async () => {
  const f=fixture((request,emit)=>{
    if(request.action==='hello')emit(hello(request));
    if(request.action==='claim')emit(envelope(request,{job:job()}));
    if(request.action==='complete')emit(envelope(request,{completed:true}));
  });
  assert.equal((await f.client.start()).state,'ready');
  f.timers.clear();
  await f.client.step();
  assert.deepEqual(f.native.sent.map(m=>m.action),['hello','claim','complete']);
  const completion=f.native.sent[2];
  assert.equal(completion.result,mockResult(job()));
  assert.equal(completion.lease,job().lease);
  assert.equal(f.client.status().completed,1);
  for(const value of [job().question,job().task_id,job().lease,'chat-alice']) assert.ok(!JSON.stringify(f.client.status()).includes(value));
  f.client.stop();
});

test('wrong nonce, protocol, executor mode or send flag closes the port without automatic reconnect', async () => {
  for(const change of [{nonce:'old'},{seq:99},{v:1},{mode:'live'},{poe_send_enabled:true},{ok:'true'}]) {
    const f=fixture((request,emit)=>emit({...hello(request),...change}));
    const status=await f.client.start();
    assert.equal(status.state,'failed');
    assert.equal(status.code,'INVALID_HOST_RESPONSE');
    assert.equal(f.connections(),1);
    assert.equal(f.native.disconnected,1);
    assert.equal(f.timers.size,0);
  }
});

test('an expired or non-MOCK job is never completed', async () => {
  for(const change of [{mode:'live'},{deadline_ms:NOW-1},{reply_chat_id:'external'}]) {
    const f=fixture((request,emit)=>request.action==='hello' ? emit(hello(request)) : emit(envelope(request,{job:{...job(),...change}})));
    await f.client.start(); f.timers.clear(); await f.client.step();
    assert.equal(f.client.status().code,'INVALID_MOCK_JOB');
    assert.equal(f.native.sent.filter(m=>m.action==='complete').length,0);
  }
});

test('a missing host response times out and clears the pending request', async () => {
  const f=fixture(()=>{});
  const started=f.client.start();
  f.fireTimeout();
  assert.equal((await started).code,'HOST_REQUEST_TIMED_OUT');
  assert.equal(f.client.pending,null);
  assert.equal(f.connections(),1);
  assert.equal(f.timers.size,0);
});

test('lost completion acknowledgement stops without reclaiming or resubmitting', async () => {
  const f=fixture((request,emit)=>{
    if(request.action==='hello')emit(hello(request));
    if(request.action==='claim')emit(envelope(request,{job:job()}));
  });
  await f.client.start(); f.timers.clear();
  const working=f.client.step();
  await Promise.resolve();
  f.fireTimeout();
  await working;
  assert.equal(f.client.status().code,'HOST_REQUEST_TIMED_OUT');
  assert.deepEqual(f.native.sent.map(m=>m.action),['hello','claim','complete']);
  assert.equal(f.client.status().completed,0);
  assert.equal(f.connections(),1);
});

test('old connection cleanup cannot overwrite a newly connected session', async () => {
  const first=port(()=>{});
  const second=port((request,emit)=>emit(hello(request)));
  const f=fixture(()=>{},[first,second]);
  const oldStart=f.client.start();
  f.client.stop();
  const newStart=f.client.start();
  first.emit(hello(first.sent[0]));
  await Promise.all([oldStart,newStart]);
  assert.equal(f.client.status().state,'ready');
  assert.equal(second.disconnected,0);
  f.client.stop();
});

test('manual stop during a claim ignores the late response', async () => {
  const f=fixture((request,emit)=>{ if(request.action==='hello')emit(hello(request)); });
  await f.client.start(); f.timers.clear();
  const working=f.client.step();
  f.client.stop();
  f.native.emit(envelope(f.native.sent[1],{job:job()}));
  await working;
  assert.equal(f.client.status().state,'stopped');
  assert.equal(f.native.sent.filter(m=>m.action==='complete').length,0);
});

test('host errors reveal only fixed diagnostic codes', async () => {
  const f=fixture((request,emit)=>emit({...hello(request),ok:false,code:'private detail https://example.invalid/?secret=x'}));
  const status=await f.client.start();
  assert.equal(status.code,'HOST_REJECTED');
  assert.ok(!JSON.stringify(status).includes('secret'));
});
