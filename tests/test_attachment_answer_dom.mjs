import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {runInNewContext} from 'node:vm';
import {poeAttachmentAnswerDom} from '../extension/poe-attachment-answer-dom.mjs';
import {CHAT,QUESTION,SAMPLE,args,fixture,style,prependCollapsedThinking} from './attachment_answer_fixture.mjs';

function safe(r) {
  for(const key of ['poe_send_enabled','file_selection_enabled','upload_verified','file_bytes_verified','pre_submit_upload_verified'])assert.equal(r[key],false);
  assert.equal(r.permit,undefined);assert.equal(r.file_contents,undefined);return r;
}
function inspect(a=args()){return safe(poeAttachmentAnswerDom(a));}
function rejected(code,a=args()) {
  const r=inspect(a);assert.equal(r.ok,false,JSON.stringify(r));assert.equal(r.complete,false);assert.equal(r.code,code);
  assert.equal(r.answer,undefined);assert.equal(r.user_message_id,undefined);return r;
}
const pin=r=>({user_message_id:r.user_message_id,assistant_message_id:r.assistant_message_id,answer:r.answer});

test('1805-byte PDF candidate answer preserves frozen filename, question and approximate size semantics',()=>{
  // Derived posted fixture; the independent live observation was the draft card.
  const file={...SAMPLE,name:'mixed-form-birch57.pdf',mime:'application/pdf',size:1805};
  const f=fixture([file]),a=args([file]);f.answer.textContent='BIRCH57';
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB';
  const before=document.documentElement.outerHTML,r=inspect(a);
  assert.equal(r.ok,true,r.code);assert.equal(r.answer,'BIRCH57');assert.equal(r.rounded_size_files,1);
  assert.equal(r.exact_metadata_match,false);assert.equal(r.file_bytes_verified,false);
  assert.equal(r.upload_verified,false);assert.equal(document.documentElement.outerHTML,before);
  for(const size of [1804,1806])assert.equal(inspect(args([{...file,size}])).ok,false);
  assert.equal(inspect({...a,question:'Another question'}).ok,false);
  f.cards[0].querySelector('[class^="FileInfo_title__"]').textContent='other.pdf';
  assert.equal(inspect(a).ok,false);
});

test('candidate PDF posted-card layout still binds the exact filename, type and one answer',()=>{
  // Derived fixture; live PDF answer layout remains a separate acceptance check.
  const file={...SAMPLE,name:'bridge-format-pdf.pdf',mime:'application/pdf',size:1929};
  const f=fixture([file]),a=args([file]);f.answer.textContent='CEDAR84';
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB';
  const r=inspect(a);assert.equal(r.ok,true,r.code);assert.equal(r.answer,'CEDAR84');
  assert.equal(r.exact_metadata_match,false);assert.equal(r.posted_files,1);
  f.cards[0].querySelector('[class^="FileInfo_title__"]').textContent='unrelated.pdf';
  assert.equal(inspect(a).ok,false);
});

test('64 KiB PDF answer binding keeps rounded metadata separate from original bytes',()=>{
  const file={...SAMPLE,name:'bridge-boundary-onepage.pdf',mime:'application/pdf',size:65536};
  const f=fixture([file]),a=args([file]);f.answer.textContent='ALDER62/PEBBLE93';
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  const before=document.documentElement.outerHTML,r=inspect(a);
  assert.equal(r.ok,true,r.code);assert.equal(r.answer,'ALDER62/PEBBLE93');assert.equal(r.rounded_size_files,1);
  assert.equal(r.exact_metadata_match,false);assert.equal(document.documentElement.outerHTML,before);
  assert.equal(inspect(args([{...file,size:65535}])).ok,false);
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 64 KiB';
  assert.equal(inspect(a).ok,false);
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  f.cards[0].querySelector('[class^="FileInfo_title__"]').textContent='other.pdf';
  assert.equal(inspect(a).ok,false);
});

