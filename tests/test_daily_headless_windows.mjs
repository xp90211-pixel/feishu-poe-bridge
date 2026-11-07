import test from 'node:test';
import assert from 'node:assert/strict';
import {rememberHeadlessBootstrap,shutdownHeadlessWindows,ensureHeadlessBootstrap} from '../extension/daily-headless-windows.mjs';

function fixture({execution=false}={}){
  const session={},local={},events=[];
  const windows=[{id:1,type:'normal',incognito:false,tabs:[{id:10,windowId:1,url:'about:blank',incognito:false}]}];
  if(execution){
    windows.push({id:2,type:'normal',incognito:false,tabs:[{id:20,windowId:2,
      url:'https://poe.com/chat/original123',status:'complete',incognito:false}]});
    Object.assign(session,{dailyHeadlessBootstrap:{window_id:1,tab_id:10},dailyOwnedWindow:{id:2,tab_id:20},dailyOwnedTab:{id:20}});
    local.dailyTabId=20;
  }
  const api={storage:{session:{get:async k=>({[k]:session[k]}),set:async v=>Object.assign(session,v)},
    local:{get:async k=>({[k]:local[k]})}},
    windows:{getAll:async()=>structuredClone(windows),get:async id=>structuredClone(windows.find(w=>w.id===id)),
      remove:async id=>{events.push('remove:'+id);windows.splice(windows.findIndex(w=>w.id===id),1);}},
    scripting:{executeScript:async()=>{events.push('empty-proof');return [{frameId:0,result:true}];}}};
  return {api,windows,session,local,events,permit:async()=>events.push('native-permit')};
}

test('only the single explicit blank launch window becomes bootstrap ownership',async()=>{
  const f=fixture();await rememberHeadlessBootstrap(f.api);
  assert.deepEqual(f.session.dailyHeadlessBootstrap,{window_id:1,tab_id:10});
  const other=fixture();other.windows[0].tabs[0].url='https://poe.com/';
  await assert.rejects(rememberHeadlessBootstrap(other.api),{code:'DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED'});
});

test('only unfinished blank launch states can be rechecked without acquiring ownership',async()=>{
  for(const mode of ['no-window','no-tab','loading','pending-blank']){
    const f=fixture();
    if(mode==='no-window')f.windows.length=0;
    if(mode==='no-tab')f.windows[0].tabs=[];
    if(mode==='loading')Object.assign(f.windows[0].tabs[0],{url:'',status:'loading'});
    if(mode==='pending-blank')f.windows[0].tabs[0].pendingUrl='about:blank';
    await assert.rejects(rememberHeadlessBootstrap(f.api),{code:'DAILY_HEADLESS_BOOTSTRAP_PENDING'});
    assert.equal(f.session.dailyHeadlessBootstrap,undefined);assert.deepEqual(f.events,[]);
  }
});

test('foreign, missing-permission and ambiguous windows cannot become pending blank launches',async()=>{
  for(const mode of ['foreign-pending','foreign-page','missing-url','second-window','second-tab','private','popup']){
    const f=fixture(),w=f.windows[0],tab=w.tabs[0];
    if(mode==='foreign-pending')tab.pendingUrl='https://poe.com/';
    if(mode==='foreign-page')Object.assign(tab,{url:'https://poe.com/',status:'loading'});
    if(mode==='missing-url')delete tab.url;
    if(mode==='second-window')f.windows.push({id:2,type:'normal',tabs:[]});
    if(mode==='second-tab')w.tabs.push({id:11,windowId:1});
    if(mode==='private')w.incognito=true;
    if(mode==='popup')w.type='popup';
    await assert.rejects(rememberHeadlessBootstrap(f.api),{code:'DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED'});
    assert.equal(f.session.dailyHeadlessBootstrap,undefined);assert.deepEqual(f.events,[]);
  }
});

test('normal shutdown proves idle draft then gets Native permission before removing exact owned windows',async()=>{
  const f=fixture({execution:true});await shutdownHeadlessWindows(f.api,f.permit);
  assert.deepEqual(f.events,['empty-proof','native-permit','remove:2','remove:1']);
  assert.equal(f.windows.length,0);
});

test('foreign windows, extra tabs, moved ownership or drafts stop before any close or permit',async()=>{
  for(const mode of ['window','tab','owner','draft','navigation']){
    const f=fixture({execution:true});
    if(mode==='window')f.windows.push({id:3,tabs:[]});
    if(mode==='tab')f.windows[1].tabs.push({id:21});
    if(mode==='owner')f.session.dailyOwnedTab.id=999;
    if(mode==='draft')f.api.scripting.executeScript=async()=>[{frameId:0,result:false}];
    if(mode==='navigation')f.windows[1].tabs[0].pendingUrl='https://poe.com/';
    await assert.rejects(shutdownHeadlessWindows(f.api,f.permit),{code:'DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED'});
    assert.equal(f.events.some(x=>x.startsWith('remove:')||x==='native-permit'),false);
  }
});

test('a lost shutdown acknowledgement or changed membership never closes a window',async()=>{
  const f=fixture();await rememberHeadlessBootstrap(f.api);
  await assert.rejects(shutdownHeadlessWindows(f.api,async()=>{throw new Error('ack lost');}));
  assert.deepEqual(f.events,[]);
  await assert.rejects(shutdownHeadlessWindows(f.api,async()=>{f.windows[0].tabs.push({id:12});}),
    {code:'DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED'});
  assert.deepEqual(f.events,[]);
});

test('a missing blank bootstrap is replaced once before the last execution window can close',async()=>{
  const f=fixture({execution:true});f.windows.shift();
  f.api.windows.create=async args=>{
    assert.equal(args.url,'about:blank');assert.equal(args.focused,false);f.events.push('create-blank');
    const w={id:3,type:'normal',incognito:false,focused:false,tabs:[{id:30,windowId:3,url:'about:blank',incognito:false}]};
    f.windows.push(w);return structuredClone(w);
  };
  assert.deepEqual(await ensureHeadlessBootstrap(f.api),{window_id:3,tab_id:30});
  await ensureHeadlessBootstrap(f.api);assert.deepEqual(f.events,['create-blank']);
  await shutdownHeadlessWindows(f.api,f.permit);
  assert.deepEqual(f.events,['create-blank','empty-proof','native-permit','remove:2','remove:3']);
});

test('uncertain blank creation and a user-modified bootstrap stop before any task window close',async()=>{
  const f=fixture({execution:true});f.windows.shift();let creates=0;
  f.api.windows.create=async()=>{creates++;throw new Error('unknown');};
  await assert.rejects(ensureHeadlessBootstrap(f.api));await assert.rejects(ensureHeadlessBootstrap(f.api));
  assert.equal(creates,1);assert.deepEqual(f.events,[]);
  const other=fixture({execution:true});other.windows[0].tabs[0].url='https://poe.com/';
  await assert.rejects(ensureHeadlessBootstrap(other.api));assert.deepEqual(other.events,[]);
});
