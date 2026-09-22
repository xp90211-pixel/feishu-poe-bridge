import assert from 'node:assert/strict';
import test from 'node:test';
import {OwnerTextClient,validTextJob} from '../extension/poe-text-client.mjs';
import {prepareTextPage} from '../extension/poe-text-navigation.mjs';
const ENTRY='https://poe.com/GPT-5.4-Nano';
function fixture({hostChange=r=>r,domChange=(a,r)=>r,navigation=async()=>{},parametersEnabled=false}={}) {
  let now=1000,listener,disconnected,next=0;const requests=[],actions=[],trace=[],timers=new Map();
  const job={mode:'poe_owner_text',task_id:'a'.repeat(32),lease:'b'.repeat(32),deadline_ms:181000,bot_id:'GPT-5.4-Nano',entry_url:ENTRY,target_url:ENTRY,question:'任意普通问题',history:[]};
  const replies={hello:{session:'c'.repeat(32),run_id:'d'.repeat(32),max_messages:20,expires_at:86401},
    claim:{job,available:true,blocked:false},resume_unsubmitted:{job,available:true,blocked:false},prepare:{prepared:true},
    submit_intent:{permit:'e'.repeat(32)},submitted:{submitted:true},complete:{completed:true},fail:{held:true}};
  if(parametersEnabled) {
    job.parameters={web_search:false,verbosity:'low',reasoning_effort:'none'};job.parameter_version=3;
    replies.hello.parameter_support=true;replies.parameters_checked={parameters_verified:true};
  }
  const port={onMessage:{addListener(fn){listener=fn;}},onDisconnect:{addListener(fn){disconnected=fn;}},disconnect(){},
    postMessage(m){requests.push(m);trace.push('host:'+m.action);const r=hostChange({v:4,ok:true,nonce:m.nonce,seq:m.seq,mode:'poe_owner_text',poe_send_enabled:true,...replies[m.action]},m);if(r!==null)queueMicrotask(()=>listener(r));}};
  const client=new OwnerTextClient({connect:()=>port,preparePage:navigation,clock:()=>now,nonce:()=>crypto.randomUUID(),parametersEnabled,
    invoke:async(tab,doc,action,args)=>{actions.push(action);trace.push('dom:'+action);const parameterProof=parametersEnabled?{parameters:job.parameters,parameter_version:job.parameter_version}:{};
      const result={guard:{ok:true,url:ENTRY},inspect:{ok:true,target_url:ENTRY,history_hash:'f'.repeat(64),empty_draft:true},fill:{ok:true},
      parameters_open:{ok:true,opening:true},parameters_set:{ok:true,applied:true},parameters_read:{ok:true,panel_ready:true,verified:true,...parameterProof},
      ready:{ok:true,target_url:ENTRY,question:job.question,send_enabled:true,...parameterProof},submit:{ok:true,clicked:true},cancel:{ok:true},
      observe:{ok:true,submitted:true,complete:true,chat_url:'https://poe.com/chat/synthetic1234',user_message_id:'message-101',assistant_message_id:'message-102',answer:'真实文字',data_complete:true}}[action];
      return domChange(action,{documentId:'synthetic-document',result},args);},
    schedule(fn,ms){const id=++next;timers.set(id,{fn,ms});return id;},cancel:id=>timers.delete(id),pause:async ms=>{now+=ms;}});
  return {client,job,replies,requests,actions,trace,timers,disconnect:()=>disconnected()};
}
test('ordinary text permits varied questions but never foreign URLs routes malformed history or modes',()=>{
  const f=fixture();assert.equal(validTextJob(f.job,1000),true);
  for(const patch of [{mode:'poe_text_test'},{question:'x'.repeat(2001)},{question:'\ud800'},{question:'a\0b'},
    {target_url:'https://evil.test/'},{target_url:'https://poe.com/chat/old12345'},{reply_chat_id:'leak'},{deadline_ms:999999},{history:[{}]}])assert.equal(validTextJob({...f.job,...patch},1000),false);
});
test('successful task sends once, persists intent, and stays ready for further owner messages',async()=>{
  const f=fixture();await f.client.start(10);await f.client.step();
  assert.deepEqual(f.requests.map(r=>r.action),['hello','claim','prepare','submit_intent','submitted','complete']);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);assert.equal(f.client.completed,1);assert.equal(f.client.state,'ready');
  assert.equal(JSON.stringify(f.client.status()).includes(f.job.question),false);
});
test('exhausted or blocked queue stops without page operations',async()=>{
  for(const change of [{job:null,available:false,blocked:false},{job:null,available:true,blocked:true}]) {
    const f=fixture({hostChange:(r,m)=>m.action==='claim'?{...r,...change}:r});await f.client.start(10);await f.client.step();
    assert.equal(f.actions.length,0);assert.equal(f.client.port,null);
  }
});
test('wrong protocol or invalid budget hello never reaches the page',async()=>{
  for(const change of [{v:3},{max_messages:99},{expires_at:0},{mode:'poe_text_test'}]) {
    const f=fixture({hostChange:r=>({...r,...change})});await f.client.start(10);assert.equal(f.client.state,'failed');assert.equal(f.actions.length,0);
  }
});
test('navigation failure and wrong document notify host and never submit',async()=>{
  const cases=[{navigation:async()=>{throw Object.assign(Error('draft'),{code:'POE_DRAFT_NOT_EMPTY'});}},
    {domChange:(a,r)=>a==='fill'?{...r,documentId:'changed'}:r}];
  for(const change of cases){const f=fixture(change);await f.client.start(10);await f.client.step();assert.equal(f.actions.includes('submit'),false);assert.equal(f.requests.at(-1).action,'fail');}
});
test('transient page loading only retries read-only inspection',async()=>{
  let reads=0;const f=fixture({domChange:(a,r)=>a==='inspect'&&++reads<3?{...r,result:{ok:false,code:'POE_PAGE_LOADING'}}:r});
  await f.client.start(10);await f.client.step();assert.equal(reads,3);assert.equal(f.actions.filter(a=>a==='submit').length,1);
});
test('explicit resume has no automatic claim fallback and resumes only once',async()=>{
  const f=fixture();await f.client.start(10,{resumeUnsubmitted:true});await f.client.step();
  assert.equal(f.requests[1].action,'resume_unsubmitted');assert.equal(f.client.claimAction,'claim');
  const g=fixture({hostChange:(r,m)=>m.action==='resume_unsubmitted'?{...r,ok:false,code:'POE_RESUME_NOT_PROVEN_UNSUBMITTED'}:r});
  await g.client.start(10,{resumeUnsubmitted:true});await g.client.step();assert.equal(g.actions.length,0);assert.equal(g.requests.length,2);
});
test('lost intent acknowledgement cannot click, and lost completion cannot resend',async()=>{
  for(const missing of ['submit_intent','complete']) {
    const f=fixture({hostChange:(r,m)=>m.action===missing?null:r});await f.client.start(10);const running=f.client.step();
    for(let i=0;i<200&&!f.requests.some(r=>r.action===missing);i++)await Promise.resolve();
    const timer=Array.from(f.timers.values()).find(t=>t.ms===10000);assert.ok(timer);timer.fn();await running;
    assert.equal(f.actions.filter(a=>a==='submit').length,missing==='complete'?1:0);assert.equal(f.requests.filter(r=>r.action===missing).length,1);
  }
});
test('partial answers time out and are never sent as completed results',async()=>{
  const f=fixture({domChange:(a,r)=>a==='observe'?{...r,result:{...r.result,complete:false}}:r});await f.client.start(10);await f.client.step();
  assert.equal(f.client.code,'POE_ANSWER_TIMED_OUT');assert.equal(f.requests.some(r=>r.action==='complete'),false);assert.equal(f.requests.at(-1).action,'fail');
});

