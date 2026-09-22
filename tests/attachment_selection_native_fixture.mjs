import {readFileSync} from 'node:fs';
import {runInContext} from 'node:vm';
import {routerFixture} from './attachment_router_fixture.mjs';
import {nativeSelectionFixture} from './attachment_selection_fixture.mjs';
import {AttachmentPageNativeClient} from '../extension/attachment-page-native-client.mjs';
import {Signal} from './attachment_preview_fixture.mjs';

export const selectionBundle=readFileSync(new URL('../extension/attachment-selection-bundle.js',import.meta.url),'utf8');
export async function selectionNativeFixture(pageOptions={}) {
  const f=await routerFixture({}, {realTime:true,...pageOptions}),native=nativeSelectionFixture(f.document);
  Object.assign(f.context,native.realm);
  let scriptHook=null;
  f.setHook(async(details,execute)=>{
    const perform=async()=>details.files?.[0]==='attachment-selection-bundle.js'?
      [{frameId:0,documentId:f.job.document_id,result:JSON.parse(JSON.stringify(runInContext(selectionBundle,f.context)))}]:await execute();
    return scriptHook?scriptHook(details,perform):perform();
  });
  const candidate=Object.fromEntries(['task_id','question','history','target_url','history_sha256'].map(k=>[k,f.job[k]]));
  const permit=()=>({format:'attachment_file_selection_permit_v1',intent_id:'8'.repeat(32),selection_id:'7'.repeat(32),
    context_id:f.offer.context_id,manifest_sha256:f.offer.manifest_sha256,deadline_ms:f.offer.deadline_ms,
    file_selection_enabled:true,poe_send_enabled:false,upload_verified:false});
  const receipt=()=>({ok:true,code:'ATTACHMENT_FILE_SELECTION_RECORDED',intent_id:'8'.repeat(32),selection_id:'7'.repeat(32),
    context_id:f.offer.context_id,manifest_sha256:f.offer.manifest_sha256,deadline_ms:f.offer.deadline_ms,
    file_cards_observed:true,file_selection_enabled:false,poe_send_enabled:false,upload_verified:false});
  const port={onMessage:new Signal(),onDisconnect:new Signal(),requests:[],disconnects:0,hook:null,
    disconnect(){this.disconnects++;this.onDisconnect.emit();},postMessage(request){
      this.requests.push(structuredClone(request));
      const extra=request.action==='hello'?{session:'1'.repeat(32),run_id:'2'.repeat(32),
        capabilities:['attachment_bytes_v1','attachment_upload_intent_v1','attachment_file_selection_v1']}:
        request.action==='candidate'?{candidate}:request.action==='start'?{offer:f.offer,job:f.job}:
        request.action==='frame'?{frame:f.frames[request.frame_seq]}:request.action==='intent'?{receipt:f.receipt()}:
        request.action==='selection_permit'?{permit:permit()}:{receipt:receipt()};
      const reply=structuredClone({v:7,ok:true,mode:'attachment_file_selection_preview',poe_send_enabled:false,file_selection_enabled:false,
        seq:request.seq,nonce:request.nonce,...extra});
      if(this.hook?.(request,reply)===false)return;this.onMessage.emit(reply);
    }};
  const client=new AttachmentPageNativeClient({port,chromeAPI:f.chromeAPI,selectionPreview:true,
    schedule:f.time.schedule,unschedule:f.time.unschedule});
  return {...f,native,port,client,candidate,permit,selectionReceipt:receipt,
    setScriptHook:value=>{scriptHook=value;}};
}
