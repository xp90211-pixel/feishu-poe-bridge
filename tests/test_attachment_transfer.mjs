import test from 'node:test';
import assert from 'node:assert/strict';
import {AttachmentReceiver,attachmentDigest} from '../extension/attachment-transfer.mjs';

const encode=s=>new TextEncoder().encode(s);
const canon=o=>JSON.stringify(o,(_k,v)=>v&&typeof v==='object'&&!Array.isArray(v)?
  Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])):v);
async function fixture(contents=[encode('海星73。\n')],patch={}) {
  const manifest={files:[],total_bytes:contents.reduce((n,b)=>n+b.length,0),chunk_bytes:16384};
  for(let i=0;i<contents.length;i++)manifest.files.push({id:String(i+1).repeat(32),name:`file${i}.txt`,
    size:contents[i].length,sha256:await attachmentDigest(contents[i]),mime:'text/plain'});
  const offer={format:'attachment_bytes_v1',transfer_id:'a'.repeat(32),context_id:'b'.repeat(64),
    deadline_ms:31000,manifest_sha256:await attachmentDigest(encode(canon(manifest)))};
  let seq=0,now=1000,timer,cleared=0;
  const base=kind=>({format:offer.format,transfer_id:offer.transfer_id,context_id:offer.context_id,seq:seq++,kind});
  const frames=[{...base('begin'),deadline_ms:offer.deadline_ms,manifest}];
  for(let i=0;i<contents.length;i++)for(let offset=0;offset<contents[i].length;offset+=16384) {
    const part=contents[i].slice(offset,offset+16384);
    frames.push({...base('chunk'),file_id:manifest.files[i].id,offset,size:part.length,
      sha256:await attachmentDigest(part),data:Buffer.from(part).toString('base64')});
  }
  frames.push({...base('end'),manifest_sha256:offer.manifest_sha256});
  const options={clock:()=>now,schedule:fn=>{timer=fn;return 1;},unschedule:()=>{timer=undefined;cleared++;},...patch};
  const receiver=new AttachmentReceiver(offer,options);
  return {receiver,offer,frames,options,contents,advance:ms=>{now+=ms;},expire:()=>timer?.(),cleared:()=>cleared};
}
async function feed(f,frames=f.frames){for(const frame of frames)await f.receiver.accept(frame);}
async function failed(f,frames,code) {
  await assert.rejects(feed(f,frames),e=>!code||e.code===code);
  assert.equal(f.receiver.bufferedBytes,0);
  assert.throws(()=>f.receiver.takeFiles());
}
async function changeManifest(f,mutate) {
  mutate(f.frames[0].manifest);
  f.offer.manifest_sha256=await attachmentDigest(encode(canon(f.frames[0].manifest)));
  f.frames.at(-1).manifest_sha256=f.offer.manifest_sha256;
  f.receiver=new AttachmentReceiver(f.offer,f.options);
}

