// Synthetic pipe adapter for the actual browser coordinator; no Chrome/network.
import assert from 'node:assert/strict';
import readline from 'node:readline';
import {parseHTML} from 'linkedom';
import {AttachmentReceiver} from '../extension/attachment-transfer.mjs';
import {AttachmentIntentClient} from '../extension/attachment-intent-client.mjs';
import {poeAttachmentDom} from '../extension/poe-attachment-dom.mjs';
import {Signal} from './attachment_preview_fixture.mjs';

const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
const iterator=lines[Symbol.asyncIterator]();
const payload=JSON.parse((await iterator.next()).value),receiver=new AttachmentReceiver(payload.offer);
const {document}=parseHTML('<html><body><main><h2>GPT-5.4-Nano</h2>'+
  '<div class="GrowingTextArea_growWrap__fixture ChatMessageInputContainer_textArea__fixture">'+
  '<textarea placeholder="Message"></textarea></div><button aria-label="Select attachment"></button>'+
  '<button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
globalThis.document=document;globalThis.location={href:payload.job.target_url};
globalThis.getComputedStyle=()=>({display:'block',visibility:'visible',opacity:'1'});
const before=document.toString();let client,closed=false;
const output=value=>process.stdout.write(JSON.stringify(value)+'\n');
const port={onMessage:new Signal(),onDisconnect:new Signal(),requests:0,disconnects:0,
  postMessage(request){this.requests++;output({event:'intent',request,prepared_files:client.status().prepared_files});},
  disconnect(){this.disconnects++;this.onDisconnect.emit();}};
const context=Object.fromEntries(['tab_id','document_id','target_url','history_sha256'].map(k=>[k,payload.job[k]]));
client=new AttachmentIntentClient({port,offer:payload.offer,context,readContext:()=>({...context}),inspectEmpty:poeAttachmentDom});
try {
  for(const frame of payload.frames)await receiver.accept(frame);
  const batch=receiver.takeBatch();
  const pump=(async()=>{
    while(!closed) {
      const next=await iterator.next();if(next.done){port.onDisconnect.emit();return;}
      const value=JSON.parse(next.value);
      if(value.event==='receipt')port.onMessage.emit(value.receipt);
      else if(value.event==='disconnect')port.onDisconnect.emit();
      else throw new Error('SYNTHETIC_INTENT_INPUT_INVALID');
    }
  })();
  let result;
  try{result=await client.run(batch);}catch{result=client.status();}
  assert.equal(result.prepared_files,0);assert.equal(result.buffered_bytes,0);
  assert.equal(port.disconnects,1);assert.equal(port.requests,1);
  assert.equal(port.onMessage.listeners.size,0);assert.equal(port.onDisconnect.listeners.size,0);
  assert.ok(batch.files.every(file=>file.bytes.every(byte=>byte===0)));
  assert.equal(document.toString(),before);
  output({event:'done',state:result.state,code:result.code,intent_state:result.intent_state,
    prepared_files_after_close:0,buffered_bytes:0,requests:port.requests,disconnects:port.disconnects,uploaded:false});
  closed=true;lines.close();await pump;
} finally {
  closed=true;client.cancel();receiver.cancel();lines.close();
}
