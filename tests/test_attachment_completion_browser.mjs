import test from 'node:test';
import assert from 'node:assert/strict';
import {completionBrowserFixture} from './attachment_completion_browser_fixture.mjs';

const actions=['intent','selection_permit','selection_result','question_submit','answer_complete'];
test('generated bundle waits through the observed initial popover before its single question',async()=>{
  const f=await completionBrowserFixture();let timer;
  f.opener.addEventListener('click',()=>{
    if(f.opener.getAttribute('aria-expanded')!=='true')return;
    f.panel.setAttribute('data-status','initial');
    timer=setTimeout(()=>{
      assert.equal(f.counts.checkbox,0);assert.equal(f.counts.select,0);assert.equal(f.counts.fill,0);
      f.panel.setAttribute('data-status','open');
    },150);
  });
  try{assert.equal((await f.client.run(f.job.tab_id)).state,'RECORDED');
    assert.deepEqual(f.port.requests.filter(r=>actions.includes(r.action)).map(r=>r.action),actions);
    assert.equal(f.native.assignments,1);assert.equal(f.counts.open,1);assert.equal(f.counts.close,1);
    assert.equal(f.counts.send,1);assert.equal(f.port.requests.at(-1).request.ui.answer,'海星73');
  }finally{clearTimeout(timer);await f.dispose();}
});
test('the generated page bundle handles native checkbox activation without duplicate selection or submit',async()=>{
  const f=await completionBrowserFixture({nativeCheckboxEvents:true});
  try {
    assert.equal((await f.client.run(f.job.tab_id)).state,'RECORDED');
    assert.deepEqual(f.port.requests.filter(r=>actions.includes(r.action)).map(r=>r.action),actions);
    assert.equal(f.native.assignments,1);assert.equal(f.counts.checkbox,1);assert.equal(f.counts.send,1);
    assert.equal(f.port.requests.at(-1).request.ui.answer,'海星73');
  }finally{await f.dispose();}
});
function clean(f){
  assert.equal(f.port.disconnects,1);assert.equal(f.port.onMessage.listeners.size,0);assert.equal(f.port.onDisconnect.listeners.size,0);
  assert.equal(f.timers.size,0);assert.equal(f.client.status().poe_send_enabled,false);assert.equal(f.client.status().upload_verified,false);
}

for(const [kind,code,assignments] of [
  ['occupied','POE_FILE_SELECTION_INPUT_NOT_EMPTY',0],
  ['changed','POE_FILE_SELECTION_BYTES_CHANGED',1],
  ['invalid-list','POE_FILE_INPUT_LIST_INVALID',1],
  ['exception','ATTACHMENT_PAGE_FAILED',1],
])test(`selection failure diagnostic survives page cleanup: ${kind}`,async()=>{
  const f=await completionBrowserFixture();
  if(kind==='occupied')f.native.occupy();
  else f.native.setSetterHook((_input,list)=>{
    if(kind==='exception')throw Object.assign(new Error('synthetic private setter detail'),
      {code:'POE_FILE_SELECTION_BYTES_CHANGED'}); // Unbranded exception must remain generic.
    if(kind==='invalid-list'){
      while(list.values.length<4)list.values.push(new File(['synthetic'],'extra.txt'));
      return;
    }
    const file=list.values[0];
    list.values[0]=new File(['z'.repeat(file.size)],file.name,{type:file.type,lastModified:0});
  });
  try {
    await assert.rejects(f.client.run(f.job.tab_id),{message:code});
    assert.equal(f.client.status().code,code);assert.equal(f.client.status().page_cleanup,'CONFIRMED');clean(f);
    assert.equal(f.native.assignments,assignments);assert.equal(f.native.events.length,0);
    assert.equal(f.counts.send,0);assert.equal(f.document.querySelector('textarea').value,'');
    assert.deepEqual(f.port.requests.filter(r=>actions.includes(r.action)).map(r=>r.action),['intent','selection_permit']);
    await f.client.cancel();await assert.rejects(f.client.run(f.job.tab_id),/ALREADY_STARTED/);
    assert.equal(f.client.status().code,code);assert.equal(f.native.assignments,assignments);
    assert.doesNotMatch(JSON.stringify(f.client.status()),/synthetic private setter detail/);clean(f);
  }finally{await f.dispose();}
});
test('known acceptance refusal is exposed as its fixed code before any page action',async()=>{
  const f=await completionBrowserFixture();f.port.hook=(request,reply)=>{
    if(request.action==='hello'){
      for(const key of Object.keys(reply))delete reply[key];
      Object.assign(reply,{v:9,ok:false,mode:'attachment_answer_completion_preview',poe_send_enabled:false,
        file_selection_enabled:false,code:'POE_TEXT_POLICY_INVALID_OR_EXPIRED'});
    }
  };
  try{await assert.rejects(f.client.run(f.job.tab_id),/POE_TEXT_POLICY_INVALID_OR_EXPIRED/);
    clean(f);assert.equal(f.calls.length,0);assert.equal(f.native.assignments,0);
  }finally{await f.dispose();}
});

