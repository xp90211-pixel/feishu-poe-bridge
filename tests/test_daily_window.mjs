import test from 'node:test';
import assert from 'node:assert/strict';
import {ensureDailyWindow,assertDailyWindow,readDailyWindowDiagnostic,validDailyWindowDiagnostic,validDailyWindowCreation} from '../extension/daily-window.mjs';

function fixture(){
  const local={dailyTabId:7},session={dailyOwnedTab:{id:7}},creates=[];
  const tabs=[{id:7,windowId:1,url:'https://poe.com/chat/abcdefgh',active:false,status:'complete',incognito:false},
    {id:8,windowId:1,url:'https://example.test/private',title:'private title',active:true}];
  const windows=[{id:1,type:'normal',incognito:false,state:'normal',focused:true}];
  const area=data=>({get:async key=>({[key]:data[key]}),set:async value=>Object.assign(data,value)});
  const api={storage:{local:area(local),session:area(session)},
    tabs:{query:async()=>structuredClone(tabs),get:async id=>structuredClone(tabs.find(t=>t.id===id)),
      update:()=>assert.fail('window isolation must not update or navigate a tab'),
      remove:()=>assert.fail('must not close user tabs')},
    windows:{getAll:async()=>structuredClone(windows),
      get:async id=>({...windows.find(w=>w.id===id),tabs:structuredClone(tabs.filter(t=>t.windowId===id))}),
      update:()=>assert.fail('never focus, resize or minimize an existing window'),
      remove:()=>assert.fail('never close an existing window'),
      create:async values=>{
        creates.push(values);
        const id=windows.length+1;
        const tab=values.tabId?tabs.find(t=>t.id===values.tabId):{id:9,windowId:id,url:values.url,status:'complete',incognito:false};
        if(!values.tabId)tabs.push(tab);
        tab.windowId=id;tab.active=true;
        const window={id,type:'normal',incognito:false,state:'minimized',focused:false};windows.push(window);
        return {...window,tabs:[structuredClone(tab)]};
      }} };
  return {api,local,session,tabs,windows,creates};
}

test('idle owned tab moves intact to a minimized original-profile window without changing owner focus',async()=>{
  const f=fixture(),before=structuredClone(f.tabs[1]);
  const tab=await ensureDailyWindow(f.api,structuredClone(f.tabs[0]));
  assert.deepEqual(f.creates,[{tabId:7,type:'normal',incognito:false,state:'minimized',focused:false}]);
  assert.equal(tab.id,7);assert.equal(tab.url,'https://poe.com/chat/abcdefgh');assert.equal(tab.windowId,2);
  assert.deepEqual(f.tabs[1],before);assert.equal(f.windows[0].focused,true);assert.equal(f.windows[0].state,'normal');
  assert.deepEqual(f.session.dailyOwnedWindow,{id:2,tab_id:7});await assertDailyWindow(f.api,tab);
});

test('restoring the exclusive execution window is respected across idle polls',async()=>{
  const f=fixture();let tab=await ensureDailyWindow(f.api,structuredClone(f.tabs[0]));
  Object.assign(f.windows[1],{state:'normal',focused:true});f.windows[0].focused=false;
  for(let i=0;i<3;i++)tab=await ensureDailyWindow(f.api,tab);
  assert.equal(f.creates.length,1);assert.equal(f.windows[1].state,'normal');assert.equal(f.windows[1].focused,true);
});

test('Chrome returning normal gets one initial minimize of only its newly created exclusive window',async()=>{
  const f=fixture(),create=f.api.windows.create,calls=[];
  f.api.windows.create=async values=>{const made=await create(values);f.windows.at(-1).state='normal';return made;};
  f.api.windows.update=async(id,values)=>{calls.push({id,...values});assert.equal(id,2);f.windows.at(-1).state=values.state;};
  const tab=await ensureDailyWindow(f.api,structuredClone(f.tabs[0]));
  assert.equal(tab.id,7);assert.deepEqual(calls,[{id:2,state:'minimized'}]);assert.equal(f.creates.length,1);
  assert.equal(f.local.dailyWindowLastCreation.phase,'SAVED');
  assert.equal(f.local.dailyWindowLastCreation.initial_minimize_attempted,true);
  f.windows.at(-1).state='normal';await ensureDailyWindow(f.api,tab);assert.equal(calls.length,1);
});

test('one-time minimize refuses pre-existing, now-focused or mixed windows',async()=>{
  for(const mode of ['pre-existing','focused','mixed']){
    const f=fixture(),create=f.api.windows.create,get=f.api.windows.get;let reads=0;
    f.api.windows.create=async values=>{
      const made=await create(values);f.windows.at(-1).state='normal';
      return mode==='pre-existing'?{...made,id:1}:made;
    };
    f.api.windows.get=async id=>{
      if(++reads===2){if(mode==='focused')f.windows.at(-1).focused=true;if(mode==='mixed')f.tabs[1].windowId=2;}
      return get(id);
    };
    await assert.rejects(ensureDailyWindow(f.api,structuredClone(f.tabs[0])),{code:'DAILY_EXECUTOR_WINDOW_UNCONFIRMED'});
    assert.equal(f.session.dailyOwnedWindow,undefined);
  }
});

