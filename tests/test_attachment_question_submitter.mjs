import assert from 'node:assert/strict';
import test from 'node:test';
import {AttachmentQuestionSubmitter} from '../extension/attachment-question-submitter.mjs';
import {questionFixture,permitFor,options} from './attachment_question_fixture.mjs';
import {SAMPLE} from './attachment_answer_fixture.mjs';
import {poeAttachmentDom,attachmentDraftUiMatches} from '../extension/poe-attachment-dom.mjs';

test('rounded draft evidence rejects invalid counts, promoted truth claims and unknown fields before Native',async()=>{
  for(const mutate of [ui=>ui.rounded_size_files=0,ui=>ui.rounded_size_files=2,
    ui=>ui.rounded_size_files=true,ui=>ui.rounded_size_files='1',ui=>delete ui.rounded_size_files,
    ui=>ui.exact_metadata_match=true,ui=>ui.file_bytes_verified=true,ui=>ui.upload_verified=true,
    ui=>ui.context_verified=true,ui=>ui.extra=true,ui=>ui.code='POE_ATTACHMENT_QUESTION_UI_MATCH']){
    const f=await questionFixture([{...SAMPLE,size:65536}]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
    const inspect=args=>{const ui=poeAttachmentDom(args);mutate(ui);return ui;};
    const gate=new AttachmentQuestionSubmitter(options(f,{inspect}));
    await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_DRAFT_MISMATCH/);
    assert.equal(f.requests.length,0);assert.equal(f.clickCount,0);
  }
});

test('rounded count must belong to eligible frozen files and exact UI rejects stray rounding fields',async()=>{
  const f=await questionFixture(),ui=poeAttachmentDom({target_url:f.context.target_url,manifest:f.manifest,expected_question:f.questionText});
  assert.equal(attachmentDraftUiMatches(ui,f.manifest,true),true);
  assert.equal(attachmentDraftUiMatches({...ui,rounded_size_files:0},f.manifest,true),false);
  assert.equal(attachmentDraftUiMatches({...ui,code:'POE_ATTACHMENT_QUESTION_UI_MATCH_ROUNDED_SIZE',
    exact_metadata_match:false,rounded_size_files:1},f.manifest,true),false);
});

test('rounded card altered after the submit intent prevents the single click without asking again',async()=>{
  const f=await questionFixture([{...SAMPLE,size:65536}]);
  const label=f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild;label.textContent=' · 66 kB';
  const gate=new AttachmentQuestionSubmitter(options(f,{exchange:async request=>{
    f.requests.push(request);label.textContent=' · 67 kB';return permitFor(request);
  }}));
  await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_DRAFT_MISMATCH/);
  assert.equal(f.requests.length,1);assert.equal(f.clickCount,0);assert.equal(gate.status().intent_state,'RECORDED');
});

test('fresh whole-file question is clicked once only after a matching committed-intent receipt',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f));
  const before=f.document.documentElement.outerHTML,result=await gate.submit();
  assert.deepEqual(f.trace,['intent','click']);assert.equal(f.clickCount,1);
  assert.equal(result.state,'CLICK_ATTEMPTED');assert.equal(result.submit_attempted,true);
  assert.equal(result.intent_state,'RECORDED');assert.equal(result.manual_review_required,true);
  assert.equal(result.upload_verified,false);assert.equal(result.poe_send_enabled,false);
  assert.equal(result.file_selection_enabled,false);assert.equal(JSON.stringify(result).includes(f.questionText),false);
  assert.equal(f.document.documentElement.outerHTML,before);assert.equal(f.requests[0].ui.question_matched,true);
});

test('changed or absent draft and missing file fail before requesting a send permit',async()=>{
  for(const change of [f=>f.input.value='',f=>f.input.value='other',f=>f.cards[0].remove(),
    f=>f.wrapper.setAttribute('data-replicated-value','stale'),f=>f.send.disabled=true]) {
    const f=await questionFixture();change(f);const gate=new AttachmentQuestionSubmitter(options(f));
    await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_DRAFT_MISMATCH/);
    assert.equal(f.requests.length,0);assert.equal(f.clickCount,0);
  }
});

