import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import {NativePipeObserver} from './native_pipe_observer.mjs';

function fixture(options) {
  const child=new EventEmitter();
  for(const key of ['stdin','stdout','stderr'])child[key]=new EventEmitter();
  return {child,observer:new NativePipeObserver(child,options)};
}

test('exit is not used as the evidence completion signal; later output survives until close',async()=>{
  const {child,observer}=fixture();let closed=false;
  observer.closed.then(()=>closed=true);
  child.emit('exit',2,null);await Promise.resolve();assert.equal(closed,false);
  child.stdout.emit('data',Buffer.from('last framed reply'));
  child.stderr.emit('data',Buffer.from('late diagnostic'));
  child.stdout.emit('end');child.stderr.emit('end');child.stdin.emit('finish');
  child.emit('close',2,null);await observer.closed;
  const value=observer.snapshot();
  assert.equal(value.stdout_bytes,17);assert.equal(value.stderr_tail,'late diagnostic');
  assert.equal(value.events.at(-1).event,'process_close');assert.ok(Object.values(value.ends).every(Boolean));
  assert.deepEqual(value.close,{code:2,signal:null});
});

test('uncorrelated v1 parser error retains its code and remains visibly orphaned',()=>{
  const {observer}=fixture();
  observer.reply(null,{v:1,ok:false,code:'TRUNCATED_NATIVE_FRAME'});
  assert.deepEqual({...observer.snapshot().events[0],ms:0},{index:1,ms:0,event:'reply',action:null,
    request_seq:null,version:1,seq:null,ok:false,code:'TRUNCATED_NATIVE_FRAME',orphan:true});
});

test('request and response records omit payloads and correlate sequence metadata',()=>{
  const {observer}=fixture();
  const request={v:4,seq:3,action:'submit_intent',nonce:'excluded',question:'excluded',lease:'excluded'};
  observer.request(request,123);observer.reply(request,{v:4,seq:3,ok:false,code:'SYNTHETIC',job:{question:'excluded'}});
  const snapshot=observer.snapshot();assert.ok(!JSON.stringify(snapshot).includes('excluded'));
  assert.equal(snapshot.events[1].request_seq,3);assert.equal(snapshot.events[1].orphan,false);
});

test('bounded evidence reports discarded events and stderr bytes instead of silently truncating',()=>{
  const {child,observer}=fixture({eventLimit:3,stderrLimit:4});
  observer.note('injection_disconnect_after_click',{clicks:1});
  child.stderr.emit('data',Buffer.from('abcdef'));
  for(let i=0;i<4;i++)observer.note('observed');
  const value=observer.snapshot();assert.equal(value.events.length,3);assert.equal(value.dropped_events,3);
  assert.equal(value.stderr_bytes,6);assert.equal(value.stderr_tail,'cdef');
});

test('pipe and spawn errors remain failures with source and code',async()=>{
  const {child,observer}=fixture();
  child.stdin.emit('error',Object.assign(new Error('excluded'),{code:'EPIPE'}));
  child.emit('error',Object.assign(new Error('excluded'),{code:'ENOENT'}));
  child.emit('close',-4058,null);await observer.closed;
  assert.deepEqual(observer.snapshot().errors,[{source:'stdin',code:'EPIPE'},{source:'process',code:'ENOENT'}]);
  assert.equal(observer.snapshot().exit,null);
});

test('snapshots are immutable observations, not views into future events',()=>{
  const {observer}=fixture();observer.note('before');const before=observer.snapshot();
  observer.note('after');assert.equal(before.events.length,1);assert.equal(observer.snapshot().events.length,2);
});
