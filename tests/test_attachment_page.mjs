import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {existsSync} from 'node:fs';
import {runInContext} from 'node:vm';
import {pageCopy} from '../extension/attachment-page-protocol.mjs';
import {attachmentDigest,attachmentCanonical} from '../extension/attachment-transfer.mjs';
import {pageFixture} from './attachment_page_fixture.mjs';
import {encode,until} from './attachment_preview_fixture.mjs';

function clear(f,result) {
  assert.equal(result.buffered_bytes,0);assert.equal(result.prepared_files,0);
  assert.equal(result.file_selection_enabled,false);assert.equal(result.poe_send_enabled,false);assert.equal(result.upload_verified,false);
  assert.equal(f.time.timers.size,0);assert.equal(f.listeners.get('pagehide')?.size||0,0);
}
async function ready(f){assert.equal((await f.start()).ok,true);await f.transfer();return f.intent();}

test('classic bundle is current and its isolated endpoint cannot be overwritten by reinjection',async()=>{
  const python=fileURLToPath(new URL('../.venv/Scripts/python.exe',import.meta.url));
  const candidate=process.env.DAILY_PAGE_BUNDLE_FOR_TESTS;
  const result=spawnSync(existsSync(python)?python:'python',['-X','utf8','scripts/build-attachment-page.py','--check',
    ...(candidate?['--daily-output',candidate]:[])],{encoding:'utf8'});
  assert.equal(result.status,0,result.stdout+result.stderr);
  const f=await pageFixture();assert.equal(f.installed.ok,true);assert.equal(f.install().code,'ATTACHMENT_PAGE_ALREADY_INSTALLED');
  assert.equal(runInContext('Object.getOwnPropertyDescriptor(globalThis,"__feishuPoeAttachmentPageV1").configurable',f.context),false);
  assert.equal(runInContext('Object.isFrozen(globalThis.__feishuPoeAttachmentPageV1)',f.context),true);
  assert.equal(runInContext('typeof modules',f.context),'undefined');
});

test('JSON frames become document-owned Files and a correlated intent without DOM mutation',async()=>{
  const f=await pageFixture({contents:[encode('\ufeff海星73\r\n'),encode('second'),encode('third')]}),before=f.document.toString();
  const request=await ready(f);assert.equal(request.ok,true,request.code);assert.equal(request.prepared_files,3);
  assert.equal(request.request.prepared_files,3);assert.equal(request.request.ui.code,'POE_ATTACHMENT_UI_EMPTY');
  assert.equal(request.request.history_sha256,f.job.history_sha256);
  const finished=await f.call('receipt',{receipt:f.receipt()});assert.equal(finished.ok,true,finished.code);
  assert.equal(finished.state,'RECORDED');assert.equal(finished.intent_state,'RECORDED');clear(f,finished);
  assert.equal(f.document.toString(),before);assert.equal((await f.call('status')).state,'RECORDED');
});

test('page cannot return the same intent twice even before a receipt arrives',async()=>{
  const f=await pageFixture();await ready(f);
  const r=await f.call('take_intent');assert.equal(r.code,'ATTACHMENT_PAGE_INTENT_ALREADY_DELIVERED');clear(f,r);
});

test('old sequence or another channel cannot continue a partially received batch',async()=>{
  for(const field of ['seq','channel']) {
    const f=await pageFixture();await f.start();await f.call('frame',{frame:f.frames[0]});
    const r=await f.dispatch({v:1,action:'status',channel:field==='channel'?'a'.repeat(32):'9'.repeat(32),seq:field==='seq'?2:3});
    assert.equal(r.ok,false);clear(f,r);
  }
});

test('cancel and pagehide destroy the pending bytes or document Files without repeating work',async()=>{
  for(const stage of ['bytes','files'])for(const kind of ['cancel','pagehide']) {
    const f=await pageFixture();await f.start();
    if(stage==='bytes')await f.call('frame',{frame:f.frames[0]});else{await f.transfer();await f.intent();}
    let result;
    if(kind==='cancel')result=await f.call('cancel');else{f.event('pagehide');result=await f.call('status');}
    assert.equal(result.state,'CANCELLED');clear(f,result);
    f.event('pageshow');const repeated=await f.call('start',{offer:f.offer,job:f.job});assert.equal(repeated.ok,false);clear(f,repeated);
  }
});

test('URL changes, replaced main and new history content stop held Files',async()=>{
  for(const change of [f=>f.location.href='https://poe.com/chat/another1234',
    f=>f.document.querySelector('main').replaceWith(f.document.querySelector('main').cloneNode(true)),
    f=>{const node=f.document.createElement('div');node.className='ChatMessage_chatMessage__xkgHx';f.document.querySelector('main').append(node);}]) {
    const f=await pageFixture();await ready(f);change(f);f.time.advance(250);
    const r=await f.call('status');assert.equal(r.ok,false);clear(f,r);
  }
});

