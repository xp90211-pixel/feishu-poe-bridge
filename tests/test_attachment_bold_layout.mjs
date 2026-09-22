import assert from 'node:assert/strict';
import test from 'node:test';
import {runInNewContext} from 'node:vm';
import {poeAttachmentAnswerDom} from '../extension/poe-attachment-answer-dom.mjs';
import {readAttachmentPlainText} from '../extension/attachment-plain-text.mjs';
import {poeAttachmentFollowupDom} from '../extension/attachment-followup-dom.mjs';
import {args,fixture,style,CHAT,prependCollapsedThinking} from './attachment_answer_fixture.mjs';
import {followupFixture,hash} from './attachment_followup_dom_fixture.mjs';

// The strong-only paragraph was observed in original Chrome on 2026-09-12.
// Combining it with an attachment fixture does not claim attachment live success.
function bold(paragraph) {
  assert.equal(paragraph.localName,'p');assert.match(paragraph.parentElement.className,/\bProse_prose__/);
  const strong=document.createElement('strong');strong.textContent=paragraph.textContent;
  paragraph.replaceChildren(strong);return strong;
}
const selectable=p=>p.closest('[class^="Message_selectableText__"]');
async function submit(f) {
  const call=async(action,extra={})=>{
    const result=await poeAttachmentFollowupDom(action,{...f.args,...extra});
    assert.equal(result.ok,true,JSON.stringify(result));return result;
  };
  await call('inspect');await call('parameters_open');await call('parameters_read');
  for(const parameter of ['web_search','verbosity','reasoning_effort'])await call('parameters_set',{parameter});
  await call('parameters_read');await call('fill');await call('ready');
  await call('submit',{permit:'f'.repeat(32)});assert.equal((await call('submit',{permit:'f'.repeat(32)})).clicked,true);
  return call;
}

test('one visible strong paragraph is read as text without changing the first attachment answer',()=>{
  const f=fixture();bold(f.answer);const before=document.documentElement.outerHTML;
  const result=poeAttachmentAnswerDom(args());assert.equal(result.ok,true,result.code);
  assert.equal(result.answer,'海星73');assert.equal(result.complete,true);
  assert.equal(document.documentElement.outerHTML,before);
  assert.deepEqual(readAttachmentPlainText(selectable(f.answer),true),{ok:true,text:'海星73'});
});

test('serialized first-turn inspector retains the same strong grammar without imports',()=>{
  const f=fixture();bold(f.answer);
  const result=runInNewContext(`(${poeAttachmentAnswerDom.toString()})(JSON.parse(serialized))`,
    {document:f.window.document,location:{href:CHAT},getComputedStyle:style,URL,serialized:JSON.stringify(args())},{timeout:2000});
  assert.equal(result.ok,true,result.code);assert.equal(result.answer,'海星73');
});

test('strong answer and observed collapsed Thinking remain separate read-only structures',()=>{
  const f=fixture();bold(f.answer);const control=prependCollapsedThinking(f.answer.parentElement);
  control.header.click=()=>{throw Error('Must not expand Thinking');};
  const result=poeAttachmentAnswerDom(args());assert.equal(result.ok,true,result.code);
  assert.equal(result.answer,'海星73');assert.equal(JSON.stringify(result).includes('Thinking'),false);
  assert.equal(readAttachmentPlainText(selectable(f.answer),true).text,'海星73');
});

test('user question emphasis is not admitted by the assistant-only grammar',()=>{
  const f=fixture();bold(f.question);
  assert.equal(poeAttachmentAnswerDom(args()).code,'POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED');
  assert.equal(readAttachmentPlainText(selectable(f.question),false).ok,false);
});

test('mixed nested linked duplicate and lookalike emphasis stay unsupported in both readers',()=>{
  const variants=['<b>海星73</b>','<strong><em>海星73</em></strong>',
    '<strong>海星</strong>73','<strong>海星</strong><strong>73</strong>',
    '<a href="https://example.invalid"><strong>海星73</strong></a>',
    '<span><strong>海星73</strong></span>','<strong>海星73<br></strong>'];
  for(const markup of variants){
    const f=fixture();f.answer.innerHTML=markup;
    assert.equal(poeAttachmentAnswerDom(args()).code,'POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED',markup);
    assert.equal(readAttachmentPlainText(selectable(f.answer),true).ok,false,markup);
  }
});

