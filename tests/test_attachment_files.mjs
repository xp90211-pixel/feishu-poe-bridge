import test from 'node:test';
import assert from 'node:assert/strict';
import {AttachmentReceiver,attachmentCanonical,attachmentDigest} from '../extension/attachment-transfer.mjs';
import {PreparedAttachmentFiles} from '../extension/attachment-files.mjs';
import {fixture,encode,until} from './attachment_preview_fixture.mjs';

const code=s=>({code:`ATTACHMENT_FILES_${s}`});
async function direct(contents,options={}) {
  const f=await fixture(contents),receiver=new AttachmentReceiver(f.offer,{clock:()=>f.time.wall,
    schedule:f.time.schedule,unschedule:f.time.unschedule});
  for(const frame of f.frames)await receiver.accept(frame);
  const batch=receiver.takeBatch(),source=batch.files.map(file=>file.bytes);
  const preparation=new PreparedAttachmentFiles({offer:f.offer,check:()=>true,...options});
  return {...f,batch,source,preparation};
}
async function equalFiles(files,contents,names=contents.map((_,i)=>`合成-${i}.txt`)) {
  assert.ok(Object.isFrozen(files));assert.equal(files.length,contents.length);
  for(let i=0;i<files.length;i++) {
    assert.ok(files[i] instanceof File);assert.equal(files[i].name,names[i]);assert.equal(files[i].type,'text/plain');
    assert.equal(files[i].lastModified,0);assert.equal(files[i].size,contents[i].length);
    assert.deepEqual(new Uint8Array(await files[i].arrayBuffer()),contents[i]);
  }
}
function empty(preparation) {
  assert.equal(preparation.status().buffered_bytes,0);assert.equal(preparation.status().prepared_files,0);
  assert.equal(preparation.status().poe_send_enabled,false);
}
function cleanClient(f) {
  assert.equal(f.client.status().buffered_bytes,0);assert.equal(f.client.status().poe_send_enabled,false);
  assert.equal(f.port.disconnects,1);assert.equal(f.port.onMessage.listeners.size,0);
  assert.equal(f.port.onDisconnect.listeners.size,0);assert.equal(f.time.timers.size,0);
}
function delayedFile() {
  let release,entered=false,readback;
  class SlowFile extends File {
    async arrayBuffer() {
      readback=await super.arrayBuffer();entered=true;
      await new Promise(resolve=>{release=resolve;});return readback;
    }
  }
  return {SlowFile,get entered(){return entered;},release:()=>release(),get readback(){return readback;}};
}

test('immutable Files retain BOM Unicode CRLF and LF bytes while source arrays are consumed once',async()=>{
  const f=await direct([encode('\ufeff海星🐋\r\n第二行\n'),encode('边界\r结尾')]);
  assert.equal((await f.preparation.prepare(f.batch)).state,'READY');
  for(const bytes of f.source)assert.ok(bytes.every(value=>value===0));
  const files=f.preparation.takeFiles();await equalFiles(files,f.contents);empty(f.preparation);
  assert.throws(()=>f.preparation.takeFiles());f.preparation.cancel();await equalFiles(files,f.contents);
});

test('maximum three-file 128 KiB batch becomes complete Files without changing any byte',async()=>{
  const f=await direct([encode('a'.repeat(65536)),encode('b'.repeat(65535)),encode('c')]);
  await f.preparation.prepare(f.batch);await equalFiles(f.preparation.takeFiles(),f.contents);empty(f.preparation);
});

test('offer metadata manifest and extra fields cannot substitute a verified batch',async()=>{
  for(const change of [b=>b.offer.context_id='0'.repeat(64),b=>b.offer.transfer_id='0'.repeat(32),
    b=>b.offer.deadline_ms++,b=>b.manifest.files[0].name='different.txt',b=>b.manifest.total_bytes++,
    b=>b.files[0].name='different.txt',b=>b.files[0].mime='text/html',b=>b.files[0].sha256='0'.repeat(64),
    b=>b.files[0].path='private',b=>b.manifest.files[0].id='bad']) {
    const f=await direct();change(f.batch);await assert.rejects(f.preparation.prepare(f.batch));empty(f.preparation);
    assert.throws(()=>f.preparation.takeFiles());
  }
});

test('changed transferred bytes fail a fresh hash before File construction and clear owned buffers',async()=>{
  const f=await direct();f.batch.files[0].bytes[0]^=1;
  await assert.rejects(f.preparation.prepare(f.batch),code('BYTES_CHANGED'));empty(f.preparation);
  assert.ok(f.source[0].every(value=>value===0));
});

