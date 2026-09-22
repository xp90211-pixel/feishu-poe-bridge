import assert from 'node:assert/strict';
import test from 'node:test';
import {poeAttachmentFollowupDom} from '../extension/attachment-followup-dom.mjs';
import {poeTextDom} from '../extension/poe-text-dom.mjs';
import {poeAttachmentAnswerDom} from '../extension/poe-attachment-answer-dom.mjs';
import {validTextJob} from '../extension/poe-text-client.mjs';
import {invokeAttachmentFollowup} from '../extension/attachment-followup-browser.mjs';
import {followupFixture,hash} from './attachment_followup_dom_fixture.mjs';
import {prependCollapsedThinking} from './attachment_answer_fixture.mjs';

async function prepare(f){
  const call=async(action,extra={})=>{const r=await poeAttachmentFollowupDom(action,{...f.args,...extra});assert.equal(r.ok,true,JSON.stringify(r));return r;};
  const inspected=await call('inspect');await call('parameters_open');await call('parameters_read');
  for(const parameter of ['web_search','verbosity','reasoning_effort'])await call('parameters_set',{parameter});
  await call('parameters_read');await call('fill');return {call,inspected,ready:await call('ready')};
}

test('first continuation checks file history, freezes evidence, and submits once without a file event',async()=>{
  const f=followupFixture(),{call,inspected,ready}=await prepare(f);
  assert.deepEqual(inspected.attachment_evidence,ready.attachment_evidence);
  assert.equal((await call('submit',{permit:'f'.repeat(32)})).closing,true);
  assert.equal((await call('submit',{permit:'f'.repeat(32)})).clicked,true);
  f.append(f.args.question,'继续答案');const result=await call('observe');
  assert.equal(result.answer,'继续答案');assert.equal(result.complete,true);
  assert.equal((await poeAttachmentFollowupDom('submit',{...f.args,permit:'f'.repeat(32)})).ok,false);
  assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});
test('multiple completed followups keep the original attachment in the first turn',async()=>{
  const f=followupFixture();f.append('第一条追问','第一条答案');
  const turn={user_message_id:'message-2001',assistant_message_id:'message-2002',question_hash:hash('第一条追问'),answer_hash:hash('第一条答案')};
  f.args.history.push(turn);const {call}=await prepare(f);
  await call('submit',{permit:'f'.repeat(32)});await call('submit',{permit:'f'.repeat(32)});
  f.append(f.args.question,'第二条答案','message-2003','message-2004');assert.equal((await call('observe')).answer,'第二条答案');
  assert.equal(f.strip.children.length,1);assert.equal(f.fileEvents(),0);
});
test('normal text routine cannot accept a followup commitment without the attachment guard',async()=>{
  const f=followupFixture();assert.equal((await poeTextDom('inspect',f.args)).code,'POE_ATTACHMENT_FOLLOWUP_ADAPTER_REQUIRED');
});
test('original collapsed Thinking header is excluded only by the strict attachment reader',async()=>{
  const f=followupFixture();prependCollapsedThinking(f.answer.parentElement);
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,true);
  f.assistant.querySelector('[class^="MarkdownThinkingBlock_root__"]').append(document.createTextNode('extra body'));
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,false);
});
test('completed followup excludes the observed collapsed Thinking header and keeps the exact answer',async()=>{
  const f=followupFixture(),{call}=await prepare(f);
  await call('submit',{permit:'f'.repeat(32)});await call('submit',{permit:'f'.repeat(32)});
  const pair=f.append(f.args.question,'5');
  const control=prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]'));
  control.header.click=()=>{throw Error('Must not expand Thinking');};
  const before=document.documentElement.outerHTML,result=await call('observe');
  assert.equal(result.complete,true);assert.equal(result.answer,'5');
  assert.equal(JSON.stringify(result).includes('Thinking'),false);
  assert.equal(document.documentElement.outerHTML,before);
  assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});
test('a completed Thinking answer can be verified as history before the next followup',async()=>{
  const f=followupFixture();const pair=f.append('第一条追问','5');
  prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]'));
  f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
    question_hash:hash('第一条追问'),answer_hash:hash('5')});
  const {call}=await prepare(f);
  await call('submit',{permit:'f'.repeat(32)});await call('submit',{permit:'f'.repeat(32)});
  const next=f.append(f.args.question,'11','message-2003','message-2004');
  prependCollapsedThinking(next.assistant.querySelector('[class^="Prose_prose__"]'));
  assert.equal((await call('observe')).answer,'11');
  assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});
