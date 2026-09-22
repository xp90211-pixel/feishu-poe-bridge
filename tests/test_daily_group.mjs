import test from 'node:test';
import assert from 'node:assert/strict';
import {ensureDailyGroup,assertDailyGroup,beginDailyGroupTask,readDailyGroupDiagnostic,validDailyGroupDiagnostic} from '../extension/daily-group.mjs';

function fixture(){
  const local={dailyTabId:7},session={dailyOwnedTab:{id:7},dailyOwnedWindow:{id:2,tab_id:7}};
  const tabs=[{id:7,windowId:2,groupId:-1,active:true,incognito:false,url:'https://poe.com/chat/abcdefgh',frozen:false,discarded:false},
    {id:8,windowId:1,groupId:10,active:true,url:'https://private.example/',title:'private'}];
  const windows=[{id:1,type:'normal',incognito:false,focused:true},{id:2,type:'normal',incognito:false,focused:false}];
  const groups=[{id:10,windowId:1,title:'Poe 桥接',collapsed:false}],calls=[];
  const area=data=>({get:async key=>({[key]:structuredClone(data[key])}),set:async values=>Object.assign(data,structuredClone(values))});
  const api={storage:{local:area(local),session:area(session)},
    windows:{getAll:async()=>structuredClone(windows),get:async id=>structuredClone(windows.find(w=>w.id===id)),
      update:()=>assert.fail('no focus or window state writes'),create:()=>assert.fail('no separate execution windows')},
    tabs:{get:async id=>structuredClone(tabs.find(t=>t.id===id)),query:async(q={})=>structuredClone(tabs.filter(t=>Object.entries(q).every(([k,v])=>t[k]===v))),
      create:async values=>{calls.push(['create',values]);const t={id:9,groupId:-1,incognito:false,frozen:false,discarded:false,...values};tabs.push(t);return structuredClone(t);},
      update:async(id,values)=>{assert.equal(Object.hasOwn(values,'active'),false);calls.push(['tab',id,values]);return Object.assign(tabs.find(t=>t.id===id),values);},
      group:async options=>{calls.push(['group',options]);const g={id:11,windowId:options.createProperties.windowId,collapsed:false};groups.push(g);
        for(const id of options.tabIds)Object.assign(tabs.find(t=>t.id===id),{windowId:g.windowId,groupId:g.id,active:false});return g.id;},
      remove:()=>assert.fail('never close a user or historical tab')},
    tabGroups:{get:async id=>structuredClone(groups.find(g=>g.id===id)),query:async()=>structuredClone(groups),
      update:async(id,values)=>{calls.push(['visuals',id,values]);return Object.assign(groups.find(g=>g.id===id),values);}}};
  return {api,local,session,tabs,windows,groups,calls};
}

test('moves only the session-owned page into a new group, preserves work tab and same-name user group',async()=>{
  const f=fixture(),before=structuredClone(f.tabs[1]),foreign=structuredClone(f.groups[0]);
  const tab=await ensureDailyGroup(f.api,structuredClone(f.tabs[0]));
  assert.equal(tab.id,7);assert.equal(tab.windowId,1);assert.equal(tab.groupId,11);assert.equal(tab.active,false);
  assert.deepEqual(f.tabs[1],before);assert.deepEqual(f.groups[0],foreign);assert.equal(f.windows[0].focused,true);
  assert.deepEqual(f.calls.find(c=>c[0]==='group')[1],{tabIds:[7],createProperties:{windowId:1}});
  assert.deepEqual(f.session.dailyOwnedGroup,{id:11,tab_id:7,window_id:1});assert.equal(f.groups[1].collapsed,true);
  f.groups[1].collapsed=false;const writes=f.calls.length;
  for(let i=0;i<3;i++)await ensureDailyGroup(f.api,await f.api.tabs.get(7));
  assert.equal(f.calls.length,writes);assert.equal(f.groups[1].collapsed,false);
});

test('reload never adopts persisted tab IDs, and excludes the old single-tab execution window',async()=>{
  const f=fixture();delete f.session.dailyOwnedTab;delete f.session.dailyOwnedWindow;
  const tab=await ensureDailyGroup(f.api);
  assert.equal(tab.id,9);assert.equal(tab.windowId,1);assert.equal(f.tabs[0].windowId,2);
  assert.equal(f.local.dailyTabId,9);assert.deepEqual(f.calls[0],['create',{windowId:1,url:'https://poe.com/GPT-5.4-Nano',active:false}]);
});

test('ambiguous main windows stop before creation; a verified binding survives later focus changes',async()=>{
  const f=fixture();f.windows[0].focused=false;
  f.windows.push({id:3,type:'normal',incognito:false,focused:false});f.tabs.push({id:30,windowId:3,active:true});
  await assert.rejects(ensureDailyGroup(f.api,await f.api.tabs.get(7)),{code:'DAILY_MAIN_WINDOW_REQUIRED'});
  assert.equal(f.calls.length,0);
  f.windows[0].focused=true;await ensureDailyGroup(f.api,await f.api.tabs.get(7));
  f.windows[0].focused=false;f.windows[2].focused=true;
  const writes=f.calls.length;await ensureDailyGroup(f.api,await f.api.tabs.get(7));assert.equal(f.calls.length,writes);
});

