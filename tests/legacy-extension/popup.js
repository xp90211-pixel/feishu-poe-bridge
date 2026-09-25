import {readDailyPopupDiagnostics} from '../../extension/daily-popup-diagnostics.mjs';
document.getElementById('extension-id').textContent = chrome.runtime.id;
const POPUP_VERSION='1.0.24';
// Each channel keeps its own result. A late reply must not replace a newer query.
const resultRequests=new Map();
function beginResult(id,message){
  const output=document.getElementById(id),request=(resultRequests.get(id)??0)+1;
  resultRequests.set(id,request);output.textContent=message;
  return value=>{
    if(resultRequests.get(id)!==request)return;
    output.textContent=typeof value==='string'?value:JSON.stringify(value,null,2);
  };
}
let runtimeCheckPending=null;
for(const action of ['daily-enable','daily-disable','daily-status']){
  document.getElementById(action).addEventListener('click',async()=>{
    const show=beginResult('daily-result','正在处理…');
    const diagnostics=action==='daily-status'?await readDailyPopupDiagnostics(chrome):null;
    let result;
    try{result=await chrome.runtime.sendMessage({action});}
    catch{result={ok:false,code:'DAILY_SERVICE_UNAVAILABLE'};}
    show(diagnostics?{...result,diagnostics}:result);
  });
}
let attachmentStartPending=false;
async function checkLoadedCode(){
  if(!runtimeCheckPending){
    const start=document.getElementById('start-attachment-acceptance');start.disabled=true;
    const pdfStart=document.getElementById('start-pdf-acceptance');pdfStart.disabled=true;
    const pngStart=document.getElementById('start-png-acceptance');pngStart.disabled=true;
    runtimeCheckPending=(async()=>{
    let response,timer;
    try {response=await Promise.race([chrome.runtime.sendMessage({action:'attachment-runtime-info'}),
      new Promise(resolve=>{timer=setTimeout(()=>resolve(null),12000);})]);}
    catch {response=null;}
    finally{clearTimeout(timer);}
    const sameCode=response?.manifest_version===POPUP_VERSION&&response?.background_version===POPUP_VERSION&&
      response?.client_version===POPUP_VERSION&&response?.extension_id===chrome.runtime.id;
    const ok=sameCode&&response.ok===true&&response.code==='ATTACHMENT_RUNTIME_READY'&&
      response.mode==='attachment_runtime_diagnostic'&&response.storage_verified===true&&
      response.diagnostic_version==='attachment_acceptance_diagnostic_v1'&&
      response.poe_send_enabled===false&&response.file_selection_enabled===false;
    const version=value=>typeof value==='string'&&/^\d{1,3}(?:\.\d{1,3}){2}$/.test(value)?value:null;
    const code=ok?'ATTACHMENT_RUNTIME_READY':!sameCode?'ATTACHMENT_RUNTIME_VERSION_MISMATCH':
      response?.code==='ATTACHMENT_RUNTIME_BUSY'?'ATTACHMENT_RUNTIME_BUSY':'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE';
    const result={ok,code,mode:'attachment_runtime_diagnostic',popup_version:POPUP_VERSION,
      manifest_version:version(response?.manifest_version),background_version:version(response?.background_version),
      client_version:version(response?.client_version),storage_verified:ok,
      poe_send_enabled:false,file_selection_enabled:false};
    document.getElementById('loaded-code').textContent=ok?`已加载代码 ${POPUP_VERSION}；诊断存储检查通过。`:
      code==='ATTACHMENT_RUNTIME_BUSY'?'附件任务正在运行，请查看附件问答状态。':'代码或诊断存储未通过检查，附件执行已暂停。';
    start.disabled=!ok||attachmentStartPending;
    pdfStart.disabled=start.disabled;pngStart.disabled=start.disabled;
    return result;
    })();
  }
  try{
    return await runtimeCheckPending;
  }finally{runtimeCheckPending=null;}
}
document.getElementById('attachment-runtime-info').addEventListener('click',async()=>{
  const show=beginResult('runtime-result','正在检查已加载代码…');
  show(await checkLoadedCode());
});
void checkLoadedCode();
for(const action of ['start-attachment-acceptance','start-pdf-acceptance','start-png-acceptance','attachment-acceptance-status','stop-attachment-acceptance']){
  document.getElementById(action).addEventListener('click',async()=>{
    const starts=['start-attachment-acceptance','start-pdf-acceptance','start-png-acceptance'].includes(action);
    if(starts&&attachmentStartPending)return;
    const show=beginResult('attachment-result','正在核对当前合成附件任务…');
    if(starts){
      attachmentStartPending=true;
      const readiness=await checkLoadedCode();
      if(!readiness.ok){show(readiness);attachmentStartPending=false;return;}
      document.getElementById(action).disabled=true;
      document.getElementById('start-attachment-acceptance').disabled=true;
      document.getElementById('start-pdf-acceptance').disabled=true;
      document.getElementById('start-png-acceptance').disabled=true;
    }
    try{show(await chrome.runtime.sendMessage({action}));}
    catch{show('附件任务状态未知。请核对网页和飞书任务，不要重复执行。');}
  });
}
const channelActions={
  'text-result':['connect-poe-text','poe-text-status','stop-poe-text','resume-poe-text'],
  'selftest-result':['attachment-page-selftest'],
  'selection-result':['selection-observation-status'],
  'retest-result':['selection-retest-status'],
  'poe-test-result':['connect-poe-test','poe-test-status','stop-poe-test','resume-poe-test'],
  'diagnostic-result':['ping','inspect'],
  'mock-result':['connect-browser-mock','browser-mock-status','stop-browser-mock'],
};
for (const [outputId,actions] of Object.entries(channelActions)) for(const action of actions) {
  document.getElementById(action).addEventListener("click", async () => {
    const show=beginResult(outputId,'正在执行本机操作…');
    try {
      show(await chrome.runtime.sendMessage({action}));
    } catch { show('扩展诊断失败。请检查扩展加载与本机 Host 注册。'); }
  });
}
document.getElementById('start-selection-observation').addEventListener('click',async()=>{
  const button=document.getElementById('start-selection-observation');
  const show=beginResult('selection-result','正在执行一次虚构附件上传、核对与移除；不会发送问题…');
  if(!document.getElementById('confirm-selection-observation').checked){show('请先确认本次虚构文件上传与移除。');return;}
  button.disabled=true;
  try {show(await chrome.runtime.sendMessage({action:'start-selection-observation',confirmed:true}));}
  catch {show('本次结果未知。请查看“这次附件联调结果”和网页，不要重试上传。');}
});
document.getElementById('start-selection-retest').addEventListener('click',async()=>{
  const button=document.getElementById('start-selection-retest');
  const show=beginResult('retest-result','正在核对旧记录并执行一次追加测试；不会发送问题…');
  if(!document.getElementById('confirm-selection-retest').checked){show('请先阅读并确认本次追加上传；旧记录会保留。');return;}
  button.disabled=true;
  try {show(await chrome.runtime.sendMessage({action:'start-selection-retest',confirmed:true,reviewConfirmed:true}));}
  catch {show('追加测试结果未知。请查看“追加测试结果”和网页，不要再次上传。');}
});