test('a continuation layout failure retains its fixed diagnostic and cannot become an answer',async()=>{
  const f=followupFixture(),{call}=await prepare(f);
  await call('submit',{permit:'f'.repeat(32)});await call('submit',{permit:'f'.repeat(32)});
  const pair=f.append(f.args.question,'5');
  prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]')).root.append('unrecognized body');
  const result=await poeAttachmentFollowupDom('observe',f.args);
  assert.equal(result.ok,false);assert.equal(result.code,'POE_ATTACHMENT_FOLLOWUP_LAYOUT_UNRECOGNIZED');
  assert.equal(result.answer,undefined);assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});
test('unknown, expanded, hidden and moved followup controls remain rejected',async()=>{
  const changes=[t=>t.root.append('extra body'),t=>t.header.append('extra label'),
    t=>t.label.textContent='Unknown control',t=>t.header.setAttribute('aria-expanded','true'),
    t=>t.arrow.classList.remove('-rotate-90'),t=>t.header.disabled=true,t=>t.label.style.opacity='0',
    t=>t.path.setAttribute('aria-hidden','true'),t=>t.root.setAttribute('inert',''),
    t=>t.root.after(t.root.cloneNode(true)),t=>t.root.parentElement.append(t.root)];
  for(const change of changes) {
    const f=followupFixture(),pair=f.append('第一条追问','5');
    const control=prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]'));
    change(control);
    f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
      question_hash:hash('第一条追问'),answer_hash:hash('5')});
    const before=document.documentElement.outerHTML,r=await poeAttachmentFollowupDom('inspect',f.args);
    assert.equal(r.code,'POE_ATTACHMENT_FOLLOWUP_LAYOUT_UNRECOGNIZED',String(change));
    assert.equal(document.documentElement.outerHTML,before);assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
  }
});
test('Thinking does not relax user text, rich answer, hidden paragraph or wrapper checks',async()=>{
  for(const kind of ['user','rich','hidden','extra wrapper text','duplicate paragraph']) {
    const f=followupFixture(),pair=f.append('第一条追问','5');
    const prose=pair.assistant.querySelector('[class^="Prose_prose__"]');
    prependCollapsedThinking(kind==='user'?pair.user.querySelector('[class^="Prose_prose__"]'):prose);
    if(kind==='rich')prose.querySelector('p').innerHTML='<b>5</b>';
    if(kind==='hidden')prose.querySelector('p').hidden=true;
    if(kind==='extra wrapper text')prose.parentElement.append('unexpected text');
    if(kind==='duplicate paragraph')prose.append(prose.querySelector('p').cloneNode(true));
    f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
      question_hash:hash('第一条追问'),answer_hash:hash('5')});
    assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).code,'POE_ATTACHMENT_FOLLOWUP_LAYOUT_UNRECOGNIZED',kind);
    assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
  }
});
test('incomplete Thinking answer cannot establish completion or leak its header',async()=>{
  const f=followupFixture(),{call}=await prepare(f);
  await call('submit',{permit:'f'.repeat(32)});await call('submit',{permit:'f'.repeat(32)});
  const pair=f.append(f.args.question,'5');prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]'));
  pair.assistant.setAttribute('data-complete','false');
  const pending=await call('observe');assert.equal(pending.complete,false);assert.equal(pending.answer,undefined);
  pair.assistant.setAttribute('data-complete','true');assert.equal((await call('observe')).answer,'5');
  assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});
test('a changed Thinking answer hash is rejected before preparing the next question',async()=>{
  const f=followupFixture(),pair=f.append('第一条追问','6');
  prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]'));
  f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
    question_hash:hash('第一条追问'),answer_hash:hash('5')});
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).code,'POE_HISTORY_CHANGED');
  assert.equal(f.clicks(),0);assert.equal(f.input.value,'');
});
test('a continuation control changing during hashing preserves the page-change diagnostic',async()=>{
  const f=followupFixture(),pair=f.append('第一条追问','5');
  const t=prependCollapsedThinking(pair.assistant.querySelector('[class^="Prose_prose__"]'));
  f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
    question_hash:hash('第一条追问'),answer_hash:hash('5')});
  const original=crypto.subtle.digest.bind(crypto.subtle);let calls=0;
  crypto.subtle.digest=async(...args)=>{const value=await original(...args);if(++calls===3)t.root.remove();return value;};
  try{assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).code,'POE_ATTACHMENT_FOLLOWUP_PAGE_CHANGED');}
  finally{crypto.subtle.digest=original;}
  assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});
