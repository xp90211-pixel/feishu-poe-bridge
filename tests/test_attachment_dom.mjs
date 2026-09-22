import assert from 'node:assert/strict';
import test from 'node:test';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {parseHTML} from 'linkedom';
import {poeAttachmentDom,attachmentDraftUiMatches} from '../extension/poe-attachment-dom.mjs';
import {attachmentManifestValid} from '../extension/attachment-transfer.mjs';

const ENTRY='https://poe.com/GPT-5.4-Nano',CHAT='https://poe.com/chat/synthetic1234';
const source=readFileSync(new URL('../examples/attachment-test.txt',import.meta.url));
const sample={id:'a'.repeat(32),name:'attachment-test.txt',mime:'text/plain',size:source.length,
  sha256:createHash('sha256').update(source).digest('hex')};
const manifest=files=>({files:structuredClone(files),total_bytes:files.reduce((n,f)=>n+f.size,0),chunk_bytes:16384});
const args=(files=[sample],target_url=ENTRY)=>({target_url,manifest:files.length?manifest(files):null});
const style=e=>({display:e.style.display||'block',visibility:e.style.visibility||'visible',
  opacity:e.style.opacity||'1',contentVisibility:e.style.contentVisibility||'visible'});
function fixture(files=[sample]) {
  const {window}=parseHTML('<html><body><main><p>New chat</p><h2>GPT-5.4-Nano</h2><section id="history"></section>'+
    '<div class="GrowingTextArea_growWrap__im5W3 ChatMessageInputContainer_textArea__fNi6E">'+
    '<div class="HorizontallyScrollable_container__biWGT ChatMessageInputAttachments_container__AAxGu"></div>'+
    '<textarea placeholder="Message"></textarea></div><button aria-label="Select attachment"></button>'+
    '<button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
  globalThis.document=window.document;globalThis.location={href:ENTRY};globalThis.getComputedStyle=style;
  const wrapper=document.querySelector('[class^="GrowingTextArea_"]'),strip=wrapper.firstElementChild;
  const input=document.querySelector('textarea'),send=document.querySelector('[aria-label="Send message"]');
  const cards=files.map(file=>{
    const card=document.createElement('div');
    card.className='Dismissable_dismissableContainer__4Q5Jv ChatMessageInputAttachments_attachment__ZTrHT';
    card.innerHTML='<div class="FileInfo_fileInfo__5ZvMO"><img class="FileInfo_fileTypePreviewIcon__9_t4E">'+
      '<div class="FileInfo_textPane__d9VVB"><div class="FileInfo_title__sUM2l"></div>'+
      '<div class="FileInfo_metadata__Wu4uZ"><span class="FileInfo_fileType__KZDVV">TXT</span></div></div></div>'+
      '<button class="Dismissable_dismissButton__faL3Y"><svg class="Dismissable_icon__nU8Xb"><path d="M0 0"></path></svg></button>';
    card.querySelector('img').setAttribute('alt',file.name);card.querySelector('[class^="FileInfo_title__"]').textContent=file.name;
    card.querySelector('[class^="FileInfo_fileType__"]').textContent=file.mime==='application/pdf'?'PDF':'TXT';
    card.querySelector('[class^="FileInfo_metadata__"]').append(document.createTextNode(` · ${file.size} byte`));
    strip.append(card);return card;
  });
  send.disabled=files.length===0;
  return {window,wrapper,strip,input,send,cards,upload:document.querySelector('input[type="file"]')};
}
function inspect(a=args()){return poeAttachmentDom(a);}
function safe(result){
  assert.equal(result.poe_send_enabled,false);assert.equal(result.upload_verified,false);
  assert.equal(result.file_bytes_verified,false);assert.equal(result.context_verified,false);
  assert.equal(result.answer,undefined);assert.equal(result.permit,undefined);
  return result;
}
function rejected(code,a=args()){
  const result=safe(inspect(a));assert.equal(result.ok,false,JSON.stringify(result));
  assert.equal(result.code,code);assert.equal(result.draft_state,'unknown');return result;
}

test('observed 109-byte TXT card matches metadata without proving upload, bytes or permission',()=>{
  assert.equal(source.length,109);const a=args();assert.equal(attachmentManifestValid(a.manifest),true);
  fixture();const r=safe(inspect(a));assert.equal(r.code,'POE_ATTACHMENT_UI_MATCH');
  assert.equal(r.visible_files,1);assert.equal(r.exact_metadata_match,true);assert.equal(r.send_control_enabled,true);
  assert.equal(JSON.stringify(r).includes(sample.name),false);assert.equal(JSON.stringify(r).includes(sample.sha256),false);
});

test('observed 1929-byte PDF draft card reports its rounded UI label without proving original bytes',()=>{
  const file={...sample,name:'bridge-format-pdf.pdf',mime:'application/pdf',size:1929};
  const f=fixture([file]),info=f.cards[0].firstElementChild;
  info.setAttribute('href','blob:https://poe.com/synthetic-selection-only');
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB';
  const before=document.documentElement.outerHTML,r=safe(inspect(args([file])));
  assert.equal(r.ok,true,r.code);assert.equal(r.code,'POE_ATTACHMENT_UI_MATCH_ROUNDED_SIZE');
  assert.equal(r.rounded_size_files,1);assert.equal(r.exact_metadata_match,false);
  assert.equal(document.documentElement.outerHTML,before);
  rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([{...file,size:1928}]));
  f.cards[0].querySelector('[class^="FileInfo_fileType__"]').textContent='TXT';
  rejected('POE_ATTACHMENT_TYPE_MISMATCH',args([file]));
});
test('empty strip or absent strip is only an empty draft snapshot',()=>{
  for(const absent of [false,true]) {
    const f=fixture([]);if(absent)f.strip.remove();
    const r=safe(inspect(args([])));assert.equal(r.ok,true,r.code);assert.equal(r.code,'POE_ATTACHMENT_UI_EMPTY');
    assert.equal(r.visible_files,0);assert.equal(r.send_control_enabled,false);assert.equal(r.removed,undefined);
  }
});

