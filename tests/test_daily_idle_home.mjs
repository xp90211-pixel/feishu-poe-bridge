import test from 'node:test';
import assert from 'node:assert/strict';
import {parseHTML} from 'linkedom';
import {inspectDailyIdleHome} from '../extension/daily-idle-home.mjs';

function fixture(){
  const {document}=parseHTML('<html><body><aside><button aria-label="Settings"></button></aside><main>'
    +'<div class="GrowingTextArea_growWrap__fixture"><textarea placeholder="Start a new chat"></textarea>'
    +'<div class="GrowingTextArea_hidden__fixture"></div></div><input type="file">'
    +'<button aria-label="Send message" disabled></button></main>'
    +'<div style="display:none"><div role="alertdialog"></div><iframe title="onetrust-text-resize" aria-hidden="true"></iframe></div>'
    +'</body></html>');
  const location={href:'https://poe.com/'};
  const window={getComputedStyle:e=>({display:e.style.display||'block',visibility:e.style.visibility||'visible',
    contentVisibility:e.style.contentVisibility||'visible',opacity:e.style.opacity||'1'})};
  const file=document.querySelector('input');Object.defineProperty(file,'files',{value:[],writable:true});
  return {document,location,window,file,read:()=>inspectDailyIdleHome({document,window,location})};
}

test('observed empty logged-in home accepts a hidden privacy dialog without changing the DOM',()=>{
  const f=fixture(),before=f.document.toString();
  assert.deepEqual(f.read(),{ok:true,code:'DAILY_IDLE_HOME_VERIFIED'});
  assert.equal(f.document.toString(),before);
});

function chineseHome(){
  const f=fixture();f.document.querySelector('textarea').setAttribute('placeholder','开始新的聊天');
  f.document.querySelector('[aria-label="Send message"]').setAttribute('aria-label','发送信息');
  f.document.querySelector('aside').innerHTML='<ul data-pdl-sidebar-menu><li><a href="/settings" aria-label="设置"></a></li>'
    +'<li data-pdl-sidebar-menu-item><button data-pdl-sidebar-menu-button data-state="closed" aria-label="Synthetic">'
    +'<div data-pdl-avatar><img alt="Synthetic"></div><span>Synthetic</span></button></li></ul>';
  return f;
}
test('Chinese empty home requires the observed sidebar account structure and never returns its label',()=>{
  const f=chineseHome(),before=f.document.toString(),result=f.read();
  assert.equal(result.ok,true);assert.equal(JSON.stringify(result).includes('Synthetic'),false);
  assert.equal(f.document.toString(),before);
  for(const mutate of [g=>g.document.querySelector('img').setAttribute('alt','different'),
    g=>g.document.querySelector('[data-pdl-sidebar-menu-button]').remove(),
    g=>g.document.querySelector('a').setAttribute('aria-label','Settings'),
    g=>g.document.querySelector('[aria-label="发送信息"]').setAttribute('aria-label','Send message'),
    g=>g.document.querySelector('textarea').value='保留草稿']){
    const g=chineseHome();mutate(g);assert.equal(g.read().ok,false);
  }
});

test('visible login, challenge, dialog or masked composer prevents using the home',()=>{
  for(const mutate of [
    f=>f.document.body.insertAdjacentHTML('beforeend','<input type="password">'),
    f=>f.document.querySelector('iframe').setAttribute('title','challenge'),
    f=>f.document.querySelector('[role="alertdialog"]').parentElement.style.display='block',
    f=>f.document.querySelector('main').setAttribute('aria-hidden','true'),
    f=>f.document.querySelector('main').style.opacity='0',
    f=>f.document.querySelector('[aria-label="Settings"]').remove(),
  ]){const f=fixture();mutate(f);assert.equal(f.read().ok,false);}
});

test('draft, selected file, upload card or active generation is never discarded',()=>{
  for(const mutate of [
    f=>f.document.querySelector('textarea').value='private draft',
    f=>f.document.querySelector('[class*="GrowingTextArea_hidden__"]').textContent='uncommitted draft',
    f=>f.file.files=[{name:'private'}],f=>f.file.files=undefined,
    f=>f.document.querySelector('main').insertAdjacentHTML('beforeend','<div class="ChatMessageInputAttachments_attachment__x"></div>'),
    f=>f.document.querySelector('main').insertAdjacentHTML('beforeend','<button aria-label="Stop message"></button>'),
    f=>f.document.querySelector('[aria-label="Send message"]').removeAttribute('disabled'),
  ]){const f=fixture();mutate(f);const before=f.document.toString();assert.equal(f.read().ok,false);assert.equal(f.document.toString(),before);}
});

test('only exact home and the unique observed composer are accepted',()=>{
  for(const url of ['https://poe.com/?bot=GPT-5.4-Nano','https://poe.com/#home','https://poe.com/login','https://example.com/']){
    const f=fixture();f.location.href=url;assert.equal(f.read().ok,false);
  }
  for(const mutate of [f=>f.document.querySelector('main').insertAdjacentHTML('beforeend','<textarea></textarea>'),
    f=>f.document.querySelector('textarea').setAttribute('placeholder','Message'),
    f=>f.document.querySelector('main').insertAdjacentHTML('beforeend','<div class="ChatMessage_chatMessage__x"></div>')]){
    const f=fixture();mutate(f);assert.equal(f.read().ok,false);
  }
});
