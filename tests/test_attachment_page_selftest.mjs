import assert from 'node:assert/strict';
import test from 'node:test';
import {runInContext} from 'node:vm';
import {pageFixture} from './attachment_page_fixture.mjs';
import {routerFixture} from './attachment_router_fixture.mjs';
import {until} from './attachment_preview_fixture.mjs';
import {checkAttachmentPageFiles} from '../extension/attachment-page-diagnostics.mjs';

const run=f=>runInContext('globalThis.__feishuPoeAttachmentPageV1.selfTest()',f.context);
const clean=f=>assert.equal(f.time.timers.size,0);
const fixture=async()=>{
  const f=await routerFixture();
  f.chromeAPI.tabs.query=async()=>[{id:f.job.tab_id,url:f.job.target_url}];
  f.chromeAPI.runtime={connectNative:()=>{throw new Error('MUST_NOT_OPEN_NATIVE');}};
  return f;
};

test('packaged self-test creates and releases one same-realm File from fixed bytes without reading or editing DOM',async()=>{
  let creations=0;
  class CountedFile extends File {constructor(...args){super(...args);creations++;}}
  const f=await pageFixture({fileConstructor:CountedFile});
  const before=f.document.toString();
  f.document.querySelectorAll=()=>{throw new Error('SELFTEST_MUST_NOT_READ_PAGE');};
  const result=await run(f);
  assert.equal(result.ok,true);assert.equal(result.code,'ATTACHMENT_PAGE_FILE_SELFTEST_PASSED');
  assert.equal(result.verified_files,1);assert.equal(result.prepared_files,0);assert.equal(result.buffered_bytes,0);
  for(const key of ['file_selection_enabled','poe_send_enabled','upload_verified'])assert.equal(result[key],false);
  assert.match(result.sha256,/^[0-9a-f]{64}$/);assert.equal(creations,1);
  assert.deepEqual(await run(f),result);assert.equal(creations,1);
  assert.equal(f.document.toString(),before);clean(f);
});

test('self-test does not consume the independent document receiver session',async()=>{
  const f=await pageFixture();assert.equal((await run(f)).ok,true);
  assert.equal((await f.start()).state,'RECEIVING');
  assert.equal((await run(f)).code,'ATTACHMENT_PAGE_ALREADY_STARTED');
  await f.call('cancel');clean(f);
});

test('concurrent self-tests share one owned operation and cannot start a receiver while File preparation runs',async()=>{
  let release;
  class SlowFile extends File {async arrayBuffer(){const bytes=await super.arrayBuffer();return new Promise(r=>{release=()=>r(bytes);});}}
  const f=await pageFixture({fileConstructor:SlowFile});
  const first=run(f),second=run(f);await until(()=>!!release);
  assert.equal((await f.start()).code,'ATTACHMENT_PAGE_SELFTEST_RUNNING');
  release();assert.equal((await first).ok,true);assert.deepEqual(await second,await first);clean(f);
});

test('incorrect File readback fails the self-test and releases all owned buffers',async()=>{
  class BadFile extends File {async arrayBuffer(){const bytes=await super.arrayBuffer();new Uint8Array(bytes)[0]^=1;return bytes;}}
  const f=await pageFixture({fileConstructor:BadFile});
  const result=await run(f);assert.equal(result.code,'ATTACHMENT_PAGE_FILE_SELFTEST_FAILED');
  assert.equal(result.prepared_files,0);assert.equal(result.buffered_bytes,0);clean(f);
});

test('self-test timeout returns bounded failure and clears a late File readback instead of reporting success',async()=>{
  let release,readback;
  class SlowFile extends File {async arrayBuffer(){readback=await super.arrayBuffer();return new Promise(r=>{release=()=>r(readback);});}}
  const f=await pageFixture({fileConstructor:SlowFile});const pending=run(f);await until(()=>!!release);
  f.time.advance(5000);const result=await pending;
  assert.equal(result.code,'ATTACHMENT_PAGE_FILE_SELFTEST_TIMEOUT');assert.equal(result.prepared_files,0);
  release();await until(()=>new Uint8Array(readback).every(v=>v===0));
  assert.deepEqual(await run(f),result);clean(f);
});

test('a slow synchronous File constructor cannot return self-test success after the deadline',async()=>{
  let f;
  class SlowFile extends File {constructor(...args){super(...args);f.time.advance(5001,{fire:false});}}
  f=await pageFixture({fileConstructor:SlowFile});
  const result=await run(f);assert.equal(result.ok,false);assert.equal(result.prepared_files,0);clean(f);
});

test('popup diagnostics discovers the main document once and then injects only there, without Native Messaging',async()=>{
  const f=await fixture(),before=f.document.toString();
  const result=await checkAttachmentPageFiles(f.chromeAPI);
  assert.equal(result.ok,true);assert.equal(result.original_document_verified,true);
  assert.equal(result.prepared_files,0);assert.equal(result.buffered_bytes,0);
  assert.equal(f.calls.length,3);assert.deepEqual(f.calls[0].target,{tabId:f.job.tab_id,frameIds:[0]});
  for(const call of f.calls.slice(1)){assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
    assert.equal(call.world,'ISOLATED');}
  assert.equal(f.document.toString(),before);assert.equal(f.closes,0);clean(f);
});

test('a changed document, extra frame or replaced tab cannot pass self-test or trigger fallback injection',async()=>{
  for(const scenario of ['document','extra','url']) {
    const f=await fixture();
    f.setHook(async(details,execute)=>{
      const result=await execute();
      if(details.files){if(scenario==='document')result[0].documentId='replacement';
        if(scenario==='extra')result.push({...result[0],frameId:1});
        if(scenario==='url')f.location.href='https://poe.com/chat/replacement123';}
      return result;
    });
    const result=await checkAttachmentPageFiles(f.chromeAPI);
    assert.equal(result.ok,false);assert.equal(f.calls.length,2);clean(f);
  }
});

test('unsupported active pages and a fabricated enabled-capability result are never reported as self-test success',async()=>{
  const wrong=await fixture();wrong.chromeAPI.tabs.query=async()=>[{id:12,url:'https://poe.com.evil.test/GPT-5.4-Nano'}];
  assert.equal((await checkAttachmentPageFiles(wrong.chromeAPI)).code,'OPEN_POE_TAB_FIRST');assert.equal(wrong.calls.length,0);
  const f=await fixture();f.setHook(async(details,execute)=>{
    const values=await execute();if(f.calls.length===3)values[0].result.file_selection_enabled=true;return values;
  });
  assert.equal((await checkAttachmentPageFiles(f.chromeAPI)).ok,false);clean(f);
});