test('original history is verified against actual message hashes and stays watched',async()=>{
  const history=[{user_message_id:'message-101',assistant_message_id:'message-102',
    question_hash:await attachmentDigest(encode('此前的问题')),answer_hash:await attachmentDigest(encode('此前的回答'))}];
  const f=await pageFixture({history});f.document.querySelector('p').remove();
  for(const [id,role,text] of [['message-101','user','此前的问题'],['message-102','assistant','此前的回答']]) {
    const row=f.document.createElement('div');row.id=id;row.className='ChatMessage_chatMessage__xkgHx';row.setAttribute('data-complete','true');
    row.innerHTML='<div class="'+(role==='user'?'ChatMessage_rightSideMessageWrapper__r0roB':'Message_leftSideMessageBubble__VPdk6')+'">'+
      '<div class="Message_selectableText__SQ8WH"></div><button aria-label="Copy message"></button><button aria-label="Follow up"></button></div>';
    row.querySelector('.Message_selectableText__SQ8WH').textContent=text;f.document.querySelector('#messages').append(row);
  }
  await ready(f);f.document.querySelector('.Message_selectableText__SQ8WH').textContent='替换后的问题';f.time.advance(250);
  const r=await f.call('status');assert.equal(r.code,'ATTACHMENT_PAGE_HISTORY_CHANGED');clear(f,r);
});

test('a fake original history digest or occupied draft prevents accepting bytes',async()=>{
  for(const mode of ['history','draft','modal']) {
    const f=await pageFixture();
    if(mode==='history')f.job.history_sha256='0'.repeat(64);
    if(mode==='draft')f.document.querySelector('textarea').value='我的草稿';
    if(mode==='modal')f.document.body.insertAdjacentHTML('beforeend','<div role="dialog"></div>');
    const r=await f.start();assert.equal(r.ok,false);assert.equal(r.code,'ATTACHMENT_PAGE_HISTORY_UNVERIFIED');clear(f,r);
  }
});

test('corrupt or incomplete frames never create a File or intent',async()=>{
  for(const mode of ['chunk','end']) {
    const f=await pageFixture();await f.start();await f.call('frame',{frame:f.frames[0]});
    const frame=structuredClone(f.frames[mode==='chunk'?1:f.frames.length-1]);
    if(mode==='chunk')frame.sha256='0'.repeat(64);
    const r=await f.call('frame',{frame});assert.equal(r.ok,false);assert.equal(r.intent_state,'NOT_REQUESTED');clear(f,r);
  }
});

test('foreign or action-enabled receipts are rejected after one intent delivery',async()=>{
  for(const change of [r=>r.file_selection_enabled=true,r=>r.context_id='0'.repeat(64),r=>r.deadline_ms++]) {
    const f=await pageFixture();await ready(f);const receipt=f.receipt();change(receipt);
    const r=await f.call('receipt',{receipt});assert.equal(r.ok,false);assert.equal(r.intent_state,'UNKNOWN');clear(f,r);
  }
});

test('deadline and backwards clocks clear the document even while no RPC is arriving',async()=>{
  for(const mode of ['expired','rollback']) {
    const f=await pageFixture();await ready(f);
    if(mode==='expired')f.time.advance(30000);else{f.time.wall=999;f.time.advance(0,{wall:false,mono:false,fire:false});f.time.advance(250,{wall:false});}
    const r=await f.call('status');assert.equal(r.ok,false);clear(f,r);
  }
});

test('cancellation during delayed page File readback releases late buffers without reviving the endpoint',async()=>{
  let entered=false,release,readback;
  class SlowFile extends File {async arrayBuffer(){readback=await super.arrayBuffer();entered=true;await new Promise(r=>{release=r;});return readback;}}
  const f=await pageFixture({fileConstructor:SlowFile});await f.start();await f.transfer();await until(()=>entered);
  f.event('pagehide');const r=await f.call('status');clear(f,r);
  release();await until(()=>new Uint8Array(readback).every(b=>b===0));clear(f,await f.call('status'));
});

test('concurrent frames and late cryptographic results cannot reassemble after cancellation',async()=>{
  let hold=false,entered=false,release;
  const cryptoApi={randomUUID:()=>crypto.randomUUID(),subtle:{digest:async(...args)=>{
    const result=await crypto.subtle.digest(...args);if(hold){entered=true;await new Promise(r=>{release=r;});}return result;
  }}};
  const f=await pageFixture({cryptoApi});await f.start();hold=true;
  const pending=f.call('frame',{frame:f.frames[0]});await until(()=>entered);
  const r=await f.call('status');assert.equal(r.code,'ATTACHMENT_PAGE_CONCURRENT_REQUEST');clear(f,r);
  assert.equal((await pending).ok,false);hold=false;release();await new Promise(r=>setImmediate(r));clear(f,await f.call('status'));
});

test('bounded JSON copier rejects getters, symbols, hidden fields and non-JSON objects',()=>{
  for(const value of [Object.assign(Object.create(null),{x:1}),{x:()=>{}},{x:Infinity},{x:'x'.repeat(32769)},
    Object.defineProperty({},'secret',{value:1}),{[Symbol('s')]:1}])assert.throws(()=>pageCopy(value));
  let read=0;assert.throws(()=>pageCopy(Object.defineProperty({},'x',{enumerable:true,get:()=>{read++;return 1;}})));
  assert.equal(read,0);const a={x:[1,'海星']},b=pageCopy(a);a.x[1]='changed';assert.deepEqual(b,{x:[1,'海星']});
});
