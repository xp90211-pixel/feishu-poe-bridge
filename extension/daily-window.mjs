// Only the daily client's session-owned tab may be isolated. Moving a tab
// preserves its document; no user window is ever focused, resized or minimized.
const OWNED='dailyOwnedWindow', PENDING='dailyWindowCreationPending';
const CREATION='dailyWindowLastCreation';
const fail=code=>Object.assign(new Error(code),{code});
const id=value=>Number.isSafeInteger(value)&&value>0&&value<2147483648;
const nullable=value=>id(value)?value:null;
const count=value=>Number.isSafeInteger(value)&&value>=0&&value<=32767;
const STATES=['normal','minimized','maximized','fullscreen','locked-fullscreen'];
const TYPES=['normal','popup','panel','app','devtools'];
const PHASES=['REQUESTED','CREATE_RETURNED','TAB_OBSERVED','WINDOW_OBSERVED','MINIMIZING','SAVING','SAVED'];
const CREATION_IDS=['returned_window_id','returned_tab_id','observed_window_id','observed_tab_id','observed_tab_window_id'];
const CREATION_KEYS=['phase',...CREATION_IDS,'returned_tab_count','window_type','window_state','window_focused',
  'window_tab_count','window_incognito','tab_incognito','initial_minimize_attempted'];
export function validDailyWindowCreation(value){
  return value&&Object.keys(value).length===CREATION_KEYS.length&&CREATION_KEYS.every(key=>Object.hasOwn(value,key))
    &&PHASES.includes(value.phase)&&CREATION_IDS.every(key=>value[key]===null||id(value[key]))
    &&['returned_tab_count','window_tab_count'].every(key=>value[key]===null||count(value[key]))
    &&['window_focused','window_incognito','tab_incognito'].every(key=>value[key]===null||typeof value[key]==='boolean')
    &&typeof value.initial_minimize_attempted==='boolean'
    &&(value.window_state===null||STATES.includes(value.window_state))
    &&(value.window_type===null||TYPES.includes(value.window_type));
}
const ownedWindow=(value,tab)=>value?.id===tab.windowId&&value.tab_id===tab.id;
const single=(window,tab)=>window?.id===tab.windowId&&window.type==='normal'&&!window.incognito
  &&Array.isArray(window.tabs)&&window.tabs.length===1&&window.tabs[0].id===tab.id;

async function owner(chromeAPI,tab){
  const saved=(await chromeAPI.storage.local.get('dailyTabId')).dailyTabId;
  const owned=(await chromeAPI.storage.session.get('dailyOwnedTab')).dailyOwnedTab;
  if(!id(tab?.id)||!id(tab.windowId)||tab.incognito||saved!==tab.id||owned?.id!==tab.id)
    throw fail('DAILY_EXECUTOR_WINDOW_UNVERIFIED');
}

