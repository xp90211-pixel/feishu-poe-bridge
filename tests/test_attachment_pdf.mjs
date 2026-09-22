import test from 'node:test';
import assert from 'node:assert/strict';
import {AttachmentReceiver,attachmentDigest,attachmentCanonical,attachmentManifestValid} from '../extension/attachment-transfer.mjs';
import {PreparedAttachmentFiles} from '../extension/attachment-files.mjs';

const encode=s=>new TextEncoder().encode(s);
const synthetic=()=>new Uint8Array([...encode('%PDF-1.4\n%'),226,227,207,211,...encode('\nsynthetic codec bytes\n%%EOF\n')]);
async function fixture({format='attachment_pdf_bytes_v1',bytes=synthetic(),name='case.pdf',mime='application/pdf'}={}){
  const manifest={files:[{id:'1'.repeat(32),name,mime,size:bytes.length,sha256:await attachmentDigest(bytes)}],
    total_bytes:bytes.length,chunk_bytes:16384};
  const offer={format,transfer_id:'2'.repeat(32),context_id:'3'.repeat(64),deadline_ms:31000,
    manifest_sha256:await attachmentDigest(encode(attachmentCanonical(manifest)))};
  const base={format,transfer_id:offer.transfer_id,context_id:offer.context_id};
  const frames=[{...base,seq:0,kind:'begin',deadline_ms:31000,manifest},
    {...base,seq:1,kind:'chunk',file_id:'1'.repeat(32),offset:0,size:bytes.length,sha256:await attachmentDigest(bytes),data:Buffer.from(bytes).toString('base64')},
    {...base,seq:2,kind:'end',manifest_sha256:offer.manifest_sha256}];
  const receiver=new AttachmentReceiver(offer,{clock:()=>1000,schedule:()=>1,unschedule:()=>{}});
  return {offer,manifest,frames,receiver,bytes};
}
async function read(f){for(const frame of f.frames)await f.receiver.accept(frame);return f.receiver.takeBatch();}
test('PDF bytes stay binary across receiver and File readback with the exact PDF MIME',async()=>{
  const f=await fixture(),batch=await read(f),source=batch.files[0].bytes;
  const prepared=new PreparedAttachmentFiles({offer:f.offer,check:()=>true});
  assert.equal((await prepared.prepare(batch)).state,'READY');
  assert.ok(source.every(v=>v===0));
  const [file]=prepared.takeFiles();
  assert.equal(file.type,'application/pdf');assert.equal(file.name,'case.pdf');assert.equal(file.lastModified,0);
  assert.deepEqual(new Uint8Array(await file.arrayBuffer()),f.bytes);
  assert.equal(prepared.status().buffered_bytes,0);
});
test('TXT wire format never accepts a PDF manifest',async()=>{
  const f=await fixture({format:'attachment_bytes_v1'});
  await assert.rejects(read(f),{code:'TRANSFER_MANIFEST_INVALID'});assert.equal(f.receiver.bufferedBytes,0);
});
test('PDF wire format never accepts TXT or mismatched MIME/name',async()=>{
  for(const options of [{mime:'text/plain',name:'case.txt'}, {name:'case.txt'}, {mime:'text/plain'}, {mime:'image/png'}]){
    const f=await fixture(options);
    await assert.rejects(read(f),{code:'TRANSFER_MANIFEST_INVALID'});assert.equal(f.receiver.bufferedBytes,0);
  }
});
test('PDF envelope rejection happens before any File is released even with matching hashes',async()=>{
  for(const bytes of [encode('not a pdf'),synthetic().slice(0,-7),new Uint8Array([...synthetic(),65])]){
    const f=await fixture({bytes});await assert.rejects(read(f),{code:'TRANSFER_PDF_REJECTED'});
    assert.equal(f.receiver.bufferedBytes,0);assert.throws(()=>f.receiver.takeFiles());
  }
});
test('PDF is restricted to one file; it does not expand old multi-TXT batches',async()=>{
  const f=await fixture(),m=structuredClone(f.manifest);
  m.files.push({...m.files[0],id:'4'.repeat(32),name:'other.pdf'});m.total_bytes*=2;
  assert.equal(attachmentManifestValid(m),false);
  m.files[1].mime='text/plain';m.files[1].name='other.txt';assert.equal(attachmentManifestValid(m),false);
});
test('File constructor MIME corruption is rejected and owned buffers are released',async()=>{
  const f=await fixture(),batch=await read(f);
  class WrongFile extends File{constructor(parts,name,options){super(parts,name,{...options,type:'text/plain'});}}
  const prepared=new PreparedAttachmentFiles({offer:f.offer,check:()=>true,fileConstructor:WrongFile});
  await assert.rejects(prepared.prepare(batch),{code:'ATTACHMENT_FILES_RESULT_INVALID'});
  assert.equal(prepared.status().buffered_bytes,0);assert.equal(prepared.status().prepared_files,0);
});
test('changing just the offer profile cannot reinterpret a received batch',async()=>{
  const f=await fixture(),batch=await read(f);
  const prepared=new PreparedAttachmentFiles({offer:{...f.offer,format:'attachment_bytes_v1'},check:()=>true});
  await assert.rejects(prepared.prepare(batch),{code:'ATTACHMENT_FILES_BINDING_CHANGED'});
  assert.equal(prepared.status().buffered_bytes,0);
});
