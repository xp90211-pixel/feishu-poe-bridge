import assert from 'node:assert/strict';
import test from 'node:test';
import {observationFixture} from './attachment_observation_fixture.mjs';
import {OBSERVATION_KEY,RETEST_OBSERVATION_KEY,RETEST_OBSERVATION_ID} from '../extension/file-selection-observation-protocol.mjs';
import {until} from './attachment_preview_fixture.mjs';
import {createContext,runInContext} from 'node:vm';
import {readFileSync} from 'node:fs';
import {parseHTML} from 'linkedom';
import {readDailyPopupDiagnostics} from '../extension/daily-popup-diagnostics.mjs';

const clean=f=>{f.finish();assert.equal(f.time.timers.size,0);};
const reordered=value=>Array.isArray(value)?value.map(reordered):value&&typeof value==='object'
  ?Object.fromEntries(Object.keys(value).sort().map(key=>[key,reordered(value[key])])):value;
test('storage may reorder every object key while preserving the complete marker values',async()=>{
  const f=await observationFixture();
  f.setStoreHook(value=>Object.assign(f.storage,reordered(structuredClone(value))));
  const result=await f.client.start({confirmed:true});assert.equal(result.ok,true,JSON.stringify(result));
  assert.equal(f.removeClicks,1);assert.equal(f.events.length,2);clean(f);
});
test('marker value changes, missing fields or additional fields stop before selecting any file',async()=>{
  for(const kind of ['value','missing','extra']) {
    const f=await observationFixture();f.setStoreHook(value=>{
      const saved=reordered(structuredClone(value));
      if(kind==='value')saved[OBSERVATION_KEY].request.context.document_id='different-document';
      if(kind==='missing')delete saved[OBSERVATION_KEY].result;
      if(kind==='extra')saved[OBSERVATION_KEY].extra=true;
      Object.assign(f.storage,saved);
    });
    const result=await f.client.start({confirmed:true});assert.equal(result.code,'SYNTHETIC_SELECTION_MARKER_UNVERIFIED');
    assert.equal(result.observation_consumed,true);assert.equal(f.events.length,0);assert.equal(f.removeClicks,0);
    assert.equal((await f.newClient().start({confirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');clean(f);
  }
});
const reviewFixture=async()=>{
  const f=await observationFixture();
  f.setStoreHook(value=>{Object.assign(f.storage,reordered(structuredClone(value)));throw Error('SIMULATED_MARKER_ACK_LOST');});
  assert.equal((await f.client.start({confirmed:true})).observation_consumed,true);
  assert.equal(f.events.length,0);assert.equal(f.marker.result,null);
  f.setStoreHook(null);f.time.advance(60001);return f;
};
test('reviewed retest needs an additional explicit confirmation before any storage or page access',async()=>{
  const f=await reviewFixture(),client=f.newRetestClient(),before=f.calls.length;
  assert.equal((await client.start({confirmed:true})).code,'LOCAL_RETEST_CONFIRMATION_REQUIRED');
  assert.equal(f.calls.length,before);assert.equal(f.retestMarker,undefined);assert.equal(f.events.length,0);clean(f);
});
test('one reviewed retest preserves the exact old marker, binds its hash and cannot be repeated after reload',async()=>{
  const f=await reviewFixture(),original=structuredClone(f.marker),client=f.newRetestClient();
  const result=await client.start({confirmed:true,reviewConfirmed:true});
  assert.equal(result.ok,true,JSON.stringify(result));assert.equal(result.observation_id,RETEST_OBSERVATION_ID);
  assert.deepEqual(f.marker,original);assert.match(f.retestMarker.review_of,/^[a-f0-9]{64}$/);
  assert.equal(f.removeClicks,1);assert.equal(f.events.length,2);
  assert.equal((await client.status()).observation_id,RETEST_OBSERVATION_ID);
  assert.equal((await f.newRetestClient().start({confirmed:true,reviewConfirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');
  assert.equal((await f.newClient().start({confirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');
  assert.equal(f.removeClicks,1);assert.deepEqual(f.marker,original);clean(f);
});
test('reviewed retest refuses missing, completed, changed-scope, malformed and still-active original records',async()=>{
  for(const kind of ['missing','complete','scope','extra','active','history']) {
    const f=await reviewFixture();
    if(kind==='missing')delete f.storage[OBSERVATION_KEY];
    if(kind==='complete')f.marker.result={ok:true};
    if(kind==='scope')f.marker.request.context.target_url='https://poe.com/chat/original1234';
    if(kind==='extra')f.marker.extra=true;
    if(kind==='active'){f.marker.created_ms=f.time.wall;f.marker.request.deadline_ms=f.time.wall+30000;}
    if(kind==='history')f.marker.request.context.history_sha256='a'.repeat(64);
    const old=structuredClone(f.storage),result=await f.newRetestClient().start({confirmed:true,reviewConfirmed:true});
    assert.equal(result.ok,false,kind);assert.equal(result.observation_consumed,false);
    assert.equal(f.retestMarker,undefined);assert.deepEqual(f.storage,old);assert.equal(f.events.length,0);clean(f);
  }
});
test('changing the old record after the retest is recorded stops before selection and preserves both records',async()=>{
  const f=await reviewFixture();f.setStoreHook(value=>{
    Object.assign(f.storage,reordered(structuredClone(value)));
    if(Object.hasOwn(value,RETEST_OBSERVATION_KEY))f.marker.request.context.document_id='changed-original-document';
  });
  const result=await f.newRetestClient().start({confirmed:true,reviewConfirmed:true});
  assert.equal(result.code,'SYNTHETIC_SELECTION_REVIEW_SOURCE_CHANGED');assert.equal(result.observation_consumed,true);
  assert.equal(f.events.length,0);assert.equal(f.retestMarker.consumed,true);
  assert.equal((await f.newRetestClient().start({confirmed:true,reviewConfirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');clean(f);
});
test('lost retest action response cannot trigger an automatic replay or reset the original observation',async()=>{
  const f=await reviewFixture(),original=structuredClone(f.marker);f.setHook(async(details,execute)=>{
    const value=await execute();if(details.args?.length)throw Error('LOST_RETEST_RESULT');return value;
  });
  const result=await f.newRetestClient().start({confirmed:true,reviewConfirmed:true});
  assert.equal(result.ok,false);assert.equal(result.observation_consumed,true);
  assert.equal(f.retestMarker.result,null);assert.equal(f.removeClicks,1);assert.deepEqual(f.marker,original);
  await f.newRetestClient().start({confirmed:true,reviewConfirmed:true});assert.equal(f.removeClicks,1);clean(f);
});
test('marker comparison captures expected values before the storage API can mutate the supplied object',async()=>{
  const f=await observationFixture();f.setStoreHook(value=>{
    value[OBSERVATION_KEY].request.selection_id='8'.repeat(32);Object.assign(f.storage,reordered(structuredClone(value)));
  });
  const result=await f.client.start({confirmed:true});assert.equal(result.code,'SYNTHETIC_SELECTION_MARKER_UNVERIFIED');
  assert.equal(f.events.length,0);assert.equal(result.observation_consumed,true);clean(f);
});
test('popup cannot reuse the original checkbox as confirmation for an additional upload',async()=>{
  const html=readFileSync(new URL('./legacy-extension/popup.html',import.meta.url),'utf8');
  const script=readFileSync(new URL('./legacy-extension/popup.js',import.meta.url),'utf8')
    .replace("import {readDailyPopupDiagnostics} from '../../extension/daily-popup-diagnostics.mjs';",'');
  const {window}=parseHTML(html),document=window.document,calls=[];
  assert.ok(document.querySelector('script[type="module"][src="popup.js"]'));
  const context=createContext({document,setTimeout,clearTimeout,readDailyPopupDiagnostics,
    chrome:{runtime:{id:'fixture-extension',sendMessage:async value=>{calls.push(value);return {ok:true};}}}});
  runInContext(script,context);
  document.getElementById('confirm-selection-observation').checked=true;
  document.getElementById('start-selection-retest').dispatchEvent(new window.Event('click'));
  assert.equal(calls.filter(c=>c.action!=='attachment-runtime-info').length,0);
  assert.match(document.getElementById('retest-result').textContent,/追加上传/);
  document.getElementById('confirm-selection-retest').checked=true;
  document.getElementById('start-selection-retest').dispatchEvent(new window.Event('click'));
  await until(()=>calls.filter(c=>c.action!=='attachment-runtime-info').length===1);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.find(c=>c.action==='start-selection-retest'))),
    {action:'start-selection-retest',confirmed:true,reviewConfirmed:true});
  assert.equal(document.getElementById('start-selection-retest').disabled,true);
});
test('explicit confirmation persists before full bundled selection, checks cards and removes only its one synthetic file',async()=>{
  const f=await observationFixture();
  f.setHook(async(details,execute)=>{
    if(details.args?.length)assert.equal(f.marker.consumed,true);
    return execute();
  });
  const result=await f.client.start({confirmed:true});assert.equal(result.ok,true,JSON.stringify(result));
  assert.equal(result.code,'SYNTHETIC_FILE_SELECTION_OBSERVATION_PASSED');assert.equal(result.file_bytes,109);
  for(const k of ['selection_attempted','input_bytes_verified','ui_cards_matched','removal_attempted','draft_removed','native_input_empty_after'])assert.equal(result[k],true);
  assert.equal(result.upload_verified,false);assert.equal(result.poe_send_enabled,false);assert.equal(f.removeClicks,1);
  assert.equal(f.input.files.length,0);assert.equal(f.document.querySelector('textarea').value,'');
  assert.equal(f.marker.result.code,result.code);assert.equal((await f.client.status()).code,result.code);
  const actions=f.calls.filter(c=>c.target);assert.equal(actions.length,3);
  for(const action of actions.slice(1))assert.deepEqual(action.target,{tabId:12,documentIds:['synthetic-document']});
  clean(f);
});
test('no confirmation means no storage, page query or file action',async()=>{
  const f=await observationFixture();assert.equal((await f.client.start()).code,'LOCAL_UPLOAD_CONFIRMATION_REQUIRED');
  assert.equal(f.calls.length,0);assert.equal(f.events.length,0);clean(f);
});
test('real-page empty sizing sibling survives the complete one-shot observation and removal',async()=>{
  const f=await observationFixture(),mirror=f.document.createElement('div');
  mirror.className='GrowingTextArea_hidden__xLW0K';mirror.style.visibility='hidden';
  f.document.querySelector('textarea').parentElement.append(mirror);
  const result=await f.client.start({confirmed:true});
  assert.equal(result.ok,true,JSON.stringify(result));assert.equal(result.code,'SYNTHETIC_FILE_SELECTION_OBSERVATION_PASSED');
  assert.equal(f.removeClicks,1);assert.equal(f.events.length,2);assert.equal(mirror.isConnected,true);clean(f);
});
test('preflight reports the exact fixed cause and leaves the one-shot marker unused',async()=>{
  for(const [kind,code] of [['url','SELECT_NANO_ENTRY_TAB'],['text','POE_DRAFT_NOT_EMPTY'],
    ['layout','POE_ATTACHMENT_LAYOUT_UNRECOGNIZED'],['file','EMPTY_NATIVE_FILE_INPUT_REQUIRED'],
    ['history','POE_HISTORY_CHANGED'],['dialog','POE_PAGE_BLOCKED'],['busy','POE_ATTACHMENT_STATE_UNSETTLED']]) {
    const f=await observationFixture();
    if(kind==='url')f.location.href='https://poe.com/chat/original1234';
    if(kind==='text')f.document.querySelector('textarea').value='private synthetic text';
    if(kind==='layout')f.document.querySelector('textarea').parentElement.append(f.document.createElement('div'));
    if(kind==='file')f.occupy();
    if(kind==='history'){const row=f.document.createElement('div');row.className='ChatMessage_chatMessage__xkgHx';f.document.querySelector('main').append(row);}
    if(kind==='dialog'){const modal=f.document.createElement('div');modal.setAttribute('role','dialog');f.document.body.append(modal);}
    if(kind==='busy')f.document.querySelector('main').setAttribute('aria-busy','true');
    const result=await f.client.start({confirmed:true});assert.equal(result.code,code,kind);
    assert.equal(result.observation_consumed,false);assert.equal(result.manual_review_required,false);
    assert.equal(f.marker,undefined);assert.equal(f.events.length,0);assert.equal(JSON.stringify(result).includes('private'),false);clean(f);
  }
});
test('a refused preflight can be corrected without clearing storage and then selects at most once',async()=>{
  const f=await observationFixture(),mirror=f.document.createElement('div');
  mirror.className='GrowingTextArea_hidden__xLW0K';mirror.style.visibility='visible';
  f.document.querySelector('textarea').parentElement.append(mirror);
  assert.equal((await f.client.start({confirmed:true})).code,'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
  assert.equal(f.marker,undefined);assert.equal(f.events.length,0);
  mirror.style.visibility='hidden';
  assert.equal((await f.client.start({confirmed:true})).ok,true);
  assert.equal((await f.newClient().start({confirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');
  assert.equal(f.events.length,2);assert.equal(f.removeClicks,1);clean(f);
});
test('unrecognized or malformed preflight responses cannot leak diagnostics or consume the marker',async()=>{
  for(const response of [{ok:false,code:'PRIVATE_PAGE_SECRET'},
    {ok:false,code:'POE_PAGE_BLOCKED',extra:'private text'},
    {ok:true,target_url:'https://poe.com/GPT-5.4-Nano',empty_draft:true}]) {
    const f=await observationFixture();f.setHook(async(details,execute)=>{
      const value=await execute();if(!details.files&&!details.args)value[0].result=response;return value;
    });
    const result=await f.client.start({confirmed:true});
    assert.equal(result.code,'SYNTHETIC_SELECTION_PREFLIGHT_UNRECOGNIZED');
    assert.equal(f.marker,undefined);assert.equal(f.events.length,0);
    assert.equal(/PRIVATE|private/.test(JSON.stringify(result)),false);clean(f);
  }
});
test('old installed page implementation requires a page reload without replacing it or granting another attempt',async()=>{
  const f=await observationFixture();
  runInContext("Object.defineProperty(globalThis,'__feishuPoeSyntheticSelectionV1',{value:Object.freeze({version:'synthetic_file_selection_observation_v1',inspect(){throw Error('MUST_NOT_CALL_OLD');},run(){throw Error('MUST_NOT_CALL_OLD');}})});",f.context);
  assert.equal((await f.client.start({confirmed:true})).code,'RELOAD_NANO_PAGE_REQUIRED');
  assert.equal(f.marker,undefined);assert.equal(f.events.length,0);
  assert.equal(runInContext('globalThis.__feishuPoeSyntheticSelectionV1.version',f.context),'synthetic_file_selection_observation_v1');clean(f);
});
test('unavailable active tab and unavailable native file platform receive distinct preflight codes',async()=>{
  for(const kind of ['tab','platform']) {
    const f=await observationFixture();
    if(kind==='tab')f.api.tabs.query=async()=>[];else f.context.DataTransfer=undefined;
    const result=await f.client.start({confirmed:true});
    assert.equal(result.code,kind==='tab'?'SYNTHETIC_SELECTION_TAB_UNAVAILABLE':'NATIVE_FILE_INPUT_UNAVAILABLE');
    assert.equal(f.marker,undefined);assert.equal(f.events.length,0);clean(f);
  }
});
test('reload or a new client cannot reuse the consumed observation or repeat input/change',async()=>{
  const f=await observationFixture();await f.client.start({confirmed:true});const events=f.events.length;
  assert.equal((await f.client.start({confirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');
  assert.equal((await f.newClient().start({confirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');
  assert.equal(f.events.length,events);assert.equal(f.removeClicks,1);clean(f);
});
test('wrong tab, existing native input and an occupied text draft are refused before consuming the marker',async()=>{
  for(const kind of ['url','file','text']) {
    const f=await observationFixture();if(kind==='url')f.location.href='https://poe.com/chat/original1234';
    if(kind==='file')f.occupy();if(kind==='text')f.document.querySelector('textarea').value='original draft';
    assert.equal((await f.client.start({confirmed:true})).ok,false);assert.equal(f.marker,undefined);assert.equal(f.events.length,0);clean(f);
  }
});
test('storage acknowledgement lost after the marker commits cannot trigger upload or be reused',async()=>{
  const f=await observationFixture();f.setStoreHook(value=>{Object.assign(f.storage,structuredClone(value));throw Error('private');});
  const result=await f.client.start({confirmed:true});assert.equal(result.ok,false);assert.equal(result.observation_consumed,true);
  assert.equal(f.events.length,0);assert.equal(f.marker.consumed,true);
  assert.equal((await f.newClient().start({confirmed:true})).code,'SYNTHETIC_SELECTION_ALREADY_USED');clean(f);
});
test('foreign document response stops after definition installation and never runs a selector',async()=>{
  const f=await observationFixture();f.setHook(async(details,execute)=>{
    const value=await execute();if(!details.files)value[0].documentId='other-document';return value;
  });
  assert.equal((await f.client.start({confirmed:true})).ok,false);assert.equal(f.marker,undefined);assert.equal(f.events.length,0);clean(f);
});
test('changed tab after durable marker leaves a consumed review and does not fall back to another page',async()=>{
  const f=await observationFixture();f.setStoreHook(value=>{Object.assign(f.storage,structuredClone(value));f.location.href='https://poe.com/chat/changed1234';});
  assert.equal((await f.client.start({confirmed:true})).ok,false);assert.equal(f.marker.consumed,true);assert.equal(f.events.length,0);clean(f);
});
test('lost action response retains the marker and status stays unknown rather than repeating a completed upload/remove',async()=>{
  const f=await observationFixture();f.setHook(async(details,execute)=>{
    const value=await execute();if(details.args?.length)throw Error('LOST_RESULT');return value;
  });
  assert.equal((await f.client.start({confirmed:true})).ok,false);assert.equal(f.marker.result,null);assert.equal(f.removeClicks,1);
  assert.equal((await f.client.status()).code,'SYNTHETIC_SELECTION_CONSUMED_REVIEW_REQUIRED');
  await f.newClient().start({confirmed:true});assert.equal(f.removeClicks,1);clean(f);
});
test('failure to save final result does not rerun selection and the original result remains read-only',async()=>{
  const f=await observationFixture();f.setStoreHook(value=>{
    if(value[OBSERVATION_KEY].result)throw Error('SAVE_FAILED');Object.assign(f.storage,structuredClone(value));
  });
  assert.equal((await f.client.start({confirmed:true})).ok,false);assert.equal(f.removeClicks,1);assert.equal(f.marker.result,null);
  await f.newClient().start({confirmed:true});assert.equal(f.removeClicks,1);clean(f);
});
test('UI removal without an empty native input reports review; it never clears that Poe control itself',async()=>{
  const f=await observationFixture({clearInput:false});const result=await f.client.start({confirmed:true});
  assert.equal(result.ok,false);assert.equal(result.draft_removed,true);assert.equal(result.native_input_empty_after,false);
  assert.equal(result.code,'SYNTHETIC_SELECTION_INPUT_REVIEW_REQUIRED');assert.equal(f.input.files.length,1);assert.equal(f.removeClicks,1);clean(f);
});
test('pagehide while waiting for the upload UI stops without clicking remove or sending a question',async()=>{
  const f=await observationFixture({autoCards:false});const pending=f.client.start({confirmed:true});await until(()=>f.events.length===2);
  f.event('pagehide');const result=await pending;assert.equal(result.ok,false);assert.equal(f.removeClicks,0);clean(f);
});
test('the installed endpoint rejects a second request even if called outside the completed popup client',async()=>{
  const f=await observationFixture();await f.client.start({confirmed:true});f.context.replay=JSON.stringify(f.marker.request);
  const result=await runInContext('globalThis.__feishuPoeSyntheticSelectionV1.run(JSON.parse(replay))',f.context);
  assert.equal(result.ok,false);assert.equal(result.code,'SYNTHETIC_SELECTION_ALREADY_USED');assert.equal(f.removeClicks,1);clean(f);
});
test('a non-working removal click is not repeated and the unchanged card is reported for review',async()=>{
  const f=await observationFixture({removeWorks:false});const pending=f.client.start({confirmed:true});
  await until(()=>f.removeClicks===1);f.time.advance(5001);const result=await pending;
  assert.equal(result.ok,false);assert.equal(result.code,'SYNTHETIC_SELECTION_REMOVE_TIMEOUT');
  assert.equal(result.draft_removed,false);assert.equal(f.removeClicks,1);assert.equal(f.marker.result.removal_attempted,true);clean(f);
});
test('unsettled upload UI expires with one selection and no remove or question send',async()=>{
  const f=await observationFixture({autoCards:false});const pending=f.client.start({confirmed:true});
  await until(()=>f.events.length===2);f.time.advance(30000);const result=await pending;
  assert.equal(result.ok,false);assert.equal(f.events.length,2);assert.equal(f.removeClicks,0);assert.equal(f.marker.consumed,true);clean(f);
});
test('a forged enabled upload result cannot become a success receipt or cause a replay',async()=>{
  const f=await observationFixture();f.setHook(async(details,execute)=>{
    const value=await execute();if(details.args?.length)value[0].result.upload_verified=true;return value;
  });
  assert.equal((await f.client.start({confirmed:true})).ok,false);assert.equal(f.marker.result,null);assert.equal(f.removeClicks,1);
  await f.newClient().start({confirmed:true});assert.equal(f.removeClicks,1);clean(f);
});
