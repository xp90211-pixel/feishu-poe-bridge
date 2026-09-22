import assert from 'node:assert/strict';
import test from 'node:test';
import {runInNewContext} from 'node:vm';
import {poeAttachmentAnswerDom} from '../extension/poe-attachment-answer-dom.mjs';
import {readAttachmentPlainText} from '../extension/attachment-plain-text.mjs';
import {poeAttachmentFollowupDom} from '../extension/attachment-followup-dom.mjs';
import {args,fixture,style,CHAT,prependCollapsedThinking} from './attachment_answer_fixture.mjs';
import {followupFixture,hash} from './attachment_followup_dom_fixture.mjs';

const SENTINEL='SYNTHETIC_THOUGHT_MUST_NOT_BECOME_ANSWER';
const selectable=p=>p.closest('[class^="Message_selectableText__"]');
// Exact tag/attribute shape observed on 2026-09-12; all body text is invented.
function expanded(prose) {
  const t=prependCollapsedThinking(prose),body=document.createElement('blockquote');
  t.arrow.setAttribute('class','-rotate-180');body.className='MarkdownThinkingBlock_content__ULGDI';
  const heading=document.createElement('p'),emphasis=document.createElement('strong'),detail=document.createElement('p');
  emphasis.textContent='Synthetic heading';heading.append(emphasis);detail.textContent=SENTINEL;
  body.append('\n',heading,'\n',detail,'\n');t.root.append(body);
  t.header.click=()=>{throw Error('Reader must not operate Thinking');};
  return {...t,body,heading,emphasis,detail};
}
function serialized(f) {
  return runInNewContext(`(${poeAttachmentAnswerDom.toString()})(JSON.parse(serialized))`,
    {document:f.window.document,location:{href:CHAT},getComputedStyle:globalThis.getComputedStyle,
      URL,serialized:JSON.stringify(args())},{timeout:2000});
}
function results(f) {
  return [poeAttachmentAnswerDom(args()),readAttachmentPlainText(selectable(f.answer),true),serialized(f)];
}
function noLeak(value) {assert.equal(JSON.stringify(value).includes(SENTINEL),false);}
async function submit(f) {
  const call=async(action,extra={})=>{
    const r=await poeAttachmentFollowupDom(action,{...f.args,...extra});
    assert.equal(r.ok,true,r.code);noLeak(r);return r;
  };
  await call('inspect');await call('parameters_open');await call('parameters_read');
  for(const parameter of ['web_search','verbosity','reasoning_effort'])await call('parameters_set',{parameter});
  await call('parameters_read');await call('fill');await call('ready');
  await call('submit',{permit:'f'.repeat(32)});await call('submit',{permit:'f'.repeat(32)});
  return call;
}

for(const bold of [false,true])test(`expanded Thinking returns only the ${bold?'strong':'plain'} external answer in both readers and serialized inspector`,()=>{
  const f=fixture(),t=expanded(f.answer.parentElement);
  if(bold){const e=document.createElement('strong');e.textContent=f.answer.textContent;f.answer.replaceChildren(e);}
  // An aggregate text read would mix the body and answer, or collect thoughts.
  for(const n of [t.root,t.body,f.answer.parentElement])Object.defineProperty(n,'textContent',{
    get(){throw Error('Aggregate Thinking/prose text must not be collected');},configurable:true});
  const before=document.documentElement.outerHTML;
  for(const r of results(f)){assert.equal(r.ok,true,r.code);assert.equal(r.answer??r.text,'海星73');noLeak(r);}
  assert.equal(document.documentElement.outerHTML,before);
});

const changes={
  'missing body with expanded arrow':t=>t.body.remove(),
  'body with collapsed arrow':t=>t.arrow.setAttribute('class','-rotate-90'),
  'unknown body wrapper':t=>{const e=document.createElement('div');e.className=t.body.className;e.append(...t.body.childNodes);t.body.replaceWith(e);},
  'unknown body class':t=>t.body.className='Other_content__x',
  'body attribute':t=>t.body.setAttribute('aria-live','polite'),
  'heading attribute':t=>t.heading.setAttribute('data-extra','1'),
  'emphasis attribute':t=>t.emphasis.setAttribute('aria-hidden','false'),
  'detail attribute':t=>t.detail.setAttribute('id','unknown'),
  'hidden body':t=>t.body.hidden=true,
  'hidden heading':t=>t.heading.style.display='none',
  'hidden detail':t=>t.detail.style.opacity='0',
  'missing heading':t=>t.heading.remove(),
  'extra paragraph':t=>t.body.append(t.detail.cloneNode(true)),
  'reversed body paragraphs':t=>t.body.prepend(t.detail),
  'heading without strong':t=>t.heading.replaceChildren('heading'),
  'mixed heading':t=>t.heading.append('extra text'),
  'nested heading markup':t=>t.emphasis.innerHTML='<em>heading</em>',
  'nested detail markup':t=>t.detail.innerHTML='<a href="https://example.invalid">detail</a>',
  'empty heading':t=>t.emphasis.textContent='',
  'empty detail':t=>t.detail.textContent=' ',
  'unexpected body text':t=>t.body.append('extra text'),
  'unexpected body comment':t=>t.body.append(document.createComment('unknown')),
  'unknown extra control':t=>t.root.append(document.createElement('button')),
  'duplicate Thinking':t=>t.root.after(t.root.cloneNode(true)),
  'nested Thinking':t=>t.body.append(t.root.cloneNode(true)),
  'Thinking after answer':t=>t.root.parentElement.append(t.root),
  'disabled control':t=>t.header.disabled=true,
  'unobserved aria state':t=>t.header.setAttribute('aria-expanded','true'),
};
for(const [label,change] of Object.entries(changes))test(label+' cannot be silently discarded to accept an answer',()=>{
  const f=fixture(),t=expanded(f.answer.parentElement);change(t);const before=document.documentElement.outerHTML;
  for(const r of results(f)){assert.equal(r.ok,false,label);assert.equal(r.answer??r.text,undefined);noLeak(r);}
  assert.equal(document.documentElement.outerHTML,before);
});

