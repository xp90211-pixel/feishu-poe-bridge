import test from 'node:test';
import assert from 'node:assert/strict';
import {parseHTML} from 'linkedom';
import {inspectLoginPage} from '../extension/daily-login-page.mjs';
import {checkLogin,TARGET} from '../extension/daily-login-check.mjs';

function page(){
  const {document}=parseHTML('<html><head><title>GPT-5.4-Nano - Poe</title></head><body>'
    +'<ul data-pdl-sidebar-menu><li><a href="/settings" aria-label="Settings"></a></li>'
    +'<li data-pdl-sidebar-menu-item><button data-pdl-sidebar-menu-button data-state="closed" aria-label="Synthetic">'
    +'<div data-pdl-avatar><img alt="Synthetic"></div><span>Synthetic</span></button></li></ul>'
    +'<main><h2>GPT-5.4-Nano</h2><textarea placeholder="Message"></textarea>'
    +'<button aria-label="Send message" disabled></button><input type="file"></main></body></html>');
  let fileCount=0;
  class SyntheticFiles {get length(){return fileCount;}item(){return null;}}
  class SyntheticInput {get files(){return new SyntheticFiles();}}
  document.visibilityState='visible';
  const window={HTMLInputElement:SyntheticInput,FileList:SyntheticFiles,
    getComputedStyle:e=>({display:e.style.display||'block',visibility:e.style.visibility||'visible',opacity:e.style.opacity||'1'}),
    performance:{getEntriesByType:()=>[{name:'visible',startTime:0}]}};
  const location={href:TARGET};
  return {document,window,location,setFiles:n=>{fileCount=n;},read:()=>inspectLoginPage({document,window,location})};
}

test('signed-in UI proof does not change DOM or return account labels',()=>{
  const f=page(),before=f.document.toString(),result=f.read();
  assert.equal(result.code,'HEADLESS_LOGIN_UI_READY');assert.equal(result.ok,true);
  assert.equal(f.document.toString(),before);assert.equal(JSON.stringify(result).includes('Synthetic'),false);
});
test('observed Chinese controls work even when html lang remains English',()=>{
  const f=page();f.document.documentElement.setAttribute('lang','en');
  f.document.querySelector('textarea').setAttribute('placeholder','信息');
  f.document.querySelector('main button').setAttribute('aria-label','发送信息');
  f.document.querySelector('a').setAttribute('aria-label','设置');
  const before=f.document.toString(),result=f.read();
  assert.equal(result.code,'HEADLESS_LOGIN_UI_READY');assert.equal(result.ui_locale,'zh-CN');
  assert.equal(f.document.toString(),before);assert.equal(JSON.stringify(result).includes('Synthetic'),false);
});
test('unknown or mixed locale controls cannot substitute for the observed complete contract',()=>{
  for(const change of [f=>f.document.querySelector('textarea').setAttribute('placeholder','anything'),
    f=>f.document.querySelector('textarea').setAttribute('placeholder','信息'),
    f=>f.document.querySelector('a').setAttribute('aria-label','设置'),
    f=>f.document.querySelector('main').insertAdjacentHTML('beforeend','<textarea placeholder="信息"></textarea>')]){
    const f=page();change(f);assert.equal(f.read().ok,false);
  }
  const f=page();f.document.querySelector('textarea').setAttribute('placeholder','anything');
  assert.equal(f.read().code,'HEADLESS_LOGIN_LOCALE_UNSUPPORTED');
});
test('challenge and visible login stop even if a usable composer is present',()=>{
  for(const [html,code] of [['<iframe title="challenge"></iframe>','HEADLESS_LOGIN_CHALLENGE'],
    ['<button>Log in</button>','HEADLESS_LOGIN_REQUIRED'],['<input autocomplete="one-time-code">','HEADLESS_LOGIN_REQUIRED'],
    ['<dialog open></dialog>','HEADLESS_LOGIN_PAGE_BLOCKED']]){
    const f=page();f.document.body.insertAdjacentHTML('beforeend',html);
    assert.equal(f.read().code,code);
  }
});
test('missing account identity, nonempty drafts/files or another model do not prove login readiness',()=>{
  for(const change of [f=>f.document.querySelector('ul').remove(),f=>f.document.querySelector('textarea').value='existing draft',
    f=>f.setFiles(1),f=>f.document.querySelector('h2').textContent='Another',f=>f.location.href='https://poe.com/login']){
    const f=page();change(f);const before=f.document.toString();assert.equal(f.read().ok,false);assert.equal(f.document.toString(),before);
  }
});