test('unknown Native error fields and arbitrary details are not copied into diagnostics',async()=>{
  const f=await completionBrowserFixture();f.port.hook=(request,reply)=>{
    if(request.action==='hello'){
      for(const key of Object.keys(reply))delete reply[key];
      Object.assign(reply,{v:9,ok:false,mode:'attachment_answer_completion_preview',poe_send_enabled:false,
        file_selection_enabled:false,code:'ATTACHMENT_ACCEPTANCE_CASE_INVALID',detail:'synthetic private detail'});
    }
  };
  try{await assert.rejects(f.client.run(f.job.tab_id),/ATTACHMENT_PAGE_CLIENT_HOST_REJECTED/);
    clean(f);assert.doesNotMatch(JSON.stringify(f.client.status()),/private/);assert.equal(f.calls.length,0);
  }finally{await f.dispose();}
});

for(const code of ['ATTACHMENT_UPLOAD_GRANT_EXPIRED','ATTACHMENT_UPLOAD_GRANT_INVALID',
  'ATTACHMENT_BATCH_EXPIRED','ATTACHMENT_GATEWAY_STALE'])test(`candidate refusal preserves ${code} without touching the page`,async()=>{
  const f=await completionBrowserFixture();f.port.hook=(request,reply)=>{
    if(request.action==='candidate'){
      for(const key of Object.keys(reply))delete reply[key];
      Object.assign(reply,{v:9,ok:false,mode:'attachment_answer_completion_preview',poe_send_enabled:false,
        file_selection_enabled:false,code});
    }
  };
  try{
    await assert.rejects(f.client.run(f.job.tab_id),new RegExp('^Error: '+code+'$'));
    assert.equal(f.client.status().code,code);clean(f);
    assert.deepEqual(f.port.requests.map(request=>request.action),['hello','candidate']);
    assert.equal(f.calls.length,0);assert.equal(f.native.assignments,0);assert.equal(f.counts.send,0);
  }finally{await f.dispose();}
});

test('an unlisted Native code is replaced with the generic refusal',async()=>{
  const f=await completionBrowserFixture();f.port.hook=(request,reply)=>{
    if(request.action==='candidate'){
      for(const key of Object.keys(reply))delete reply[key];
      Object.assign(reply,{v:9,ok:false,mode:'attachment_answer_completion_preview',poe_send_enabled:false,
        file_selection_enabled:false,code:'ATTACHMENT_UPLOAD_GRANT_EXPIRED_PRIVATE_DETAIL'});
    }
  };
  try{
    await assert.rejects(f.client.run(f.job.tab_id),/ATTACHMENT_PAGE_CLIENT_HOST_REJECTED/);clean(f);
    assert.doesNotMatch(JSON.stringify(f.client.status()),/PRIVATE_DETAIL/);assert.equal(f.calls.length,0);
  }finally{await f.dispose();}
});