test('observed 1933-byte PDF label is checked before and after question preparation',()=>{
  const file={...sample,name:'followup-stock.pdf',mime:'application/pdf',size:1933},a=args([file]);
  for(const question of [null,'Read the synthetic PDF project code.']) {
    const f=question===null?fixture([file]):composerFixture(question,[file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB';
    const before=document.documentElement.outerHTML,r=safe(inspect(question===null?a:{...a,expected_question:question}));
    assert.equal(r.ok,true,r.code);assert.equal(r.rounded_size_files,1);assert.equal(r.exact_metadata_match,false);
    assert.equal(attachmentDraftUiMatches(r,a.manifest,question!==null),true);
    assert.equal(attachmentDraftUiMatches({...r,rounded_size_files:2},a.manifest,question!==null),false);
    assert.equal(document.documentElement.outerHTML,before);
  }
});

test('observed 1805-byte PDF card remains UI evidence before and after question preparation',()=>{
  const file={...sample,name:'mixed-form-birch57.pdf',mime:'application/pdf',size:1805},a=args([file]);
  for(const question of [null,'Read TEST CODE in the synthetic PDF.']) {
    const f=question===null?fixture([file]):composerFixture(question,[file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB';
    const before=document.documentElement.outerHTML,r=safe(inspect(question===null?a:{...a,expected_question:question}));
    assert.equal(r.ok,true,r.code);assert.equal(r.rounded_size_files,1);assert.equal(r.exact_metadata_match,false);
    assert.equal(r.file_bytes_verified,false);assert.equal(r.upload_verified,false);assert.equal(r.poe_send_enabled,false);
    assert.equal(attachmentDraftUiMatches(r,a.manifest,question!==null),true);
    assert.equal(attachmentDraftUiMatches({...r,rounded_size_files:2},a.manifest,question!==null),false);
    assert.equal(document.documentElement.outerHTML,before);
  }
});

test('1805-byte PDF observation does not authorize neighboring lengths, other labels or another file',()=>{
  const file={...sample,name:'mixed-form-birch57.pdf',mime:'application/pdf',size:1805};
  const f=fixture([file]),metadata=f.cards[0].querySelector('[class^="FileInfo_metadata__"]');
  metadata.lastChild.textContent=' · 2 kB';
  for(const size of [1804,1806])rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([{...file,size}]));
  for(const label of [' · 2 KB',' · 2 KiB',' · 2.0 kB',' · 3 kB']) {
    metadata.lastChild.textContent=label;rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([file]));
  }
  metadata.lastChild.textContent=' · 2 kB';
  rejected('POE_ATTACHMENT_NAME_MISMATCH',args([{...file,name:'another.pdf'}]));
  f.cards[0].querySelector('[class^="FileInfo_fileType__"]').textContent='TXT';
  rejected('POE_ATTACHMENT_TYPE_MISMATCH',args([file]));
});

test('new PDF observation still rejects adjacent lengths, different units and names',()=>{
  const file={...sample,name:'followup-stock.pdf',mime:'application/pdf',size:1933};
  const f=fixture([file]),metadata=f.cards[0].querySelector('[class^="FileInfo_metadata__"]');
  metadata.lastChild.textContent=' · 2 kB';
  for(const size of [1932,1934])rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([{...file,size}]));
  for(const label of [' · 2 KB',' · 2 KiB',' · 2.0 kB',' · 3 kB']) {
    metadata.lastChild.textContent=label;rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([file]));
  }
  metadata.lastChild.textContent=' · 2 kB';
  rejected('POE_ATTACHMENT_NAME_MISMATCH',args([{...file,name:'different.pdf'}]));
});

