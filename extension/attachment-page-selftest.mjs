// Fixed synthetic bytes only. No DOM reads/writes, Native port, file selection,
// network or submission. Exercise the same Receiver -> File preparation modules.
import {AttachmentReceiver,attachmentDigest,attachmentCanonical} from './attachment-transfer.mjs';
import {PreparedAttachmentFiles} from './attachment-files.mjs';

export async function runAttachmentPageSelfTest({clock=()=>Date.now(),monotonic=()=>performance.now(),
  schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id),fileConstructor=globalThis.File}={}) {
  let active=true,receiver,prepared,timer,bytes;
  const started=clock(),monoStarted=monotonic();let lastWall=started,lastMono=monoStarted;
  const check=()=>{
    const wall=clock(),mono=monotonic();
    const valid=active&&Number.isSafeInteger(wall)&&Number.isFinite(mono)&&wall>=lastWall&&mono>=lastMono&&
      wall<started+5000&&mono<monoStarted+5000;
    lastWall=wall;lastMono=mono;return valid;
  };
  const close=()=>{active=false;receiver?.cancel();prepared?.cancel();bytes?.fill(0);};
  const result=(ok,code,extra={})=>({ok,code,mode:'synthetic_page_file_selftest',...extra,
    prepared_files:prepared?.status().prepared_files||0,
    buffered_bytes:(receiver?.bufferedBytes||0)+(prepared?.status().buffered_bytes||0),
    file_selection_enabled:false,poe_send_enabled:false,upload_verified:false});
  const work=(async()=>{
    if(!check())throw new Error('SELFTEST_CLOCK_INVALID');
    bytes=new TextEncoder().encode('Bridge synthetic TXT file self-test.\n测试代号：海星73。\r\n');
    const size=bytes.length,digest=await attachmentDigest(bytes);
    if(!check())throw new Error('SELFTEST_CLOSED');
    const manifest={files:[{id:'1'.repeat(32),name:'bridge-page-selftest.txt',size,sha256:digest,mime:'text/plain'}],
      total_bytes:size,chunk_bytes:16384};
    const manifestHash=await attachmentDigest(new TextEncoder().encode(attachmentCanonical(manifest)));
    if(!check())throw new Error('SELFTEST_CLOSED');
    const offer={format:'attachment_bytes_v1',transfer_id:'2'.repeat(32),context_id:'3'.repeat(64),
      deadline_ms:started+5000,manifest_sha256:manifestHash};
    receiver=new AttachmentReceiver(offer,{clock,schedule,unschedule});
    const base={format:offer.format,transfer_id:offer.transfer_id,context_id:offer.context_id};
    const frames=[{...base,seq:0,kind:'begin',deadline_ms:offer.deadline_ms,manifest},
      {...base,seq:1,kind:'chunk',file_id:manifest.files[0].id,offset:0,size,sha256:digest,
        data:btoa(String.fromCharCode(...bytes))},
      {...base,seq:2,kind:'end',manifest_sha256:manifestHash}];
    for(const frame of frames){await receiver.accept(frame);if(!check())throw new Error('SELFTEST_CLOSED');}
    prepared=new PreparedAttachmentFiles({offer,check,fileConstructor});
    const ready=await prepared.prepare(receiver.takeBatch());
    if(!check()||ready.state!=='READY'||ready.prepared_files!==1||
      attachmentCanonical(prepared.manifest())!==attachmentCanonical(manifest))throw new Error('SELFTEST_UNVERIFIED');
    close();return result(true,'ATTACHMENT_PAGE_FILE_SELFTEST_PASSED',{verified_files:1,verified_bytes:size,sha256:digest});
  })();
  const timeout=new Promise(resolve=>{timer=schedule(()=>{close();resolve(result(false,'ATTACHMENT_PAGE_FILE_SELFTEST_TIMEOUT'));},5000);});
  try{return await Promise.race([work,timeout]);}
  catch{close();return result(false,'ATTACHMENT_PAGE_FILE_SELFTEST_FAILED');}
  finally{close();unschedule(timer);}
}
