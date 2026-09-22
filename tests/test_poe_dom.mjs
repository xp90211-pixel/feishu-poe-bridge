import assert from 'node:assert/strict';
import test from 'node:test';
import {parseHTML} from 'linkedom';
import {poeDom} from '../extension/poe-dom.mjs';
const ENTRY='https://poe.com/GPT-5.4-Nano';
const QUESTION='3+5 等于几？只回复数字，不要联网搜索。';
const args={task_id:'a'.repeat(32),question:QUESTION};
// Reduced fixture reconstructed from observed DOM, with synthetic message IDs.
function fixture() {
  const {window}=parseHTML(`<main><p>New chat</p><h2>GPT-5.4-Nano</h2><section id="messages"></section>
    <textarea placeholder="Message"></textarea><button aria-label="Send message" disabled></button></main>`);
  globalThis.document=window.document; globalThis.HTMLTextAreaElement=window.HTMLTextAreaElement;
  globalThis.Event=window.Event; globalThis.location={href:ENTRY};
  globalThis.getComputedStyle=element=>({display:element.style.display||'block'});
  delete globalThis.__feishuPoeTextTestV1;
  const input=document.querySelector('textarea'), send=document.querySelector('button');
  input.addEventListener('input',()=>{send.disabled=input.value.length===0;});
  let clicks=0;
  send.addEventListener('click',()=>{clicks++; input.value='';send.disabled=true;});
  return {input,send,clicks:()=>clicks};
}
function node({id='message-101',role='user',text=QUESTION,complete='true',copy=true,follow=true}={}) {
  const element=document.createElement('div');element.className='ChatMessage_chatMessage__xkgHx';element.id=id;
  if(complete!==null)element.setAttribute('data-complete',complete);
  element.innerHTML=`<div class="${role==='user'?'ChatMessage_rightSideMessageWrapper__r0roB':'Message_leftSideMessageBubble__VPdk6'}">
    <div class="Message_selectableText__SQ8WH"></div>${copy?'<button aria-label="Copy message"></button>':''}
    ${role==='assistant'&&follow?'<button aria-label="Follow up"></button>':''}</div>`;
  element.querySelector('.Message_selectableText__SQ8WH').textContent=text;
  document.getElementById('messages').append(element);return element;
}
function submit() {
  assert.equal(poeDom('inspect',args).ok,true);
  assert.equal(poeDom('fill',args).ok,true);
  assert.equal(poeDom('ready',args).send_enabled,true);
  assert.equal(poeDom('submit',{...args,permit:'b'.repeat(32)}).clicked,true);
}
function pair(answer='8') {
  location.href='https://poe.com/chat/synthetic1234';
  node();return node({id:'message-102',role:'assistant',text:answer});
}
test('fresh document sends once; completed answer is read from DOM, not calculated',()=>{
  const f=fixture();submit();pair('八');
  const r=poeDom('observe',args);
  assert.equal(r.answer,'八');assert.equal(r.complete,true);assert.equal(r.data_complete,true);
  assert.equal(r.user_message_id,'message-101');assert.equal(r.assistant_message_id,'message-102');
  assert.equal(poeDom('submit',{...args,permit:'b'.repeat(32)}).ok,false);assert.equal(f.clicks(),1);
});
test('off-site URL is rejected before any page read',()=>{
  for(const href of ['https://poe.com.evil.test/GPT-5.4-Nano','http://poe.com/GPT-5.4-Nano','https://user@poe.com/GPT-5.4-Nano',ENTRY+'?q=1']) {
    globalThis.location={href};globalThis.document={querySelector(){throw Error('read forbidden');}};
    assert.equal(poeDom('inspect',args).code,'POE_URL_REJECTED');
  }
});
test('mounted modal under display:none does not block a complete authorized workflow',()=>{
  const f=fixture();
  document.body.insertAdjacentHTML('beforeend','<div style="display:none"><div role="alertdialog" aria-modal="true">Synthetic closed dialog</div></div>');
  submit();pair();assert.equal(poeDom('observe',args).complete,true);assert.equal(f.clicks(),1);
});
test('visible empty dialogs and even hidden challenge frames remain hard stops',()=>{
  for(const html of ['<div role="alertdialog" style="width:0;height:0"></div>',
    '<div style="display:none"><iframe title="captcha challenge"></iframe></div>']) {
    const f=fixture();document.body.insertAdjacentHTML('beforeend',html);
    assert.equal(poeDom('inspect',args).code,'POE_PAGE_BLOCKED');
    assert.equal(poeDom('fill',args).code,'POE_PAGE_BLOCKED');assert.equal(f.clicks(),0);
  }
});
test('existing chat, draft, wrong bot, blocked page and wrong question never click',()=>{
  const changes=[()=>node(),()=>{document.querySelector('textarea').value='my draft';},
    ()=>{document.querySelector('h2').textContent='Other bot';},()=>{document.body.insertAdjacentHTML('beforeend','<div role="dialog">Challenge</div>');}];
  for(const change of changes){const f=fixture();change();assert.equal(poeDom('inspect',args).ok,false);assert.equal(poeDom('fill',args).ok,false);assert.equal(f.clicks(),0);}
  const f=fixture();assert.equal(poeDom('fill',{...args,question:'Unapproved'}).ok,false);assert.equal(f.clicks(),0);
});
test('foreign draft or messages arriving after preparation stop submission',()=>{
  for(const change of [()=>{document.querySelector('textarea').value='changed';},()=>node()]) {
    const f=fixture();assert.equal(poeDom('fill',args).ok,true);change();
    assert.equal(poeDom('submit',{...args,permit:'b'.repeat(32)}).ok,false);assert.equal(f.clicks(),0);
  }
});
test('cancel cannot reset the irreversible click latch',()=>{
  const f=fixture();submit();poeDom('cancel',args);
  location.href=ENTRY;document.querySelector('textarea').value='';
  assert.equal(poeDom('inspect',args).ok,false);assert.equal(poeDom('fill',args).ok,false);
  assert.equal(poeDom('submit',{...args,permit:'b'.repeat(32)}).ok,false);assert.equal(f.clicks(),1);
});
test('partial response needs explicit completion and both observed completion controls',()=>{
  for(const change of [e=>e.setAttribute('data-complete','false'),e=>e.removeAttribute('data-complete'),
    e=>e.querySelector('[aria-label="Follow up"]').remove(),e=>e.querySelector('[aria-label="Copy message"]').disabled=true]) {
    fixture();submit();const e=pair();change(e);const r=poeDom('observe',args);assert.equal(r.submitted,true);assert.equal(r.complete,false);assert.equal(r.answer,undefined);
  }
});
test('matching text is insufficient with wrong order, IDs or extra messages',()=>{
  for(const change of [()=>{document.querySelector('.Message_selectableText__SQ8WH').textContent='old question';},
    ()=>{document.querySelectorAll('.ChatMessage_chatMessage__xkgHx')[1].id='message-101';},
    ()=>node({id:'message-103',role:'assistant',text:'extra'}),
    ()=>{document.getElementById('messages').prepend(document.getElementById('message-102'));}]) {
    fixture();submit();pair();change();assert.equal(poeDom('observe',args).ok,false);
  }
});
test('changed user message identity and lost extension state stop observation',()=>{
  fixture();submit();pair();assert.equal(poeDom('observe',args).ok,true);
  document.getElementById('message-101').id='message-201';assert.equal(poeDom('observe',args).code,'POE_QUESTION_ID_CHANGED');
  delete globalThis.__feishuPoeTextTestV1;assert.equal(poeDom('observe',args).code,'POE_DOCUMENT_SESSION_LOST');
});
test('oversize answers stop instead of silently returning a truncated answer',()=>{
  fixture();submit();pair('x'.repeat(4501));assert.equal(poeDom('observe',args).code,'POE_ANSWER_TOO_LONG');
});
test('message HTML is treated only as text; no script instruction is executed',()=>{
  fixture();submit();pair('<script>globalThis.bad=1</script>');
  assert.equal(poeDom('observe',args).answer,'<script>globalThis.bad=1</script>');assert.equal(globalThis.bad,undefined);
});
