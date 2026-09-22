import test from 'node:test';
import assert from 'node:assert/strict';
import {completionBrowserFixture} from './attachment_completion_browser_fixture.mjs';

const actions=['intent','selection_permit','selection_result','question_submit','answer_complete'];
function clean(f){
  assert.equal(f.port.disconnects,1);assert.equal(f.port.onMessage.listeners.size,0);
  assert.equal(f.port.onDisconnect.listeners.size,0);assert.equal(f.timers.size,0);
}
for(const stage of ['selection_receipt','after_submit'])
test(`trusted user interruption reports one fixed cause without replay: ${stage}`,async()=>{
  const f=await completionBrowserFixture();let interventions=0;
  const interrupt=()=>{
    interventions++;
    const event=new f.window.Event('keydown',{bubbles:true});
    Object.defineProperty(event,'isTrusted',{value:true});f.input.dispatchEvent(event);
  };
  if(stage==='selection_receipt')f.port.hook=request=>{if(request.action==='selection_result')interrupt();};
  else f.send.addEventListener('click',interrupt);
  try{
    await assert.rejects(f.client.run(f.job.tab_id),{message:'ATTACHMENT_COMPLETION_USER_INTERACTION'});
    const status=f.client.status(),reports=f.port.requests.filter(r=>r.action==='browser_failure');
    assert.equal(interventions,1);assert.equal(reports.length,1);
    assert.equal(status.browser_failure_receipt,'RECORDED');
    assert.equal(reports[0].request.code,'ATTACHMENT_COMPLETION_USER_INTERACTION');
    assert.equal(reports[0].request.phase,stage==='selection_receipt'?'SELECTING':'CLICK_ATTEMPTED');
    assert.equal(reports[0].request.native_requests,stage==='selection_receipt'?3:4);
    assert.equal(reports[0].request.submit_attempted,stage==='after_submit');
    assert.equal(f.native.assignments,1);assert.equal(f.counts.send,stage==='after_submit'?1:0);
    assert.equal(f.port.requests.filter(r=>r.action==='answer_complete').length,0);
    await f.client.cancel();await assert.rejects(f.client.run(f.job.tab_id));
    assert.deepEqual(f.client.status(),status);clean(f);
  }finally{await f.dispose();}
});
test('untrusted key events do not impersonate a user interruption',async()=>{
  const f=await completionBrowserFixture();
  f.port.hook=request=>{if(request.action==='selection_result')f.input.dispatchEvent(new f.window.Event('keydown',{bubbles:true}));};
  try{
    assert.equal((await f.client.run(f.job.tab_id)).state,'RECORDED');
    assert.equal(f.port.requests.filter(r=>r.action==='browser_failure').length,0);
    assert.equal(f.native.assignments,1);assert.equal(f.counts.send,1);clean(f);
  }finally{await f.dispose();}
});
for(const kind of ['known','ordinary','cleanup_changes','lost_ack','bad_ack'])
test(`first page failure persists through terminal diagnostic handling: ${kind}`,async()=>{
  const f=await completionBrowserFixture();
  if(kind==='ordinary')f.native.setSetterHook(()=>{throw Object.assign(new Error('private page detail'),
    {code:'POE_FILE_SELECTION_BYTES_CHANGED'});});
  else f.native.occupy();
  f.setHook(async(details,execute)=>{
    const result=await execute();
    if(kind==='cleanup_changes'&&details.args?.[0]?.action==='cancel'){
      result[0].result.code='POE_FILE_SELECTION_BYTES_CHANGED';result[0].result.phase='OBSERVING';
    }
    return result;
  });
  f.port.hook=(request,reply)=>{
    if(request.action==='browser_failure'){
      if(kind==='lost_ack'){f.port.onDisconnect.emit();return false;}
      if(kind==='bad_ack')reply.receipt.request_sha256='0'.repeat(64);
    }
  };
  try{
    const code=kind==='ordinary'?'ATTACHMENT_PAGE_FAILED':'POE_FILE_SELECTION_INPUT_NOT_EMPTY';
    await assert.rejects(f.client.run(f.job.tab_id),{message:code});
    const status=f.client.status(),reports=f.port.requests.filter(r=>r.action==='browser_failure');
    assert.equal(reports.length,1);assert.equal(reports[0].request.code,code);
    assert.equal(reports[0].request.phase,'SELECTING');assert.equal(reports[0].request.native_requests,2);
    assert.equal(status.browser_failure_receipt,['lost_ack','bad_ack'].includes(kind)?'UNKNOWN':'RECORDED');
    assert.equal(status.code,code);assert.equal(f.counts.send,0);
    assert.deepEqual(f.port.requests.filter(r=>actions.includes(r.action)).map(r=>r.action),['intent','selection_permit']);
    assert.doesNotMatch(JSON.stringify(reports),/private page detail/);
    await f.client.cancel();await assert.rejects(f.client.run(f.job.tab_id));
    assert.deepEqual(f.client.status(),status);clean(f);
  }finally{await f.dispose();}
});
for(const kind of ['unknown_code','wrong_channel','wrong_document','wrong_phase','extra_text'])
test(`untrusted endpoint evidence cannot become a Native diagnostic: ${kind}`,async()=>{
  const f=await completionBrowserFixture();f.native.occupy();
  f.setHook(async(details,execute)=>{
    const result=await execute(),reply=result[0].result;
    if(reply?.ok===false&&details.args?.[0]?.action!=='cancel'){
      if(kind==='unknown_code')reply.code='POE_ARBITRARY_PRIVATE_TEXT';
      if(kind==='wrong_channel')reply.channel='0'.repeat(32);
      if(kind==='wrong_document')result[0].documentId='forged-document';
      if(kind==='wrong_phase')reply.phase='OBSERVING';
      if(kind==='extra_text')reply.message='untrusted webpage text';
    }
    return result;
  });
  try{
    await assert.rejects(f.client.run(f.job.tab_id));
    assert.equal(f.port.requests.filter(r=>r.action==='browser_failure').length,0);
    assert.equal(f.client.status().browser_failure_receipt,'NOT_OBTAINED');
    assert.doesNotMatch(JSON.stringify(f.client.status()),/ARBITRARY_PRIVATE|untrusted webpage text/);
    assert.equal(f.counts.send,0);clean(f);
  }finally{await f.dispose();}
});
test('successful completion has no failure report and retains the single final receipt',async()=>{
  const f=await completionBrowserFixture();
  try{
    assert.equal((await f.client.run(f.job.tab_id)).state,'RECORDED');
    assert.equal(f.port.requests.filter(r=>r.action==='browser_failure').length,0);
    assert.equal(f.native.assignments,1);assert.equal(f.counts.send,1);clean(f);
  }finally{await f.dispose();}
});