test('observed 64 KiB PDF matches only its rounded label before and after question preparation',()=>{
  const file={...sample,name:'bridge-boundary-onepage.pdf',mime:'application/pdf',size:65536},a=args([file]);
  for(const question of [null,'Read both synthetic PDF codes.']) {
    const f=question===null?fixture([file]):composerFixture(question,[file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
    const before=document.documentElement.outerHTML,r=safe(inspect(question===null?a:{...a,expected_question:question}));
    assert.equal(r.ok,true,r.code);assert.equal(r.rounded_size_files,1);assert.equal(r.exact_metadata_match,false);
    assert.equal(attachmentDraftUiMatches(r,a.manifest,question!==null),true);
    assert.equal(attachmentDraftUiMatches({...r,rounded_size_files:2},a.manifest,question!==null),false);
    assert.equal(document.documentElement.outerHTML,before);
  }
});

test('PDF 66 kB observation does not admit neighboring bytes or alternative size labels',()=>{
  const file={...sample,name:'bridge-boundary-onepage.pdf',mime:'application/pdf',size:65536};
  const f=fixture([file]);
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  for(const size of [65000,65535])rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([{...file,size}]));
  for(const label of [' · 64 KiB',' · 66 KB',' · 66.0 kB',' · 65 kB',' · 2 kB']) {
    fixture([file]).cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=label;
    rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([file]));
  }
});
test('observed empty hidden GrowingTextArea sizing sibling is accepted beside an empty or matching draft',()=>{
  for(const files of [[],[sample]]) {
    const f=fixture(files),mirror=document.createElement('div');
    mirror.className='GrowingTextArea_hidden__xLW0K';mirror.style.visibility='hidden';f.wrapper.append(mirror);
    const result=safe(inspect(args(files)));
    assert.equal(result.ok,true,result.code);assert.equal(result.visible_files,files.length);
    assert.equal(mirror.childNodes.length,0);assert.equal(f.input.value,'');
  }
});
test('sizing sibling does not permit visible, populated, nested, duplicate or differently typed UI',()=>{
  for(const kind of ['visible','text','child','duplicate','tag','class','role']) {
    const f=fixture([]),mirror=document.createElement(kind==='tag'?'span':'div');
    mirror.className=kind==='class'?'XGrowingTextArea_hidden__xLW0K':'GrowingTextArea_hidden__xLW0K';
    mirror.style.visibility=kind==='visible'?'visible':'hidden';
    if(kind==='text')mirror.textContent='unrelated draft';
    if(kind==='child')mirror.append(document.createElement('div'));
    if(kind==='role')mirror.setAttribute('role','presentation');
    f.wrapper.append(mirror);if(kind==='duplicate')f.wrapper.append(mirror.cloneNode(true));
    rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED',args([]));
  }
});
test('readback after fixture removal reports empty without calling remove or send itself',()=>{
  const f=fixture();assert.equal(inspect().ok,true);
  f.cards[0].remove();f.send.disabled=true;
  rejected('POE_ATTACHMENT_COUNT_MISMATCH');assert.equal(inspect(args([])).code,'POE_ATTACHMENT_UI_EMPTY');
});
test('synthetic multiple files must match the frozen order and whole count',()=>{
  const second={...sample,id:'b'.repeat(32),name:'海星73.txt',size:301};
  const third={...sample,id:'c'.repeat(32),name:'third.txt',size:65536};const files=[sample,second,third];
  fixture(files);assert.equal(inspect(args(files)).visible_files,3);
  fixture([second,sample,third]);rejected('POE_ATTACHMENT_NAME_MISMATCH',args(files));
  fixture([sample]);rejected('POE_ATTACHMENT_COUNT_MISMATCH',args(files));
  fixture(files);rejected('POE_ATTACHMENT_COUNT_MISMATCH');
  fixture([sample,sample,third]);rejected('POE_ATTACHMENT_NAME_MISMATCH',args(files));
});
test('CSS module hash changes work, substring lookalikes and renamed roles do not',()=>{
  fixture();for(const n of document.querySelectorAll('[class]'))n.setAttribute('class',n.getAttribute('class').replace(/__[\w-]+/g,'__newHash9'));
  assert.equal(inspect().ok,true);
  document.querySelector('[class^="FileInfo_title__"]').className='XFileInfo_title__newHash9';
  rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
  fixture().strip.className='NewAttachmentList_container__abc';rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
});
test('history file cards and headings cannot satisfy a missing composer attachment',()=>{
  const f=fixture(),history=document.querySelector('#history');history.className='ChatMessage_chatMessage__synthetic';
  history.append(f.cards[0]);history.append(document.createElement('h2'));f.send.disabled=true;
  rejected('POE_ATTACHMENT_COUNT_MISMATCH');assert.equal(inspect(args([])).ok,true);
  history.append(f.wrapper);rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED',args([]));
});
test('wrong origin, changed chat, bot identity or duplicate bot heading stops inspection',()=>{
  for(const url of ['https://example.com/GPT-5.4-Nano',ENTRY+'?tab=1',CHAT]) {
    fixture();location.href=url;rejected('POE_ATTACHMENT_PAGE_CHANGED');
  }
  fixture();location.href=CHAT;assert.equal(inspect(args([sample],CHAT)).ok,true);
  document.querySelector('h2').textContent='Another bot';rejected('POE_ATTACHMENT_BOT_CHANGED',args([sample],CHAT));
  fixture();document.querySelector('main').append(document.querySelector('h2').cloneNode(true));
  rejected('POE_ATTACHMENT_BOT_CHANGED');
});
test('strict manifest rejects malformed scope, aliases, accessors and unsupported files before reading them',()=>{
  const bad=[{...args(),target_url:'https://poe.com/GPT-5.4-Nano#x'}, {...args(),extra:true},
    {target_url:ENTRY,manifest:{}},args([{...sample,name:'../x.txt'}]),args([{...sample,name:'x.pdf'}]),
    args([{...sample,mime:'application/pdf'}]),args([{...sample,sha256:'unknown'}]),args([{...sample,size:65537}]),
    args([{...sample,name:'a\u0000.txt'}]),args([{...sample,name:'CON.txt'}]),args([{...sample,name:' file.txt'}]),
    args([sample,{...sample,id:'b'.repeat(32),name:'ATTACHMENT-TEST.TXT'}]),args([sample,{...sample,name:'other.txt'}])];
  const wrongTotal=args();wrongTotal.manifest.total_bytes++;bad.push(wrongTotal);
  const wrongChunk=args();wrongChunk.manifest.chunk_bytes=1;bad.push(wrongChunk);
  const sparse=args();delete sparse.manifest.files[0];bad.push(sparse);
  const extraKey=args();extraKey.manifest.files[Symbol('x')]=true;bad.push(extraKey);
  let reads=0;const accessor=args();Object.defineProperty(accessor.manifest.files[0],'name',{get(){reads++;return sample.name;},enumerable:true});bad.push(accessor);
  const arrayAccessor=args();Object.defineProperty(arrayAccessor.manifest.files,0,{get(){reads++;return sample;},enumerable:true});bad.push(arrayAccessor);
  for(const a of bad){fixture();rejected('POE_ATTACHMENT_ARGS_INVALID',a);}assert.equal(reads,0);
});
test('exact filename and icon alt are both required, including Unicode spelling',()=>{
  for(const change of [f=>f.cards[0].querySelector('img').setAttribute('alt','other.txt'),
    f=>f.cards[0].querySelector('[class^="FileInfo_title__"]').textContent='other.txt']) {
    change(fixture());rejected('POE_ATTACHMENT_NAME_MISMATCH');
  }
  const f={...sample,name:'café.txt'};fixture([{...f,name:'cafe\u0301.txt'}]);rejected('POE_ATTACHMENT_NAME_MISMATCH',args([f]));
});
test('type, integer byte size, and exact size must all be visible, never inferred from KB',()=>{
  fixture();document.querySelector('[class^="FileInfo_fileType__"]').textContent='PDF';rejected('POE_ATTACHMENT_TYPE_MISMATCH');
  for(const suffix of [' · 1 KB',' · 0.1 KB',' · 109 bytes',' · １０９ byte',' · 00109 byte',' · 0 byte',' · 65537 byte',' · 1e2 byte']) {
    fixture();document.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=suffix;
    rejected('POE_ATTACHMENT_SIZE_UNVERIFIED');
  }
  fixture();document.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 108 byte';
  rejected('POE_ATTACHMENT_SIZE_MISMATCH');
});
test('observed 65536-byte file display is recognized without claiming exact UI byte metadata',()=>{
  const file={...sample,size:65536},f=fixture([file]);
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  const r=safe(inspect(args([file])));
  assert.equal(r.ok,true);assert.equal(r.code,'POE_ATTACHMENT_UI_MATCH_ROUNDED_SIZE');
  assert.equal(r.exact_metadata_match,false);assert.equal(r.rounded_size_files,1);
  assert.equal(r.file_bytes_verified,false);assert.equal(r.upload_verified,false);
});
test('three observed rounded TXT cards match the whole batch before and after question preparation',()=>{
  const files=[65536,32768,32768].map((size,i)=>({...sample,size,id:String(i+1).repeat(32),name:`batch-${i}.txt`}));
  const f=fixture(files),a=args(files);
  f.cards.forEach((card,i)=>card.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=` · ${i===0?66:33} kB`);
  const before=document.documentElement.outerHTML,r=safe(inspect(a));
  assert.equal(r.ok,true,r.code);assert.equal(r.rounded_size_files,3);assert.equal(r.exact_metadata_match,false);
  assert.equal(attachmentDraftUiMatches(r,a.manifest),true);
  assert.equal(attachmentDraftUiMatches({...r,rounded_size_files:4},a.manifest),false);
  assert.equal(document.documentElement.outerHTML,before);
  const composer=composerFixture('Synthetic batch question',files);
  composer.cards.forEach((card,i)=>card.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=` · ${i===0?66:33} kB`);
  const prepared=safe(inspect({...a,expected_question:composer.input.value}));
  assert.equal(prepared.ok,true,prepared.code);assert.equal(prepared.rounded_size_files,3);
  assert.equal(attachmentDraftUiMatches(prepared,a.manifest,true),true);
});