async function create(chromeAPI,tab=null){
  // A rejected/absent creation receipt may still have made a window. Do not
  // make another every reconnect, adopt an arbitrary tab, or claim readiness.
  if((await chromeAPI.storage.session.get(PENDING))[PENDING])throw fail('DAILY_EXECUTOR_WINDOW_UNCONFIRMED');
  if(tab)await owner(chromeAPI,tab);
  const existing=new Set((await chromeAPI.windows.getAll({populate:false})).map(window=>window.id));
  const record=Object.fromEntries(CREATION_KEYS.map(key=>[key,null]));
  Object.assign(record,{phase:'REQUESTED',initial_minimize_attempted:false});
  await chromeAPI.storage.local.set({[CREATION]:record});
  await chromeAPI.storage.session.set({[PENDING]:true});
  try{
    const made=await chromeAPI.windows.create({
      ...(tab?{tabId:tab.id}:{url:'https://poe.com/GPT-5.4-Nano'}),
      type:'normal',incognito:false,focused:false,state:'minimized',
    });
    Object.assign(record,{phase:'CREATE_RETURNED',returned_window_id:nullable(made?.id),
      returned_tab_id:nullable(made?.tabs?.[0]?.id),returned_tab_count:count(made?.tabs?.length)?made.tabs.length:null});
    await chromeAPI.storage.local.set({[CREATION]:record});
    if(!id(made?.id)||existing.has(made.id)||!Array.isArray(made.tabs)||made.tabs.length!==1||!id(made.tabs[0].id))
      throw fail('DAILY_EXECUTOR_WINDOW_UNCONFIRMED');
    const current=await chromeAPI.tabs.get(tab?.id??made.tabs[0].id);
    Object.assign(record,{phase:'TAB_OBSERVED',observed_tab_id:nullable(current?.id),
      observed_tab_window_id:nullable(current?.windowId),tab_incognito:typeof current?.incognito==='boolean'?current.incognito:null});
    await chromeAPI.storage.local.set({[CREATION]:record});
    let window;
    for(let attempt=0;attempt<11;attempt++){
      window=await chromeAPI.windows.get(made.id,{populate:true});
      Object.assign(record,{phase:'WINDOW_OBSERVED',observed_window_id:nullable(window?.id),
        window_type:TYPES.includes(window?.type)?window.type:null,window_state:STATES.includes(window?.state)?window.state:null,
        window_focused:typeof window?.focused==='boolean'?window.focused:null,
        window_incognito:typeof window?.incognito==='boolean'?window.incognito:null,
        window_tab_count:count(window?.tabs?.length)?window.tabs.length:null});
      await chromeAPI.storage.local.set({[CREATION]:record});
      if(!current||!single(window,current)||window.focused!==false||window.state==='minimized'||attempt===10)break;
      if(attempt===0&&window.state==='normal'){
        // Chrome on Windows can return a normal window despite create's
        // minimized state. One initial correction is allowed ONLY for the
        // newly returned ID, never a pre-existing or now-mixed/focused window.
        Object.assign(record,{phase:'MINIMIZING',initial_minimize_attempted:true});
        await chromeAPI.storage.local.set({[CREATION]:record});
        const before=await chromeAPI.windows.get(made.id,{populate:true});
        const member=await chromeAPI.tabs.get(current.id);
        if(!member||member.windowId!==made.id||!single(before,member)||before.focused!==false||before.state!=='normal')
          throw fail('DAILY_EXECUTOR_WINDOW_UNCONFIRMED');
        await chromeAPI.windows.update(made.id,{state:'minimized'});
      }
      // Some window managers report the show-state asynchronously. Only read
      // this exact creation receipt for at most two seconds; never force state.
      await new Promise(resolve=>setTimeout(resolve,200));
    }
    if(!current||current.windowId!==made.id||!single(window,current)||current.incognito||window.state!=='minimized'||window.focused!==false
      ||tab&&(current.id!==tab.id||current.url!==tab.url||current.pendingUrl!==tab.pendingUrl))
      throw fail('DAILY_EXECUTOR_WINDOW_UNCONFIRMED');
    record.phase='SAVING';await chromeAPI.storage.local.set({[CREATION]:record});
    await chromeAPI.storage.local.set({dailyTabId:current.id});
    await chromeAPI.storage.session.set({dailyOwnedTab:{id:current.id},
      [OWNED]:{id:window.id,tab_id:current.id},[PENDING]:false});
    // Optional final diagnostic must not invalidate already verified and
    // committed ownership. The durable SAVING record remains if this fails.
    record.phase='SAVED';try{await chromeAPI.storage.local.set({[CREATION]:record});}catch{}
    return current;
  }catch{throw fail('DAILY_EXECUTOR_WINDOW_UNCONFIRMED');}
}

// Call only before polling a job, after the Host's dirty/recovery path. An
// already isolated window stays as the owner left it, including restored.
export async function ensureDailyWindow(chromeAPI,tab=null){
  if((await chromeAPI.storage.session.get(PENDING))[PENDING])throw fail('DAILY_EXECUTOR_WINDOW_UNCONFIRMED');
  if(!tab)return create(chromeAPI);
  await owner(chromeAPI,tab);
  const owned=(await chromeAPI.storage.session.get(OWNED))[OWNED];
  const window=await chromeAPI.windows.get(tab.windowId,{populate:true});
  if(ownedWindow(owned,tab)&&single(window,tab))return tab;
  // The owner may have dragged other tabs in, or moved our tab out. Move only
  // our idle tab into a NEW minimized window; do not act on the mixed window.
  return create(chromeAPI,tab);
}

