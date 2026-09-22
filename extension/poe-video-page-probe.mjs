// Fixed diagnostics. No business task, submission or caller script. A bound
// existing result may be revealed once before its original media is read.
import {poeVideoDom} from './poe-video-dom.mjs';
import {validateVideoDomObservation} from './poe-video-document.mjs';
import {VIDEO_ENTRY} from './poe-video-start-target.mjs';
export const VIDEO_PROBE_ACTION='inspect-video-page',VIDEO_PROBE_VERSION='1.0.24';
export const VIDEO_PROBE_OK='POE_VIDEO_PAGE_PROBE_READ';
const UUID=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const HEX=/^[0-9a-f]{64}$/,DOC=/^[A-Za-z0-9-]{1,80}$/;
const match=(p,v)=>typeof v==='string'&&!/[\r\n]/.test(v)&&p.test(v);
const exact=(v,keys)=>v!==null&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k));
const fields=['inspection_id','browser_instance','boot_id','extension_id','source_sha256','source_version',
  'regression_run_id','tab_id','url','phase','document_id'];
const resultFields=['inspection_id','browser_instance','boot_id','extension_id','source_version',
  'tab_id','url','phase','document_id','question_id','answer_id','question'];
const ensure=(v,code)=>{if(!v)throw Object.assign(new Error(code),{code});};
const safe=code=>match(/^[A-Z][A-Z0-9_]{0,63}$/,code)?code:'POE_VIDEO_PAGE_PROBE_FAILED';
const loadingStages=['file_preview','player_mounting','placeholder','media_loading'];
const validLoading=o=>!Object.hasOwn(o,'loading_stages')&&!Object.hasOwn(o,'reveal_count')||
  Array.isArray(o.loading_stages)&&o.loading_stages.length>=1&&o.loading_stages.length<=5&&
  new Set(o.loading_stages).size===o.loading_stages.length&&o.loading_stages.at(-1)==='ready'&&
  o.loading_stages.slice(0,-1).every(s=>loadingStages.includes(s))&&[0,1].includes(o.reveal_count);