test('v9 browser client and actual page bundle keep one original document through first chat and final Native close',async()=>{
  const f=await completionBrowserFixture();
  try {
    const result=await f.client.run(f.job.tab_id);assert.equal(result.state,'RECORDED');
    assert.equal(result.page_cleanup,'CONFIRMED');clean(f);
    assert.deepEqual(f.port.requests.slice(-5).map(r=>r.action),actions);assert.equal(f.native.assignments,1);assert.equal(f.counts.send,1);
    assert.equal(f.port.requests.at(-1).request.ui.answer,'海星73');
    for(const call of f.calls.slice(1))assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
    await assert.rejects(f.client.run(f.job.tab_id),/ALREADY_STARTED/);assert.equal(f.port.disconnects,1);
  }finally{await f.dispose();}
});

test('page acknowledges a submit permit promptly and polls an answer arriving after five seconds',async()=>{
  const f=await completionBrowserFixture({delayAnswer:5200});
  try {assert.equal((await f.client.run(f.job.tab_id)).state,'RECORDED');clean(f);assert.equal(f.counts.send,1);}
  finally{await f.dispose();}
});

for(const action of actions)test(`Native disconnect at ${action} never replays the action or advances the pipeline`,async()=>{
  const f=await completionBrowserFixture();f.port.hook=request=>{
    if(request.action===action){f.port.onDisconnect.emit();return false;}
  };
  try {
    await assert.rejects(f.client.run(f.job.tab_id));clean(f);
    assert.deepEqual(f.port.requests.filter(r=>actions.includes(r.action)).map(r=>r.action),actions.slice(0,actions.indexOf(action)+1));
    assert.equal(f.counts.send,action==='answer_complete'?1:0);
    assert.ok(f.native.assignments<=1);await assert.rejects(f.client.run(f.job.tab_id));
  }finally{await f.dispose();}
});

test('an invalid final receipt remains unconfirmed despite expected Native EOF',async()=>{
  const f=await completionBrowserFixture();f.port.hook=(request,reply)=>{
    if(request.action==='answer_complete')reply.receipt.request_sha256='0'.repeat(64);
  };
  try {
    await assert.rejects(f.client.run(f.job.tab_id),/ATTACHMENT_ANSWER_RECEIPT_INVALID/);clean(f);assert.equal(f.counts.send,1);
    assert.equal(f.port.requests.at(-1).action,'answer_complete');
  }
  finally{await f.dispose();}
});

test('same URL document replacement never receives a tab-only injection fallback',async()=>{
  const f=await completionBrowserFixture();let replaced=false;
  f.port.hook=r=>{if(r.action==='selection_permit')replaced=true;};
  f.setHook(async(details,execute)=>{const result=await execute();if(replaced)result[0].documentId='replacement';return result;});
  try {
    await assert.rejects(f.client.run(f.job.tab_id));clean(f);assert.equal(f.client.status().page_cleanup,'UNCONFIRMED');
    assert.equal(f.counts.send,0);for(const call of f.calls.slice(1))assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
  }finally{await f.dispose();}
});

test('navigation to a chat before Native grants submission stops without a click',async()=>{
  const f=await completionBrowserFixture();f.port.hook=r=>{if(r.action==='question_submit')f.location.href='https://poe.com/chat/replacement1234';};
  try {await assert.rejects(f.client.run(f.job.tab_id));clean(f);assert.equal(f.counts.send,0);}
  finally{await f.dispose();}
});

test('a second run call cannot cancel the first active owner',async()=>{
  const f=await completionBrowserFixture();
  try {
    const first=f.client.run(f.job.tab_id);await assert.rejects(f.client.run(f.job.tab_id),/ALREADY_STARTED/);
    assert.equal((await first).state,'RECORDED');clean(f);assert.equal(f.counts.send,1);
  }finally{await f.dispose();}
});

test('a foreign frozen parameter version fails before byte transfer',async()=>{
  const f=await completionBrowserFixture();f.port.hook=(r,reply)=>{if(r.action==='start')reply.job.parameter_version++;};
  try {
    await assert.rejects(f.client.run(f.job.tab_id),/JOB_CHANGED/);clean(f);assert.equal(f.native.assignments,0);
    assert.equal(f.port.requests.at(-1).action,'start');
  }finally{await f.dispose();}
});

