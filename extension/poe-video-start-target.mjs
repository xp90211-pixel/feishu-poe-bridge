// Data-only fixed video command. This does not provide a page or billing adapter.
export const VIDEO_ACTION='connect-owner-video';
export const VIDEO_ENTRY='https://poe.com/Gemini-Omni-1.1-Flash';
export const VIDEO_STARTED='POE_VIDEO_START_ACCEPTED';
const UUID=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const HEX32=/^[0-9a-f]{32}$/,HEX64=/^[0-9a-f]{64}$/;
const CODE=/^[A-Z][A-Z0-9_]{0,63}$/;
const match=(pattern,value)=>typeof value==='string'&&!/[\r\n]/.test(value)&&pattern.test(value);
const exact=(value,fields)=>value!==null&&typeof value==='object'&&!Array.isArray(value)&&
  Object.keys(value).length===fields.length&&fields.every(field=>Object.hasOwn(value,field));
const targetFields=['task_id','request_sha256','grant_id','case_id','run_id','command_id',
  'browser_instance','extension_id','source_sha256','tab_id','document_id'];

export function validVideoIdentityTarget(t){
  if(!exact(t,targetFields))return false;
  if(!['task_id','grant_id','case_id','run_id'].every(k=>match(HEX32,t[k]))||
     !['request_sha256','source_sha256'].every(k=>match(HEX64,t[k]))||
     !['command_id','browser_instance'].every(k=>match(UUID,t[k]))||
     !match(/^[a-p]{32}$/,t.extension_id)||!match(/^[A-Za-z0-9-]{1,80}$/,t.document_id)||
     !Number.isSafeInteger(t.tab_id)||t.tab_id<=0)return false;
  return true;
}

export function validVideoStartTarget(params){
  if(!exact(params,['url','intake_id','plan_sha256','target'])||params.url!==VIDEO_ENTRY||
     !match(HEX32,params.intake_id)||!match(HEX64,params.plan_sha256)||!validVideoIdentityTarget(params.target))return false;
  try{return new TextEncoder().encode(JSON.stringify(params)).byteLength<=32768;}catch{return false;}
}

export function validVideoStartCommand(command,bootId,now){
  return exact(command,['id','action','boot_id','deadline_ms','params'])&&
    command.action===VIDEO_ACTION&&match(UUID,command.id)&&match(UUID,command.boot_id)&&
    command.boot_id===bootId&&Number.isFinite(now)&&Number.isSafeInteger(command.deadline_ms)&&
    now<command.deadline_ms&&command.deadline_ms<=now+120000&&validVideoStartTarget(command.params)&&
    command.id===command.params.target.command_id;
}

export async function startVideoCommand({chromeAPI,video,identity,command,clock=()=>Date.now()}){
  const fail=code=>({ok:false,code});
  if(!validVideoStartCommand(command,command?.boot_id,clock()))return fail('DEV_INVALID_COMMAND');
  // An absent implementation is a capability gap, never permission to fall
  // back to a text client, a popup, or an arbitrary script.
  if(typeof video?.startBoundVideo!=='function'||typeof identity!=='function')return fail('POE_VIDEO_AUTOSTART_UNAVAILABLE');
  const fixed=structuredClone(command),t=fixed.params.target;
  const current=()=>{
    const value=identity();
    return exact(value,['instance_id','boot_id','extension_id'])&&value.instance_id===t.browser_instance&&
      value.boot_id===fixed.boot_id&&value.extension_id===t.extension_id&&chromeAPI.runtime.id===t.extension_id;
  };
  try{
    if(!current())return fail('POE_VIDEO_START_CLIENT_CHANGED');
    if(!await chromeAPI.permissions.contains({origins:['https://poe.com/*']}))return fail('DEV_POE_PERMISSION_REQUIRED');
    if(!current())return fail('POE_VIDEO_START_CLIENT_CHANGED');
    if(clock()>=fixed.deadline_ms)return fail('DEV_COMMAND_EXPIRED');
    const tab=await chromeAPI.tabs.get(t.tab_id);
    if(!current())return fail('POE_VIDEO_START_CLIENT_CHANGED');
    if(!tab||tab.id!==t.tab_id||tab.url!==VIDEO_ENTRY||tab.pendingUrl||tab.incognito||tab.status!=='complete')
      return fail('DEV_POE_TAB_CHANGED');
    if(clock()>=fixed.deadline_ms)return fail('DEV_COMMAND_EXPIRED');
    // The dedicated client must inspect this exact document before Native hello.
    const result=await video.startBoundVideo(fixed);
    if(!current())return fail('POE_VIDEO_START_CLIENT_CHANGED');
    if(!exact(result,['ok','code'])||typeof result.ok!=='boolean'||!match(CODE,result.code)||
      result.ok&&result.code!==VIDEO_STARTED||!result.ok&&result.code===VIDEO_STARTED)
      return fail('POE_VIDEO_START_RESULT_INVALID');
    return result;
  }catch(error){return fail(match(CODE,error?.code)?error.code:'POE_VIDEO_START_FAILED');}
}
