import test from 'node:test';
import assert from 'node:assert/strict';
import {AttachmentPageNativeClient} from '../extension/attachment-page-native-client.mjs';
import {routerFixture} from './attachment_router_fixture.mjs';
import {Signal,until} from './attachment_preview_fixture.mjs';

async function setup(options={}) {
  const f=await routerFixture({}, {realTime:true});
  const candidate=Object.fromEntries(['task_id','question','history','target_url','history_sha256'].map(k=>[k,f.job[k]]));
  const port={onMessage:new Signal(),onDisconnect:new Signal(),requests:[],disconnects:0,hook:null,
    disconnect(){this.disconnects++;this.onDisconnect.emit();},
    postMessage(request){
      this.requests.push(structuredClone(request));
      const extra=request.action==='hello'?{session:'1'.repeat(32),run_id:'2'.repeat(32),
        capabilities:['attachment_bytes_v1','attachment_upload_intent_v1']}:
        request.action==='candidate'?{candidate}:request.action==='start'?{offer:f.offer,job:f.job}:
        request.action==='frame'?{frame:f.frames[request.frame_seq]}:{receipt:f.receipt()};
      const reply=structuredClone({v:6,ok:true,mode:'attachment_page_preview',poe_send_enabled:false,file_selection_enabled:false,
        seq:request.seq,nonce:request.nonce,...extra});
      if(this.hook?.(request,reply)===false)return;this.onMessage.emit(reply);
    }};
  const client=new AttachmentPageNativeClient({port,chromeAPI:f.chromeAPI,schedule:f.time.schedule,unschedule:f.time.unschedule,...options});
  return {...f,port,client,candidate};
}
function clean(f){assert.equal(f.port.disconnects,1);assert.equal(f.port.onMessage.listeners.size,0);
  assert.equal(f.port.onDisconnect.listeners.size,0);assert.equal(f.time.timers.size,0);
  assert.equal(f.client.status().file_selection_enabled,false);assert.equal(f.client.status().poe_send_enabled,false);}

test('full v6 workflow discovers document readonly then routes every file operation to that exact document',async()=>{
  const f=await setup(),before=f.document.toString();const result=await f.client.run(f.job.tab_id);
  assert.equal(result.state,'RECORDED');assert.equal(result.page_cleanup,'CONFIRMED');clean(f);
  assert.equal(f.port.requests.filter(r=>r.action==='intent').length,1);
  assert.equal(f.port.requests.filter(r=>r.action==='start').length,1);
  assert.deepEqual(f.calls[0].target,{tabId:f.job.tab_id,frameIds:[0]});
  assert.equal(f.calls[0].args[0],'inspect');
  for(const call of f.calls.slice(1))assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
  assert.equal(f.document.toString(),before);
});

test('an empty Native queue closes without page injection or file preparation',async()=>{
  const f=await setup();f.port.hook=(request,reply)=>{if(request.action==='candidate')reply.candidate=null;};
  assert.equal((await f.client.run(f.job.tab_id)).state,'EMPTY');assert.equal(f.calls.length,0);clean(f);
});

test('Native version nonce seq capabilities and action flags cannot be substituted',async()=>{
  for(const change of [r=>r.v=5,r=>r.nonce='0',r=>r.seq++,r=>r.capabilities=['attachment_bytes_v1'],
    r=>r.file_selection_enabled=true,r=>r.poe_send_enabled=true,r=>r.session='bad']) {
    const f=await setup();f.port.hook=(_request,reply)=>change(reply);
    await assert.rejects(f.client.run(f.job.tab_id));assert.equal(f.calls.length,0);clean(f);
  }
});

test('mismatched DOM history or a replacement URL cannot reach Native claim',async()=>{
  for(const mode of ['history','url']) {
    const f=await setup();if(mode==='history')f.candidate.history_sha256='0'.repeat(64);else f.location.href='https://poe.com/chat/other1234';
    await assert.rejects(f.client.run(f.job.tab_id));assert.equal(f.port.requests.some(r=>r.action==='start'),false);clean(f);
  }
});

test('the claimed question and history must equal the frozen candidate',async()=>{
  const f=await setup();f.port.hook=(request,reply)=>{if(request.action==='start')reply.job.question='replacement';};
  await assert.rejects(f.client.run(f.job.tab_id),{code:'ATTACHMENT_PAGE_CLIENT_JOB_CHANGED'});
  assert.equal(f.calls.filter(c=>c.files).length,0);clean(f);
});

test('unknown Host error text is replaced by a local fixed diagnostic',async()=>{
  const f=await setup();f.port.hook=(_request,reply)=>{reply.ok=false;reply.code='private credential or path';};
  await assert.rejects(f.client.run(f.job.tab_id),{code:'ATTACHMENT_PAGE_CLIENT_HOST_REJECTED'});clean(f);
});

test('Native disconnect while document holds Files cancels the page and never sends intent twice',async()=>{
  const f=await setup();let entered=false;
  f.port.hook=(request)=>{if(request.action==='intent'){entered=true;return false;}};
  const pending=f.client.run(f.job.tab_id);pending.catch(()=>{});await until(()=>entered);f.port.onDisconnect.emit();
  await assert.rejects(pending,{code:'ATTACHMENT_PAGE_CLIENT_DISCONNECTED'});clean(f);
  assert.equal(f.client.status().page_cleanup,'CONFIRMED');assert.equal(f.port.requests.filter(r=>r.action==='intent').length,1);
});

test('a malformed intent receipt leaves one original Native request and cleans the document',async()=>{
  const f=await setup();f.port.hook=(request,reply)=>{if(request.action==='intent')reply.receipt.context_id='0'.repeat(64);};
  await assert.rejects(f.client.run(f.job.tab_id));assert.equal(f.port.requests.filter(r=>r.action==='intent').length,1);clean(f);
});

test('cancel during initial read-only discovery ignores its late result and cannot claim',async()=>{
  const f=await setup();let entered=false,release;
  f.setHook(async(details,execute)=>{if(details.args?.[0]==='inspect'){entered=true;await new Promise(r=>{release=r;});}return execute();});
  const pending=f.client.run(f.job.tab_id);pending.catch(()=>{});await until(()=>entered);
  await f.client.cancel();await assert.rejects(pending,{code:'ATTACHMENT_PAGE_CLIENT_CANCELLED'});clean(f);
  release();await new Promise(r=>setTimeout(r,20));assert.equal(f.port.requests.some(r=>r.action==='start'),false);clean(f);
});