test('empty Native queue exits without injecting a page endpoint or touching any file',async()=>{
  const f=await completionBrowserFixture();f.port.hook=(r,reply)=>{if(r.action==='candidate')reply.candidate=null;};
  try {assert.equal((await f.client.run(f.job.tab_id)).state,'EMPTY');clean(f);assert.equal(f.calls.length,0);assert.equal(f.native.assignments,0);}
  finally{await f.dispose();}
});

test('a changed page channel closes the original receiver before selecting any file',async()=>{
  const f=await completionBrowserFixture();let changed=false;
  f.setHook(async(details,execute)=>{
    if(!changed&&details.args?.[0]?.action==='frame'){changed=true;details.args[0].channel='0'.repeat(32);}
    return execute();
  });
  try {
    await assert.rejects(f.client.run(f.job.tab_id));clean(f);assert.equal(f.native.assignments,0);
    assert.equal(f.port.requests.filter(r=>actions.includes(r.action)).length,0);
  }finally{await f.dispose();}
});

test('a duplicate page receipt cannot grant another selection or start a question',async()=>{
  const f=await completionBrowserFixture();let duplicated=false;
  f.setHook(async(details,execute)=>{
    const result=await execute();
    if(!duplicated&&details.args?.[0]?.receipt?.format==='attachment_file_selection_permit_v1'){
      duplicated=true;return execute();
    }
    return result;
  });
  try {
    await assert.rejects(f.client.run(f.job.tab_id));clean(f);assert.equal(f.counts.send,0);assert.ok(f.native.assignments<=1);
    assert.deepEqual(f.port.requests.filter(r=>actions.includes(r.action)).map(r=>r.action),['intent','selection_permit']);
  }finally{await f.dispose();}
});

test('page request action substitution cannot restart an earlier Native stage',async()=>{
  const f=await completionBrowserFixture();
  f.setHook(async(details,execute)=>{
    const result=await execute(),reply=result[0].result;
    if(reply.request?.action==='question_submit')reply.request.action='intent';return result;
  });
  try {
    await assert.rejects(f.client.run(f.job.tab_id),/REQUEST_BINDING_INVALID/);clean(f);assert.equal(f.counts.send,0);
    assert.deepEqual(f.port.requests.filter(r=>actions.includes(r.action)).map(r=>r.action),actions.slice(0,3));
  }finally{await f.dispose();}
});

test('missing v9 completion capability is rejected before any page inspection or task claim',async()=>{
  const f=await completionBrowserFixture();f.port.hook=(r,reply)=>{if(r.action==='hello')reply.capabilities.pop();};
  try {
    await assert.rejects(f.client.run(f.job.tab_id),/CAPABILITY_INVALID/);clean(f);assert.equal(f.calls.length,0);
    assert.equal(f.port.requests.length,1);
  }finally{await f.dispose();}
});

test('a false page upload-success flag cannot be used as a valid protocol response',async()=>{
  const f=await completionBrowserFixture();
  f.setHook(async(details,execute)=>{const result=await execute();
    if(details.args?.[0]?.action==='take_request')result[0].result.upload_verified=true;return result;});
  try {await assert.rejects(f.client.run(f.job.tab_id),/RESPONSE_INVALID/);clean(f);assert.equal(f.native.assignments,0);}
  finally{await f.dispose();}
});

test('losing the page acknowledgement after a committed answer never repeats the Native completion',async()=>{
  const f=await completionBrowserFixture({schedule:(fn,ms)=>setTimeout(fn,ms===5000?300:ms),unschedule:clearTimeout});
  f.setHook(async(details,execute)=>{
    const result=await execute();
    if(details.args?.[0]?.receipt?.format==='attachment_answer_complete_receipt_v1')return new Promise(()=>{});
    return result;
  });
  try {
    await assert.rejects(f.client.run(f.job.tab_id),/TIMEOUT/);clean(f);
    assert.equal(f.port.requests.filter(r=>r.action==='answer_complete').length,1);assert.equal(f.counts.send,1);
    assert.equal(f.client.status().page_cleanup,'CONFIRMED');
  }finally{await f.dispose();}
});