test('wrong frozen manifest digest does not reach Native or the button',async()=>{
  const f=await questionFixture();f.selectionReceipt.manifest_sha256='0'.repeat(64);
  await assert.rejects(new AttachmentQuestionSubmitter(options(f)).submit(),/ATTACHMENT_QUESTION_MANIFEST_CHANGED/);
  assert.equal(f.requests.length,0);assert.equal(f.clickCount,0);
});

test('the old intent, selection permit or a forged upload claim is not a selection result',async()=>{
  for(const change of [r=>r.code='ATTACHMENT_UPLOAD_INTENT_RECORDED',r=>r.poe_send_enabled=true,
    r=>r.file_cards_observed=false,r=>r.upload_verified=true,r=>r.extra=true]) {
    const f=await questionFixture();change(f.selectionReceipt);
    assert.throws(()=>new AttachmentQuestionSubmitter(options(f)),/ATTACHMENT_QUESTION_SELECTION_INVALID/);
    assert.equal(f.clickCount,0);
  }
});

test('a mismatched or broader submit permit never reaches the button',async()=>{
  for(const change of [r=>r.max_clicks=2,r=>r.poe_send_enabled=false,r=>r.deadline_ms++,r=>r.question_sha256='0'.repeat(64),
    r=>r.request_sha256='0'.repeat(64),r=>r.submit_id=r.selection_id,r=>r.upload_verified=true,r=>r.extra=true]) {
    const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{exchange:async request=>{
      const receipt=await permitFor(request);change(receipt);return receipt;
    }}));
    await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_PERMIT_INVALID/);assert.equal(f.clickCount,0);
  }
});

test('a changed document, route or history during the Native wait prevents clicking',async()=>{
  for(const change of [f=>f.context.document_id='replacement',()=>location.href='https://poe.com/chat/another123',
    f=>f.history.append(f.user)]) {
    const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{exchange:async request=>{
      const receipt=await permitFor(request);change(f);return receipt;
    }}));
    await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_(DOCUMENT|HISTORY)_CHANGED/);assert.equal(f.clickCount,0);
  }
});

test('an external draft edit after commit is retained and never submitted',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{exchange:async request=>{
    const receipt=await permitFor(request);f.input.value='external edit';return receipt;
  }}));
  await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_DRAFT_MISMATCH/);
  assert.equal(f.clickCount,0);assert.equal(f.input.value,'external edit');assert.equal(gate.status().intent_state,'RECORDED');
});

test('lost Native reply keeps unknown intent and never retries through a second object',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{exchange:()=>{throw Error('private text');}}));
  await assert.rejects(gate.submit(),/ATTACHMENT_PAGE_FAILED/);
  assert.equal(gate.status().intent_state,'UNKNOWN');assert.equal(f.clickCount,0);
  await assert.rejects(new AttachmentQuestionSubmitter(options(f)).submit(),/ATTACHMENT_QUESTION_DOCUMENT_ALREADY_USED/);
  assert.equal(f.clickCount,0);assert.equal(JSON.stringify(gate.status()).includes('private'),false);
});

test('cancellation ignores a late valid permit without a button action',async()=>{
  const f=await questionFixture();let release,entered;
  const started=new Promise(resolve=>entered=resolve);
  const gate=new AttachmentQuestionSubmitter(options(f,{exchange:request=>{
    entered();return new Promise(resolve=>release=async()=>resolve(await permitFor(request)));
  }}));
  const running=gate.submit();await started;gate.cancel();await assert.rejects(running,/ATTACHMENT_QUESTION_CANCELLED/);
  await release();await Promise.resolve();assert.equal(f.clickCount,0);
});

test('a nonresponding Native operation is bounded and cannot click after timeout',async()=>{
  let nativeRequests=0;
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{
    exchange:()=>{nativeRequests++;return new Promise(()=>{});},
    // Shorten only the Native wait under test, not preceding digest operations.
    schedule:(fn,ms)=>setTimeout(fn,ms===5000&&nativeRequests?30:ms)}));
  await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_TIMEOUT/);assert.equal(f.clickCount,0);
  assert.equal(nativeRequests,1);
  assert.equal(gate.status().intent_state,'UNKNOWN');assert.equal(gate.status().manual_review_required,true);
});

