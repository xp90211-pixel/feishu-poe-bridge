// Synthetic integration harness only. Never registered with Chrome.
import {spawn} from 'node:child_process';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {AttachmentPreviewClient} from '../extension/attachment-preview-client.mjs';
import {attachmentDigest} from '../extension/attachment-transfer.mjs';
import {Signal} from './attachment_preview_fixture.mjs';

const [python,root,jobText,driver='schema6',representation='bytes']=process.argv.slice(2);
if(!['schema6','schema7'].includes(driver))throw new Error('SYNTHETIC_DRIVER_REQUIRED');
if(!['bytes','files'].includes(representation))throw new Error('SYNTHETIC_REPRESENTATION_REQUIRED');
const migrated=driver==='schema7';
const marker=migrated?'attachment-schema7-test.marker':'attachment-test-root.marker';
const markerText=migrated?'SYNTHETIC_ATTACHMENT_SCHEMA7_ROOT\n':'SYNTHETIC_ATTACHMENT_TEST_ROOT\n';
if(readFileSync(path.join(root,'.local',marker),'utf8')!==markerText)
  throw new Error('SYNTHETIC_ROOT_REQUIRED');
const job=JSON.parse(jobText),{task_id,...context}=job;
const script=fileURLToPath(new URL(migrated?'./attachment_schema7_process.py':'./attachment_native_process.py',import.meta.url));
const child=spawn(python,['-X','utf8','-W','error::ResourceWarning',script,root],
  {stdio:['pipe','pipe','ignore'],windowsHide:true});
let buffer=Buffer.alloc(0),pipeFailed=false,ended=false,requests=0,disconnects=0;
const port={onMessage:new Signal(),onDisconnect:new Signal(),
  postMessage(message) {
    const raw=Buffer.from(JSON.stringify(message),'utf8');if(raw.length>32768)throw new Error('FRAME_TOO_LARGE');
    const header=Buffer.alloc(4);header.writeUInt32LE(raw.length);requests++;
    child.stdin.write(Buffer.concat([header,raw]));
  },
  disconnect(){disconnects++;child.stdin.end();}};
const fail=()=>{pipeFailed=true;port.onDisconnect.emit();child.stdin.end();};
child.stdin.on('error',fail);child.on('error',fail);
child.stdout.on('data',chunk=>{
  try {
    if(buffer.length+chunk.length>65544)throw new Error('FRAME_TOO_LARGE');
    buffer=Buffer.concat([buffer,chunk]);
    while(buffer.length>=4) {
      const length=buffer.readUInt32LE(0);if(length<1||length>32768)throw new Error('FRAME_TOO_LARGE');
      if(buffer.length<length+4)break;
      const message=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(buffer.subarray(4,4+length)));
      buffer=buffer.subarray(4+length);port.onMessage.emit(message);
    }
  } catch{fail();}
});
const exit=new Promise(resolve=>child.on('close',code=>{
  ended=true;if(buffer.length)pipeFailed=true;port.onDisconnect.emit();resolve(code);
}));
const limit=setTimeout(()=>{pipeFailed=true;child.kill();},8000);
const client=new AttachmentPreviewClient({port,readContext:()=>({...context}),requestTimeout:3000});
try {
  let state=await client.start(job);
  if(representation==='files')state=await client.prepareFiles();
  const files=representation==='files'?client.takePreparedFiles():client.takeFiles(),metadata=[];
  for(const file of files) {
    if(representation==='files'&&(!(file instanceof File)||file.type!=='text/plain'||file.lastModified!==0))
      throw new Error('SYNTHETIC_FILE_INVALID');
    const bytes=representation==='files'?new Uint8Array(await file.arrayBuffer()):file.bytes;
    try{metadata.push({name:file.name,size:bytes.length,sha256:await attachmentDigest(bytes)});}
    finally{bytes.fill(0);}
  }
  client.cancel();const exitCode=await exit;
  if(exitCode!==0||pipeFailed)throw new Error('PIPE_FAILED');
  process.stdout.write(JSON.stringify({state:state.state,poe_send_enabled:state.poe_send_enabled,
    files:metadata,requests,disconnects,host_exit_code:exitCode,listeners:port.onMessage.listeners.size+port.onDisconnect.listeners.size,
    ...(representation==='files'?{file_objects:true,mutable_buffer_bytes:client.status().buffered_bytes}:{})}));
} catch {
  client.cancel();if(!ended)await exit;
  process.stdout.write(JSON.stringify({ok:false,code:'SYNTHETIC_CLIENT_PIPE_FAILED'}));process.exitCode=2;
} finally{clearTimeout(limit);}
