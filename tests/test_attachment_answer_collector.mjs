import assert from 'node:assert/strict';
import test from 'node:test';
import {AttachmentAnswerCollector} from '../extension/attachment-answer-collector.mjs';
import {AttachmentQuestionSubmitter} from '../extension/attachment-question-submitter.mjs';
import {poeAttachmentAnswerDom} from '../extension/poe-attachment-answer-dom.mjs';
import {questionFixture,options} from './attachment_question_fixture.mjs';
import {completionFixture,completeReceipt,postAnswer} from './attachment_completion_fixture.mjs';

test('original-document stable answer creates one completion request without further DOM changes or clicks',async()=>{
  const f=await completionFixture(),before=f.document.documentElement.outerHTML;
  const collector=new AttachmentAnswerCollector(f.collectOptions),status=await collector.collect();
  assert.equal(status.state,'RECORDED');assert.equal(status.completion_intent,'RECORDED');
  assert.equal(status.manual_review_required,false);assert.equal(status.poe_send_enabled,false);assert.equal(status.upload_verified,false);
  assert.equal(f.completionRequests.length,1);assert.equal(f.completionRequests[0].ui.answer,'海星73');
  assert.ok(f.completionRequests[0].observation_interval_ms>=500);assert.equal(f.clickCount,1);
  assert.equal(f.document.documentElement.outerHTML,before);
  await assert.rejects(collector.collect(),/ATTACHMENT_ANSWER_ALREADY_STARTED/);assert.equal(f.completionRequests.length,1);
});

test('a ticket can be taken and consumed only once and a JSON imitation cannot collect',async()=>{
  const f=await completionFixture();assert.throws(()=>f.gate.takeObservation(),/TICKET_UNAVAILABLE/);
  assert.throws(()=>new AttachmentAnswerCollector({...f.collectOptions,ticket:{}}),/TICKET_INVALID/);
  const c=new AttachmentAnswerCollector(f.collectOptions);
  assert.throws(()=>new AttachmentAnswerCollector(f.collectOptions),/TICKET_INVALID/);c.cancel();
});

test('a thrown or unattempted click never yields an observation ticket',async()=>{
  const f=await questionFixture(),gate=new AttachmentQuestionSubmitter(options(f,{click:()=>{throw Error('unknown');}}));
  assert.throws(()=>gate.takeObservation(),/TICKET_UNAVAILABLE/);await assert.rejects(gate.submit());
  assert.throws(()=>gate.takeObservation(),/TICKET_UNAVAILABLE/);assert.equal(gate.status().submit_attempted,true);
});

test('entry may become the first chat URL, but never a different document',async()=>{
  const f=await completionFixture({post:false}),collector=new AttachmentAnswerCollector(f.collectOptions);
  const result=collector.collect();setTimeout(()=>postAnswer(f),30);assert.equal((await result).state,'RECORDED');
});

test('unfinished temporary message IDs are not pinned before both rows complete',async()=>{
  const f=await completionFixture();f.postedUser.id='temporary-user';f.postedAssistant.id='temporary-answer';
  f.postedAssistant.setAttribute('data-complete','false');
  const c=new AttachmentAnswerCollector(f.collectOptions),result=c.collect();
  setTimeout(()=>{f.postedUser.id='message-2001';f.postedAssistant.id='message-2002';f.postedAssistant.setAttribute('data-complete','true');},40);
  assert.equal((await result).state,'RECORDED');assert.equal(f.completionRequests[0].ui.user_message_id,'message-2001');
});

for(const [name,change] of Object.entries({
  'answer':f=>f.postedAnswer.textContent='replacement',
  'assistant ID':f=>f.postedAssistant.id='message-2011',
  'user ID':f=>f.postedUser.id='message-2012',
  'file list':f=>f.postedUser.querySelector('a').remove(),
  'question':f=>f.postedUser.querySelector('p').textContent='different question',
  'completion state':f=>f.postedAssistant.setAttribute('data-complete','false'),
  'chat URL':()=>location.href='https://poe.com/chat/another1234',
  'document identity':f=>f.context.document_id='another-document',
  'main element':f=>{const main=f.document.querySelector('main');main.replaceWith(main.cloneNode(true));},
}))test(`changed ${name} after the first complete read does not reach Native`,async()=>{
  const f=await completionFixture();let reads=0;
  const c=new AttachmentAnswerCollector({...f.collectOptions,inspect:args=>{
    const ui=poeAttachmentAnswerDom(args);if(++reads===1)setTimeout(()=>change(f),20);return ui;
  }});
  await assert.rejects(c.collect());assert.equal(c.status().state,'NEEDS_REVIEW');
  assert.equal(f.completionRequests.length,0);assert.equal(f.clickCount,1);
});

