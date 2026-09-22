// Only session-owned execution tabs/groups are managed. Names are never proof.
const OWNED='dailyOwnedGroup', MAIN='dailyMainWindow', PENDING='dailyGroupCreationPending', TRACE='dailyGroupTrace';
const fail=code=>Object.assign(new Error(code),{code});
const id=value=>Number.isSafeInteger(value)&&value>0&&value<2147483648;
const gid=value=>Number.isSafeInteger(value)&&value>=0&&value<2147483648;
const nullable=value=>id(value)?value:null;
const split=tab=>tab.splitViewId!==undefined&&tab.splitViewId!==-1;
const area=async(chrome,key)=>(await chrome.storage.session.get(key))[key];
const PHASES=['OBSERVED','BEFORE','EXPANDED','READY','BEFORE_SUBMIT','WAIT_ANSWER','ANSWER','CLEANUP','CLEANED','FAILED'];
const ROW_IDS=['tab_id','window_id','work_tab_id','focused_window_id','focused_tab_id'];
const ROW_FLAGS=['collapsed','active','frozen','discarded'];
const ROW_KEYS=['at','phase',...ROW_IDS,'group_id',...ROW_FLAGS];

async function owner(chrome,tab){
  const saved=(await chrome.storage.local.get('dailyTabId')).dailyTabId;
  if(!id(tab?.id)||tab.incognito||saved!==tab.id||(await area(chrome,'dailyOwnedTab'))?.id!==tab.id)
    throw fail('DAILY_EXECUTOR_GROUP_UNVERIFIED');
}

export async function assertDailyGroup(chrome,tab,{expanded=false}={}){
  await owner(chrome,tab);
  const proof=await area(chrome,OWNED),main=await area(chrome,MAIN);
  if(!proof||proof.tab_id!==tab.id||proof.window_id!==tab.windowId||proof.id!==tab.groupId
      ||main?.id!==tab.windowId||tab.pinned||split(tab))throw fail('DAILY_EXECUTOR_GROUP_CHANGED');
  const group=await chrome.tabGroups.get(proof.id),window=await chrome.windows.get(tab.windowId,{populate:false});
  const members=await chrome.tabs.query({groupId:proof.id});
  if(group.windowId!==tab.windowId||window.type!=='normal'||window.incognito
      ||members.length!==1||members[0].id!==tab.id)throw fail('DAILY_EXECUTOR_GROUP_CHANGED');
  if(tab.active)throw fail('DAILY_EXECUTOR_TAB_IN_USE');
  if(expanded&&group.collapsed)throw fail('DAILY_EXECUTOR_GROUP_COLLAPSED');
  return group;
}

async function mainWindow(chrome,tab,tabs){
  const windows=(await chrome.windows.getAll({populate:false,windowTypes:['normal']}))
    .filter(w=>w.type==='normal'&&!w.incognito);
  const bound=await area(chrome,MAIN);
  if(bound){
    const found=windows.find(w=>w.id===bound.id);
    if(!found)throw fail('DAILY_MAIN_WINDOW_REQUIRED');
    return found;
  }
  const legacy=await area(chrome,'dailyOwnedWindow');
  const saved=(await chrome.storage.local.get('dailyTabId')).dailyTabId;
  const previous=tabs.find(t=>t.id===saved);
  // Persistent IDs are used only to exclude the former dedicated window,
  // never to adopt its tab after session ownership was lost on reload.
  const excluded=new Set([legacy?.id]);
  if(previous&&tabs.filter(t=>t.windowId===previous.windowId).length===1)excluded.add(previous.windowId);
  if(tab&&tabs.filter(t=>t.windowId===tab.windowId).length===1)excluded.add(tab.windowId);
  const eligible=windows.filter(w=>!excluded.has(w.id)&&tabs.some(t=>t.windowId===w.id&&t.id!==tab?.id));
  const focused=eligible.filter(w=>w.focused===true);
  if(focused.length===1)return focused[0];
  if(eligible.length===1)return eligible[0];
  throw fail('DAILY_MAIN_WINDOW_REQUIRED');
}

