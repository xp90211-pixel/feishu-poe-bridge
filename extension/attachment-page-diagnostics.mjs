// Explicit popup self-test only. Never opens Native Messaging or uses a live job.
const allowed=url=>url==='https://poe.com/GPT-5.4-Nano'||/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(url);
const identify=()=>({url:location.href});
const probe=()=>{
  const endpoint=globalThis.__feishuPoeAttachmentPageV1;
  if(endpoint?.version!=='attachment_page_preview_v1'||typeof endpoint.selfTest!=='function')
    return {ok:false,code:'ATTACHMENT_PAGE_FILE_SELFTEST_UNAVAILABLE'};
  return endpoint.selfTest();
};
const error=()=>new Error('ATTACHMENT_PAGE_FILE_SELFTEST_UNVERIFIED');

export async function checkAttachmentPageFiles(chromeAPI,{schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id)}={}) {
  const bounded=async operation=>{
    let timer;
    const timeout=new Promise((_resolve,reject)=>{timer=schedule(()=>reject(error()),7000);});
    try{return await Promise.race([operation,timeout]);}finally{unschedule(timer);}
  };
  try {
    const tabs=await bounded(chromeAPI.tabs.query({active:true,lastFocusedWindow:true}));
    if(tabs.length!==1||!Number.isSafeInteger(tabs[0].id)||!allowed(tabs[0].url))
      return {ok:false,code:'OPEN_POE_TAB_FIRST'};
    const original=tabs[0];
    const check=async()=>{
      const current=await bounded(chromeAPI.tabs.get(original.id));
      if(current.id!==original.id||current.url!==original.url||current.status!=='complete')throw error();
    };
    await check();
    const discovery=await bounded(chromeAPI.scripting.executeScript({target:{tabId:original.id,frameIds:[0]},
      world:'ISOLATED',func:identify}));
    if(discovery.length!==1||discovery[0].frameId!==0||discovery[0].result?.url!==original.url||
      typeof discovery[0].documentId!=='string'||!discovery[0].documentId.length||discovery[0].documentId.length>80)throw error();
    const documentId=discovery[0].documentId,target={tabId:original.id,documentIds:[documentId]};
    const one=values=>{
      if(values.length!==1||values[0].frameId!==0||values[0].documentId!==documentId)throw error();
      return values[0].result;
    };
    await check();
    const installed=one(await bounded(chromeAPI.scripting.executeScript({target,world:'ISOLATED',files:['attachment-page-bundle.js']})));
    if(!(installed?.ok===true&&installed.version==='attachment_page_preview_v1')&&
      !(installed?.ok===false&&installed.code==='ATTACHMENT_PAGE_ALREADY_INSTALLED'))throw error();
    await check();
    const result=one(await bounded(chromeAPI.scripting.executeScript({target,world:'ISOLATED',func:probe})));
    await check();
    if(result?.ok!==true||result.code!=='ATTACHMENT_PAGE_FILE_SELFTEST_PASSED'||result.mode!=='synthetic_page_file_selftest'||
      result.verified_files!==1||!Number.isSafeInteger(result.verified_bytes)||result.verified_bytes<1||result.verified_bytes>65536||
      !/^[0-9a-f]{64}$/.test(result.sha256)||result.prepared_files!==0||result.buffered_bytes!==0||
      result.file_selection_enabled!==false||result.poe_send_enabled!==false||result.upload_verified!==false)throw error();
    return {ok:true,code:result.code,mode:result.mode,verified_files:1,verified_bytes:result.verified_bytes,
      sha256:result.sha256,prepared_files:0,buffered_bytes:0,original_document_verified:true,
      file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};
  }catch{return {ok:false,code:'ATTACHMENT_PAGE_FILE_SELFTEST_UNVERIFIED',
    file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};}
}
