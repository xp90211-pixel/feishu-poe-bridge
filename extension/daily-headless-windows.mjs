// Fixed ownership checks for normal shutdown of this dedicated instance only.
const fail=code=>Object.assign(new Error(code),{code});
const id=value=>Number.isSafeInteger(value)&&value>0;
const sole=(window,tab)=>window?.id===tab.windowId&&window.type==='normal'&&!window.incognito
  &&window.tabs?.length===1&&window.tabs[0].id===tab.id&&!tab.incognito&&!tab.pendingUrl;

export async function rememberHeadlessBootstrap(api){
  const prior=(await api.storage.session.get('dailyHeadlessBootstrap')).dailyHeadlessBootstrap;
  if(prior)return prior;
  const windows=await api.windows.getAll({populate:true});
  const tab=windows[0]?.tabs?.[0];
  // The worker may run before Chrome has committed its explicit launch tab.
  // Recheck only an empty inventory or the sole, still-loading blank tab;
  // never adopt an extra window, a real page or an uncertain navigation.
  const first=windows[0];
  const pending=windows.length===0||windows.length===1&&id(first.id)&&first.type==='normal'&&!first.incognito
    &&(first.tabs?.length===0||first.tabs?.length===1&&id(tab?.id)&&tab.windowId===first.id&&!tab.incognito
      &&(!tab.url||tab.url==='about:blank')&&(!tab.pendingUrl||tab.pendingUrl==='about:blank')
      &&(tab.status==='loading'||tab.pendingUrl==='about:blank'));
  if(pending)throw fail('DAILY_HEADLESS_BOOTSTRAP_PENDING');
  if(windows.length!==1||!id(tab?.id)||!sole(windows[0],tab)||tab.url!=='about:blank')
    throw fail('DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED');
  const saved={window_id:windows[0].id,tab_id:tab.id};
  await api.storage.session.set({dailyHeadlessBootstrap:saved});
  return saved;
}

// Keep a verified blank window alive until Native acknowledges result closure.
// Unknown window creation remains latched and is never attempted again.
export async function ensureHeadlessBootstrap(api){
  const prior=(await api.storage.session.get('dailyHeadlessBootstrap')).dailyHeadlessBootstrap;
  const replacement=(await api.storage.session.get('dailyHeadlessBootstrapReplacement')).dailyHeadlessBootstrapReplacement;
  if(!id(prior?.window_id)||!id(prior?.tab_id))throw fail('DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED');
  const windows=await api.windows.getAll({populate:true});
  const existing=windows.find(w=>w.id===prior.window_id);
  if(existing){
    const tab=existing.tabs?.[0];
    if(!tab||!sole(existing,tab)||tab.id!==prior.tab_id||tab.url!=='about:blank')
      throw fail('DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED');
    return prior;
  }
  if(windows.some(w=>w.tabs?.some(t=>t.id===prior.tab_id))||replacement)
    throw fail('DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED');
  await api.storage.session.set({dailyHeadlessBootstrapReplacement:{phase:'CREATE_REQUESTED',previous:prior}});
  const made=await api.windows.create({url:'about:blank',type:'normal',incognito:false,focused:false,state:'minimized'});
  const tab=made?.tabs?.[0];
  if(!id(made?.id)||windows.some(w=>w.id===made.id)||!id(tab?.id)||!sole(made,tab)||tab.url!=='about:blank')
    throw fail('DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED');
  const observed=await api.windows.get(made.id,{populate:true});
  if(!sole(observed,tab)||observed.tabs[0].url!=='about:blank'||observed.focused!==false)
    throw fail('DAILY_HEADLESS_BOOTSTRAP_UNCONFIRMED');
  const saved={window_id:made.id,tab_id:tab.id};
  await api.storage.session.set({dailyHeadlessBootstrap:saved,dailyHeadlessBootstrapReplacement:{phase:'BOUND',...saved}});
  return saved;
}

