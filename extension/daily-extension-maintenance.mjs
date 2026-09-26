import {prepareHeadlessReload} from './daily-headless-windows.mjs';
// Bump BUILD with any deployed worker/import change that maintenance must verify.
export const MAINTENANCE_CAPABILITY='daily-extension-maintenance-v1';
export const WORKER_BUILD='daily-maintenance-20260926-v1';
const KEY='dailyExtensionMaintenance';
const LOAD='dailyMaintenanceLoad';
const fail=code=>Object.assign(new Error(code),{code});
const token=value=>typeof value==='string'&&/^[0-9a-f]{32}$/.test(value);

async function blank(api){
  const saved=(await api.storage.session.get('dailyHeadlessBootstrap')).dailyHeadlessBootstrap;
  const windows=await api.windows.getAll({populate:true}),w=windows[0],tab=w?.tabs?.[0];
  if(windows.length!==1||!Number.isSafeInteger(saved?.window_id)||saved.window_id<=0
    ||!Number.isSafeInteger(saved.tab_id)||saved.tab_id<=0||w.id!==saved.window_id
    ||w.type!=='normal'||w.incognito||w.tabs.length!==1||tab.id!==saved.tab_id
    ||tab.windowId!==w.id||tab.incognito||tab.pendingUrl||tab.url!=='about:blank')
    throw fail('DAILY_MAINTENANCE_BLANK_REQUIRED');
  return {window_id:w.id,tab_id:tab.id};
}