test('rejected binding or lifetime after receiver handoff still clears recognized source buffers',async()=>{
  for(const mode of ['binding','lifetime']) {
    const f=await direct(undefined,{check:()=>mode!=='lifetime'});
    if(mode==='binding')f.batch.offer.context_id='0'.repeat(64);
    await assert.rejects(f.preparation.prepare(f.batch));empty(f.preparation);
    assert.ok(f.source.every(bytes=>bytes.every(value=>value===0)));
  }
});

test('caller mutation during async digest cannot change snapshotted bytes or metadata',async()=>{
  const f=await direct();const result=f.preparation.prepare(f.batch);
  f.batch.files[0].bytes.fill(1);f.batch.files[0].name='changed.txt';f.batch.manifest.files[0].name='changed.txt';
  f.batch.offer.context_id='0'.repeat(64);
  await result;await equalFiles(f.preparation.takeFiles(),f.contents);empty(f.preparation);
});

test('verified manifest copies do not expose Files or retain mutable aliases',async()=>{
  const f=await direct();await f.preparation.prepare(f.batch);
  const expected=structuredClone(f.batch.manifest),metadata=f.preparation.manifest();
  assert.deepEqual(metadata,expected);metadata.files[0].name='changed.txt';metadata.total_bytes=1;
  f.batch.manifest.files[0].size=1;assert.deepEqual(f.preparation.manifest(),expected);
  assert.equal(f.preparation.status().prepared_files,1);f.preparation.cancel();
  assert.throws(()=>f.preparation.manifest());empty(f.preparation);
});

test('manifest readback rechecks original context before returning verified metadata',async()=>{
  let active=true;const f=await direct(undefined,{check:()=>active});await f.preparation.prepare(f.batch);
  active=false;assert.throws(()=>f.preparation.manifest(),code('CONTEXT_CHANGED'));empty(f.preparation);
});

test('getters and malformed byte views are rejected without invoking metadata getters',async()=>{
  let accessed=0;
  const f=await direct();Object.defineProperty(f.batch.files[0],'name',{enumerable:true,get:()=>{accessed++;return 'secret';}});
  await assert.rejects(f.preparation.prepare(f.batch),code('RECORD_INVALID'));assert.equal(accessed,0);empty(f.preparation);
  for(const bytes of [new Uint8Array(new SharedArrayBuffer(8)),new Uint8Array(9).subarray(1),Buffer.from('test'),null]) {
    const g=await direct();g.batch.files[0].bytes=bytes;
    await assert.rejects(g.preparation.prepare(g.batch));empty(g.preparation);
  }
});

test('byte-array property overrides are never executed during copy size checks or clearing',async()=>{
  const f=await direct(),bytes=f.source[0],buffer=bytes.buffer;let accessed=0;
  Object.defineProperty(bytes,'buffer',{get(){accessed++;return buffer;}});
  Object.defineProperty(bytes,'byteLength',{get(){accessed++;return buffer.byteLength;}});
  Object.defineProperty(bytes,'fill',{value(){accessed++;return this;}});
  await f.preparation.prepare(f.batch);assert.equal(accessed,0);
  await equalFiles(f.preparation.takeFiles(),f.contents);
  assert.ok(new Uint8Array(buffer).every(value=>value===0));empty(f.preparation);
});

test('hash-correct unsupported contents and names remain refused at the File boundary',async()=>{
  for(const bytes of [new Uint8Array([255]),encode('\0hidden'),encode(' \r\n')]) {
    const f=await direct();f.batch.files[0].bytes=bytes;f.batch.files[0].sha256=await attachmentDigest(bytes);
    Object.assign(f.batch.manifest.files[0],{size:bytes.length,sha256:f.batch.files[0].sha256});
    f.batch.manifest.total_bytes=bytes.length;
    const digest=await attachmentDigest(encode(attachmentCanonical(f.batch.manifest)));
    f.batch.offer.manifest_sha256=digest;
    const preparation=new PreparedAttachmentFiles({offer:f.batch.offer,check:()=>true});
    await assert.rejects(preparation.prepare(f.batch),code('TEXT_INVALID'));empty(preparation);
  }
  for(const name of ['../file.txt','NUL.txt','file.html',' file.txt','file.txt.']) {
    const f=await direct();f.batch.manifest.files[0].name=name;
    await assert.rejects(f.preparation.prepare(f.batch),code('MANIFEST_INVALID'));empty(f.preparation);
  }
});