function emptyOwnedDraft(){
  try{
    const all=selector=>Array.from(document.querySelectorAll(selector));
    const inputs=all('main textarea'),files=all('input[type="file"]');
    if(inputs.length!==1||inputs[0].value!==''||files.length!==1
      ||all('[class*="ChatMessageInputAttachments_attachment__"],[contenteditable="true"]').length)return false;
    const native=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'files').get.call(files[0]);
    if(!(native instanceof FileList)||native.length!==0)return false;
    const wrapper=inputs[0].closest('[class*="GrowingTextArea_growWrap__"]');
    if(!wrapper)return false;
    const mirrors=wrapper.querySelectorAll('[class*="GrowingTextArea_hidden__"]');
    return mirrors.length===1&&mirrors[0].textContent.trim()===''
      &&(wrapper.getAttribute('data-replicated-value')??'').trim()==='';
  }catch{return false;}
}

// Maintenance retains the original blank bootstrap. It may close only the
// session-owned, idle executor after Native rechecks the held request.
export async function prepareHeadlessReload(api,requestId,permit){
  const closeKey='dailyMaintenanceWindowClose';
  const read=async(area,key)=>(await api.storage[area].get(key))[key];
  const bootstrap=await read('session','dailyHeadlessBootstrap');
  const owner=await read('session','dailyOwnedWindow'),tabOwner=await read('session','dailyOwnedTab');
  const saved=await read('local','dailyTabId'),closing=await read('session',closeKey);
  const windows=await api.windows.getAll({populate:true});
  const blank=windows.find(w=>w.id===bootstrap?.window_id),blankTab=blank?.tabs?.[0];
  if(!id(bootstrap?.window_id)||!id(bootstrap.tab_id)||!blankTab||!sole(blank,blankTab)
    ||blankTab.id!==bootstrap.tab_id||blankTab.url!=='about:blank'
    ||await read('session','dailyWindowCreationPending'))throw fail('DAILY_MAINTENANCE_BLANK_REQUIRED');
  const finish=async record=>{
    const current=await api.windows.getAll({populate:true}),w=current[0],t=w?.tabs?.[0];
    if(current.length!==1||!t||!sole(w,t)||w.id!==bootstrap.window_id
      ||t.id!==bootstrap.tab_id||t.url!=='about:blank')throw fail('DAILY_MAINTENANCE_CLOSE_UNCONFIRMED');
    const tab=await read('local','dailyTabId'),owned=await read('session','dailyOwnedTab');
    const ownWindow=await read('session','dailyOwnedWindow');
    if(tab!==undefined&&tab!==record.tab_id||owned&&owned.id!==record.tab_id
      ||ownWindow&&(ownWindow.id!==record.window_id||ownWindow.tab_id!==record.tab_id))
      throw fail('DAILY_MAINTENANCE_CLOSE_UNCONFIRMED');
    await api.storage.local.remove('dailyTabId');
    await api.storage.session.remove('dailyOwnedTab');
    await api.storage.session.remove('dailyOwnedWindow');
    await api.storage.session.set({[closeKey]:{...record,phase:'CLOSED'}});
  };
  if(closing?.phase==='CLOSE_REQUESTED'){
    // A missing remove ACK is resolved only by observing exact disappearance.
    // Never issue the close again while its original target still exists.
    if(closing.bootstrap_window_id!==bootstrap.window_id
      ||closing.bootstrap_tab_id!==bootstrap.tab_id||windows.some(w=>w.id===closing.window_id))
      throw fail('DAILY_MAINTENANCE_CLOSE_UNCONFIRMED');
    await finish(closing);return;
  }
  if(windows.length===1&&!owner&&!tabOwner&&saved===undefined)return;
  const w=windows.find(w=>w.id===owner?.id),tab=w?.tabs?.[0];
  if(windows.length!==2||!id(owner?.id)||owner.id===bootstrap.window_id||!tab||!sole(w,tab)
    ||!id(owner.tab_id)||tab.id!==owner.tab_id||tab.id!==tabOwner?.id||tab.id!==saved
    ||tab.status!=='complete'||!/^https:\/\/poe\.com\//.test(tab.url))
    throw fail('DAILY_MAINTENANCE_BLANK_REQUIRED');
  const empty=async documentId=>{
    const result=await api.scripting.executeScript({target:{tabId:tab.id,
      ...(documentId?{documentIds:[documentId]}:{frameIds:[0]})},world:'ISOLATED',func:emptyOwnedDraft});
    const proof=result[0];
    if(result.length!==1||proof.frameId!==0||proof.result!==true||typeof proof.documentId!=='string'
      ||!proof.documentId||documentId&&proof.documentId!==documentId)
      throw fail('DAILY_MAINTENANCE_DRAFT_UNCONFIRMED');
    return proof.documentId;
  };
  const documentId=await empty();
  await permit();
  const current=await api.windows.getAll({populate:true});
  // Recheck the complete inventory, not only the window we intend to remove.
  for(const original of windows){
    const now=current.find(item=>item.id===original.id),t=now?.tabs?.[0];
    if(current.length!==windows.length||!t||!sole(now,t)||t.id!==original.tabs[0].id
      ||t.url!==original.tabs[0].url||now.id===owner.id&&t.status!=='complete')
      throw fail('DAILY_MAINTENANCE_BLANK_CHANGED');
  }
  await empty(documentId);
  const record={phase:'CLOSE_REQUESTED',request_id:requestId,window_id:owner.id,tab_id:tab.id,
    bootstrap_window_id:bootstrap.window_id,bootstrap_tab_id:bootstrap.tab_id};
  await api.storage.session.set({[closeKey]:record});
  await api.windows.remove(owner.id);
  await finish(record);
}

export async function shutdownHeadlessWindows(api,permit){
  const bootstrap=(await api.storage.session.get('dailyHeadlessBootstrap')).dailyHeadlessBootstrap;
  const owner=(await api.storage.session.get('dailyOwnedWindow')).dailyOwnedWindow;
  const ownedTab=(await api.storage.session.get('dailyOwnedTab')).dailyOwnedTab;
  const saved=(await api.storage.local.get('dailyTabId')).dailyTabId;
  if(!id(bootstrap?.window_id)||!id(bootstrap?.tab_id))throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
  const before=await api.windows.getAll({populate:true});
  const known=new Set([bootstrap.window_id]);
  if(owner){
    if(!id(owner.id)||owner.tab_id!==ownedTab?.id||owner.tab_id!==saved||owner.id===bootstrap.window_id)
      throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
    known.add(owner.id);
  }
  if(before.length!==known.size||before.some(w=>!known.has(w.id)))throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
  for(const window of before){
    const tab=window.tabs?.[0];
    if(!tab||!sole(window,tab))throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
    if(window.id===bootstrap.window_id){
      if(tab.id!==bootstrap.tab_id||tab.url!=='about:blank')throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
    }else{
      if(tab.id!==owner.tab_id||tab.status!=='complete'||!/^https:\/\/poe\.com\//.test(tab.url))
        throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
      const result=await api.scripting.executeScript({target:{tabId:tab.id,frameIds:[0]},world:'ISOLATED',func:emptyOwnedDraft});
      if(result.length!==1||result[0].frameId!==0||result[0].result!==true)
        throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
    }
  }
  await permit();
  // Remove execution first and bootstrap last so the Native acknowledgement
  // precedes Chrome's natural exit. Changed membership stops the close.
  for(const wid of [...known].reverse()){
    const original=before.find(w=>w.id===wid),current=await api.windows.get(wid,{populate:true});
    if(current.tabs?.length!==1||current.tabs[0].id!==original.tabs[0].id
      ||current.tabs[0].url!==original.tabs[0].url||current.tabs[0].pendingUrl)
      throw fail('DAILY_HEADLESS_SHUTDOWN_UNCONFIRMED');
    await api.windows.remove(wid);
  }
}