test('wrong model answer is preserved verbatim without rewriting it to a test expectation',async()=>{
  const f=await completionFixture();f.postedAnswer.textContent='山雀28，海星73';
  await new AttachmentAnswerCollector(f.collectOptions).collect();assert.equal(f.completionRequests[0].ui.answer,'山雀28，海星73');
});

test('lost completion acknowledgement stays unknown without repeating the completion request or click',async()=>{
  const f=await completionFixture();let requests=0;
  const c=new AttachmentAnswerCollector({...f.collectOptions,exchange:()=>{requests++;throw Error('private failure');}});
  await assert.rejects(c.collect(),/ATTACHMENT_PAGE_FAILED/);await assert.rejects(c.collect());
  assert.equal(c.status().completion_intent,'UNKNOWN');assert.equal(requests,1);assert.equal(f.clickCount,1);
  assert.equal(JSON.stringify(c.status()).includes('private'),false);
});

test('invalid completion receipt cannot be called a recorded answer',async()=>{
  const f=await completionFixture();const c=new AttachmentAnswerCollector({...f.collectOptions,exchange:async request=>{
    const receipt=await completeReceipt(request);receipt.request_sha256='0'.repeat(64);return receipt;
  }});
  await assert.rejects(c.collect(),/ATTACHMENT_ANSWER_RECEIPT_INVALID/);assert.equal(c.status().completion_intent,'UNKNOWN');
});

test('valid durable receipt remains recorded when navigation happens during its return',async()=>{
  const f=await completionFixture();const c=new AttachmentAnswerCollector({...f.collectOptions,exchange:async request=>{
    const receipt=await completeReceipt(request);location.href='https://poe.com/GPT-5.4-Nano';return receipt;
  }});
  assert.equal((await c.collect()).state,'RECORDED');assert.equal(f.clickCount,1);
});

test('cancellation before Native completion cannot later be revived by another call',async()=>{
  const f=await completionFixture();const c=new AttachmentAnswerCollector(f.collectOptions),running=c.collect();
  c.cancel();await assert.rejects(running,/CANCELLED/);await assert.rejects(c.collect());
  assert.equal(f.completionRequests.length,0);
});

test('a completion exchange that never responds times out without replay',async()=>{
  const f=await completionFixture();let calls=0;
  const c=new AttachmentAnswerCollector({...f.collectOptions,exchange:()=>{calls++;return new Promise(()=>{});},
    schedule:(fn,ms)=>setTimeout(fn,ms===5000?300:ms)});
  await assert.rejects(c.collect(),/TIMEOUT/);assert.equal(calls,1);assert.equal(f.clickCount,1);
});

test('original wall and monotonic deadlines are not restarted for answer collection',async()=>{
  const f=await completionFixture();const c=new AttachmentAnswerCollector({...f.collectOptions,clock:()=>f.selectionReceipt.deadline_ms});
  await assert.rejects(c.collect(),/EXPIRED/);assert.equal(f.completionRequests.length,0);
});

test('original monotonic deadline still expires if the wall clock has barely advanced',async()=>{
  const f=await completionFixture();const c=new AttachmentAnswerCollector({...f.collectOptions,monotonic:()=>performance.now()+31000});
  await assert.rejects(c.collect(),/EXPIRED/);assert.equal(f.completionRequests.length,0);
});

test('pagehide on the original window cancels the collector immediately',async()=>{
  const f=await completionFixture(),c=new AttachmentAnswerCollector(f.collectOptions),running=c.collect();
  f.window.dispatchEvent(new f.window.Event('pagehide'));
  await assert.rejects(running,/CANCELLED/);assert.equal(f.completionRequests.length,0);
});

test('cancellation during completion exchange keeps unknown state even when a valid receipt arrives later',async()=>{
  const f=await completionFixture();let entered,release,request;
  const started=new Promise(resolve=>entered=resolve);
  const c=new AttachmentAnswerCollector({...f.collectOptions,exchange:r=>{request=r;entered();return new Promise(resolve=>release=resolve);}});
  const running=c.collect();await started;c.cancel();await assert.rejects(running,/CANCELLED/);
  release(await completeReceipt(request));await Promise.resolve();assert.equal(c.status().completion_intent,'UNKNOWN');
  assert.equal(c.status().state,'NEEDS_REVIEW');assert.equal(f.clickCount,1);
});

test('maximum Unicode answer is transmitted once and stays within the Native budget',async()=>{
  const f=await completionFixture();f.postedAnswer.textContent='🐋'.repeat(4000);
  await new AttachmentAnswerCollector(f.collectOptions).collect();assert.equal(f.completionRequests[0].ui.answer,f.postedAnswer.textContent);
  assert.ok(Buffer.byteLength(JSON.stringify(f.completionRequests[0]))<30000);
});