test('foreign groups, split views, pinned pages and missing ownership are not regrouped',async()=>{
  for(const change of [{groupId:10},{splitViewId:22},{pinned:true},{incognito:true}]){
    const f=fixture();Object.assign(f.tabs[0],change);
    await assert.rejects(ensureDailyGroup(f.api,await f.api.tabs.get(7)));assert.equal(f.calls.length,0);
  }
  const f=fixture();delete f.session.dailyOwnedTab;
  await assert.rejects(ensureDailyGroup(f.api,await f.api.tabs.get(7)));assert.equal(f.calls.length,0);
});

test('mixed, moved or user-active owned groups stop without folding or migrating other tabs',async()=>{
  for(const change of ['mixed','moved','active']){
    const f=fixture();await ensureDailyGroup(f.api,await f.api.tabs.get(7));
    if(change==='mixed')f.tabs[1].groupId=11;
    if(change==='moved')f.tabs[0].windowId=3;
    if(change==='active')f.tabs[0].active=true;
    const writes=f.calls.length;await assert.rejects(ensureDailyGroup(f.api,await f.api.tabs.get(7)));
    assert.equal(f.calls.length,writes);
  }
});

test('unknown creation, foreign receipt, membership race or storage failure blocks repeated creation',async()=>{
  for(const mode of ['missing','foreign','race','storage']){
    const f=fixture(),group=f.api.tabs.group;
    f.api.tabs.group=async options=>{
      const result=await group(options);
      if(mode==='missing')return undefined;
      if(mode==='foreign')return 10;
      if(mode==='race')f.tabs[1].groupId=result;
      if(mode==='storage')f.api.storage.session.set=async()=>{throw Error('disk');};
      return result;
    };
    await assert.rejects(ensureDailyGroup(f.api,await f.api.tabs.get(7)),{code:'DAILY_EXECUTOR_GROUP_UNCONFIRMED'});
    const count=f.calls.length;
    await assert.rejects(ensureDailyGroup(f.api,await f.api.tabs.get(7)),{code:'DAILY_EXECUTOR_GROUP_UNCONFIRMED'});
    assert.equal(f.calls.length,count);assert.equal(f.session.dailyGroupCreationPending,true);
  }
});

test('task expands without activation, samples during execution, and folds only after safe cleanup',async()=>{
  const f=fixture();await ensureDailyGroup(f.api,await f.api.tabs.get(7));let now=100,callback,canceled=false;
  f.tabs[0].frozen=true;
  const run=await beginDailyGroupTask(f.api,7,{clock:()=>now,schedule:fn=>{callback=fn;return 1;},cancel:()=>{canceled=true;}});
  assert.equal(f.groups[1].collapsed,false);assert.equal(f.tabs[1].active,true);
  f.tabs[0].frozen=false;now+=100;await run.mark('WAIT_ANSWER');now+=100;callback();await run.mark('ANSWER');
  now+=100;await run.finish(true);
  const diag=await readDailyGroupDiagnostic(f.api,()=>now);
  assert.equal(diag.trace.frozen_seen,true);assert.equal(diag.trace.active_seen,false);
  assert.equal(diag.trace.work_tab_changed,false);assert.equal(diag.trace.focus_changed,false);
  assert.ok(diag.trace.rows.some(r=>r.phase==='WAIT_ANSWER'&&!r.collapsed&&!r.frozen));
  assert.equal(diag.trace.rows.at(-1).collapsed,true);assert.equal(canceled,true);
  assert.equal(validDailyGroupDiagnostic(diag,now),true);assert.equal(/private|https|Poe/.test(JSON.stringify(diag)),false);
});

test('uncertain tasks stay expanded and cleanup never collapses mixed or user-active groups',async()=>{
  for(const change of ['unknown','mixed','active']){
    const f=fixture();await ensureDailyGroup(f.api,await f.api.tabs.get(7));
    const run=await beginDailyGroupTask(f.api,7,{schedule:()=>1,cancel:()=>{}});
    if(change==='mixed')f.tabs[1].groupId=11;
    if(change==='active')f.tabs[0].active=true;
    await run.finish(change!=='unknown');assert.equal(f.groups[1].collapsed,false);
  }
});

test('fixed trace rejects browsing content, arbitrary phases, future timestamps and unbounded data',async()=>{
  const f=fixture();await ensureDailyGroup(f.api,await f.api.tabs.get(7));
  const run=await beginDailyGroupTask(f.api,7,{clock:()=>100,schedule:()=>1,cancel:()=>{}});await run.finish(true);
  const d=await readDailyGroupDiagnostic(f.api,()=>100);
  for(const bad of [{...d,url:'private'},{...d,current:{...d.current,active:'false'}},
    {...d,current:{...d.current,phase:'private text'}},{...d,current:{...d.current,at:101}},
    {...d,trace:{...d.trace,rows:Array(97).fill(d.current)}},{...d,trace:{...d.trace,sample_count:true}}])
    assert.equal(validDailyGroupDiagnostic(bad,100),false);
});