test('all files, Unicode, BOM and chunk boundaries are preserved; ownership transfers once',async()=>{
  const contents=[encode('\ufeff'+'界🙂\r\n'.repeat(4000)),encode('最后一个附件')],f=await fixture(contents);
  await feed(f);assert.equal(f.receiver.state,'DONE');
  const files=f.receiver.takeFiles();assert.equal(f.receiver.state,'TAKEN');
  assert.equal(f.receiver.bufferedBytes,0);assert.equal(f.cleared(),1);
  assert.deepEqual(files.map(f=>f.bytes),contents);assert.throws(()=>f.receiver.takeFiles());
});
test('partial batches can never be taken, even when the first file is complete',async()=>{
  const f=await fixture([encode('first'),encode('second')]);await feed(f,f.frames.slice(0,2));
  assert.throws(()=>f.receiver.takeFiles(),{code:'TRANSFER_INCOMPLETE'});
  assert.equal(f.receiver.bufferedBytes,0);assert.equal(f.receiver.state,'FAILED');
});
test('offer limits and extra fields are rejected before receiver allocation',async()=>{
  const f=await fixture();
  for(const patch of [{deadline_ms:1000},{deadline_ms:31001},{deadline_ms:2000.5},{context_id:'x'},
    {transfer_id:'x'},{manifest_sha256:'x'},{path:'private'},{format:'another'}])
    assert.throws(()=>new AttachmentReceiver({...f.offer,...patch},f.options),{code:'TRANSFER_OFFER_INVALID'});
});
test('oversize and malformed manifests fail before allocating file buffers',async()=>{
  const mutations=[m=>m.files.push(...m.files,...m.files),m=>m.total_bytes++,m=>m.chunk_bytes++,
    m=>m.files[0].size=65537,m=>m.files[0].size=0,m=>m.files[0].mime='application/pdf',
    m=>m.files[0].file_key='private',m=>m.files[0].name='../file.txt',m=>m.files[0].name='NUL.txt',
    m=>m.files[0].name='a.pdf',m=>m.files[0].name='a\u202e.txt'];
  for(const mutate of mutations){const f=await fixture();await changeManifest(f,mutate);await failed(f,f.frames,'TRANSFER_MANIFEST_INVALID');}
});
test('duplicate identifiers and normalized names reject the entire manifest',async()=>{
  for(const mutate of [m=>m.files[1].id=m.files[0].id,m=>m.files[1].name=m.files[0].name.toUpperCase()]) {
    const f=await fixture([encode('first'),encode('second')]);await changeManifest(f,mutate);
    await failed(f,f.frames,'TRANSFER_MANIFEST_INVALID');
  }
});
test('a changed manifest cannot replace the caller-pinned commitment',async()=>{
  const f=await fixture();f.frames[0].manifest.files[0].name='different.txt';
  await failed(f,f.frames,'TRANSFER_MANIFEST_CHANGED');
});
test('foreign transfer, context, ordering and repeated chunk all discard the batch',async()=>{
  for(const mutate of [frames=>frames[1].transfer_id='c'.repeat(32),frames=>frames[1].context_id='c'.repeat(64),
    frames=>frames[1].seq++,frames=>frames.splice(2,0,structuredClone(frames[1]))]) {
    const f=await fixture();mutate(f.frames);await failed(f,f.frames);
  }
});
test('unknown fields, wrong file, offsets, lengths and oversized base64 are rejected',async()=>{
  for(const patch of [{path:'private'},{file_id:'c'.repeat(32)},{offset:1},{offset:'0'},
    {size:0},{data:'x'.repeat(22000)},{data:'%%%='},{sha256:'bad'}]) {
    const f=await fixture();Object.assign(f.frames[1],patch);await failed(f,f.frames);
  }
});
test('noncanonical base64 padding bits cannot carry alternate encodings',async()=>{
  const f=await fixture([encode('a')]);assert.equal(f.frames[1].data,'YQ==');
  f.frames[1].data='YR==';await failed(f,f.frames,'TRANSFER_CHUNK_INVALID');
});
test('chunk corruption and recomputed chunk hash still fail whole-file validation',async()=>{
  for(const recompute of [false,true]) {
    const f=await fixture([encode('a')]);f.frames[1].data='Yg==';
    if(recompute)f.frames[1].sha256=await attachmentDigest(encode('b'));
    await failed(f,f.frames,recompute?'TRANSFER_FILE_CHANGED':'TRANSFER_CHUNK_CHANGED');
  }
});
test('early finish, omitted finish and extra frames expose no partial result',async()=>{
  const f=await fixture();const end={...f.frames.at(-1),seq:1};
  await failed(f,[f.frames[0],end],'TRANSFER_INCOMPLETE');
  const omitted=await fixture();await feed(omitted,omitted.frames.slice(0,-1));
  assert.throws(()=>omitted.receiver.takeFiles(),{code:'TRANSFER_INCOMPLETE'});
  const extra=await fixture();await feed(extra);
  await failed(extra,[extra.frames.at(-1)],'TRANSFER_CLOSED');
});
test('hash-correct binary, control characters and whitespace-only bytes cannot masquerade as TXT',async()=>{
  for(const bytes of [new Uint8Array([255]),encode('a\0b'),encode(' \r\n'),encode('\ufeff')]) {
    const f=await fixture([bytes]);await failed(f,f.frames);
  }
});
test('deadline expires during transfer and releases a completed but untaken batch',async()=>{
  for(const complete of [false,true]) {
    const f=await fixture();await feed(f,complete?f.frames:f.frames.slice(0,1));
    f.advance(30000);f.expire();assert.equal(f.receiver.state,'EXPIRED');
    assert.equal(f.receiver.bufferedBytes,0);assert.throws(()=>f.receiver.takeFiles());
  }
});
test('taking after deadline fails even if a suspended page has not run its timer',async()=>{
  const f=await fixture();await feed(f);f.advance(30000);
  assert.throws(()=>f.receiver.takeFiles(),{code:'TRANSFER_EXPIRED'});assert.equal(f.receiver.bufferedBytes,0);
});
test('cancel clears all files and rejects later data; sender abort has the same effect',async()=>{
  const f=await fixture();await feed(f,f.frames.slice(0,2));f.receiver.cancel();
  assert.equal(f.receiver.state,'CANCELLED');assert.equal(f.receiver.bufferedBytes,0);
  await assert.rejects(f.receiver.accept(f.frames.at(-1)),{code:'TRANSFER_CLOSED'});
  const other=await fixture();await other.receiver.accept(other.frames[0]);
  const abort={...other.frames[1],kind:'abort',code:'TRANSFER_CANCELLED'};
  for(const key of ['file_id','offset','size','sha256','data'])delete abort[key];
  await other.receiver.accept(abort);assert.equal(other.receiver.state,'CANCELLED');assert.equal(other.receiver.bufferedBytes,0);
});
test('cancel during digest cannot resurrect cleared buffers',async()=>{
  const f=await fixture();const pending=f.receiver.accept(f.frames[0]);f.receiver.cancel();
  await assert.rejects(pending,{code:'TRANSFER_CLOSED'});assert.equal(f.receiver.state,'CANCELLED');
  assert.equal(f.receiver.bufferedBytes,0);
});
test('overlapping frames fail closed instead of racing sequence or offsets',async()=>{
  const f=await fixture();const first=f.receiver.accept(f.frames[0]),second=f.receiver.accept(f.frames[0]);
  const results=await Promise.allSettled([first,second]);assert.ok(results.every(r=>r.status==='rejected'));
  assert.equal(f.receiver.state,'FAILED');assert.equal(f.receiver.bufferedBytes,0);
});
test('mutable caller objects cannot alter a committed offer or manifest after digest starts',async()=>{
  const f=await fixture();f.offer.context_id='d'.repeat(64);
  const pending=f.receiver.accept(f.frames[0]);f.frames[0].manifest.files[0].name='changed.txt';
  await pending;await feed(f,f.frames.slice(1));
  assert.equal(f.receiver.takeFiles()[0].name,'file0.txt');
});