export function createMaintenanceRuntime(api,{workerId=crypto.randomUUID().replaceAll('-',''),build=WORKER_BUILD}={}){
  const read=async()=>(await api.storage.local.get(KEY))[KEY];
  // This flag is deliberately worker-local: only this exact original worker
  // can prove it has never entered runtime.reload. A new worker cannot infer it.
  let handling=false,reloadInvoked=false;
  const proof=async saved=>{
    const loaded=(await api.storage.session.get(LOAD))[LOAD];
    return saved&&['RELOAD_REQUESTED','VERIFIED'].includes(saved.state)
      &&loaded?.request_id===saved.request_id&&loaded.build===build&&loaded.reason==='update'
      &&token(loaded.worker_id)&&loaded.worker_id!==saved.previous_worker_id
      &&workerId!==saved.previous_worker_id;
  };
  return {
    async installed(details){
      const saved=await read();
      if(details?.reason==='update'&&saved?.state==='RELOAD_REQUESTED'&&token(saved.request_id)
        &&saved.previous_worker_id!==workerId){
        const observed={request_id:saved.request_id,worker_id:workerId,build,reason:'update'};
        // Session data outlives a worker, but is cleared by reload/browser exit.
        // A single durable event write avoids a race with the Native observer.
        await api.storage.session.set({[LOAD]:observed});
      }
    },
    async ready(){
      const saved=await read();
      return !saved||saved.state==='VERIFIED'||saved.previous_worker_id===workerId
        ||await proof(saved);
    },
    async hello(){
      const saved=await read();
      return {capability:MAINTENANCE_CAPABILITY,worker_id:workerId,build,
        reloaded_request_id:await proof(saved)?saved.request_id:null};
    },
    async handle(client,offer,{opening=false}={}){
      if(handling)throw fail('DAILY_MAINTENANCE_BUSY');
      handling=true;
      try{return await this.handleOnce(client,offer,{opening});}
      finally{handling=false;}
    },
    async handleOnce(client,offer,{opening=false}={}){
      let saved=await read();
      // A cancellation may have been followed by a new maintenance request
      // before this worker reconnected. Fetch only that exact audited receipt;
      // absence of the current offer is never evidence that an intent vanished.
      if(saved&&saved.state!=='VERIFIED'&&saved.request_id!==offer?.request_id){
        const receipt=await client.request('maintenance_receipt',{request_id:saved.request_id});
        if(receipt.request_id!==saved.request_id)
          throw fail('DAILY_MAINTENANCE_RECORD_UNCONFIRMED');
        if(receipt.state==='CANCELLED'&&(['PREPARED','NOT_CALLED'].includes(saved.state)
          ||receipt.not_called===true&&saved.state==='RELOAD_REQUESTED')){
          await api.storage.local.remove(KEY);saved=null;
        }else if(receipt.state==='COMPLETE'&&receipt.expected_build===build
          &&['PREPARED','RELOAD_REQUESTED'].includes(saved.state)){
          saved={...saved,state:'VERIFIED'};await api.storage.local.set({[KEY]:saved});
        }else throw fail('DAILY_MAINTENANCE_RECORD_UNCONFIRMED');
      }
      if(!offer){
        if(saved&&saved.state!=='VERIFIED')throw fail('DAILY_MAINTENANCE_RECORD_UNCONFIRMED');
        return false;
      }
      if(!client.headless||client.job||client.imageActive||!token(offer.request_id)
        ||offer.extension_id!==api.runtime.id||offer.gateway_run_id!==client.runId)
        throw fail('DAILY_MAINTENANCE_INSTANCE_CHANGED');
      if(offer.state==='CANCELLED'){
        if(saved?.request_id===offer.request_id){
          if(!['PREPARED','NOT_CALLED'].includes(saved.state)
            &&!(offer.not_called===true&&saved.state==='RELOAD_REQUESTED'))
            throw fail('DAILY_MAINTENANCE_RECORD_UNCONFIRMED');
          await api.storage.local.remove(KEY);
        }else if(saved&&saved.state!=='VERIFIED')throw fail('DAILY_MAINTENANCE_RECORD_UNCONFIRMED');
        return false;
      }
      if(saved&&saved.state!=='VERIFIED'&&saved.request_id!==offer.request_id)
        throw fail('DAILY_MAINTENANCE_RECORD_UNCONFIRMED');
      client.code='DAILY_EXTENSION_MAINTENANCE';
      const proof=await this.hello();
      if(offer.state==='NOT_CALLED'){
        if(saved?.request_id===offer.request_id&&['PREPARED','RELOAD_REQUESTED'].includes(saved.state))
          await api.storage.local.set({[KEY]:{...saved,state:'NOT_CALLED'}});
        return !opening;
      }
      if(offer.state==='RELOAD_REQUESTED'&&offer.context_matches===true
        &&offer.previous_worker_id===workerId&&saved?.request_id===offer.request_id
        &&saved.previous_worker_id===workerId&&['PREPARED','RELOAD_REQUESTED'].includes(saved.state)
        &&!reloadInvoked){
        const receipt=await client.request('maintenance_not_called',{request_id:offer.request_id});
        if(receipt.request_id!==offer.request_id||receipt.not_called!==true)
          throw fail('DAILY_MAINTENANCE_RECORD_UNCONFIRMED');
        await api.storage.local.set({[KEY]:{...saved,state:'NOT_CALLED'}});
        // Still held until explicit cancellation. Never rearm this request.
        return !opening;
      }
      if(offer.recovery_required===true&&!(offer.state==='RELOAD_REQUESTED'&&offer.context_matches===true
        &&proof.reloaded_request_id===offer.request_id&&workerId!==offer.previous_worker_id&&build===offer.expected_build))
        return !opening;
      if(offer.state==='HELD')return true;
      if(offer.state==='ARMED'){
        if(offer.previous_worker_id!==workerId||saved?.request_id===offer.request_id)
          throw fail('DAILY_MAINTENANCE_RELOAD_UNCERTAIN');
        await prepareHeadlessReload(api,offer.request_id,async()=>{
          const checked=await client.request('maintenance_check',{request_id:offer.request_id});
          if(checked.request_id!==offer.request_id||checked.cleanup_permitted!==true)
            throw fail('DAILY_MAINTENANCE_CLOSE_UNCONFIRMED');
        });
        client.tab=null;
        const before=await blank(api);
        const journal={state:'PREPARED',request_id:offer.request_id,previous_worker_id:workerId};
        await api.storage.local.set({[KEY]:journal});
        const permit=await client.request('maintenance_begin',{request_id:offer.request_id});
        if(permit.reload_permitted!==true||permit.request_id!==offer.request_id)
          throw fail('DAILY_MAINTENANCE_RELOAD_UNCERTAIN');
        await api.storage.local.set({[KEY]:{...journal,state:'RELOAD_REQUESTED'}});
        const after=await blank(api);
        if(after.window_id!==before.window_id||after.tab_id!==before.tab_id)
          throw fail('DAILY_MAINTENANCE_BLANK_CHANGED');
        // Do not set the login-pause latch: a late old-worker disconnect must
        // not write that latch into the new worker's session after reload.
        client.running=false;
        reloadInvoked=true;
        api.runtime.reload();
        return true;
      }
      if(offer.state==='RELOAD_REQUESTED'||offer.state==='VERIFIED'){
        if(proof.reloaded_request_id!==offer.request_id||workerId===offer.previous_worker_id
          ||build!==offer.expected_build)throw fail('DAILY_MAINTENANCE_RELOAD_NOT_VERIFIED');
        if(offer.state==='VERIFIED'&&(await read())?.state==='VERIFIED')return !opening;
        const result=await client.request('maintenance_observe',{request_id:offer.request_id,maintenance:proof});
        if(result.reload_verified!==true||result.request_id!==offer.request_id)
          throw fail('DAILY_MAINTENANCE_RELOAD_NOT_VERIFIED');
        const saved=await read();
        await api.storage.local.set({[KEY]:{...saved,state:'VERIFIED'}});
        // A fresh login check is allowed; claims remain held in the host until
        // the explicit completion command verifies the new live connection.
        return !opening;
      }
      throw fail('DAILY_MAINTENANCE_STATE_INVALID');
    },
  };
}
