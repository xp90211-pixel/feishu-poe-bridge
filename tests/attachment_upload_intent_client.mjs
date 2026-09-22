// Synthetic Node File + DOM observation harness; no Chrome or network actions.
import assert from 'node:assert/strict';
import readline from 'node:readline';
import {parseHTML} from 'linkedom';
import {AttachmentReceiver} from '../extension/attachment-transfer.mjs';
import {PreparedAttachmentFiles} from '../extension/attachment-files.mjs';
import {poeAttachmentDom} from '../extension/poe-attachment-dom.mjs';

const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
const iterator=lines[Symbol.asyncIterator]();
const payload=JSON.parse((await iterator.next()).value);
let active=true;
const receiver=new AttachmentReceiver(payload.offer);
const prepared=new PreparedAttachmentFiles({offer:payload.offer,check:()=>active});
try {
  for(const frame of payload.frames)await receiver.accept(frame);
  const batch=receiver.takeBatch();await prepared.prepare(batch);
  assert.equal(prepared.status().state,'READY');assert.equal(prepared.status().prepared_files,3);
  const {document}=parseHTML('<html><body><main><h2>GPT-5.4-Nano</h2>'+
    '<div class="GrowingTextArea_growWrap__fixture ChatMessageInputContainer_textArea__fixture">'+
    '<textarea placeholder="Message"></textarea></div><button aria-label="Select attachment"></button>'+
    '<button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
  globalThis.document=document;globalThis.location={href:payload.job.target_url};
  globalThis.getComputedStyle=()=>({display:'block',visibility:'visible',opacity:'1'});
  const ui=poeAttachmentDom({target_url:payload.job.target_url,manifest:null});assert.equal(ui.ok,true,ui.code);
  const request={format:'attachment_upload_intent_request_v1',request_id:'c'.repeat(32),
    transfer_id:payload.offer.transfer_id,context_id:payload.offer.context_id,manifest_sha256:payload.offer.manifest_sha256,
    prepared_state:'FILES_READY',prepared_files:prepared.status().prepared_files,prepared_bytes:batch.manifest.total_bytes,
    ...Object.fromEntries(['tab_id','document_id','target_url','history_sha256'].map(k=>[k,payload.job[k]])),ui};
  process.stdout.write(JSON.stringify({request})+'\n');
  // Hold the prepared Files until the Python session's committed result arrives.
  const receipt=JSON.parse((await iterator.next()).value);
  assert.equal(receipt.code,'ATTACHMENT_UPLOAD_INTENT_RECORDED');
  assert.equal(receipt.file_selection_enabled,false);assert.equal(receipt.poe_send_enabled,false);
  assert.equal(prepared.status().state,'READY');assert.equal(prepared.status().prepared_files,3);
  active=false;prepared.cancel();
  assert.equal(prepared.status().prepared_files,0);assert.equal(prepared.status().buffered_bytes,0);
  process.stdout.write(JSON.stringify({ok:true,prepared_files_after_close:0,buffered_bytes:0,uploaded:false})+'\n');
} finally {
  active=false;prepared.cancel();receiver.cancel();lines.close();
}