test('stylesheet-hidden expanded contents remain rejected without inline attributes',()=>{
  for(const leaf of ['body','heading','emphasis','detail'])for(const hidden of [{display:'none'},{opacity:'0'},{visibility:'hidden'}]) {
    const f=fixture(),t=expanded(f.answer.parentElement);
    globalThis.getComputedStyle=n=>({...style(n),...(n===t[leaf]?hidden:{})});
    for(const r of results(f)){assert.equal(r.ok,false);noLeak(r);}
  }
});

test('body content never substitutes for a missing, hidden, duplicate or rich external answer',()=>{
  for(const change of [f=>f.answer.remove(),f=>f.answer.hidden=true,
    f=>f.answer.after(f.answer.cloneNode(true)),f=>f.answer.innerHTML='<em>海星73</em>',
    f=>f.answer.textContent='',f=>f.answer.textContent='x'.repeat(4001)]) {
    const f=fixture();expanded(f.answer.parentElement);const s=selectable(f.answer);change(f);
    for(const r of [poeAttachmentAnswerDom(args()),serialized(f)]){assert.equal(r.ok,false);noLeak(r);}
    // The shared reader checks structure; text length/completion belongs to its caller.
    noLeak(readAttachmentPlainText(s,true));
  }
});

test('expanded Thinking is not accepted in user questions',()=>{
  const f=fixture();expanded(f.question.parentElement);
  assert.equal(poeAttachmentAnswerDom(args()).ok,false);
  assert.equal(readAttachmentPlainText(selectable(f.question),false).ok,false);
});

test('expanded Thinking cannot establish completion while the answer is streaming',()=>{
  const f=fixture();expanded(f.answer.parentElement);f.assistant.setAttribute('data-complete','false');
  for(const r of [poeAttachmentAnswerDom(args()),serialized(f)]){
    assert.equal(r.ok,true,r.code);assert.equal(r.complete,false);assert.equal(r.answer,undefined);noLeak(r);
  }
});

test('first attachment answer can be expanded before inspecting an unchanged followup history',async()=>{
  const f=followupFixture();expanded(f.answer.parentElement);const before=document.documentElement.outerHTML;
  const r=await poeAttachmentFollowupDom('inspect',f.args);assert.equal(r.ok,true,r.code);noLeak(r);
  assert.equal(document.documentElement.outerHTML,before);assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});

test('expanded completed followup returns the final answer with no additional submit or file event',async()=>{
  const f=followupFixture(),call=await submit(f),pair=f.append(f.args.question,'5');
  expanded(pair.assistant.querySelector('[class^="Prose_prose__"]'));
  const before=document.documentElement.outerHTML,r=await call('observe');
  assert.equal(r.complete,true);assert.equal(r.answer,'5');noLeak(r);
  assert.equal(document.documentElement.outerHTML,before);assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});

test('expanded followup history still rejects changed external answers before another submission',async()=>{
  const f=followupFixture(),pair=f.append('第一次追问','5'),prose=pair.assistant.querySelector('[class^="Prose_prose__"]');
  expanded(prose);f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
    question_hash:hash('第一次追问'),answer_hash:hash('5')});
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,true);
  prose.lastElementChild.textContent='6';
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).code,'POE_HISTORY_CHANGED');
  assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});

test('expanded control changing during history hashing stops before any submit',async()=>{
  const f=followupFixture(),pair=f.append('第一次追问','5'),t=expanded(pair.assistant.querySelector('[class^="Prose_prose__"]'));
  f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
    question_hash:hash('第一次追问'),answer_hash:hash('5')});
  const original=crypto.subtle.digest.bind(crypto.subtle);let calls=0;
  crypto.subtle.digest=async(...a)=>{const v=await original(...a);if(++calls===3)t.body.remove();return v;};
  try{assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).code,'POE_ATTACHMENT_FOLLOWUP_PAGE_CHANGED');}
  finally{crypto.subtle.digest=original;}
  assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});
