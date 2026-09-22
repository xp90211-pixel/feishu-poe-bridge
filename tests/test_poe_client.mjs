import assert from 'node:assert/strict';
import test from 'node:test';
import {PoeTextClient,validPoeJob} from '../extension/poe-client.mjs';
const QUESTION='3+5 等于几？只回复数字，不要联网搜索。';
const ENTRY='https://poe.com/GPT-5.4-Nano';
function fixture({hostChange=(r)=>r,domChange=(a,r)=>r}={}) {
  let now=1000;const requests=[],actions=[],timers=new Map();let next=0,listener,disconnected;
  const job={mode:'poe_text_test',task_id:'a'.repeat(32),lease:'b'.repeat(32),deadline_ms:181000,
    bot_id:'GPT-5.4-Nano',entry_url:ENTRY,question:QUESTION};
  const replies={hello:{session:'c'.repeat(32),run_id:'d'.repeat(32)},claim:{job},resume_unsubmitted:{job},prepare:{prepared:true},
    submit_intent:{permit:'e'.repeat(32)},submitted:{submitted:true},complete:{completed:true}};
  const port={onMessage:{addListener(fn){listener=fn;}},onDisconnect:{addListener(fn){disconnected=fn;}},
    disconnect(){},postMessage(m){requests.push(m);const r=hostChange({v:3,ok:true,nonce:m.nonce,seq:m.seq,mode:'poe_text_test',poe_send_enabled:true,...replies[m.action]},m);
      if(r!==null)queueMicrotask(()=>listener(r));}};
  const invoke=async(tab,doc,action,args)=>{
    actions.push(action);
    const result={inspect:{ok:true,entry_url:ENTRY,empty_chat:true,empty_draft:true},fill:{ok:true},
      ready:{ok:true,entry_url:ENTRY,question:QUESTION,send_enabled:true},submit:{ok:true,clicked:true},cancel:{ok:true},
      observe:{ok:true,submitted:true,complete:true,chat_url:'https://poe.com/chat/synthetic1234',user_message_id:'message-101',
        assistant_message_id:'message-102',answer:'8',data_complete:true}}[action];
    return domChange(action,{documentId:'synthetic-document',result},args);
  };
  const client=new PoeTextClient({connect:()=>port,invoke,clock:()=>now,nonce:()=>crypto.randomUUID(),
    schedule(fn,ms){const id=++next;timers.set(id,{fn,ms});return id;},cancel(id){timers.delete(id);},pause:async ms=>{now+=ms;}});
  return {client,job,requests,actions,timers,disconnect:()=>disconnected(),now:()=>now};
}
test('strict test grant cannot be changed into arbitrary questions, targets, modes or routes',()=>{
  const f=fixture();assert.equal(validPoeJob(f.job,1000),true);
  for(const change of [{question:'another question'},{entry_url:'https://evil.test/'},{mode:'browser_mock'},
    {deadline_ms:1000},{deadline_ms:999999},{reply_chat_id:'leak'},{bot_id:'Other'}])assert.equal(validPoeJob({...f.job,...change},1000),false);
});
test('full workflow persists intent before a single DOM click and waits for stable complete evidence',async()=>{
  const f=fixture();await f.client.start(10);await f.client.step();
  assert.deepEqual(f.requests.map(r=>r.action),['hello','claim','prepare','submit_intent','submitted','complete']);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);assert.ok(f.actions.filter(a=>a==='observe').length>=3);
  assert.equal(f.client.status().state,'completed');assert.equal(f.client.status().completed,1);
  assert.equal(f.requests.at(-1).answer,'8');assert.equal(JSON.stringify(f.client.status()).includes(QUESTION),false);
});
test('invalid hello envelope cannot reach a page action',async()=>{
  for(const bad of [{v:2},{seq:99},{nonce:'wrong'},{mode:'browser_mock'},{poe_send_enabled:false}]) {
    const f=fixture({hostChange:r=>({...r,...bad})});await f.client.start(10);
    assert.equal(f.actions.length,0);assert.equal(f.client.status().state,'failed');
  }
});
test('explicit resume requests the held original job once and performs one submission',async()=>{
  const f=fixture();await f.client.start(10,{resumeUnsubmitted:true});await f.client.step();
  assert.deepEqual(f.requests.map(r=>r.action),['hello','resume_unsubmitted','prepare','submit_intent','submitted','complete']);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);assert.equal(f.client.completed,1);
});
test('denied or empty resume never falls back to claiming or invoking the page',async()=>{
  for(const result of [{ok:false,code:'POE_RESUME_NOT_PROVEN_UNSUBMITTED'},{job:null}]) {
    const f=fixture({hostChange:(r,m)=>m.action==='resume_unsubmitted'?{...r,...result}:r});
    await f.client.start(10,{resumeUnsubmitted:true});await f.client.step();await f.client.step();
    assert.deepEqual(f.requests.map(r=>r.action),['hello','resume_unsubmitted']);
    assert.equal(f.actions.length,0);assert.equal(f.client.state,'failed');
  }
});
test('wrong or missing document identity stops before submission',async()=>{
  for(const documentId of ['changed-document',undefined]) {
    const f=fixture({domChange:(a,r)=>a==='fill'?{...r,documentId}:r});await f.client.start(10);await f.client.step();
    assert.equal(f.actions.includes('submit'),false);assert.equal(f.client.status().code,'POE_DOCUMENT_CHANGED');
  }
});
test('lost intent acknowledgement cannot submit; timeout stops without retries',async()=>{
  const f=fixture({hostChange:(r,m)=>m.action==='submit_intent'?null:r});await f.client.start(10);
  const running=f.client.step();
  for(let i=0;i<30&&!f.requests.some(r=>r.action==='submit_intent');i++)await Promise.resolve();
  const pending=Array.from(f.timers.values()).find(t=>t.ms===10000);assert.ok(pending);pending.fn();await running;
  assert.equal(f.actions.includes('submit'),false);assert.equal(f.requests.filter(r=>r.action==='submit_intent').length,1);
});
test('lost completion acknowledgement never repeats the page submission',async()=>{
  const f=fixture({hostChange:(r,m)=>m.action==='complete'?null:r});await f.client.start(10);const running=f.client.step();
  for(let i=0;i<150&&!f.requests.some(r=>r.action==='complete');i++)await Promise.resolve();
  const pending=Array.from(f.timers.values()).find(t=>t.ms===10000);assert.ok(pending);pending.fn();await running;
  assert.equal(f.actions.filter(a=>a==='submit').length,1);assert.equal(f.requests.filter(r=>r.action==='complete').length,1);
  assert.equal(f.client.completed,0);
});
test('partial answers time out without completion or a second submission',async()=>{
  const f=fixture({domChange:(a,r)=>a==='observe'?{...r,result:{...r.result,complete:false}}:r});
  await f.client.start(10);await f.client.step();
  assert.equal(f.client.code,'POE_ANSWER_TIMED_OUT');assert.equal(f.requests.some(r=>r.action==='complete'),false);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
});
test('changed question association stops after submission and preserves uncertainty',async()=>{
  let count=0;const f=fixture({domChange:(a,r)=>a==='observe'&&++count>1?{...r,result:{...r.result,user_message_id:'message-999'}}:r});
  await f.client.start(10);await f.client.step();assert.equal(f.client.code,'POE_ANSWER_ASSOCIATION_REJECTED');
  assert.equal(f.requests.some(r=>r.action==='complete'),false);assert.equal(f.actions.filter(a=>a==='submit').length,1);
});
test('stop during preparation prevents late continuation from submitting',async()=>{
  let f;f=fixture({domChange:(a,r)=>{if(a==='fill')f.client.stop();return r;}});
  await f.client.start(10);await f.client.step();assert.equal(f.actions.includes('submit'),false);assert.equal(f.client.state,'stopped');
});
test('host exception details are not exposed in popup status',async()=>{
  const f=fixture({hostChange:r=>({...r,ok:false,code:'secret content https://private.example'})});await f.client.start(10);
  assert.equal(f.client.code,'POE_EXECUTION_FAILED');assert.equal(JSON.stringify(f.client.status()).includes('secret'),false);
});