// No migration once a task has been claimed. Recheck just before activation,
// and again before installing the page adapter, to avoid work in a moved tab.
export async function assertDailyWindow(chromeAPI,tab){
  await owner(chromeAPI,tab);
  const owned=(await chromeAPI.storage.session.get(OWNED))[OWNED];
  const window=await chromeAPI.windows.get(tab.windowId,{populate:true});
  if(!ownedWindow(owned,tab)||!single(window,tab))throw fail('DAILY_EXECUTOR_WINDOW_CHANGED');
}

export const DAILY_WINDOW_DIAGNOSTIC='read-daily-window';
const IDS=['tab_id','owned_tab_id','window_id','owned_window_id','focused_window_id','focused_tab_id'];
const KEYS=['ok','code','observed_at_ms',...IDS,'window_state','window_focused','window_tab_count','exclusive','creation_pending'];
export function validDailyWindowDiagnostic(value,now){
  const keys=Object.hasOwn(value??{},'creation')?[...KEYS,'creation']:KEYS;
  return value&&Object.keys(value).length===keys.length&&keys.every(key=>Object.hasOwn(value,key))
    &&value.ok===true&&value.code==='DAILY_WINDOW_OBSERVED'
    &&Number.isSafeInteger(value.observed_at_ms)&&value.observed_at_ms>=0&&value.observed_at_ms<=now
    &&IDS.every(key=>value[key]===null||id(value[key]))
    &&(value.window_state===null||STATES.includes(value.window_state))
    &&(value.window_focused===null||typeof value.window_focused==='boolean')
    &&(value.window_tab_count===null||Number.isSafeInteger(value.window_tab_count)&&value.window_tab_count>=0&&value.window_tab_count<=32767)
    &&typeof value.exclusive==='boolean'&&typeof value.creation_pending==='boolean'
    &&(!Object.hasOwn(value,'creation')||value.creation===null||validDailyWindowCreation(value.creation));
}

// Fixed, read-only metadata: no page URL/title/content, no chosen target or
// generic window control. A diagnostic does not authorize a business action.
export async function readDailyWindowDiagnostic(chromeAPI,clock=()=>Date.now()){
  const saved=(await chromeAPI.storage.local.get('dailyTabId')).dailyTabId;
  const owned=(await chromeAPI.storage.session.get('dailyOwnedTab')).dailyOwnedTab;
  const ownWindow=(await chromeAPI.storage.session.get(OWNED))[OWNED];
  const pending=(await chromeAPI.storage.session.get(PENDING))[PENDING];
  const creation=(await chromeAPI.storage.local.get(CREATION))[CREATION];
  const tabs=await chromeAPI.tabs.query({});
  const windows=await chromeAPI.windows.getAll({populate:false,windowTypes:['normal','popup']});
  const tab=tabs.find(t=>t.id===saved), window=windows.find(w=>w.id===tab?.windowId);
  const focused=windows.filter(w=>w.focused===true);
  if(focused.length>1)throw fail('DAILY_WINDOW_OBSERVATION_CHANGED');
  const active=tabs.find(t=>t.windowId===focused[0]?.id&&t.active);
  const members=window?tabs.filter(t=>t.windowId===window.id):null;
  return {ok:true,code:'DAILY_WINDOW_OBSERVED',observed_at_ms:clock(),
    tab_id:nullable(saved),owned_tab_id:nullable(owned?.id),window_id:nullable(window?.id),
    owned_window_id:nullable(ownWindow?.id),focused_window_id:nullable(focused[0]?.id),focused_tab_id:nullable(active?.id),
    window_state:STATES.includes(window?.state)?window.state:null,
    window_focused:typeof window?.focused==='boolean'?window.focused:null,
    window_tab_count:members?.length??null,exclusive:Boolean(tab&&owned?.id===tab.id&&ownedWindow(ownWindow,tab)
      &&single({...window,tabs:members},tab)),creation_pending:pending===true,
    creation:validDailyWindowCreation(creation)?creation:null};
}
