// Temporary synthetic root and DOM only; actual registered Windows Native dispatch.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {spawn} from 'node:child_process';
import {runInThisContext} from 'node:vm';
import {AttachmentRefreshClient} from '../extension/attachment-refresh-client.mjs';
import {NativePipeObserver} from './native_pipe_observer.mjs';
import {Signal} from './attachment_preview_fixture.mjs';
import {followupFixture} from './attachment_followup_dom_fixture.mjs';

const payload=JSON.parse(readFileSync(0,'utf8'));
const f=followupFixture(payload.link);
if(payload.scenario==='missing_card')f.strip.replaceChildren();
const child=spawn(payload.python,['-X','utf8','-W','error::ResourceWarning','tests/attachment_acceptance_native_process.py',
  payload.root,'chrome-extension://'+'a'.repeat(32)+'/'],{stdio:['pipe','pipe','pipe'],windowsHide:true});
const observer=new NativePipeObserver(child),requests=[],replies=[];
let buffer=Buffer.alloc(0),pending=null,parserError=null,exited=false;
const port={onMessage:new Signal(),onDisconnect:new Signal(),disconnect(){if(!exited){exited=true;child.stdin.end();this.onDisconnect.emit();}},
  postMessage(value){
    assert.equal(pending,null);pending=value;requests.push(value.action);
    const body=Buffer.from(JSON.stringify(value)),header=Buffer.alloc(4);header.writeUInt32LE(body.length);
    observer.request(value,body.length+4);child.stdin.write(Buffer.concat([header,body]));
  }};
child.on('error',()=>port.onDisconnect.emit());child.stdin.on('error',()=>port.onDisconnect.emit());
child.stdout.on('end',()=>port.onDisconnect.emit());
child.stdout.on('data',data=>{
  buffer=Buffer.concat([buffer,data]);
  try{
    while(buffer.length>=4){
      const size=buffer.readUInt32LE(0);assert.ok(size>0&&size<=262144);if(buffer.length<size+4)return;
      const reply=JSON.parse(buffer.subarray(4,size+4).toString('utf8'));buffer=buffer.subarray(size+4);
      const request=pending;pending=null;observer.reply(request,reply);assert.ok(request);
      replies.push({action:request.action,ok:reply.ok,code:reply.code??null});
      if(payload.scenario==='lost_ack'&&request.action==='observe'){port.disconnect();continue;}
      port.onMessage.emit(reply);
    }
  }catch(error){parserError=error;port.disconnect();}
});
const bundle=readFileSync(new URL('../extension/attachment-followup-bundle.js',import.meta.url),'utf8');
const calls=[];
const api={tabs:{get:async id=>({id,url:payload.link.chat_url,status:'complete'})},scripting:{executeScript:async details=>{
  calls.push({target:details.target,files:details.files});
  const result=details.files?runInThisContext(bundle):await details.func(...details.args);
  return [{frameId:0,documentId:'synthetic-refreshed-document',result}];
}}};
const client=new AttachmentRefreshClient({chromeAPI:api,connect:()=>port});
let result;
try{
  result=await client.inspectBound(payload.command);
}finally{
  client.disconnect('FIXTURE_FINISHED');child.stdin.end();
  let timer;
  const drained=await Promise.race([observer.closed.then(()=>true),new Promise(resolve=>{timer=setTimeout(()=>resolve(false),4000);})]);
  clearTimeout(timer);
  if(!drained&&child.exitCode===null&&child.signalCode===null){observer.note('fixture_cleanup_kill');child.kill();}
  await observer.closed;
}
assert.equal(parserError,null);assert.equal(buffer.length,0);assert.equal(observer.stderrBytes,0,observer.stderrTail.toString('utf8'));
assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);assert.equal(client.busy,false);
process.stdout.write(JSON.stringify({result,requests,replies,calls,clicks:f.clicks(),file_events:f.fileEvents(),
  native_diagnostic:observer.snapshot(),real_poe_used:false,real_feishu_used:false})+'\n');