export function validVideoProbeParams(p){
  if(p?.phase==='result')return exact(p,resultFields)&&
    ['inspection_id','browser_instance','boot_id'].every(k=>match(UUID,p[k]))&&
    match(/^[a-p]{32}$/,p.extension_id)&&p.source_version===VIDEO_PROBE_VERSION&&
    Number.isInteger(p.tab_id)&&p.tab_id>0&&p.tab_id<2147483648&&
    match(/^https:\/\/poe\.com\/chat\/[A-Za-z0-9]{8,64}$/,p.url)&&
    (p.document_id===null||match(DOC,p.document_id))&&
    ['question_id','answer_id'].every(k=>match(/^message-[1-9][0-9]{0,23}$/,p[k]))&&p.question_id!==p.answer_id&&
    typeof p.question==='string'&&p.question.trim().length>0&&Array.from(p.question).length<=20000&&
    !/[\u0000-\u0008\u000b-\u001f]/u.test(p.question);
  return exact(p,fields)&&['inspection_id','browser_instance','boot_id','regression_run_id'].every(k=>match(UUID,p[k]))&&
    match(/^[a-p]{32}$/,p.extension_id)&&match(HEX,p.source_sha256)&&p.source_version===VIDEO_PROBE_VERSION&&
    Number.isInteger(p.tab_id)&&p.tab_id>0&&p.tab_id<2147483648&&p.url===VIDEO_ENTRY&&
    ['blank','parameters'].includes(p.phase)&&(match(DOC,p.document_id)||p.phase==='blank'&&p.document_id===null);
}
export function validVideoProbeCommand(c,boot,now){
  return exact(c,['id','action','boot_id','deadline_ms','params'])&&c.action===VIDEO_PROBE_ACTION&&
    validVideoProbeParams(c.params)&&c.id===c.params.inspection_id&&c.boot_id===boot&&boot===c.params.boot_id&&
    Number.isSafeInteger(now)&&Number.isSafeInteger(c.deadline_ms)&&now<c.deadline_ms&&c.deadline_ms<=now+60000;
}
export function validVideoProbeResult(r,c,now){
  if(exact(r,['ok','code'])&&r.ok===false&&safe(r.code)===r.code&&r.code!==VIDEO_PROBE_OK)return true;
  const p=c.params,o=r?.observation;
  if(p.phase==='result')return exact(r,['ok','code','observation'])&&r.ok===true&&r.code===VIDEO_PROBE_OK&&
    exact(o,['inspection_id','document_id','question_id','answer_id','observed_at_ms','read_only',
      'video_submission_allowed','bytes','chunks','declared_size','width','height','duration','mime','byob','complete',
      ...(Object.hasOwn(o??{},'loading_stages')?['loading_stages','reveal_count']:[])])&&validLoading(o)&&
    ['inspection_id','question_id','answer_id'].every(k=>o[k]===p[k])&&match(DOC,o.document_id)&&
    (p.document_id===null||o.document_id===p.document_id)&&Number.isSafeInteger(now)&&
    Number.isSafeInteger(o.observed_at_ms)&&0<=o.observed_at_ms&&o.observed_at_ms<=now&&now-o.observed_at_ms<=5000&&now<c.deadline_ms&&
    o.read_only===true&&o.video_submission_allowed===false&&o.byob===true&&o.complete===true&&o.mime==='video/mp4'&&
    ['bytes','chunks','width','height'].every(k=>Number.isSafeInteger(o[k])&&o[k]>0)&&
    o.chunks<=o.bytes&&o.bytes/o.chunks<=16384&&(o.declared_size===null||o.declared_size===o.bytes)&&
    Number.isFinite(o.duration)&&o.duration>0;
  if(!exact(r,['ok','code','observation'])||r.ok!==true||r.code!==VIDEO_PROBE_OK||
    !exact(o,['inspection_id','browser_instance','boot_id','extension_id','source_sha256','source_version','tab_id',
      'url','phase','document_id','observed_at_ms','login_ui_verified','native_file_count','empty_draft','attachment_count',
      'message_count','generation','read_only','parameters_applied','cost_bound_verified','video_submission_allowed','video_completion_verified']))return false;
  if(!['inspection_id','browser_instance','boot_id','extension_id','source_sha256','source_version','tab_id','url','phase'].every(k=>o[k]===p[k])||
    !match(DOC,o.document_id)||(p.document_id!==null&&o.document_id!==p.document_id)||
    !Number.isSafeInteger(now)||!Number.isSafeInteger(o.observed_at_ms)||o.observed_at_ms<0||now<o.observed_at_ms||
    now-o.observed_at_ms>5000||now>=c.deadline_ms||o.login_ui_verified!==true||o.native_file_count!==0||
    o.empty_draft!==true||o.attachment_count!==0||o.message_count!==0||o.read_only!==true||
    ['parameters_applied','cost_bound_verified','video_submission_allowed','video_completion_verified'].some(k=>o[k]!==false))return false;
  const g=o.generation;
  return p.phase==='blank'?g===null:exact(g,['task','resolution','aspect_ratio'])&&
    ['Auto','Use references','First and last frame (2 images)','Extend scene'].includes(g.task)&&
    ['360p','720p','1080p','4K'].includes(g.resolution)&&['16:9','9:16'].includes(g.aspect_ratio);
}

