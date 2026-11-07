import {inspectLoginPage} from './daily-login-page.mjs';
export const TARGET='https://poe.com/GPT-5.4-Nano';
const fixed=(error,stage)=>/^HEADLESS_[A-Z_]+$/u.test(error?.message??'')?error.message:`HEADLESS_LOGIN_${stage}_FAILED`;
const require=(value,code)=>{if(!value)throw new Error(code);};

export async function checkLogin({chromeAPI:api,clock=()=>performance.now(),pause=ms=>new Promise(resolve=>setTimeout(resolve,ms))}) {
  const report={ok:false,code:'HEADLESS_LOGIN_CHECK_FAILED',read_only:true,poe_send_enabled:false,
    file_selection_enabled:false,poe_visited:false,window_closed:false,document_id:null,observations:0};
  let created=null,tabId=null,stage='CHECK';
  try {
    stage='PERMISSION_CHECK';
    require(await api.permissions.contains({origins:['https://poe.com/*']}),'HEADLESS_LOGIN_PERMISSION_REQUIRED');
    stage='WINDOW_LIST';
    const original=await api.windows.getAll({populate:true});
    stage='WINDOW_CREATE';
    created=await api.windows.create({url:TARGET,type:'normal',focused:false,width:1280,height:960});
    require(created?.id&&created.tabs?.length===1&&!original.some(w=>w.id===created.id),'HEADLESS_LOGIN_WINDOW_UNCONFIRMED');
    tabId=created.tabs[0].id;report.poe_visited=true;
    const deadline=clock()+25000;let proof=null,consecutive=0,locale=null;
    while(clock()<deadline){
      stage='TAB_READ';
      const tab=await api.tabs.get(tabId);
      require(tab.id===tabId&&tab.windowId===created.id&&!tab.incognito,'HEADLESS_LOGIN_TAB_CHANGED');
      // Chrome retains the requested HTTPS URL on a certificate interstitial,
      // but refuses content-script inspection. Stop at the observed browser
      // warning; never request an exception or treat it as a signed-out page.
      require(!['Privacy error','隐私设置错误'].includes(tab.title?.trim()),'HEADLESS_LOGIN_BROWSER_SECURITY_PAGE');
      if(tab.url&&tab.url!==TARGET&&tab.url!=='about:blank')throw new Error('HEADLESS_LOGIN_URL_CHANGED');
      if(tab.status!=='complete'||tab.url!==TARGET||tab.pendingUrl){stage='WAIT';await pause(200);continue;}
      const target=report.document_id?{tabId,documentIds:[report.document_id]}:{tabId,frameIds:[0]};
      stage='PAGE_READ';
      const values=await api.scripting.executeScript({target,world:'ISOLATED',func:inspectLoginPage});
      require(values?.length===1&&values[0].frameId===0&&typeof values[0].documentId==='string'
        &&(!report.document_id||values[0].documentId===report.document_id),'HEADLESS_LOGIN_DOCUMENT_CHANGED');
      report.document_id=values[0].documentId;report.observations++;
      stage='TAB_READ';
      const after=await api.tabs.get(tabId);
      require(after.id===tabId&&after.windowId===created.id&&after.url===TARGET&&!after.pendingUrl,'HEADLESS_LOGIN_TAB_CHANGED');
      proof=values[0].result;
      if(proof?.code==='HEADLESS_LOGIN_PAGE_LOADING'){consecutive=0;stage='WAIT';await pause(200);continue;}
      require(proof?.ok===true&&proof.code==='HEADLESS_LOGIN_UI_READY'
        &&proof.signed_in_ui_verified===true&&proof.empty_composer===true&&proof.native_file_count===0,
      /^HEADLESS_[A-Z_]+$/u.test(proof?.code??'')?proof.code:'HEADLESS_LOGIN_PROOF_INVALID');
      require(['visible','hidden'].includes(proof.visibility)&&[null,'visible','hidden'].includes(proof.initial_visibility),'HEADLESS_LOGIN_PROOF_INVALID');
      require(['en','zh-CN'].includes(proof.ui_locale),'HEADLESS_LOGIN_PROOF_INVALID');
      require(locale===null||locale===proof.ui_locale,'HEADLESS_LOGIN_LOCALE_CHANGED');
      locale=proof.ui_locale;
      if(++consecutive===2)break;
      stage='WAIT';
      await pause(200);
    }
    require(consecutive===2&&clock()<deadline,'HEADLESS_LOGIN_TIMED_OUT');
    Object.assign(report,{ok:true,code:'HEADLESS_LOGIN_UI_READY',signed_in_ui_verified:true,
      ui_locale:proof.ui_locale,visibility:proof.visibility,initial_visibility:proof.initial_visibility});
  }catch(error){report.code=fixed(error,stage);}
  if(created?.id&&tabId){
    try{
      const current=await api.windows.get(created.id,{populate:true});
      require(current.tabs?.length===1&&current.tabs[0].id===tabId,'HEADLESS_LOGIN_CLEANUP_UNCONFIRMED');
      await api.windows.remove(created.id);report.window_closed=true;
    }catch{
      report.ok=false;report.cleanup_code='HEADLESS_LOGIN_CLEANUP_UNCONFIRMED';
    }
  }
  return report;
}