export async function ensureDailyGroup(chrome,tab=null){
  if(!chrome.tabGroups)throw fail('DAILY_TAB_GROUP_PERMISSION_REQUIRED');
  if(await area(chrome,PENDING))throw fail('DAILY_EXECUTOR_GROUP_UNCONFIRMED');
  if(tab){
    await owner(chrome,tab);
    if(await area(chrome,OWNED)){await assertDailyGroup(chrome,tab);return tab;}
    if(tab.pinned||split(tab)||gid(tab.groupId))throw fail('DAILY_EXECUTOR_GROUP_CHANGED');
  }
  const tabs=await chrome.tabs.query({}),window=await mainWindow(chrome,tab,tabs);
  const active=tabs.filter(t=>t.windowId===window.id&&t.active);
  if(active.length!==1||active[0].id===tab?.id)throw fail('DAILY_MAIN_WINDOW_REQUIRED');
  const beforeGroups=new Set((await chrome.tabGroups.query({windowId:window.id})).map(g=>g.id));
  await chrome.storage.session.set({[PENDING]:true});
  try{
    if(!tab){
      tab=await chrome.tabs.create({windowId:window.id,url:'https://poe.com/GPT-5.4-Nano',active:false});
      if(!id(tab?.id)||tabs.some(t=>t.id===tab.id)||tab.windowId!==window.id||tab.active||tab.incognito)
        throw fail('DAILY_EXECUTOR_GROUP_UNCONFIRMED');
      await chrome.storage.local.set({dailyTabId:tab.id});
      await chrome.storage.session.set({dailyOwnedTab:{id:tab.id}});
    }
    const groupId=await chrome.tabs.group({tabIds:[tab.id],createProperties:{windowId:window.id}});
    if(!gid(groupId)||beforeGroups.has(groupId))throw fail('DAILY_EXECUTOR_GROUP_UNCONFIRMED');
    await chrome.storage.session.set({[MAIN]:{id:window.id},[OWNED]:{id:groupId,tab_id:tab.id,window_id:window.id}});
    tab=await chrome.tabs.get(tab.id);await assertDailyGroup(chrome,tab);
    const after=await chrome.tabs.query({windowId:window.id,active:true});
    if(after.length!==1||after[0].id!==active[0].id)throw fail('DAILY_EXECUTOR_GROUP_UNCONFIRMED');
    // Prevent discarding only; this does not promise to prevent freezing.
    await chrome.tabs.update(tab.id,{autoDiscardable:false});
    await assertDailyGroup(chrome,await chrome.tabs.get(tab.id));
    await chrome.tabGroups.update(groupId,{title:'Poe 桥接',color:'blue',collapsed:true});
    const verified=await assertDailyGroup(chrome,await chrome.tabs.get(tab.id));
    if(!verified.collapsed)throw fail('DAILY_EXECUTOR_GROUP_UNCONFIRMED');
    await chrome.storage.session.set({[PENDING]:false});
    return await chrome.tabs.get(tab.id);
  }catch{throw fail('DAILY_EXECUTOR_GROUP_UNCONFIRMED');}
}

export async function observeDailyGroup(chrome,tabId,phase='OBSERVED',clock=()=>Date.now()){
  const tabs=await chrome.tabs.query({}),windows=await chrome.windows.getAll({populate:false});
  const tab=tabs.find(t=>t.id===tabId);
  let group=null;if(gid(tab?.groupId))try{group=await chrome.tabGroups.get(tab.groupId);}catch{}
  const focused=windows.filter(w=>w.focused===true);
  if(focused.length>1)throw fail('DAILY_GROUP_OBSERVATION_CHANGED');
  const focusedTab=tabs.find(t=>t.windowId===focused[0]?.id&&t.active);
  const work=tabs.find(t=>t.windowId===tab?.windowId&&t.active);
  return {at:clock(),phase,tab_id:nullable(tab?.id),window_id:nullable(tab?.windowId),
    group_id:gid(group?.id)?group.id:null,work_tab_id:nullable(work?.id),
    focused_window_id:nullable(focused[0]?.id),focused_tab_id:nullable(focusedTab?.id),
    collapsed:typeof group?.collapsed==='boolean'?group.collapsed:null,
    active:typeof tab?.active==='boolean'?tab.active:null,
    frozen:typeof tab?.frozen==='boolean'?tab.frozen:null,
    discarded:typeof tab?.discarded==='boolean'?tab.discarded:null};
}