// Account-menu structure observed in original Chrome on 2026-09-14. This proves
// visible signed-in UI, not account ownership, billing eligibility, or a cookie.
export function poeVideoProbeIdentityDom(){
  const fail=()=>({ok:false,code:'POE_VIDEO_LOGIN_OR_NATIVE_FILES_UNVERIFIED'});
  try{
    if(location.href!=='https://poe.com/Gemini-Omni-1.1-Flash'||document.visibilityState!=='visible')return fail();
    const visible=node=>{
      for(let n=node;n;n=n.parentElement){const s=getComputedStyle(n);
        if(n.hidden||n.getAttribute('aria-hidden')==='true'||s.display==='none'||['hidden','collapse'].includes(s.visibility)||s.opacity==='0')return false;}
      return true;
    };
    const settings=Array.from(document.querySelectorAll('ul[data-pdl-sidebar-menu] a[href="/settings"][aria-label="Settings"]')).filter(visible);
    if(settings.length!==1)return fail();
    const group=settings[0].closest('ul[data-pdl-sidebar-menu]');
    const buttons=Array.from(group.querySelectorAll('li[data-pdl-sidebar-menu-item] button[data-pdl-sidebar-menu-button]')).filter(visible);
    if(buttons.length!==1)return fail();
    const b=buttons[0],label=b.getAttribute('aria-label'),images=b.querySelectorAll('[data-pdl-avatar] img'),spans=b.querySelectorAll('span');
    if(!label||!label.trim()||label.length>160||b.disabled||b.getAttribute('data-state')!=='closed'||
      images.length!==1||images[0].getAttribute('alt')!==label||spans.length!==1||spans[0].textContent!==label)return fail();
    const inputs=document.querySelectorAll('input[type="file"]');
    const getter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'files')?.get;
    if(inputs.length!==1||typeof getter!=='function'||typeof FileList!=='function')return fail();
    const files=getter.call(inputs[0]);
    if(!(files instanceof FileList)||files.length!==0||FileList.prototype.item.call(files,0)!==null)return fail();
    return {ok:true,code:'POE_VIDEO_LOGIN_NATIVE_FILES_READ',login_ui_verified:true,native_file_count:0};
  }catch{return fail();}
}

