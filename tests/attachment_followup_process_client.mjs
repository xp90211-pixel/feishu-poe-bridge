// Synthetic DOM + the registered Python Native pipe. Never opens a browser.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {spawn} from 'node:child_process';
import {runInThisContext} from 'node:vm';
import {OwnerTextClient} from '../extension/poe-text-client.mjs';
import {invokeAttachmentFollowup} from '../extension/attachment-followup-browser.mjs';
import {prepareTextPage} from '../extension/poe-text-navigation.mjs';
import {Signal} from './attachment_preview_fixture.mjs';
import {followupFixture} from './attachment_followup_dom_fixture.mjs';
import {prependCollapsedThinking} from './attachment_answer_fixture.mjs';
import {NativePipeObserver} from './native_pipe_observer.mjs';

const payload=JSON.parse(readFileSync(0,'utf8'));
const f=followupFixture(payload.link),link=payload.link;
let thinkingClicks=0;
const append=(question,answer,uid,aid)=>{
  const pair=f.append(question,answer,uid,aid);
  if(['collapsed_thinking','expanded_thinking'].includes(payload.scenario)) {
    const t=prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]'));
    t.header.addEventListener('click',()=>thinkingClicks++);
    if(payload.scenario==='expanded_thinking')t.root.append('unrecognized body');
  }
};
for(const turn of payload.prior??[])append(turn.question,turn.answer,turn.user_message_id,turn.assistant_message_id);
let question=null;
f.send.addEventListener('click',()=>append(question,payload.answer,payload.user_id,payload.assistant_id));
const child=spawn(payload.python,['-X','utf8','-W','error::ResourceWarning','tests/attachment_acceptance_native_process.py',payload.root],
  {stdio:['pipe','pipe','pipe'],windowsHide:true});
const observer=new NativePipeObserver(child);
let buffer=Buffer.alloc(0),pending=null,parserError=null,injectionReached=false;
const requests=[],calls=[],replies=[];
const port={onMessage:new Signal(),onDisconnect:new Signal(),
  postMessage(request){
    assert.equal(pending,null);pending=request;requests.push(structuredClone(request));
    const body=Buffer.from(JSON.stringify(request)),header=Buffer.alloc(4);header.writeUInt32LE(body.length);
    observer.request(request,body.length+4);
    child.stdin.write(Buffer.concat([header,body]),error=>observer.note('write_callback',{
      action:request.action,seq:request.seq,code:error?.code??null}));
  },disconnect(){observer.note('port_disconnect',{pending_action:pending?.action??null});child.stdin.end();this.onDisconnect.emit();}};