test('1933-byte PDF candidate answer keeps its frozen file and question binding',()=>{
  // Posted layout is a derived fixture; the live observation was the draft card.
  const file={...SAMPLE,name:'followup-stock.pdf',mime:'application/pdf',size:1933};
  const f=fixture([file]),a=args([file]);f.answer.textContent='ALDER36';
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB';
  const before=document.documentElement.outerHTML,r=inspect(a);
  assert.equal(r.ok,true,r.code);assert.equal(r.answer,'ALDER36');assert.equal(r.rounded_size_files,1);
  assert.equal(r.exact_metadata_match,false);assert.equal(document.documentElement.outerHTML,before);
  for(const size of [1932,1934])assert.equal(inspect(args([{...file,size}])).ok,false);
  assert.equal(inspect({...a,question:'An unrelated question'}).ok,false);
  f.cards[0].querySelector('[class^="FileInfo_title__"]').textContent='other.pdf';
  assert.equal(inspect(a).ok,false);
});

test('completed two-file answer excludes the observed collapsed Thinking control without expanding it',()=>{
  const files=[{...SAMPLE,name:'bridge-batch-a.txt',size:120},
    {...SAMPLE,id:'b'.repeat(32),name:'bridge-batch-b.txt',size:128}];
  const f=fixture(files),a=args(files),t=prependCollapsedThinking(f.answer.parentElement);
  a.question='分别核对两个附件中的测试代号，按 bridge-batch-a.txt、bridge-batch-b.txt 的顺序输出“文件名=代号；文件名=代号”，不要联网搜索。';
  f.question.textContent=a.question;f.answer.textContent='bridge-batch-a.txt=白鹭31；bridge-batch-b.txt=银杏84';
  t.header.click=()=>{throw Error('Must not expand reasoning');};
  const before=document.documentElement.outerHTML,r=inspect(a);
  assert.equal(r.ok,true,r.code);assert.equal(r.complete,true);assert.equal(r.posted_files,2);
  assert.equal(r.answer,f.answer.textContent);assert.equal(JSON.stringify(r).includes('Thinking'),false);
  assert.equal(document.documentElement.outerHTML,before);
  assert.deepEqual(inspect({...a,prior:pin(r)}),r);
});

test('collapsed control cannot provide a final answer or complete a streaming message',()=>{
  const f=fixture();prependCollapsedThinking(f.answer.parentElement);
  f.assistant.setAttribute('data-complete','false');
  const pending=inspect();assert.equal(pending.code,'POE_ATTACHMENT_ANSWER_PENDING');assert.equal(pending.answer,undefined);
  f.assistant.setAttribute('data-complete','true');f.answer.remove();
  rejected('POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED');
});