test('mixed or moved execution tab isolates only its owned page, never the user window',async()=>{
  for(const mode of ['mixed','moved']){
    const f=fixture();await ensureDailyWindow(f.api,structuredClone(f.tabs[0]));
    if(mode==='mixed')f.tabs[1].windowId=2;else f.tabs[0].windowId=1;
    const other=structuredClone(f.tabs[1]);
    Object.assign(f.windows.find(w=>w.id===f.tabs[0].windowId),{state:'normal',focused:true});
    const tab=await ensureDailyWindow(f.api,structuredClone(f.tabs[0]));
    assert.equal(tab.windowId,3);assert.equal(f.creates.length,2);assert.deepEqual(f.tabs[1],other);
    assert.equal(f.creates[1].tabId,7);
  }
});

test('persistent or reused IDs never adopt another tab after session ownership is lost',async()=>{
  const f=fixture();delete f.session.dailyOwnedTab;
  await assert.rejects(ensureDailyWindow(f.api,structuredClone(f.tabs[0])),{code:'DAILY_EXECUTOR_WINDOW_UNVERIFIED'});
  assert.equal(f.creates.length,0);
  const tab=await ensureDailyWindow(f.api);
  assert.equal(tab.id,9);assert.equal(f.tabs[0].windowId,1);assert.equal(f.local.dailyTabId,9);
});

test('missing, changed, mixed, or private window proof forbids task activation',async()=>{
  for(const change of ['owner','window','mixed','private']){
    const f=fixture();const tab=await ensureDailyWindow(f.api,structuredClone(f.tabs[0]));
    if(change==='owner')f.session.dailyOwnedTab={id:99};
    if(change==='window')f.session.dailyOwnedWindow={id:99,tab_id:7};
    if(change==='mixed')f.tabs[1].windowId=2;
    if(change==='private')f.windows[1].incognito=true;
    await assert.rejects(assertDailyWindow(f.api,tab));assert.equal(f.creates.length,1);
  }
});

test('creation throws, missing receipt, foreign member, or storage failure stops reconnect without false ownership',async()=>{
  for(const failure of ['throws','undefined','member','storage']){
    const f=fixture();const create=f.api.windows.create;
    f.api.windows.create=async values=>{
      if(failure==='throws'){f.creates.push(values);throw Error('Chrome unavailable');}
      const made=await create(values);
      if(failure==='undefined')return undefined;
      if(failure==='member')f.tabs[1].windowId=made.id;
      if(failure==='storage')f.api.storage.local.set=async()=>{throw Error('disk');};
      return made;
    };
    await assert.rejects(ensureDailyWindow(f.api,structuredClone(f.tabs[0])),{code:'DAILY_EXECUTOR_WINDOW_UNCONFIRMED'});
    assert.equal(f.session.dailyOwnedWindow,undefined);assert.equal(f.session.dailyWindowCreationPending,true);
    assert.equal(validDailyWindowCreation(f.local.dailyWindowLastCreation),true);
    await assert.rejects(ensureDailyWindow(f.api,structuredClone(f.tabs[0])),{code:'DAILY_EXECUTOR_WINDOW_UNCONFIRMED'});
    assert.equal(f.creates.length,1);
  }
});

test('fixed diagnostic contains only bounded identifiers and window states with no browsing content',async()=>{
  const f=fixture();await ensureDailyWindow(f.api,structuredClone(f.tabs[0]));
  const value=await readDailyWindowDiagnostic(f.api,()=>1234);
  assert.equal(validDailyWindowDiagnostic(value,1234),true);
  assert.equal(value.exclusive,true);assert.equal(value.window_state,'minimized');
  assert.equal(value.focused_window_id,1);assert.equal(value.focused_tab_id,8);
  assert.equal(value.creation.phase,'SAVED');assert.equal(value.creation.returned_window_id,2);
  assert.equal(value.creation.window_tab_count,1);
  assert.equal(/private|example|https|abcdefgh/.test(JSON.stringify(value)),false);
  for(const bad of [{...value,title:'anything'},{...value,tab_id:true},{...value,observed_at_ms:1235},
    {...value,window_focused:'false'},{...value,window_tab_count:-1},{...value,window_state:'hidden'},
    {...value,creation:{...value.creation,url:'private'}}])
    assert.equal(validDailyWindowDiagnostic(bad,1234),false);
  assert.equal(f.creates.length,1);
});
