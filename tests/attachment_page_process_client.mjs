import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import readline from 'node:readline';
import {routerFixture} from './attachment_router_fixture.mjs';
import {Signal} from './attachment_preview_fixture.mjs';
import {AttachmentPageNativeClient} from '../extension/attachment-page-native-client.mjs';

const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
const payload=JSON.parse((await lines[Symbol.asyncIterator]().next()).value);lines.close();
assert.ok(['success','lost_intent_receipt','foreign_document','disconnect_chunk'].includes(payload.scenario));
const f=await routerFixture({}, {realTime:true,history:payload.history});
f.location.href=payload.target_url;f.document.querySelector('p').remove();
for(const row of payload.rows) {
  const element=f.document.createElement('div');element.id=row.id;element.className='ChatMessage_chatMessage__xkgHx';
  element.setAttribute('data-complete','true');
  element.innerHTML='<div class="'+(row.role==='user'?'ChatMessage_rightSideMessageWrapper__r0roB':'Message_leftSideMessageBubble__VPdk6')+'">'+
    '<div class="Message_selectableText__SQ8WH"></div><button aria-label="Copy message"></button><button aria-label="Follow up"></button></div>';
  element.querySelector('.Message_selectableText__SQ8WH').textContent=row.text;f.document.querySelector('#messages').append(element);
}
if(payload.scenario==='foreign_document')f.setHook(async(details,execute)=>{
  const result=await execute();if(details.files)result[0].documentId='replacement-document';return result;
});
const before=f.document.toString();
const child=spawn(payload.python,['-X','utf8','-W','error::ResourceWarning','tests/attachment_page_native_process.py',payload.root],
  {stdio:['pipe','pipe','pipe'],windowsHide:true});
let stderr='',buffer=Buffer.alloc(0),wireFrames=0,intents=0,interrupted=false;
child.stderr.on('data',chunk=>{stderr+=chunk.toString('utf8');});
const exited=new Promise((resolve,reject)=>{child.once('error',reject);child.once('exit',(code,signal)=>resolve({code,signal}));});
const port={onMessage:new Signal(),onDisconnect:new Signal(),disconnects:0,
  postMessage(request){
    if(request.action==='intent')intents++;
    const body=Buffer.from(JSON.stringify(request)),header=Buffer.alloc(4);assert.ok(body.length<=32768);header.writeUInt32LE(body.length);
    child.stdin.write(Buffer.concat([header,body]));
  },disconnect(){this.disconnects++;child.stdin.end();}};
child.stdout.on('end',()=>port.onDisconnect.emit());
child.stdout.on('data',chunk=>{
  buffer=Buffer.concat([buffer,chunk]);
  while(buffer.length>=4) {
    const size=buffer.readUInt32LE(0);assert.ok(size>0&&size<=32768);if(buffer.length<4+size)return;
    const reply=JSON.parse(buffer.subarray(4,4+size).toString('utf8'));buffer=buffer.subarray(4+size);wireFrames++;
    if(!interrupted&&((payload.scenario==='lost_intent_receipt'&&reply.receipt)||
      (payload.scenario==='disconnect_chunk'&&reply.frame?.kind==='chunk'))) {
      interrupted=true;port.onDisconnect.emit();continue;
    }
    port.onMessage.emit(reply);
  }
});
const client=new AttachmentPageNativeClient({port,chromeAPI:f.chromeAPI,schedule:f.time.schedule,unschedule:f.time.unschedule});
try {
  let result;
  try{result=await client.run(12);}catch{result=client.status();}
  const exit=await exited;assert.equal(exit.code,0);assert.equal(exit.signal,null);assert.equal(stderr,'');
  assert.equal(port.disconnects,1);assert.equal(port.onMessage.listeners.size,0);assert.equal(port.onDisconnect.listeners.size,0);
  assert.equal(f.time.timers.size,0);assert.equal(f.document.toString(),before);assert.equal(buffer.length,0);
  process.stdout.write(JSON.stringify({state:result.state,code:result.code,cleanup:result.page_cleanup,
    native_frames:wireFrames,intents,disconnects:port.disconnects,timers:0,native_exit:0,dom_unchanged:true,uploaded:false})+'\n');
} finally {
  await client.cancel();if(child.exitCode===null)child.kill();await exited;
}