test('constructor failure and changed File readback never expose partial Files or callback details',async()=>{
  for(const fileConstructor of [class {constructor(){throw Object.assign(new Error('private'),{code:'ATTACHMENT_FILES_PRIVATE'});}},
    class extends File {constructor(parts,name,options){super([new Uint8Array(parts[0].length).fill(97)],name,options);}},
    class extends File {constructor(parts,name,options){super(parts,'changed.txt',options);}}]) {
    const f=await direct(undefined,{fileConstructor});await assert.rejects(f.preparation.prepare(f.batch));
    assert.ok(!JSON.stringify(f.preparation.status()).includes('PRIVATE'));empty(f.preparation);assert.throws(()=>f.preparation.takeFiles());
  }
  const f=await direct();assert.throws(()=>new PreparedAttachmentFiles({offer:f.offer,check:()=>true,fileConstructor:null}),code('UNSUPPORTED'));
});

test('cancel during delayed immutable File readback clears late mutable results and cannot resurrect readiness',async()=>{
  const slow=delayedFile(),f=await direct(undefined,{fileConstructor:slow.SlowFile});
  const result=assert.rejects(f.preparation.prepare(f.batch),code('CANCELLED'));
  await until(()=>slow.entered);f.preparation.cancel();empty(f.preparation);slow.release();await result;
  assert.ok(new Uint8Array(slow.readback).every(value=>value===0));empty(f.preparation);
});

test('overlapping preparation and failing trusted checks stop the whole batch',async()=>{
  const f=await direct();const first=assert.rejects(f.preparation.prepare(f.batch));
  await assert.rejects(f.preparation.prepare(f.batch),code('ALREADY_STARTED'));await first;empty(f.preparation);
  for(const check of [()=>false,()=>{throw Object.assign(new Error('private'),{code:'ATTACHMENT_FILES_PRIVATE'});}]) {
    const g=await direct(undefined,{check});await assert.rejects(g.preparation.prepare(g.batch));empty(g.preparation);
    assert.ok(!JSON.stringify(g.preparation.status()).includes('PRIVATE'));
  }
});

test('bound preview client checks Host before and after File preparation and hands off once',async()=>{
  const f=await fixture([encode('\ufeff完整🙂\r\n'),encode('第二份。')]);await f.client.start(f.job);
  assert.equal((await f.client.prepareFiles()).state,'FILES_READY');
  assert.equal(f.port.requests.filter(q=>q.action==='status').length,3);
  const files=f.client.takePreparedFiles();await equalFiles(files,f.contents);assert.throws(()=>f.client.takeFiles());
  f.client.cancel();cleanClient(f);await equalFiles(files,f.contents);assert.throws(()=>f.client.takePreparedFiles());
});

test('final Host rejection discards the prepared batch with no upload or retry action',async()=>{
  const f=await fixture();await f.client.start(f.job);let statuses=0;
  f.port.hook=(request,reply)=>{if(request.action==='status'&&++statuses===2)reply.ok=false;};
  await assert.rejects(f.client.prepareFiles(),{code:'ATTACHMENT_CLIENT_HOST_REJECTED'});cleanClient(f);
  assert.throws(()=>f.client.takePreparedFiles());assert.ok(f.port.requests.every(q=>['hello','start','frame','status'].includes(q.action)));
});

test('disconnect navigation and clock expiry during File conversion discard all client-owned data',async()=>{
  for(const change of [f=>f.port.onDisconnect.emit(),f=>f.context.document_id='changed',
    f=>f.time.advance(30000,{fire:false}),f=>f.time.wall--,f=>f.time.mono--]) {
    const slow=delayedFile(),f=await fixture(undefined,{fileConstructor:slow.SlowFile});await f.client.start(f.job);
    const result=assert.rejects(f.client.prepareFiles());await until(()=>slow.entered);change(f);slow.release();await result;
    cleanClient(f);assert.throws(()=>f.client.takePreparedFiles());
  }
});

test('prepared but untaken Files stay under the document watchdog and cancellation',async()=>{
  for(const change of [f=>{f.context.document_id='changed';f.time.advance(250);},f=>f.client.cancel(),
    f=>f.time.advance(30000),f=>f.port.onDisconnect.emit()]) {
    const f=await fixture();await f.client.start(f.job);await f.client.prepareFiles();change(f);
    cleanClient(f);assert.throws(()=>f.client.takePreparedFiles());
  }
});