export async function inspectVideoPage({chromeAPI,identity,command,clock=()=>Date.now(),monotonic=()=>performance.now(),
  pause=ms=>new Promise(resolve=>setTimeout(resolve,ms))}){
  try{
    ensure(validVideoProbeCommand(command,command?.boot_id,clock()),'DEV_INVALID_COMMAND');
    const c=structuredClone(command),p=c.params;
    let wall=clock(),mono=monotonic();const endMono=mono+c.deadline_ms-wall;
    const check=()=>{
      const now=clock(),elapsed=monotonic(),who=identity();
      ensure(Number.isSafeInteger(now)&&now>=wall&&Number.isFinite(elapsed)&&elapsed>=mono,'POE_VIDEO_PAGE_PROBE_CLOCK_INVALID');
      ensure(now<c.deadline_ms&&elapsed<endMono,'DEV_COMMAND_EXPIRED');wall=now;mono=elapsed;
      ensure(who?.instance_id===p.browser_instance&&who.boot_id===p.boot_id&&who.extension_id===p.extension_id&&
        chromeAPI.runtime.id===p.extension_id&&chromeAPI.runtime.getManifest().version===p.source_version,'POE_VIDEO_PAGE_PROBE_CLIENT_CHANGED');
    };
    ensure(Number.isSafeInteger(wall)&&wall>=0&&Number.isFinite(mono)&&mono>=0,'POE_VIDEO_PAGE_PROBE_CLOCK_INVALID');
    const checkTab=async()=>{
      check();ensure(await chromeAPI.permissions.contains({origins:['https://poe.com/*']}),'DEV_POE_PERMISSION_REQUIRED');check();
      const tab=await chromeAPI.tabs.get(p.tab_id);check();
      ensure(tab?.id===p.tab_id&&tab.url===p.url&&tab.status==='complete'&&!tab.incognito&&!tab.pendingUrl,'DEV_POE_TAB_CHANGED');
    };
    let documentId=p.document_id;
    const inject=async(func,args)=>{
      await checkTab();
      // Discovery is read-only in main frame. Every subsequent read binds the
      // browser-returned documentId; navigation never falls back to frame 0.
      const target=documentId===null?{tabId:p.tab_id,frameIds:[0]}:{tabId:p.tab_id,documentIds:[documentId]};
      const values=await chromeAPI.scripting.executeScript({target,world:'ISOLATED',func,args});check();
      ensure(Array.isArray(values)&&values.length===1&&values[0]?.frameId===0&&match(DOC,values[0].documentId)&&
        (documentId===null||values[0].documentId===documentId),'POE_VIDEO_PAGE_PROBE_DOCUMENT_CHANGED');
      documentId=values[0].documentId;await checkTab();return values[0].result;
    };
    const login=async()=>{
      const value=await inject(poeVideoProbeIdentityDom,[]);
      ensure(exact(value,['ok','code','login_ui_verified','native_file_count'])&&value.ok===true&&
        value.code==='POE_VIDEO_LOGIN_NATIVE_FILES_READ'&&value.login_ui_verified===true&&value.native_file_count===0,
        'POE_VIDEO_LOGIN_OR_NATIVE_FILES_UNVERIFIED');
    };
    if(p.phase==='result'){
      // Discover and bind the browser's original document before installing
      // the production bundle. Never fetch from the worker or accept a URL.
      await inject(()=>({url:location.href}),[]);
      await checkTab();
      const loaded=await chromeAPI.scripting.executeScript({target:{tabId:p.tab_id,documentIds:[documentId]},
        world:'ISOLATED',files:['daily-page-bundle.js']});
      check();ensure(loaded?.length===1&&loaded[0].frameId===0&&loaded[0].documentId===documentId,
        'POE_VIDEO_PAGE_PROBE_DOCUMENT_CHANGED');
      const binding=Object.fromEntries(['url','question_id','answer_id','question'].map(k=>[k,p[k]]));
      let value;const stages=[];
      do {
        value=await inject(async(b,deadline)=>{
          const api=globalThis.__feishuPoeDailyPageV1;
          return api?api.call('inspect_existing_video',{binding:b,deadline_ms:deadline}):
            {ok:false,code:'DAILY_VIDEO_INSPECTION_UNAVAILABLE'};
        },[binding,c.deadline_ms]);
        ensure(value?.ok===true,value?.code??'DAILY_VIDEO_INSPECTION_FAILED');
        if(value.code!=='DAILY_VIDEO_EXISTING_RESULT_PENDING')break;
        ensure(exact(value,['ok','code','loading_stage','reveal_count'])&&loadingStages.includes(value.loading_stage)
          &&[0,1].includes(value.reveal_count),'POE_VIDEO_PAGE_PROBE_RESULT_INVALID');
        if(!stages.includes(value.loading_stage))stages.push(value.loading_stage);
        await pause(100);check();
      } while(true);
      const {ok,code,...details}=value;
      ensure(code==='DAILY_VIDEO_EXISTING_RESULT_READ','POE_VIDEO_PAGE_PROBE_RESULT_INVALID');
      const result={ok:true,code:VIDEO_PROBE_OK,observation:{inspection_id:p.inspection_id,document_id:documentId,
        question_id:p.question_id,answer_id:p.answer_id,observed_at_ms:clock(),read_only:true,
        video_submission_allowed:false,...details,loading_stages:[...stages,'ready'],reveal_count:value.reveal_count??0}};
      ensure(validVideoProbeResult(result,c,clock()),'POE_VIDEO_PAGE_PROBE_RESULT_INVALID');return result;
    }
    await login();
    const action=p.phase==='blank'?'guard':'parameters-read';
    const value=await inject(poeVideoDom,[action,{}]);validateVideoDomObservation(value,action);
    const observed=clock();await login();check();
    const observation=Object.fromEntries(['inspection_id','browser_instance','boot_id','extension_id','source_sha256',
      'source_version','tab_id','url','phase'].map(k=>[k,p[k]]));
    Object.assign(observation,{document_id:documentId,observed_at_ms:observed,login_ui_verified:true,native_file_count:0,
      empty_draft:true,attachment_count:0,message_count:0,generation:p.phase==='parameters'?value.generation:null,
      read_only:true,parameters_applied:false,cost_bound_verified:false,video_submission_allowed:false,video_completion_verified:false});
    const result={ok:true,code:VIDEO_PROBE_OK,observation};
    ensure(validVideoProbeResult(result,c,clock()),'POE_VIDEO_PAGE_PROBE_RESULT_INVALID');return result;
  }catch(error){return {ok:false,code:safe(error?.code)};}
}