test('visible send failure after intent reports review and stops without clicking again or accepting a late answer',async()=>{
  const f=fixture({domChange:(a,r)=>a==='observe'?{...r,result:{ok:false,code:'POE_SEND_FAILURE_VISIBLE'}}:r});
  await f.client.start(10);await f.client.step();
  assert.equal(f.client.code,'POE_SEND_FAILURE_VISIBLE');assert.equal(f.client.state,'failed');
  assert.deepEqual(f.requests.map(r=>r.action),['hello','claim','prepare','submit_intent','fail']);
  assert.equal(f.requests.at(-1).code,'POE_SEND_FAILURE_VISIBLE');
  assert.equal(f.actions.filter(a=>a==='submit').length,1);assert.equal(f.client.completed,0);
  const count=f.requests.length;await f.client.step();assert.equal(f.requests.length,count);assert.equal(f.client.port,null);
});
test('stop during a pending DOM action prevents late submission',async()=>{
  let f;f=fixture({domChange:(a,r)=>{if(a==='fill')f.client.stop();return r;}});await f.client.start(10);await f.client.step();assert.equal(f.actions.includes('submit'),false);
});

test('host IDs bind only after a completed answer settles, ignoring provisional IDs',async()=>{
  let reads=0,submittedAt=0;
  const f=fixture({domChange:(a,r)=>a==='observe'?{...r,result:{...r.result,complete:++reads>3,user_message_id:reads<=3?'message-1234567':'message-496300000001'}}:r,
    hostChange:(r,m)=>{if(m.action==='submitted')submittedAt=reads;return r;}});
  await f.client.start(10);await f.client.step();
  assert.equal(f.client.completed,1);assert.ok(submittedAt>=6);
  assert.equal(f.requests.find(r=>r.action==='submitted').user_message_id,'message-496300000001');
  assert.equal(f.requests.filter(r=>r.action==='submitted').length,1);assert.equal(f.actions.filter(a=>a==='submit').length,1);
});