function runner({permission=true,proof=null,documentChanges=false,tabChanges=false,neverLoads=false,mixedWindow=false}={}){
  let now=0,calls=0,reads=0,created=0,removed=[];const specs=[];
  const tab={id:3,windowId:2,status:neverLoads?'loading':'complete',url:TARGET,incognito:false};
  const api={permissions:{contains:async()=>permission},
    windows:{getAll:async()=>[{id:1,tabs:[{id:1,url:'about:blank'}]}],
      create:async()=>{created++;return {id:2,tabs:[tab]};},
      get:async()=>({id:2,tabs:mixedWindow?[tab,{id:99,url:'https://example.test'}]:[tab]}),
      remove:async id=>{removed.push(id);}},
    tabs:{get:async()=>{reads++;return {...tab,url:tabChanges&&reads>1?'https://poe.com/chat/another':TARGET};}},
    scripting:{executeScript:async spec=>{
      specs.push(spec);calls++;
      return [{frameId:0,documentId:documentChanges&&calls>1?'different-document':'original-document',
        result:typeof proof==='function'?proof(calls):proof??{ok:true,code:'HEADLESS_LOGIN_UI_READY',signed_in_ui_verified:true,empty_composer:true,native_file_count:0,ui_locale:'en',visibility:'visible',initial_visibility:'visible'}}];
    }}};
  return {api,specs,removed,run:()=>checkLogin({chromeAPI:api,clock:()=>now,pause:async ms=>{now+=ms;}}),created:()=>created};
}
test('readiness requires two observations in the same document, then closes only its created window',async()=>{
  const f=runner(),result=await f.run();assert.equal(result.ok,true,result.code);assert.equal(result.observations,2);
  assert.deepEqual(f.specs[0].target,{tabId:3,frameIds:[0]});assert.deepEqual(f.specs[1].target,{tabId:3,documentIds:['original-document']});
  assert.deepEqual(f.removed,[2]);assert.equal(result.poe_send_enabled,false);assert.equal(result.read_only,true);
});
test('missing optional permission never navigates or asks Chrome to grant it',async()=>{
  const f=runner({permission:false}),result=await f.run();assert.equal(result.code,'HEADLESS_LOGIN_PERMISSION_REQUIRED');
  assert.equal(f.created(),0);assert.equal(f.specs.length,0);
});
test('document or tab changes cannot be accepted as a new successful context',async()=>{
  for(const opts of [{documentChanges:true},{tabChanges:true}]){
    const f=runner(opts),result=await f.run();assert.equal(result.ok,false);assert.deepEqual(f.removed,[2]);
  }
});
test('two different locale proofs in one document are not a stable ready state',async()=>{
  const f=runner({proof:n=>({ok:true,code:'HEADLESS_LOGIN_UI_READY',signed_in_ui_verified:true,
    empty_composer:true,native_file_count:0,ui_locale:n===1?'en':'zh-CN',visibility:'visible',initial_visibility:'visible'})});
  assert.equal((await f.run()).code,'HEADLESS_LOGIN_LOCALE_CHANGED');assert.deepEqual(f.removed,[2]);
});
test('challenge is read once without retry while ordinary loading has a finite deadline',async()=>{
  const challenge=runner({proof:{ok:false,code:'HEADLESS_LOGIN_CHALLENGE'}});
  assert.equal((await challenge.run()).code,'HEADLESS_LOGIN_CHALLENGE');assert.equal(challenge.specs.length,1);
  const loading=runner({neverLoads:true});assert.equal((await loading.run()).code,'HEADLESS_LOGIN_TIMED_OUT');assert.equal(loading.specs.length,0);
});
test('an unexpected tab prevents closing the window and invalidates the success',async()=>{
  const f=runner({mixedWindow:true}),result=await f.run();assert.equal(result.ok,false);
  assert.equal(result.cleanup_code,'HEADLESS_LOGIN_CLEANUP_UNCONFIRMED');assert.deepEqual(f.removed,[]);
});

test('Chrome privacy interstitials stop before page inspection without bypassing or retrying',async()=>{
  for(const title of ['隐私设置错误','Privacy error']){
    const f=runner(),get=f.api.tabs.get;
    f.api.tabs.get=async()=>({...await get(),title});
    const result=await f.run();
    assert.equal(result.code,'HEADLESS_LOGIN_BROWSER_SECURITY_PAGE');
    assert.equal(result.ok,false);assert.equal(result.observations,0);
    assert.equal(f.specs.length,0);assert.deepEqual(f.removed,[2]);
    assert.equal(result.poe_send_enabled,false);
  }
});

test('Chrome API failures identify their stage without leaking exception text',async()=>{
  for(const [area,method,code,closed] of [
    ['permissions','contains','HEADLESS_LOGIN_PERMISSION_CHECK_FAILED',false],
    ['windows','getAll','HEADLESS_LOGIN_WINDOW_LIST_FAILED',false],
    ['windows','create','HEADLESS_LOGIN_WINDOW_CREATE_FAILED',false],
    ['tabs','get','HEADLESS_LOGIN_TAB_READ_FAILED',true],
    ['scripting','executeScript','HEADLESS_LOGIN_PAGE_READ_FAILED',true],
  ]){
    const f=runner();let attempts=0;
    f.api[area][method]=async()=>{attempts++;throw new Error('private-account@example.test secret-token');};
    const result=await f.run();
    assert.equal(result.code,code);assert.equal(result.ok,false);assert.equal(attempts,1);
    assert.equal(result.window_closed,closed);
    assert.equal(JSON.stringify(result).includes('secret-token'),false);
    assert.equal(JSON.stringify(result).includes('private-account'),false);
  }
});