for(const [label,change] of Object.entries({
  'missing card':f=>f.strip.replaceChildren(),
  'changed name':f=>f.cards[0].setAttribute('alt','different.txt'),
  'changed size':f=>f.cards[0].querySelector('[class^="FileInfo_metadata__"]').append('changed'),
  'changed original question':f=>f.question.textContent='different question',
  'changed original answer':f=>f.answer.textContent='different answer',
  'missing original question':f=>f.user.remove(),
  'changed original id':f=>f.user.id='message-9999',
  'incomplete origin':f=>f.assistant.setAttribute('data-complete','false'),
  'other conversation':()=>location.href='https://poe.com/chat/other1234',
  'hidden origin':f=>f.user.setAttribute('hidden',''),
  'foreign dialog':()=>{const e=document.createElement('div');e.setAttribute('role','dialog');document.body.append(e);},
  'new attachment draft':f=>{Object.defineProperty(f.upload,'files',{value:[{}]});},
  'different history':f=>f.args.history[0].answer_hash='f'.repeat(64),
}))test(label+' blocks before any question or upload',async()=>{
  const f=followupFixture();change(f);assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,false,label);
  assert.equal(f.clicks(),0);assert.equal(f.input.value,'');assert.equal(f.fileEvents(),0);
});
test('attachment disappearing after prepare never gets a submit click',async()=>{
  const f=followupFixture();await prepare(f);f.cards[0].remove();
  assert.equal((await poeAttachmentFollowupDom('submit',{...f.args,permit:'f'.repeat(32)})).ok,false);assert.equal(f.clicks(),0);
});
test('a card changing while text hashes yield is rechecked before any mutation',async()=>{
  const f=followupFixture(),{call}=await prepare(f);
  const original=crypto.subtle.digest.bind(crypto.subtle);let count=0;
  crypto.subtle.digest=async(...args)=>{const result=await original(...args);if(++count===3)f.cards[0].setAttribute('alt','changed.txt');return result;};
  try{assert.equal((await poeAttachmentFollowupDom('submit',{...f.args,permit:'f'.repeat(32)})).ok,false);}
  finally{crypto.subtle.digest=original;}
  assert.equal(f.clicks(),0);
});
test('unrecorded turn or an attachment on a later turn cannot be adopted',async()=>{
  const f=followupFixture();const row=f.append('foreign question','foreign answer').user;row.append(f.strip.cloneNode(true));
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,false);
});
test('plain first-turn attachment inspector retains its two-row restriction',()=>{
  const f=followupFixture();f.append('later','answer');const a=f.args.attachment_followup;
  assert.equal(poeAttachmentAnswerDom({chat_url:a.chat_url,question:a.question,manifest:a.manifest,prior:null}).ok,false);
});
test('client exact contract rejects a followup on a different history, origin or document shape',()=>{
  const f=followupFixture(),job={...f.args,mode:'poe_owner_text',lease:'e'.repeat(32),deadline_ms:Date.now()+10000,
    bot_id:'GPT-5.4-Nano',entry_url:'https://poe.com/GPT-5.4-Nano'};
  assert.equal(validTextJob(job,Date.now(),true),true);
  for(const field of ['origin_task_id','document_id','history']){
    const changed=structuredClone(job);changed.attachment_followup[field]=null;assert.equal(validTextJob(changed,Date.now(),true),false);}
});
test('browser dispatch rejects other tabs/documents before any injection',async()=>{
  const f=followupFixture();let calls=0;const api={scripting:{executeScript:async()=>{calls++;}}};
  await assert.rejects(invokeAttachmentFollowup(api,11,null,'inspect',f.args));
  await assert.rejects(invokeAttachmentFollowup(api,10,'replacement','inspect',f.args));assert.equal(calls,0);
});
