// Host records are the authority across Native/service-worker restarts. A
// Missing pages require a prior request. Still-present pages require fresh
// exact-document safety checks before one bounded close in a recovery turn.
const fail=code=>Object.assign(new Error(code),{code});
const equal=(a,b)=>a&&b&&['tab_id','window_id','document_id'].every(k=>a[k]===b[k]);
const phases=new Set(['NONE','PREPARED','REQUESTED','CLOSED']);
export const RESULT_CLOSE_CAPABILITY='daily-result-close-v1';

export async function closeWaitPages(client,checker,binding,initial){
  let closing=initial;
  const task_id=client.job.task_id;
  const live=()=>{if(!client.running||client.stopping)throw fail('DAILY_CLIENT_STOPPING');};
  const bounded=async work=>{
    let timer;
    try{return await Promise.race([work,new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(fail('DAILY_PAGE_OPERATION_TIMEOUT')),10000);
    })]);}finally{clearTimeout(timer);}
  };
  const validate=()=>{
    if(closing?.version!==1||!['reader','original'].every(role=>phases.has(closing[role]?.phase))
      ||!equal(closing.reader.document,checker.reader))
      throw fail('DAILY_WAIT_CLOSE_BINDING_CHANGED');
    const original=closing.original.document;
    if(closing.original.phase!=='NONE'&&(original?.tab_id!==client.tab||original.document_id!==client.documentId
      ||!Number.isSafeInteger(original.window_id)||original.window_id<=0||original.window_id===checker.reader.window_id
      ||closing.reader.phase!=='CLOSED'))throw fail('DAILY_WAIT_CLOSE_BINDING_CHANGED');
  };
  const record=async(role,stage,document)=>{
    live();
    closing=(await client.request('wait_close',{task_id,role,stage,document,binding})).closing;
    validate();
    if(closing[role].phase!==stage||!equal(closing[role].document,document))
      throw fail('DAILY_NATIVE_RESPONSE_INVALID');
  };
  const absent=async document=>{
    live();
    const [tabs,windows]=await bounded(Promise.all([
      client.chrome.tabs.query({}),client.chrome.windows.getAll({populate:false})]));
    if(!Array.isArray(tabs)||!Array.isArray(windows))throw fail('DAILY_WAIT_CLOSE_UNVERIFIED');
    return !tabs.some(t=>t.id===document.tab_id)&&!windows.some(w=>w.id===document.window_id);
  };
  const confirm=async document=>{
    const until=client.clock()+10000;let interval=250;
    for(;;){
      live();
      if(await absent(document))return;
      if(client.clock()>=until)throw fail('DAILY_WAIT_CLOSE_UNVERIFIED');
      await client.request('ping');await client.pause(Math.min(interval,until-client.clock()));
      interval=Math.min(1000,interval*2);
    }
  };
  validate();
  for(const role of ['reader','original']){
    let state=closing[role],document=state.document;
    if(['NONE','PREPARED'].includes(state.phase)||state.phase==='REQUESTED'&&!await absent(document)){
      // Missing pages are not success without this task's persisted request.
      const prepare=async()=>{
        live();
        if(role==='reader'){
          await client.verifyWaitOriginal(binding);
          await checker.prepareRefresh();return {...checker.reader};
        }
        return client.verifyWaitOriginal(binding);
      };
      const proof=await bounded(prepare());
      if(document&&!equal(document,proof))throw fail('DAILY_WAIT_CLOSE_BINDING_CHANGED');
      document=proof;
      if(state.phase!=='REQUESTED')await record(role,'PREPARED',document);
      if(!equal(await bounded(prepare()),document))throw fail('DAILY_WAIT_CLOSE_BINDING_CHANGED');
      await record(role,'REQUESTED',document);
      // The Host acknowledgement precedes the one allowed remove call.
      live();
      if(!equal(await bounded(prepare()),document))throw fail('DAILY_WAIT_CLOSE_BINDING_CHANGED');
      if(role==='reader')await bounded(client.chrome.windows.remove(document.window_id));
      else await bounded(client.chrome.tabs.remove(document.tab_id));
    }
    await confirm(document);
    if(closing[role].phase!=='CLOSED')await record(role,'CLOSED',document);
  }
}