test('attributes hidden emphasis and hidden ancestors cannot enter the narrow observed format',()=>{
  for(const change of [e=>e.hidden=true,e=>e.setAttribute('aria-hidden','false'),e=>e.setAttribute('data-extra','1'),
    e=>e.style.display='none',e=>e.style.opacity='0',e=>e.parentElement.hidden=true]) {
    const f=fixture();change(bold(f.answer));
    assert.equal(poeAttachmentAnswerDom(args()).ok,false);
    assert.equal(readAttachmentPlainText(selectable(f.answer),true).ok,false);
  }
});

test('strong cannot hide extra paragraphs or unknown Thinking bodies',()=>{
  for(const kind of ['paragraph','thinking']) {
    const f=fixture();bold(f.answer);
    if(kind==='paragraph')f.answer.after(document.createElement('p'));
    else prependCollapsedThinking(f.answer.parentElement).root.append('unrecognized body');
    assert.equal(poeAttachmentAnswerDom(args()).ok,false);
    assert.equal(readAttachmentPlainText(selectable(f.answer),true).ok,false);
  }
});

test('stylesheet-hidden strong content is rejected even without element attributes',()=>{
  for(const hidden of [{display:'none'},{visibility:'hidden'},{contentVisibility:'hidden'},{opacity:'0'}]) {
    const f=fixture(),strong=bold(f.answer);
    globalThis.getComputedStyle=node=>({...style(node),...(node===strong?hidden:{})});
    assert.equal(strong.attributes.length,0);
    assert.equal(poeAttachmentAnswerDom(args()).ok,false);
    assert.equal(readAttachmentPlainText(selectable(f.answer),true).ok,false);
  }
});

test('strong preserves existing empty oversized and control-character answer rejection',()=>{
  for(const text of ['', ' ', 'x'.repeat(4001), 'a\u0000b']) {
    const f=fixture();f.answer.textContent=text;bold(f.answer);
    assert.equal(poeAttachmentAnswerDom(args()).code,'POE_ATTACHMENT_ANSWER_TEXT_INVALID');
  }
});

test('strong first attachment answer remains valid history for the first followup',async()=>{
  const f=followupFixture();bold(f.answer);
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,true);
  f.answer.firstElementChild.textContent='changed';
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,false);
  assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});

test('completed strong followup is returned once without another file event',async()=>{
  const f=followupFixture(),call=await submit(f),pair=f.append(f.args.question,'5');
  bold(pair.assistant.querySelector('[class^="Prose_prose__"] > p'));const before=document.documentElement.outerHTML;
  const result=await call('observe');assert.equal(result.complete,true);assert.equal(result.answer,'5');
  assert.equal(document.documentElement.outerHTML,before);
  assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});

test('strong followup history is checked before the next question and rejects changed text',async()=>{
  const f=followupFixture(),pair=f.append('第一次追问','5');bold(pair.assistant.querySelector('[class^="Prose_prose__"] > p'));
  f.args.history.push({user_message_id:pair.user.id,assistant_message_id:pair.assistant.id,
    question_hash:hash('第一次追问'),answer_hash:hash('5')});
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,true);
  pair.assistant.querySelector('strong').textContent='6';
  assert.equal((await poeAttachmentFollowupDom('inspect',f.args)).ok,false);
  assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});

test('unfinished strong followup cannot become a completed answer',async()=>{
  const f=followupFixture(),call=await submit(f),pair=f.append(f.args.question,'5');
  bold(pair.assistant.querySelector('[class^="Prose_prose__"] > p'));pair.assistant.setAttribute('data-complete','false');
  const result=await call('observe');assert.equal(result.complete,false);assert.equal(result.answer,undefined);
  assert.equal(f.clicks(),1);assert.equal(f.fileEvents(),0);
});