test('Thinking controls are only recognized before the completed assistant paragraph',()=>{
  for(const place of ['user','after','duplicate']) {
    const f=fixture();const t=prependCollapsedThinking((place==='user'?f.question:f.answer).parentElement);
    if(place==='after')f.answer.parentElement.append(t.root);
    if(place==='duplicate')t.root.after(t.root.cloneNode(true));
    rejected('POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
  }
});

test('expanded bodies, extra text and unknown control structure cannot be discarded as Thinking',()=>{
  for(const change of [t=>t.root.insertAdjacentHTML('beforeend','<div>synthetic reasoning body</div>'),
    t=>t.header.append('synthetic extra text'),t=>t.label.textContent='Unknown control',
    t=>t.root.className='Unknown_root__bad',t=>t.header.className='Unknown_header__bad',
    t=>t.label.innerHTML='<span>Thinking</span>',t=>t.arrow.classList.remove('-rotate-90'),
    t=>t.arrow.append(document.createElement('text')),t=>t.root.prepend(t.label),
    t=>t.header.insertBefore(t.arrow,t.label)]) {
    const f=fixture(),t=prependCollapsedThinking(f.answer.parentElement);change(t);
    rejected('POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
  }
});

test('hidden, disabled or state-marked Thinking controls never establish the observed collapsed layout',()=>{
  for(const change of [t=>t.root.hidden=true,t=>t.root.setAttribute('inert',''),
    t=>t.label.style.opacity='0',t=>t.header.disabled=true,t=>t.header.setAttribute('aria-disabled','true'),
    t=>t.header.setAttribute('aria-expanded','true'),t=>t.root.setAttribute('data-state','open'),
    t=>t.header.setAttribute('aria-busy','true'),t=>t.arrow.style.display='none',
    t=>t.path.setAttribute('aria-hidden','true')]) {
    const f=fixture(),t=prependCollapsedThinking(f.answer.parentElement);change(t);
    rejected('POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
  }
});

test('a collapsed control does not relax rich answer, hidden body or extra paragraph rejection',()=>{
  for(const body of ['<p>one</p><p>two</p>','<p><span>海星73</span></p>',
    '<p hidden>hidden synthetic answer</p>']) {
    const f=fixture(),prose=f.answer.parentElement;prose.innerHTML=body;prependCollapsedThinking(prose);
    rejected('POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED');
  }
});

test('the control changing after inspection is caught by the final document consistency check',()=>{
  const f=fixture(),t=prependCollapsedThinking(f.answer.parentElement);let changed=false;
  globalThis.getComputedStyle=node=>{
    if(!changed&&node.getAttribute('aria-label')==='Follow up'){changed=true;t.root.remove();}
    return style(node);
  };
  rejected('POE_ATTACHMENT_ANSWER_PAGE_CHANGED');assert.equal(changed,true);
});

test('observed completed TXT question and short answer are correlated without claiming server bytes or an upload permit',()=>{
  const source=readFileSync(new URL('../examples/attachment-test.txt',import.meta.url));
  assert.equal(source.length,SAMPLE.size);assert.equal(createHash('sha256').update(source).digest('hex'),SAMPLE.sha256);
  fixture();const r=inspect();assert.equal(r.ok,true,r.code);assert.equal(r.code,'POE_ATTACHMENT_ANSWER_OBSERVED');
  assert.equal(r.complete,true);assert.equal(r.answer,'海星73');assert.equal(r.posted_files,1);assert.equal(r.exact_metadata_match,true);
  assert.deepEqual(pin(r),{user_message_id:'message-1001',assistant_message_id:'message-1002',answer:'海星73'});
  assert.equal(JSON.stringify(r).includes('pfst.'),false);assert.equal(JSON.stringify(r).includes(SAMPLE.sha256),false);
});
test('actual hover-hidden toolbar and visible toolbar are accepted; hidden answer content never is',()=>{
  for(const opacity of ['0','1']) {const f=fixture();f.toolbar.style.opacity=opacity;assert.equal(inspect().ok,true);}
  fixture().answer.style.opacity='0';rejected('POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED');
});
test('an unobserved hidden toolbar, disabled action or duplicate action is not completion evidence',()=>{
  for(const mutate of [f=>f.toolbar.removeAttribute('class'),f=>f.toolbar.style.display='none',
    f=>f.toolbar.setAttribute('hidden',''),f=>f.toolbar.firstElementChild.disabled=true,
    f=>f.toolbar.append(f.toolbar.firstElementChild.cloneNode(true))]) {
    mutate(fixture());const r=inspect();assert.equal(r.ok,false);assert.equal(r.complete,false);
  }
});
test('pending snapshots disclose neither provisional IDs nor an answer',()=>{
  for(const kind of ['empty','user-only','user-streaming','assistant-streaming']) {
    const f=fixture();if(kind==='empty')f.history.replaceChildren();
    if(kind==='user-only')f.assistant.remove();
    if(kind==='user-streaming')f.user.setAttribute('data-complete','false');
    if(kind==='assistant-streaming')f.assistant.setAttribute('data-complete','false');
    const r=inspect();assert.equal(r.ok,true,r.code);assert.equal(r.code,'POE_ATTACHMENT_ANSWER_PENDING');
    assert.equal(r.complete,false);assert.equal(r.answer,undefined);assert.equal(r.user_message_id,undefined);
  }
});
test('a provisional user ID may change before completion; a completed identity is then pinned',()=>{
  const f=fixture();f.assistant.setAttribute('data-complete','false');assert.equal(inspect().complete,false);
  f.user.id='message-2001';f.assistant.setAttribute('data-complete','true');
  const r=inspect();assert.equal(r.complete,true);const a={...args(),prior:pin(r)};
  assert.equal(inspect(a).ok,true);f.user.id='message-3001';rejected('POE_ATTACHMENT_ANSWER_CHANGED',a);
});
test('completed answer edits, replacement IDs, disappearance or regression cannot silently replace a pinned result',()=>{
  for(const mutate of [f=>f.answer.textContent='海星74',f=>f.assistant.id='message-2002',
    f=>f.assistant.remove(),f=>f.user.setAttribute('data-complete','false'),f=>f.history.replaceChildren()]) {
    const f=fixture(),a={...args(),prior:pin(inspect())};mutate(f);rejected('POE_ATTACHMENT_ANSWER_CHANGED',a);
  }
});
test('history, an extra comparison answer, nested rows, or reversed roles fail closed',()=>{
  for(const mutate of [f=>f.history.prepend(f.user.cloneNode(true)),f=>f.history.append(f.assistant.cloneNode(true)),
    f=>f.user.append(f.assistant),f=>f.history.prepend(f.assistant)]) {
    mutate(fixture());assert.equal(inspect().ok,false);
  }
});
test('wrong or ambiguous roles cannot borrow a matching question or answer',()=>{
  for(const mutate of [f=>f.user.querySelector('[class^="Message_rightSideMessageBubble__"]').className='Message_leftSideMessageBubble__bad',
    f=>f.assistant.querySelector('[class^="Message_leftSideMessageBubble__"]').classList.add('Message_rightSideMessageBubble__bad'),
    f=>f.user.querySelector('[class*="ChatMessage_rightSideMessageWrapper__"]').className='Unknown_wrapper__bad']) {
    mutate(fixture());rejected('POE_ATTACHMENT_ANSWER_ROLE_CHANGED');
  }
});
test('only the frozen question is accepted; whitespace collapsed by paragraph display remains comparable',()=>{
  fixture().question.textContent='另一个问题';rejected('POE_ATTACHMENT_QUESTION_MISMATCH');
  const f=fixture();f.question.textContent='附件问题 第二行';assert.equal(inspect({...args(),question:'附件问题\n第二行'}).ok,true);
});
test('bot heading and answer author must both match Nano',()=>{
  for(const selector of ['h2','[class^="BotHeader_name__"]']) {
    fixture();document.querySelector(selector).textContent='Another bot';rejected('POE_ATTACHMENT_ANSWER_BOT_CHANGED');
  }
  const f=fixture();f.root.append(document.querySelector('h2').cloneNode(true));rejected('POE_ATTACHMENT_ANSWER_BOT_CHANGED');
});
test('new-chat URLs, fragments, altered chat IDs and other origins do not match the pinned chat',()=>{
  for(const url of ['https://poe.com/GPT-5.4-Nano',CHAT+'?x=1','https://poe.com/chat/other1234','https://example.invalid/chat/synthetic1234']) {
    fixture();location.href=url;rejected('POE_ATTACHMENT_ANSWER_PAGE_CHANGED');
  }
  fixture();rejected('POE_ATTACHMENT_ANSWER_ARGS_INVALID',{...args(),chat_url:CHAT+'#x'});
});
test('all files must be on the matching user message in frozen order, including synthetic three-file batches',()=>{
  const files=[SAMPLE,{...SAMPLE,id:'b'.repeat(32),name:'second.txt',size:301},
    {...SAMPLE,id:'c'.repeat(32),name:'third.txt',size:4000}];
  fixture(files);assert.equal(inspect(args(files)).posted_files,3);
  fixture([files[1],files[0],files[2]]);rejected('POE_ATTACHMENT_POSTED_NAME_MISMATCH',args(files));
  fixture();rejected('POE_ATTACHMENT_POSTED_COUNT_MISMATCH',args(files));
  fixture(files);rejected('POE_ATTACHMENT_POSTED_COUNT_MISMATCH');
});
test('a draft card, another row attachment or a detached strip cannot stand in for a submitted attachment',()=>{
  for(const mutate of [f=>f.root.append(f.strip),f=>f.assistant.append(f.strip),
    f=>f.user.querySelector('[class^="Message_messageTextContainer__"]').append(f.strip)]) {
    mutate(fixture());assert.equal(inspect().ok,false);
  }
});
test('a blob preview, foreign CDN, credentials, port or relative link is not the observed posted link',()=>{
  for(const href of ['blob:https://poe.com/synthetic','https://example.invalid/file.txt',
    'https://pfst.cf2.poecdn.net.evil.invalid/file.txt','https://user:pass@pfst.cf2.poecdn.net/file.txt',
    'https://pfst.cf2.poecdn.net:444/file.txt','/synthetic.txt','javascript:alert(1)','']) {
    fixture().cards[0].setAttribute('href',href);rejected('POE_ATTACHMENT_POSTED_LINK_UNVERIFIED');
  }
});
test('opaque CDN query strings are neither fetched nor returned',()=>{
  fixture().cards[0].setAttribute('href','https://pfst.cf2.poecdn.net/synthetic/file.txt?signature=DO_NOT_RETURN');
  const r=inspect();assert.equal(r.ok,true);assert.equal(JSON.stringify(r).includes('DO_NOT_RETURN'),false);
});
test('filename, card alt and icon alt each must exactly match the frozen file',()=>{
  for(const change of [f=>f.cards[0].setAttribute('alt','other.txt'),f=>f.cards[0].querySelector('img').setAttribute('alt','other.txt'),
    f=>f.cards[0].querySelector('[class^="FileInfo_title__"]').textContent='other.txt']) {
    change(fixture());rejected('POE_ATTACHMENT_POSTED_NAME_MISMATCH');
  }
});
test('unknown submitted sizes and rounding for a non-boundary file remain rejected',()=>{
  for(const suffix of [' · 108 byte',' · 109 bytes',' · 0.1 kB',' · 00109 byte',' · 66 kB']) {
    fixture().cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=suffix;
    rejected('POE_ATTACHMENT_POSTED_SIZE_UNVERIFIED');
  }
  fixture().cards[0].querySelector('[class^="FileInfo_fileType__"]').textContent='PDF';rejected('POE_ATTACHMENT_POSTED_TYPE_MISMATCH');
});

test('known 64 KiB posted card is independently read as rounded metadata with no byte or upload claim',()=>{
  const file={...SAMPLE,size:65536},f=fixture([file]);
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  const result=inspect(args([file]));assert.equal(result.ok,true);assert.equal(result.complete,true);
  assert.equal(result.code,'POE_ATTACHMENT_ANSWER_OBSERVED_ROUNDED_SIZE');
  assert.equal(result.exact_metadata_match,false);assert.equal(result.rounded_size_files,1);
  for(const suffix of [' · 65 kB',' · 67 kB',' · 66 KB',' · 64 KiB']){
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=suffix;
    rejected('POE_ATTACHMENT_POSTED_SIZE_UNVERIFIED',args([file]));
  }
});
test('a completed three-file answer rechecks all observed 66/33/33 kB labels',()=>{
  const files=[65536,32768,32768].map((size,i)=>({...SAMPLE,size,id:String(i+1).repeat(32),name:`batch-${i}.txt`}));
  const f=fixture(files),a=args(files);
  f.cards.forEach((card,i)=>card.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=` · ${i===0?66:33} kB`);
  const r=inspect(a);assert.equal(r.ok,true,r.code);assert.equal(r.complete,true);
  assert.equal(r.posted_files,3);assert.equal(r.rounded_size_files,3);assert.equal(r.exact_metadata_match,false);
  f.cards[2].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 32 kB';
  rejected('POE_ATTACHMENT_POSTED_SIZE_UNVERIFIED',a);
});

test('posted 33 kB does not establish any neighboring byte length or alternative label',()=>{
  for(const size of [32767,32769]) {
    const file={...SAMPLE,size},f=fixture([file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 33 kB';
    rejected('POE_ATTACHMENT_POSTED_SIZE_UNVERIFIED',args([file]));
  }
  for(const suffix of [' · 32 kB',' · 32 KiB',' · 33 KB',' · 33.0 kB',' · 66 kB']) {
    const file={...SAMPLE,size:32768},f=fixture([file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=suffix;
    rejected('POE_ATTACHMENT_POSTED_SIZE_UNVERIFIED',args([file]));
  }
});

test('hidden file cards, metadata or rows cannot provide attachment evidence',()=>{
  for(const change of [f=>f.cards[0].setAttribute('hidden',''),f=>f.cards[0].setAttribute('aria-hidden','true'),
    f=>f.cards[0].setAttribute('inert',''),f=>f.cards[0].style.opacity='0',f=>f.strip.style.visibility='hidden',
    f=>f.cards[0].querySelector('[class^="FileInfo_metadata__"]').style.display='none',f=>f.user.style.display='none']) {
    change(fixture());assert.equal(inspect().ok,false);
  }
});
test('a populated or newly enabled composer blocks correlation without clearing it',()=>{
  for(const change of [f=>f.input.value=' ',f=>f.send.disabled=false,f=>f.input.disabled=true,
    f=>f.input.setAttribute('readonly',''),f=>{const strip=document.createElement('div');
      strip.className='ChatMessageInputAttachments_container__new';strip.append(f.cards[0].cloneNode(true));f.root.append(strip);}]) {
    const f=fixture();change(f);const before=document.documentElement.outerHTML;
    rejected('POE_ATTACHMENT_ANSWER_COMPOSER_CHANGED');assert.equal(document.documentElement.outerHTML,before);
  }
});
test('dialogs, challenges and current error or busy semantics block without being handled',()=>{
  for(const markup of ['<div role="dialog"></div>','<iframe title="Security challenge"></iframe>']) {
    fixture().root.insertAdjacentHTML('beforeend',markup);rejected('POE_ATTACHMENT_ANSWER_PAGE_BLOCKED');
  }
  for(const markup of ['<div role="alert">Failed</div>','<progress></progress>','<div aria-busy="true"></div>']) {
    fixture().root.insertAdjacentHTML('beforeend',markup);rejected('POE_ATTACHMENT_ANSWER_STATE_UNSETTLED');
  }
});
test('missing or duplicate message IDs cannot produce a completed receipt',()=>{
  for(const change of [f=>f.user.removeAttribute('id'),f=>f.assistant.id=f.user.id,f=>f.user.id='message-0']) {
    change(fixture());rejected('POE_ATTACHMENT_ANSWER_ID_INVALID');
  }
});
test('unsupported rich replies, hidden text and empty or oversized answers are rejected',()=>{
  for(const markup of ['<p>one</p><p>two</p>','<pre>海星73</pre>','<p><span>海星73</span></p>']) {
    fixture().answer.parentElement.innerHTML=markup;rejected('POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED');
  }
  for(const answer of ['', ' ', 'a'.repeat(4001), 'a\u0000b']) {
    fixture().answer.textContent=answer;rejected('POE_ATTACHMENT_ANSWER_TEXT_INVALID');
  }
});
test('CSS hash changes are accepted but lookalike class tokens and unrecognized card wrappers are rejected',()=>{
  fixture();for(const n of document.querySelectorAll('[class]'))n.className=n.className.replace(/__[\w-]+/g,'__newHash9');
  assert.equal(inspect().ok,true);
  fixture().cards[0].className='XFileInfo_fileInfo__bad Attachments_attachment__bad';assert.equal(inspect().ok,false);
});
test('invalid manifests, bounds, duplicate identities and filename aliases are rejected before DOM reads',()=>{
  const bad=[{...args(),extra:true}, {...args(),question:''}, args([{...SAMPLE,name:'../x.txt'}]),
    args([{...SAMPLE,mime:'application/pdf'}]),args([{...SAMPLE,size:65537}]),args([{...SAMPLE,sha256:'bad'}]),
    args([SAMPLE,{...SAMPLE,name:'second.txt'}]),args([SAMPLE,{...SAMPLE,id:'b'.repeat(32),name:'ATTACHMENT-TEST.TXT'}]),
    {...args(),prior:{user_message_id:'message-1',assistant_message_id:'message-1',answer:'x'}}];
  const wrongTotal=args();wrongTotal.manifest.total_bytes++;bad.push(wrongTotal);
  const sparse=args();delete sparse.manifest.files[0];bad.push(sparse);
  for(const a of bad){fixture();rejected('POE_ATTACHMENT_ANSWER_ARGS_INVALID',a);}
});
test('accessors in input records, arrays and prior results are rejected without invocation',()=>{
  let reads=0;const bad=[];
  for(const path of ['question','file','array','prior']) {
    const a=args();let target=a,key='question';
    if(path==='file'){target=a.manifest.files[0];key='name';}
    if(path==='array'){target=a.manifest.files;key='0';}
    if(path==='prior'){a.prior={user_message_id:'message-1',assistant_message_id:'message-2',answer:'x'};target=a.prior;key='answer';}
    Object.defineProperty(target,key,{enumerable:true,get(){reads++;throw Error('must not read');}});bad.push(a);
  }
  for(const a of bad){fixture();rejected('POE_ATTACHMENT_ANSWER_ARGS_INVALID',a);}assert.equal(reads,0);
});
test('no file reads, clicks, requests, storage writes or DOM mutations occur on any successful inspection',()=>{
  const f=fixture();let calls=0;
  Object.defineProperty(f.upload,'files',{get(){calls++;throw Error('forbidden');}});
  for(const button of document.querySelectorAll('button'))button.click=()=>{calls++;throw Error('forbidden');};
  globalThis.fetch=()=>{calls++;throw Error('forbidden');};
  const before=document.documentElement.outerHTML,a=args(),frozen=JSON.stringify(a);
  assert.equal(inspect(a).ok,true);assert.equal(calls,0);assert.equal(document.documentElement.outerHTML,before);
  assert.equal(JSON.stringify(a),frozen);delete globalThis.fetch;
});
test('unexpected DOM errors return a fixed code without exposing page strings',()=>{
  fixture();document.querySelectorAll=()=>{throw Error('PRIVATE PAGE TEXT');};
  const r=rejected('POE_ATTACHMENT_ANSWER_INSPECTION_FAILED');assert.equal(JSON.stringify(r).includes('PRIVATE'),false);
});
test('serialized inspector runs without module imports in a fresh isolated VM',()=>{
  const f=fixture();
  const r=runInNewContext(`(${poeAttachmentAnswerDom.toString()})(JSON.parse(serialized))`,
    {document:f.window.document,location:{href:CHAT},getComputedStyle:style,URL,serialized:JSON.stringify(args())}, {timeout:2000});
  assert.equal(r.ok,true,r.code);assert.equal(r.answer,'海星73');safe(r);
});
test('extra bubble text or alerts cannot be omitted while reading the apparently matching paragraph',()=>{
  for(const selector of ['[class^="Message_messageTextContainer__"]','[class^="Message_bubbleContent__"]']) {
    const f=fixture();f.user.querySelector(selector).insertAdjacentHTML('beforeend','<div role="alert">Additional content</div>');
    rejected('POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
  }
});
test('IDs duplicated outside the selected rows still invalidate a completed receipt',()=>{
  const f=fixture(),other=document.createElement('aside');other.id=f.user.id;f.root.append(other);
  rejected('POE_ATTACHMENT_ANSWER_ID_INVALID');
});
test('a DOM change during a read cannot escape the final consistency check',()=>{
  const f=fixture();let changed=false;
  globalThis.getComputedStyle=node=>{
    if(!changed&&node.getAttribute('aria-label')==='Follow up') {changed=true;f.question.textContent='Changed during inspection';}
    return style(node);
  };
  rejected('POE_ATTACHMENT_ANSWER_PAGE_CHANGED');assert.equal(changed,true);
});
test('observed two-file response is returned verbatim even when the model reverses requested answer order',()=>{
  const bytes=readFileSync(new URL('../examples/attachment-second-test.txt',import.meta.url));
  const second={id:'b'.repeat(32),name:'attachment-second-test.txt',size:bytes.length,mime:'text/plain',
    sha256:createHash('sha256').update(bytes).digest('hex')};
  assert.equal(second.size,118);
  const files=[SAMPLE,second],f=fixture(files),a=args(files);
  a.question='分别读出两个附件中的测试代号，按 attachment-test.txt、attachment-second-test.txt 的顺序，只用中文逗号连接两个代号，不要联网搜索。';
  f.question.textContent=a.question;f.answer.textContent='山雀28，海星73';
  const result=inspect(a);assert.equal(result.ok,true,result.code);assert.equal(result.posted_files,2);
  assert.equal(result.answer,'山雀28，海星73');assert.notEqual(result.answer,'海星73，山雀28');
  assert.equal(f.answer.textContent,result.answer);
});