test('an unfinished answer never persists a provisional question ID',async()=>{
  const f=fixture({domChange:(a,r)=>a==='observe'?{...r,result:{...r.result,complete:false}}:r});
  await f.client.start(10);await f.client.step();
  assert.equal(f.client.code,'POE_ANSWER_TIMED_OUT');assert.equal(f.requests.some(r=>r.action==='submitted'),false);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
});

test('parameter capability and exact typed job are required without downgrade',async()=>{
  const f=fixture({parametersEnabled:true});assert.equal(validTextJob(f.job,1000,true),true);
  for(const patch of [{parameters:{...f.job.parameters,web_search:0}},{parameters:{...f.job.parameters,verbosity:'short'}},
    {parameters:{...f.job.parameters,reasoning_effort:'extreme'}},{parameter_version:true},{parameter_version:0}])assert.equal(validTextJob({...f.job,...patch},1000,true),false);
  assert.equal(validTextJob(f.job,1000),false);
  for(const parameter_support of [undefined,false,'true']) {
    const g=fixture({parametersEnabled:true,hostChange:r=>({...r,parameter_support})});await g.client.start(10);
    assert.equal(g.client.code,'POE_TEXT_GATEWAY_UPDATE_REQUIRED');assert.equal(g.actions.length,0);
  }
});
test('parameter UI happens after durable prepare and checked readback happens before filling and intent',async()=>{
  const f=fixture({parametersEnabled:true});await f.client.start(10);await f.client.step();
  assert.deepEqual(f.requests[0].capabilities,['poe_parameters_v1']);
  assert.equal(f.client.completed,1);
  const order=['host:prepare','dom:parameters_open','dom:parameters_set','host:parameters_checked','dom:fill','dom:ready','host:submit_intent','dom:submit','host:complete'];
  for(let i=1;i<order.length;i++)assert.ok(f.trace.indexOf(order[i])>f.trace.indexOf(order[i-1]),f.trace.join(','));
  assert.equal(f.actions.filter(a=>a==='parameters_set').length,3);
  assert.deepEqual(f.requests.find(r=>r.action==='submit_intent').parameters,f.job.parameters);
});
test('readback mismatch or wrong version never fills or submits a question',async()=>{
  for(const change of [{parameters:{web_search:true,verbosity:'low',reasoning_effort:'none'}},{parameter_version:4}]) {
    const f=fixture({parametersEnabled:true,domChange:(a,r)=>a==='parameters_read'?{...r,result:{...r.result,...change}}:r});
    await f.client.start(10);await f.client.step();assert.equal(f.actions.includes('fill'),false);assert.equal(f.actions.includes('submit'),false);
    assert.equal(f.requests.at(-1).action,'fail');
  }
});
test('changed parameters at ready or a lost checked acknowledgement cannot send',async()=>{
  const f=fixture({parametersEnabled:true,domChange:(a,r)=>a==='ready'?{...r,result:{...r.result,parameters:{web_search:true,verbosity:'low',reasoning_effort:'none'}}}:r});
  await f.client.start(10);await f.client.step();assert.equal(f.actions.includes('submit'),false);
  const g=fixture({parametersEnabled:true,hostChange:(r,m)=>m.action==='parameters_checked'?null:r});await g.client.start(10);
  const running=g.client.step();
  for(let i=0;i<300&&!g.requests.some(r=>r.action==='parameters_checked');i++)await Promise.resolve();
  const timer=Array.from(g.timers.values()).find(t=>t.ms===10000);assert.ok(timer);timer.fn();await running;
  assert.equal(g.actions.includes('fill'),false);assert.equal(g.actions.includes('submit'),false);
});
test('panel closing waits do not repeat parameter mutations or a successful send',async()=>{
  let waiting=0;
  const f=fixture({parametersEnabled:true,domChange:(a,r)=>a==='submit'&&++waiting<=3?{...r,result:{ok:true,clicked:false,closing:true}}:r});
  await f.client.start(10);await f.client.step();assert.equal(f.client.completed,1);
  assert.equal(waiting,4);assert.equal(f.actions.filter(a=>a==='parameters_set').length,3);
  assert.equal(f.requests.filter(r=>r.action==='submit_intent').length,1);
});