child.on('error',()=>port.onDisconnect.emit());
child.stdin.on('error',()=>port.onDisconnect.emit());
child.stdout.on('end',()=>port.onDisconnect.emit());
child.stdout.on('data',data=>{
  buffer=Buffer.concat([buffer,data]);
  if(parserError)return;
  try {
  while(buffer.length>=4){
    const size=buffer.readUInt32LE(0);assert.ok(size>0&&size<262144);if(buffer.length<size+4)return;
    const reply=JSON.parse(buffer.subarray(4,size+4).toString('utf8'));buffer=buffer.subarray(size+4);
    const request=pending;observer.reply(request,reply);pending=null;assert.ok(request,'Unsolicited Native reply');
    replies.push({action:request.action,ok:reply.ok,code:reply.code??null});
    if(reply.job)question=reply.job.question;
    if(request.action==='submit_intent'&&payload.scenario==='lost_intent_ack'){
      injectionReached=true;observer.note('injection_lost_intent_ack');port.disconnect();continue;
    }
    port.onMessage.emit(reply);
  }
  }catch(error){parserError=error;observer.note('reply_dispatch_error',{code:error.code??error.name});port.disconnect();}
});
const bundle=readFileSync(new URL('../extension/attachment-followup-bundle.js',import.meta.url),'utf8');
const api={scripting:{executeScript:async details=>{
  calls.push({target:details.target,files:details.files});
  assert.deepEqual(details.target,{tabId:link.tab_id,documentIds:[link.document_id]});
  let result;
  if(details.files){assert.deepEqual(details.files,['attachment-followup-bundle.js']);result=runInThisContext(bundle);}
  else {
    const [action,args]=details.args;
    if(payload.scenario==='missing_card'&&action==='inspect')f.strip.replaceChildren();
    result=await details.func(action,args);
    if(payload.scenario==='disconnect_after_click'&&action==='submit'&&result.clicked===true){
      injectionReached=true;observer.note('injection_disconnect_after_click',{clicks:f.clicks()});port.disconnect();
    }
  }
  return [{frameId:0,documentId:link.document_id,result}];
}}};
const refreshed=link.format==='attachment_text_followup_v2';
const client=new OwnerTextClient({parametersEnabled:true,multiModelEnabled:true,attachmentRefreshEnabled:refreshed,connect:()=>port,
  invoke:(tab,doc,action,args)=>invokeAttachmentFollowup(api,tab,doc,action,args),
  preparePage:(tabId,target,guard,current)=>prepareTextPage({tabId,target,guard,current,
    getTab:async id=>({id,url:location.href,active:true,status:'complete'}),
    updateTab:async()=>{throw Error('Navigation forbidden in this fixture');},pause:ms=>new Promise(r=>setTimeout(r,ms))})});
let status=null,result=null,failure=null;
const diagnostic=()=>({...observer.snapshot(),scenario:payload.scenario,injection_reached:injectionReached,
  status,clicks:f.clicks(),pending_action:pending?.action??null,pending_seq:pending?.seq??null,
  buffered_stdout_bytes:buffer.length,parser_error:parserError?.message??null,replies});
try{
  const ready=await client.start(link.tab_id);
  observer.note('client_start_returned',{code:ready.code});
  assert.equal(ready.code,'POE_TEXT_READY',JSON.stringify({ready,replies}));
  assert.equal(requests[0].action,'hello');
  assert.deepEqual(requests[0].capabilities,['poe_parameters_v1','poe_multi_text_v1',...(refreshed?['poe_attachment_followup_v2']:[])]);
  assert.deepEqual(client.botIds,['GPT-5.4-Nano']);
  const until=Date.now()+18000;
  while(!client.completed&&client.state!=='failed'&&Date.now()<until)await new Promise(r=>setTimeout(r,25));
  status=client.status();observer.note('client_stopping',{state:status.state,code:status.code});
  client.stop();child.stdin.end();await observer.closed;
  assert.equal(observer.exit?.code,0,JSON.stringify(diagnostic()));
  assert.equal(observer.stderrBytes,0,observer.stderrTail.toString('utf8'));
  assert.deepEqual(observer.errors,[]);assert.equal(parserError,null);
  assert.equal(buffer.length,0,'Incomplete Native response at stdout EOF');
  result={status,clicks:f.clicks(),file_events:f.fileEvents(),thinking_clicks:thinkingClicks,requests:requests.map(r=>r.action),
    targets_pinned:calls.every(c=>c.target.documentIds[0]===link.document_id),real_poe_used:false,real_feishu_used:false};
}catch(error){failure=error;status??=client.status();}
finally{
  client.stop();child.stdin.end();
  if(!observer.close){
    let timer;
    const drained=await Promise.race([observer.closed.then(()=>true),new Promise(resolve=>{timer=setTimeout(()=>resolve(false),2000);})]);
    clearTimeout(timer);
    if(!drained&&child.exitCode===null&&child.signalCode===null){observer.note('fixture_cleanup_kill');child.kill();}
  }
  await observer.closed;
}
if(failure){process.stderr.write('NATIVE_PIPE_DIAGNOSTIC '+JSON.stringify(diagnostic())+'\n');throw failure;}
process.stdout.write(JSON.stringify({...result,native_diagnostic:diagnostic()})+'\n');
