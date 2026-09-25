import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {parseHTML} from 'linkedom';
import {installDailyBackground} from '../extension/background.js';
import {installDailyPopup} from '../extension/popup.js';

function fixture(){
  const calls=[];let listener;
  const api={runtime:{id:'synthetic',getURL:path=>'chrome-extension://synthetic/'+path,
    onMessage:{addListener:fn=>{listener=fn;}},connectNative:name=>{calls.push(name);return {};}}};
  class Controller{
    constructor(options){calls.push('create');this.options=options;}
    install(){calls.push('install');}
    async enable(){calls.push('enable');return {ok:true};}
    async disable(){calls.push('disable');return {ok:true};}
    async status(){calls.push('status');return {ok:true};}
  }
  const controller=installDailyBackground(api,{Controller});
  const sender={id:api.runtime.id,url:api.runtime.getURL('popup.html')};
  return {api,calls,controller,sender,send:(request,from=sender)=>new Promise(resolve=>listener(request,from,resolve))};
}

test('ordinary production initializes only one daily controller and uses the existing Native host',async()=>{
  const f=fixture();assert.deepEqual(f.calls,['create','install']);
  for(const action of ['daily-enable','daily-status','daily-disable'])assert.equal((await f.send({action})).ok,true);
  f.controller.options.connect();assert.equal(f.calls.at(-1),'com.feishu_poe.bridge');
});

test('ordinary entry rejects old executable actions, extra fields and foreign senders',async()=>{
  const f=fixture();
  for(const action of ['dev-enable','connect-browser-mock','connect-poe-text','start-attachment-acceptance','constructor'])
    assert.equal((await f.send({action})).code,'INVALID_REQUEST');
  assert.equal((await f.send({action:'daily-enable',script:'anything'})).code,'INVALID_REQUEST');
  for(const sender of [{...f.sender,id:'other'},{...f.sender,url:'https://poe.com/'},{...f.sender,url:f.sender.url+'#x'}])
    assert.equal((await f.send({action:'daily-enable'},sender)).code,'SENDER_REJECTED');
  assert.deepEqual(f.calls,['create','install']);
});

test('ordinary popup does no legacy startup work and requests only Poe permission on its button',async()=>{
  const {document}=parseHTML(readFileSync(new URL('../extension/popup.html',import.meta.url),'utf8'));
  const calls=[];
  const api={runtime:{id:'synthetic',sendMessage:async value=>{calls.push(value);return {ok:true};}},
    permissions:{request:async value=>{calls.push(value);return true;}}};
  installDailyPopup(document,api);assert.deepEqual(calls,[]);
  assert.deepEqual([...document.querySelectorAll('button')].map(e=>e.id),['daily-permission','daily-enable','daily-status','daily-disable']);
  document.getElementById('daily-permission').click();await new Promise(r=>setImmediate(r));
  assert.deepEqual(calls,[{origins:['https://poe.com/*']}]);
  document.getElementById('daily-enable').click();await new Promise(r=>setImmediate(r));
  assert.deepEqual(calls[1],{action:'daily-enable'});
});