test('a parameter panel stalled by an inactive tab is foregrounded before the first open and completes once',async()=>{
  const tab={id:10,url:ENTRY,active:false,status:'complete'},updates=[];
  const f=fixture({parametersEnabled:true,
    navigation:(tabId,target,guard,current)=>prepareTextPage({tabId,target,guard,current,getTab:async()=>({...tab}),
      updateTab:async(id,patch)=>{updates.push({id,...patch});Object.assign(tab,patch);},pause:async()=>{}}),
    domChange:(action,result)=>action==='parameters_read'&&!tab.active?
      {...result,result:{ok:true,panel_ready:false,verified:false}}:result});
  await f.client.start(10);await f.client.step();
  assert.deepEqual(updates,[{id:10,active:true}]);assert.equal(f.client.completed,1);
  assert.equal(f.actions.filter(a=>a==='parameters_open').length,1);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.equal(f.requests.filter(r=>r.action==='submit_intent').length,1);
});

test('a hidden window after tab activation stops before durable preparation and never resends',async()=>{
  const f=fixture({parametersEnabled:true,domChange:(action,result)=>action==='inspect'?
    {...result,result:{ok:false,code:'POE_PAGE_NOT_VISIBLE'}}:result});
  await f.client.start(10);await f.client.step();await f.client.step();
  assert.equal(f.client.code,'POE_PAGE_NOT_VISIBLE');
  assert.equal(f.actions.filter(a=>a==='inspect').length,60);
  assert.deepEqual(f.requests.map(r=>r.action),['hello','claim','fail']);
  for(const action of ['parameters_open','fill','submit'])assert.equal(f.actions.includes(action),false);
});