test('33 kB is accepted only for the observed 32768-byte TXT file',()=>{
  for(const size of [32767,32769]) {
    const file={...sample,size},f=fixture([file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 33 kB';
    rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([file]));
  }
  for(const suffix of [' · 32 kB',' · 32 KiB',' · 33 KB',' · 33.0 kB',' · 66 kB']) {
    const file={...sample,size:32768},f=fixture([file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=suffix;
    rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([file]));
  }
});

test('one observed rounded size does not establish a general KB conversion rule',()=>{
  for(const size of [109,65000,65535]) {
    const file={...sample,size},f=fixture([file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
    rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([file]));
  }
  for(const suffix of [' · 64 KiB',' · 65.536 kB',' · 65 kB',' · 66 KB',' · 66.0 kB']) {
    const file={...sample,size:65536},f=fixture([file]);
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=suffix;
    rejected('POE_ATTACHMENT_SIZE_UNVERIFIED',args([file]));
  }
});
test('mixed exact and observed rounded cards still require the entire frozen batch',()=>{
  const files=[sample,{...sample,id:'b'.repeat(32),name:'large.txt',size:65536}],f=fixture(files);
  f.cards[1].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  const result=safe(inspect(args(files)));assert.equal(result.ok,true);assert.equal(result.visible_files,2);
  assert.equal(result.exact_metadata_match,false);assert.equal(result.rounded_size_files,1);
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 108 byte';
  rejected('POE_ATTACHMENT_SIZE_MISMATCH',args(files));
});
test('hidden cards, metadata, controls or ancestors never count as visible evidence',()=>{
  const mutations=[f=>f.cards[0].setAttribute('hidden',''),f=>f.strip.style.display='none',
    f=>f.cards[0].querySelector('[class^="FileInfo_metadata__"]').style.visibility='hidden',
    f=>f.cards[0].style.opacity='0',f=>f.cards[0].setAttribute('aria-hidden','true'),
    f=>f.cards[0].setAttribute('inert',''),f=>f.cards[0].style.contentVisibility='hidden'];
  for(const mutate of mutations){mutate(fixture());rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');}
  fixture();document.querySelector('main').style.display='none';rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
});
test('nonempty question including whitespace is never cleared or accepted',()=>{
  for(const value of [' ', '\n','请先发另一个问题']) {
    const f=fixture();f.input.value=value;rejected('POE_ATTACHMENT_DRAFT_NOT_EMPTY');assert.equal(f.input.value,value);
  }
});
test('missing, duplicated and noninteractive page controls are rejected',()=>{
  for(const change of [f=>f.input.disabled=true,f=>f.input.setAttribute('readonly',''),
    f=>f.input.setAttribute('aria-disabled','true'),f=>f.send.setAttribute('hidden',''),
    f=>f.send.remove(),f=>f.wrapper.append(f.input.cloneNode(true)),
    ()=>document.querySelector('[aria-label="Select attachment"]').disabled=true,
    f=>f.upload.disabled=true,f=>f.upload.setAttribute('accept','.txt'),f=>f.upload.removeAttribute('multiple'),
    f=>document.body.append(f.upload.cloneNode(true))]) {
    change(fixture());rejected('POE_ATTACHMENT_CONTROL_UNAVAILABLE');
  }
});
test('file input FileList and bytes are not read, even for an apparently empty draft',()=>{
  for(const files of [[sample],[]]) {
    const f=fixture(files);let reads=0;
    Object.defineProperty(f.upload,'files',{get(){reads++;throw new Error('not exposed');}});
    assert.equal(inspect(args(files)).ok,true);assert.equal(reads,0);
  }
});
test('visible dialogs and challenge frames stop inspection without handling them',()=>{
  for(const markup of ['<div role="dialog"></div>','<div role="alertdialog"></div>',
    '<dialog open></dialog>','<iframe src="https://example.invalid/challenge"></iframe>']) {
    fixture();document.body.insertAdjacentHTML('beforeend',markup);rejected('POE_ATTACHMENT_PAGE_BLOCKED');
  }
  fixture();document.body.insertAdjacentHTML('beforeend','<div role="dialog" hidden></div>');
  assert.equal(inspect().ok,true);
});
test('generic busy, progress, or error semantics stop; they do not pretend to identify Poe upload outcomes',()=>{
  for(const markup of ['<progress></progress>','<div role="progressbar" hidden></div>',
    '<div aria-busy="true"></div>','<div aria-busy="unexpected"></div>',
    '<div role="alert">Upload failed</div>','<div role="status">Uploading</div>','<div aria-live="polite">Wait</div>']) {
    const f=fixture();f.cards[0].insertAdjacentHTML('beforeend',markup);rejected('POE_ATTACHMENT_STATE_UNSETTLED');
  }
  fixture().cards[0].setAttribute('aria-busy','false');assert.equal(inspect().ok,true);
});
test('busy on the composer or controls and a nearby alert cannot hide outside the file card',()=>{
  for(const selector of ['main','[class^="GrowingTextArea_"]','[aria-label="Send message"]','[aria-label="Select attachment"]']) {
    fixture();document.querySelector(selector).setAttribute('aria-busy','true');
    rejected('POE_ATTACHMENT_STATE_UNSETTLED');
  }
  fixture();document.querySelector('main').insertAdjacentHTML('beforeend','<div role="alert">Attachment failed</div>');
  rejected('POE_ATTACHMENT_STATE_UNSETTLED');
});
test('historical quoted alert or progress content is data, not current upload state',()=>{
  fixture();const history=document.querySelector('#history');history.className='ChatMessage_chatMessage__synthetic';
  history.innerHTML='<div role="alert">Attachment failed</div><progress></progress><div aria-busy="true"></div>';
  assert.equal(inspect().ok,true);
});
test('unknown wrappers, children and inline markup stop rather than guessing file state',()=>{
  for(const change of [f=>f.wrapper.append(document.createElement('div')),
    f=>f.strip.append(document.createTextNode('Unrecognized upload error')),
    f=>f.cards[0].append(document.createElement('div')),
    f=>f.cards[0].querySelector('[class^="FileInfo_title__"]').innerHTML='<span>attachment-test.txt</span>',
    f=>f.cards[0].querySelector('[class^="FileInfo_metadata__"]').append(document.createElement('i')),
    f=>f.wrapper.append(f.strip.cloneNode(true)),f=>{
      const unexpected=document.createElement('section');unexpected.className=f.strip.className;
      unexpected.append(...Array.from(f.strip.childNodes));f.strip.replaceWith(unexpected);
    }]) {
    change(fixture());rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
  }
});
test('remove affordance must be the observed sole enabled card button',()=>{
  fixture().cards[0].querySelector('button').disabled=true;rejected('POE_ATTACHMENT_REMOVE_UNAVAILABLE');
  for(const change of [f=>f.cards[0].querySelector('button').className='Another_button__hash',
    f=>f.cards[0].querySelector('button').textContent='Retry',
    f=>f.cards[0].querySelector('button').setAttribute('aria-label','Delete chat'),
    f=>f.cards[0].append(document.createElement('button')),f=>f.cards[0].querySelector('svg').remove()]) {
    change(fixture());rejected('POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
  }
});
test('send button disagreement is unsettled, never a reason to send or retry',()=>{
  const f=fixture();f.send.disabled=true;rejected('POE_ATTACHMENT_STATE_UNSETTLED');
  const empty=fixture([]);empty.send.disabled=false;rejected('POE_ATTACHMENT_STATE_UNSETTLED',args([]));
});
test('success and failure paths leave DOM, question, listeners and text-executor state untouched',()=>{
  for(const fail of [false,true]) {
    const f=fixture();if(fail)f.send.disabled=true;
    const state=Object.freeze({task:'synthetic',stage:'UNCHANGED'});globalThis.__feishuPoeOwnerTextV1=state;
    let events=0;document.addEventListener('click',()=>events++);f.input.addEventListener('input',()=>events++);
    f.input.addEventListener('change',()=>events++);f.upload.addEventListener('change',()=>events++);
    const before=document.documentElement.outerHTML;const a=args(),snapshot=structuredClone(a);
    safe(inspect(a));assert.equal(document.documentElement.outerHTML,before);assert.equal(f.input.value,'');
    assert.equal(events,0);assert.deepEqual(a,snapshot);assert.equal(globalThis.__feishuPoeOwnerTextV1,state);
  }
});
test('arbitrary DOM errors are replaced by a fixed code without leaking text',()=>{
  fixture();globalThis.getComputedStyle=()=>{throw new Error('private webpage content');};
  const r=rejected('POE_ATTACHMENT_INSPECTION_FAILED');assert.equal(JSON.stringify(r).includes('private'),false);
});
test('function survives serialization without module closures or imported helpers',()=>{
  fixture();const result=runInNewContext(`(${poeAttachmentDom.toString()})(JSON.parse(payload))`,
    {document,location,getComputedStyle:style,payload:JSON.stringify(args())});
  assert.equal(result.ok,true,result.code);safe(result);
});
test('a syntactically valid wrong digest cannot be mistaken for verified page bytes',()=>{
  fixture();const result=safe(inspect(args([{...sample,sha256:'0'.repeat(64)}])));
  assert.equal(result.ok,true);assert.equal(result.exact_metadata_match,true);assert.equal(result.file_bytes_verified,false);
});

const draftQuestion='附件草稿检查：这段文字不会发送。';
const secondSource=readFileSync(new URL('../examples/attachment-second-test.txt',import.meta.url));
const secondSample={id:'b'.repeat(32),name:'attachment-second-test.txt',mime:'text/plain',size:secondSource.length,
  sha256:createHash('sha256').update(secondSource).digest('hex')};
const questionArgs=(question=draftQuestion,files=[sample,secondSample])=>({...args(files),expected_question:question});
function composerFixture(question=draftQuestion,files=[sample,secondSample]) {
  const f=fixture(files),mirror=document.createElement('div');
  mirror.className='GrowingTextArea_hidden__xLW0K';mirror.style.visibility='hidden';
  f.wrapper.insertBefore(f.input,f.strip);f.wrapper.insertBefore(mirror,f.strip);
  f.input.value=question;f.wrapper.setAttribute('data-replicated-value',question);
  return {...f,mirror};
}

test('observed two-file composer matches only an explicit exact frozen question',()=>{
  assert.equal(secondSource.length,118);const f=composerFixture();
  const result=safe(inspect(questionArgs()));
  assert.deepEqual(result,{mode:'poe_attachment_question_ui_inspection',poe_send_enabled:false,
    upload_verified:false,file_bytes_verified:false,context_verified:false,ok:true,
    code:'POE_ATTACHMENT_QUESTION_UI_MATCH',draft_state:'matching_question_and_files',visible_files:2,
    exact_metadata_match:true,send_control_enabled:true,question_matched:true});
  assert.equal(f.mirror.childNodes.length,0);assert.equal(JSON.stringify(result).includes(draftQuestion),false);
  assert.equal(JSON.stringify(result).includes(sample.name),false);
});

test('old two-key callers still refuse nonempty questions and cannot consume question snapshots',()=>{
  composerFixture();rejected('POE_ATTACHMENT_DRAFT_NOT_EMPTY',args([sample,secondSample]));
  const q=safe(inspect(questionArgs()));assert.notEqual(q.mode,'poe_attachment_ui_inspection');
  assert.notEqual(q.code,'POE_ATTACHMENT_UI_MATCH');assert.notEqual(q.draft_state,'matching_files');
});

test('question mode requires nonempty bounded well-formed text and a nonempty manifest',()=>{
  for(const question of [undefined,null,1,{},'', ' \t\n', 'x'.repeat(2001), '\u0000text', 'text\r\n',
    '\ud800', '\udc00', 'x\u007fy']) {
    composerFixture();rejected('POE_ATTACHMENT_ARGS_INVALID',{...questionArgs(),expected_question:question});
  }
  composerFixture();rejected('POE_ATTACHMENT_ARGS_INVALID',questionArgs(draftQuestion,[]));
  for(const question of ['🐳'.repeat(2000),'第一行\n第二行\t数据',' café ']) {
    composerFixture(question);assert.equal(safe(inspect(questionArgs(question))).ok,true);
  }
});

test('question input records reject getters, inherited values and extra fields before reading them',()=>{
  composerFixture();let reads=0;const a=questionArgs();
  Object.defineProperty(a,'expected_question',{enumerable:true,get(){reads++;return draftQuestion;}});
  rejected('POE_ATTACHMENT_ARGS_INVALID',a);assert.equal(reads,0);
  const b=Object.create({expected_question:draftQuestion});Object.assign(b,args([sample,secondSample]));
  rejected('POE_ATTACHMENT_ARGS_INVALID',b);
  rejected('POE_ATTACHMENT_ARGS_INVALID',{...questionArgs(),send:true});
});

test('question comparison never trims, normalizes, adds whitespace or accepts another draft',()=>{
  for(const actual of ['',draftQuestion+' ',draftQuestion+'\n','unrelated text','cafe\u0301']) {
    composerFixture(actual);rejected('POE_ATTACHMENT_QUESTION_MISMATCH',questionArgs(actual==='cafe\u0301'?'café':draftQuestion));
  }
});

test('observed replicated-value attribute must agree with exact question, not only the textarea',()=>{
  for(const value of [null,'',draftQuestion+' ','unrelated']) {
    const f=composerFixture();
    if(value===null)f.wrapper.removeAttribute('data-replicated-value');
    else f.wrapper.setAttribute('data-replicated-value',value);
    rejected('POE_ATTACHMENT_QUESTION_UNSETTLED',questionArgs());
  }
});

test('question inspection requires the whole frozen batch in order, even if send remains enabled',()=>{
  for(const files of [[sample],[secondSample,sample],[sample,secondSample,{...sample,id:'c'.repeat(32),name:'third.txt'}]]) {
    composerFixture(draftQuestion,files);
    rejected(files.length===2?'POE_ATTACHMENT_NAME_MISMATCH':'POE_ATTACHMENT_COUNT_MISMATCH',questionArgs());
  }
});

test('question mode retains strict metadata and rounded-size boundaries',()=>{
  composerFixture();document.querySelector('[class^="FileInfo_fileType__"]').textContent='PDF';
  rejected('POE_ATTACHMENT_TYPE_MISMATCH',questionArgs());
  const large={...secondSample,size:65536},files=[sample,large],f=composerFixture(draftQuestion,files);
  f.cards[1].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  const r=safe(inspect(questionArgs(draftQuestion,files)));assert.equal(r.ok,true);
  assert.equal(r.code,'POE_ATTACHMENT_QUESTION_UI_MATCH_ROUNDED_SIZE');
  assert.equal(r.exact_metadata_match,false);assert.equal(r.rounded_size_files,1);
  f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 108 byte';
  rejected('POE_ATTACHMENT_SIZE_MISMATCH',questionArgs(draftQuestion,files));
});

test('question mode rejects hidden or disabled evidence and a nonempty sizing mirror',()=>{
  const changes=[['POE_ATTACHMENT_LAYOUT_UNRECOGNIZED',f=>f.cards[1].hidden=true],
    ['POE_ATTACHMENT_CONTROL_UNAVAILABLE',f=>f.input.disabled=true],
    ['POE_ATTACHMENT_CONTROL_UNAVAILABLE',f=>f.input.setAttribute('readonly','')],
    ['POE_ATTACHMENT_STATE_UNSETTLED',f=>f.send.disabled=true],
    ['POE_ATTACHMENT_LAYOUT_UNRECOGNIZED',f=>f.mirror.textContent=draftQuestion]];
  for(const [code,change] of changes){change(composerFixture());rejected(code,questionArgs());}
});

test('question mode rejects busy or error controls without treating historical content as a live signal',()=>{
  for(const markup of ['<progress></progress>','<div role="alert">Failed</div>','<span aria-busy="true"></span>']) {
    composerFixture();document.querySelector('main').insertAdjacentHTML('beforeend',markup);
    rejected('POE_ATTACHMENT_STATE_UNSETTLED',questionArgs());
  }
  composerFixture();const history=document.querySelector('#history');history.className='ChatMessage_chatMessage__synthetic';
  history.innerHTML='<div role="alert">Quoted failure</div>';
  assert.equal(safe(inspect(questionArgs())).ok,true);
});

test('question mode rechecks the input and its mirror before returning a snapshot',()=>{
  for(const target of ['input','mirror']) {
    const f=composerFixture();const originalStyle=getComputedStyle;let changed=false;
    globalThis.getComputedStyle=node=>{
      if(node===f.cards[1]&&!changed) {
        changed=true;
        if(target==='input')f.input.value='external edit';
        else f.wrapper.setAttribute('data-replicated-value','external edit');
      }
      return originalStyle(node);
    };
    rejected(target==='input'?'POE_ATTACHMENT_QUESTION_MISMATCH':'POE_ATTACHMENT_QUESTION_UNSETTLED',questionArgs());
  }
});

test('a replaced input cannot reuse a snapshot of the previously checked composer',()=>{
  const f=composerFixture(),originalStyle=getComputedStyle;let changed=false;
  globalThis.getComputedStyle=node=>{
    if(node===f.cards[1]&&!changed){changed=true;f.input.replaceWith(f.input.cloneNode(true));}
    return originalStyle(node);
  };
  rejected('POE_ATTACHMENT_PAGE_CHANGED',questionArgs());
});

test('question inspection is read-only, does not read FileList, and emits no question or file contents',()=>{
  for(const bad of [false,true]) {
    const f=composerFixture();if(bad)f.send.disabled=true;
    let events=0,reads=0;
    Object.defineProperty(f.upload,'files',{get(){reads++;throw new Error('unavailable');}});
    for(const type of ['input','change','click'])document.addEventListener(type,()=>events++);
    const before=document.documentElement.outerHTML,a=questionArgs(),frozen=structuredClone(a);
    const result=safe(inspect(a));
    assert.equal(document.documentElement.outerHTML,before);assert.equal(f.input.value,draftQuestion);
    assert.equal(reads,0);assert.equal(events,0);assert.deepEqual(a,frozen);
    for(const value of [draftQuestion,sample.name,sample.sha256,ENTRY])assert.equal(JSON.stringify(result).includes(value),false);
  }
});

test('question inspection remains self-contained when serialized into an isolated world',()=>{
  composerFixture();const result=runInNewContext(`(${poeAttachmentDom.toString()})(JSON.parse(payload))`,
    {document,location,getComputedStyle:style,payload:JSON.stringify(questionArgs())});
  assert.equal(result.ok,true,result.code);assert.equal(result.question_matched,true);safe(result);
});