export function validDailyGroupRow(row,now){
  return row&&Object.keys(row).length===ROW_KEYS.length&&ROW_KEYS.every(k=>Object.hasOwn(row,k))
    &&Number.isSafeInteger(row.at)&&row.at>=0&&row.at<=now&&PHASES.includes(row.phase)
    &&ROW_IDS.every(k=>row[k]===null||id(row[k]))&&(row.group_id===null||gid(row.group_id))
    &&ROW_FLAGS.every(k=>row[k]===null||typeof row[k]==='boolean');
}
const TRACE_KEYS=['started_at','finished_at','sample_count','frozen_seen','active_seen','work_tab_changed','focus_changed','observation_failed','rows'];
export function validDailyGroupTrace(value,now){
  return value&&Object.keys(value).length===TRACE_KEYS.length&&TRACE_KEYS.every(k=>Object.hasOwn(value,k))
    &&Number.isSafeInteger(value.started_at)&&value.started_at>=0&&value.started_at<=now
    &&(value.finished_at===null||Number.isSafeInteger(value.finished_at)&&value.finished_at>=value.started_at&&value.finished_at<=now)
    &&Number.isSafeInteger(value.sample_count)&&value.sample_count>=0&&value.sample_count<=100000
    &&['frozen_seen','active_seen','work_tab_changed','focus_changed','observation_failed'].every(k=>typeof value[k]==='boolean')
    &&Array.isArray(value.rows)&&value.rows.length<=96&&value.sample_count>=value.rows.length
    &&value.rows.every((r,i)=>validDailyGroupRow(r,now)&&r.at>=value.started_at&&(!i||r.at>=value.rows[i-1].at));
}

// The worker, not DevTools, samples while a real job is in flight. Values are
// bounded metadata only. Diagnostic failure never changes a business outcome.
export async function beginDailyGroupTask(chrome,tabId,{clock=()=>Date.now(),schedule=setInterval,cancel=clearInterval}={}){
  let tab=await chrome.tabs.get(tabId),group=await assertDailyGroup(chrome,tab);
  const data={started_at:clock(),finished_at:null,sample_count:0,frozen_seen:false,active_seen:false,
    work_tab_changed:false,focus_changed:false,observation_failed:false,rows:[]};
  let phase='BEFORE',chain=Promise.resolve(),timer=null,stopped=false;
  const mark=next=>{
    if(next)phase=next;
    const samplePhase=phase;
    chain=chain.then(async()=>{
      try{
        const row=await observeDailyGroup(chrome,tabId,samplePhase,clock),first=data.rows[0];
        data.sample_count++;data.frozen_seen||=row.frozen===true;data.active_seen||=row.active===true;
        if(first){data.work_tab_changed||=row.work_tab_id!==first.work_tab_id;
          data.focus_changed||=row.focused_window_id!==first.focused_window_id||row.focused_tab_id!==first.focused_tab_id;}
        data.rows.push(row);if(data.rows.length>96)data.rows.splice(1,1);
        await chrome.storage.local.set({[TRACE]:structuredClone(data)});
      }catch{data.observation_failed=true;}
    });return chain;
  };
  await mark('BEFORE');
  if(group.collapsed)await chrome.tabGroups.update(group.id,{collapsed:false});
  await assertDailyGroup(chrome,await chrome.tabs.get(tabId),{expanded:true});
  await mark('EXPANDED');
  timer=schedule(()=>{if(!stopped)void mark();},1000);
  return {mark,async finish(clean){
    if(stopped)return;stopped=true;cancel(timer);await chain;
    if(clean){
      try{
        tab=await chrome.tabs.get(tabId);group=await assertDailyGroup(chrome,tab);
        if(!group.collapsed)await chrome.tabGroups.update(group.id,{collapsed:true});
        if(!(await assertDailyGroup(chrome,await chrome.tabs.get(tabId))).collapsed)data.observation_failed=true;
      }catch{data.observation_failed=true;}
    }
    await mark(clean?'CLEANED':'FAILED');data.finished_at=clock();
    try{await chrome.storage.local.set({[TRACE]:structuredClone(data)});}catch{}
  }};
}

export const DAILY_GROUP_DIAGNOSTIC='read-daily-group';
export async function readDailyGroupDiagnostic(chrome,clock=()=>Date.now()){
  const saved=(await chrome.storage.local.get('dailyTabId')).dailyTabId;
  const current=await observeDailyGroup(chrome,saved,'OBSERVED',clock);
  const trace=(await chrome.storage.local.get(TRACE))[TRACE],now=clock();
  return {ok:true,code:'DAILY_GROUP_OBSERVED',observed_at_ms:now,current,
    creation_pending:(await area(chrome,PENDING))===true,
    trace:validDailyGroupTrace(trace,now)?trace:null};
}
export function validDailyGroupDiagnostic(value,now){
  const keys=['ok','code','observed_at_ms','current','creation_pending','trace'];
  return value&&Object.keys(value).length===keys.length&&keys.every(k=>Object.hasOwn(value,k))
    &&value.ok===true&&value.code==='DAILY_GROUP_OBSERVED'
    &&Number.isSafeInteger(value.observed_at_ms)&&value.observed_at_ms>=0&&value.observed_at_ms<=now
    &&typeof value.creation_pending==='boolean'&&validDailyGroupRow(value.current,value.observed_at_ms)
    &&(value.trace===null||validDailyGroupTrace(value.trace,value.observed_at_ms));
}