test('tab activation can precede DOM visibility; initial inspection waits before any page mutation',async()=>{
  const tab={id:10,url:ENTRY,active:false,status:'complete'},updates=[];let reads=0;
  const f=fixture({parametersEnabled:true,
    navigation:(tabId,target,guard,current)=>prepareTextPage({tabId,target,guard,current,getTab:async()=>({...tab}),
      updateTab:async(id,patch)=>{updates.push({id,...patch});Object.assign(tab,patch);},pause:async()=>{}}),
    domChange:(action,result)=>action==='inspect'&&++reads<=3?
      {...result,result:{ok:false,code:'POE_PAGE_NOT_VISIBLE'}}:result});
  await f.client.start(10);await f.client.step();
  assert.deepEqual(updates,[{id:10,active:true}]);assert.equal(reads,4);assert.equal(f.client.completed,1);
  assert.equal(f.actions.filter(a=>a==='parameters_open').length,1);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.equal(f.requests.filter(r=>r.action==='claim').length,1);
  assert.equal(f.requests.filter(r=>r.action==='submit_intent').length,1);
  assert.deepEqual(f.trace.slice(0,f.trace.indexOf('host:prepare')).filter(a=>a.startsWith('dom:')&&a!=='dom:guard'),Array(4).fill('dom:inspect'));
});

test('loading and visibility waits share one bound and preserve the last readiness reason',async()=>{
  let reads=0;
  const f=fixture({domChange:(action,result)=>action==='inspect'?
    {...result,result:{ok:false,code:++reads%2?'POE_PAGE_LOADING':'POE_PAGE_NOT_VISIBLE'}}:result});
  await f.client.start(10);await f.client.step();
  assert.equal(reads,60);assert.equal(f.client.code,'POE_PAGE_NOT_VISIBLE');
  assert.deepEqual(f.requests.map(r=>r.action),['hello','claim','fail']);
  assert.equal(f.actions.includes('fill'),false);
});

test('cancellation or the job deadline during visibility waiting cannot prepare or submit later',async()=>{
  for(const reason of ['cancel','deadline']) {
    const f=fixture({domChange:(action,result)=>action==='inspect'?
      {...result,result:{ok:false,code:'POE_PAGE_NOT_VISIBLE'}}:result});
    let pauses=0;const pause=f.client.pause;
    f.client.pause=async ms=>{pauses++;if(reason==='cancel')f.client.stop();await pause(ms);};
    if(reason==='deadline')f.job.deadline_ms=3250;
    await f.client.start(10);await f.client.step();await f.client.step();
    assert.equal(pauses,1);assert.equal(f.actions.filter(a=>a==='inspect').length,1);
    assert.equal(f.client.code,reason==='cancel'?'STOPPED':'POE_ANSWER_TIMED_OUT');
    for(const action of ['prepare','submit_intent','complete'])assert.equal(f.requests.some(r=>r.action===action),false);
  }
});

test('a draft, navigation or page block appearing during visibility waiting fails without another wait',async()=>{
  for(const code of ['POE_DRAFT_NOT_EMPTY','POE_PAGE_CHANGED','POE_PAGE_BLOCKED']) {
    let reads=0;
    const f=fixture({domChange:(action,result)=>action==='inspect'?
      {...result,result:{ok:false,code:++reads===1?'POE_PAGE_NOT_VISIBLE':code}}:result});
    await f.client.start(10);await f.client.step();
    assert.equal(reads,2);assert.equal(f.client.code,code);
    assert.deepEqual(f.requests.map(r=>r.action),['hello','claim','fail']);
    assert.equal(f.actions.includes('fill'),false);
  }
});

test('visibility loss after initial inspection still stops without retrying parameters, fill or submission',async()=>{
  for(const blockedAction of ['parameters_open','parameters_read','parameters_set','fill','ready','submit']) {
    const f=fixture({parametersEnabled:true,domChange:(action,result)=>action===blockedAction?
      {...result,result:{ok:false,code:'POE_PAGE_NOT_VISIBLE'}}:result});
    await f.client.start(10);await f.client.step();await f.client.step();
    assert.equal(f.client.code,'POE_PAGE_NOT_VISIBLE');
    assert.equal(f.actions.filter(a=>a===blockedAction).length,1);
    assert.equal(f.requests.filter(r=>r.action==='claim').length,1);
    assert.equal(f.requests.at(-1).action,'fail');
    assert.equal(f.requests.some(r=>r.action==='complete'),false);
    assert.equal(f.actions.filter(a=>a==='submit').length,blockedAction==='submit'?1:0);
  }
});