test('a thrown click is latched before execution and can never be repeated',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{click:()=>{
    f.clickCount++;throw Error('unknown browser outcome');
  }}));
  await assert.rejects(gate.submit(),/ATTACHMENT_PAGE_FAILED/);
  assert.equal(gate.status().submit_attempted,true);assert.equal(gate.status().intent_state,'RECORDED');
  await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_ALREADY_STARTED/);
  await assert.rejects(new AttachmentQuestionSubmitter(options(f)).submit(),/ATTACHMENT_QUESTION_DOCUMENT_ALREADY_USED/);
  assert.equal(f.clickCount,1);
});

test('two simultaneous calls issue at most one request and one click',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f));
  const result=await Promise.allSettled([gate.submit(),gate.submit()]);
  assert.equal(result.filter(r=>r.status==='fulfilled').length,1);assert.equal(f.requests.length,1);assert.equal(f.clickCount,1);
});

test('new object cannot reuse a selection while the first object is waiting for Native',async()=>{
  const f=await questionFixture();let release,entered;const started=new Promise(resolve=>entered=resolve);
  const gate=new AttachmentQuestionSubmitter(options(f,{exchange:request=>{
    entered();return new Promise(resolve=>release=async()=>resolve(await permitFor(request)));
  }}));
  const pending=gate.submit();await started;
  await assert.rejects(new AttachmentQuestionSubmitter(options(f)).submit(),/ATTACHMENT_QUESTION_DOCUMENT_ALREADY_USED/);
  await release();await pending;assert.equal(f.clickCount,1);
});

test('expiry after the reply prevents clicking and does not renew the old deadline',async()=>{
  const f=await questionFixture();let wall=Date.now();
  const gate=new AttachmentQuestionSubmitter(options(f,{clock:()=>wall,exchange:async request=>{
    const receipt=await permitFor(request);wall=f.selectionReceipt.deadline_ms;return receipt;
  }}));
  await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_EXPIRED/);assert.equal(f.clickCount,0);
});

test('caller mutation of copied question options cannot change the frozen request',async()=>{
  const f=await questionFixture(),opts=options(f),gate=new AttachmentQuestionSubmitter(opts);
  opts.manifest.files[0].name='changed.txt';opts.selectionReceipt.selection_id='9'.repeat(32);opts.question='different';
  await gate.submit();assert.equal(f.requests[0].selection_id,'2'.repeat(32));assert.equal(f.clickCount,1);
});

test('a nonempty history hash cannot opt into this first-turn execution gate',async()=>{
  const f=await questionFixture();f.context.history_sha256='0'.repeat(64);
  assert.throws(()=>new AttachmentQuestionSubmitter(options(f)),/ATTACHMENT_QUESTION_FIRST_TURN_REQUIRED/);
});

test('a question gate requires a parameter preparation source',async()=>{
  const f=await questionFixture(),opts=options(f);delete opts.preparation;
  assert.throws(()=>new AttachmentQuestionSubmitter(opts),/ATTACHMENT_QUESTION_PREPARATION_REQUIRED/);
  assert.equal(f.clickCount,0);
});

test('incomplete, mismatched or broader preparation never requests a Native permit',async()=>{
  for(const change of [p=>p.panel_closed=false,p=>p.selection_id='9'.repeat(32),p=>p.question_sha256='0'.repeat(64),
    p=>p.deadline_ms++,p=>p.poe_send_enabled=true,p=>p.upload_verified=true,p=>p.parameters.web_search=0,
    p=>p.parameter_version=0,p=>p.extra=true]) {
    const f=await questionFixture();change(f.preparationProof);const gate=new AttachmentQuestionSubmitter(options(f));
    await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_PREPARATION_INVALID/);
    assert.equal(f.requests.length,0);assert.equal(f.clickCount,0);
  }
});

test('changing parameter readback after Native commits prevents a click',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{exchange:async request=>{
    const permit=await permitFor(request);f.preparationProof.parameters.web_search=true;return permit;
  }}));
  await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_PREPARATION_CHANGED/);
  assert.equal(gate.status().intent_state,'RECORDED');assert.equal(f.clickCount,0);
});

test('a submit permit for a different preparation cannot authorize a click',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{exchange:async request=>{
    const permit=await permitFor(request);permit.preparation_sha256='0'.repeat(64);return permit;
  }}));
  await assert.rejects(gate.submit(),/ATTACHMENT_QUESTION_PERMIT_INVALID/);assert.equal(f.clickCount,0);
});
