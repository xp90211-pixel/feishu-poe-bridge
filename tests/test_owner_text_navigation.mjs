import assert from 'node:assert/strict';
import test from 'node:test';
import {prepareTextPage} from '../extension/poe-text-navigation.mjs';
const ENTRY='https://poe.com/GPT-5.4-Nano',CHAT='https://poe.com/chat/synthetic1234';
function fixture() {
  const tab={id:10,url:CHAT,status:'complete',active:true},updates=[];let guards=0;
  return {tab,updates,args:{tabId:10,target:ENTRY,getTab:async()=>({...tab}),updateTab:async(id,patch)=>{updates.push({id,...patch});Object.assign(tab,patch);},
    guard:async()=>{guards++;return {ok:true,url:tab.url};},pause:async()=>{},current:()=>{}},guards:()=>guards};
}
test('same-origin fresh-topic navigation uses only the selected tab after checking drafts',async()=>{
  const f=fixture();await prepareTextPage(f.args);assert.deepEqual(f.updates,[{id:10,url:ENTRY}]);assert.equal(f.guards(),2);
});
test('existing conversation is reused without reloading its document',async()=>{
  const f=fixture();await prepareTextPage({...f.args,target:CHAT});assert.equal(f.updates.length,0);assert.equal(f.guards(),1);
});
test('an existing or newly typed draft is never navigated away from',async()=>{
  for(const failAt of [1,2]) {
    const f=fixture();let calls=0;
    await assert.rejects(prepareTextPage({...f.args,guard:async()=>++calls===failAt?{ok:false,code:'POE_DRAFT_NOT_EMPTY'}:{ok:true,url:CHAT}}),/POE_DRAFT_NOT_EMPTY/);
    assert.equal(f.updates.length,0);
  }
});
test('user navigation, foreign target and lost tab abort without discovering other tabs',async()=>{
  const f=fixture();await assert.rejects(prepareTextPage({...f.args,target:'https://evil.test/'}),/POE_URL_REJECTED/);
  await assert.rejects(prepareTextPage({...f.args,getTab:async()=>({id:11,url:CHAT})}),/POE_PAGE_CHANGED/);
  await assert.rejects(prepareTextPage({...f.args,guard:async()=>{f.tab.url='https://poe.com/chat/another1234';return {ok:true,url:CHAT};}}),/POE_PAGE_CHANGED/);
  assert.equal(f.updates.length,0);
});
test('loading is bounded and cancellation prevents a late navigation',async()=>{
  const f=fixture();let paused=0;
  await assert.rejects(prepareTextPage({...f.args,updateTab:async()=>{f.tab.status='loading';},pause:async()=>{paused++;}}),/POE_PAGE_LOADING_TIMED_OUT/);
  assert.equal(paused,60);
  const g=fixture();let active=true;
  await assert.rejects(prepareTextPage({...g.args,guard:async()=>{active=false;return {ok:true,url:CHAT};},current:()=>{if(!active)throw Error('stopped');}}),/stopped/);
  assert.equal(g.updates.length,0);
});

test('an inactive pinned Poe tab is activated even when its URL already matches',async()=>{
  const f=fixture();f.tab.active=false;
  await prepareTextPage({...f.args,target:CHAT});
  assert.deepEqual(f.updates,[{id:10,active:true}]);
  assert.ok(f.guards()>=2);
  const g=fixture();g.tab.active=false;
  await prepareTextPage(g.args);
  assert.deepEqual(g.updates,[{id:10,url:ENTRY},{id:10,active:true}]);
});

test('activation rechecks tab identity, URL, pending navigation and draft before changing focus',async()=>{
  for(const patch of [{id:11},{url:'https://evil.test/'},{pendingUrl:ENTRY}]) {
    const f=fixture();f.tab.active=false;let reads=0;
    await assert.rejects(prepareTextPage({...f.args,target:CHAT,getTab:async()=>{
      if(++reads>=3)Object.assign(f.tab,patch);return {...f.tab};
    }}),/POE_PAGE_CHANGED/);
    assert.equal(f.updates.length,0);
  }
  const f=fixture();f.tab.active=false;let guards=0;
  await assert.rejects(prepareTextPage({...f.args,target:CHAT,guard:async()=>++guards===2?
    {ok:false,code:'POE_DRAFT_NOT_EMPTY'}:{ok:true,url:CHAT}}),/POE_DRAFT_NOT_EMPTY/);
  assert.equal(f.updates.length,0);
});

test('activation is bounded, occurs once and cannot navigate or continue after cancellation',async()=>{
  const f=fixture();f.tab.active=false;let pauses=0;
  await assert.rejects(prepareTextPage({...f.args,target:CHAT,updateTab:async(id,patch)=>f.updates.push({id,...patch}),
    pause:async()=>{pauses++;}}),/POE_PAGE_NOT_VISIBLE/);
  assert.deepEqual(f.updates,[{id:10,active:true}]);assert.equal(pauses,60);
  const g=fixture();g.tab.active=false;let live=true;
  await assert.rejects(prepareTextPage({...g.args,target:CHAT,updateTab:async(id,patch)=>{
    g.updates.push({id,...patch});live=false;
  },current:()=>{if(!live)throw Error('stopped');}}),/stopped/);
  assert.deepEqual(g.updates,[{id:10,active:true}]);
});

test('a changed tab or new draft after activation prevents subsequent page preparation',async()=>{
  const f=fixture();f.tab.active=false;
  await assert.rejects(prepareTextPage({...f.args,target:CHAT,updateTab:async(id,patch)=>{
    f.updates.push({id,...patch});Object.assign(f.tab,patch,{url:'https://poe.com/chat/another1234'});
  }}),/POE_PAGE_CHANGED/);
  assert.deepEqual(f.updates,[{id:10,active:true}]);
  const g=fixture();g.tab.active=false;let draft=false;
  await assert.rejects(prepareTextPage({...g.args,target:CHAT,updateTab:async(id,patch)=>{
    g.updates.push({id,...patch});Object.assign(g.tab,patch);draft=true;
  },guard:async()=>draft?{ok:false,code:'POE_DRAFT_NOT_EMPTY'}:{ok:true,url:CHAT}}),/POE_DRAFT_NOT_EMPTY/);
  assert.deepEqual(g.updates,[{id:10,active:true}]);
});
