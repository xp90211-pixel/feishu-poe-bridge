// Typed v14 data only. No DOM selectors, site permissions, upload, or billing authority.
import {VIDEO_ENTRY,validVideoStartTarget} from './poe-video-start-target.mjs';
export const VIDEO_MODE='poe_owner_video',VIDEO_CAPABILITY='poe_video_link_v1';
export const VIDEO_VERSION=14,MAX_VIDEO_FRAMES=192,MAX_VIDEO_BYTES=32768;
export const videoError=code=>Object.assign(new Error(code),{code});
export const exact=(v,keys)=>v!==null&&typeof v==='object'&&!Array.isArray(v)&&
  Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k));
export const matches=(value,re)=>typeof value==='string'&&!/[\r\n]/.test(value)&&re.test(value);
export const HEX32=/^[0-9a-f]{32}$/,HEX64=/^[0-9a-f]{64}$/;
export const UUID=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const CODE=/^[A-Z][A-Z0-9_]{0,63}$/;
const MID=/^message-[1-9][0-9]{0,23}$/;
const CHAT=/^https:\/\/poe\.com\/chat\/[A-Za-z0-9]{8,64}$/;
const GENERATION={task:'Auto',resolution:'360p',aspect_ratio:'16:9'};
export const ensure=(value,code='POE_VIDEO_CLIENT_DATA_INVALID')=>{if(!value)throw videoError(code);};
export const safeVideoCode=code=>matches(code,CODE)?code:'POE_VIDEO_CLIENT_FAILED';
export function encodeVideoFrame(value){
  let raw;try{raw=JSON.stringify(value);}catch{throw videoError('POE_VIDEO_NATIVE_JSON_INVALID');}
  ensure(typeof raw==='string'&&new TextEncoder().encode(raw).byteLength<=MAX_VIDEO_BYTES,'POE_VIDEO_NATIVE_FRAME_TOO_LARGE');
  return raw;
}
const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const sorted=value=>Array.isArray(value)?value.map(sorted):value&&typeof value==='object'?
  Object.fromEntries(Object.keys(value).sort().map(key=>[key,sorted(value[key])])):value;
export const equalVideoData=(a,b)=>same(sorted(a),sorted(b));
export const validGeneration=value=>exact(value,Object.keys(GENERATION))&&Object.keys(GENERATION).every(k=>value[k]===GENERATION[k]);
export const validVideoQuestion=value=>typeof value==='string'&&value.trim().length>0&&Array.from(value).length<=2000&&
  !/[\x00-\x08\x0b-\x1f\x7f]/.test(value)&&
  !Array.from(value).some(ch=>ch.length===1&&ch.charCodeAt(0)>=0xd800&&ch.charCodeAt(0)<=0xdfff);

async function digest(raw){
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(raw)))]
    .map(byte=>byte.toString(16).padStart(2,'0')).join('');
}
export async function videoCompletionOutboxId(taskId){
  ensure(matches(taskId,HEX32),'POE_VIDEO_REFERENCE_INVALID');
  return (await digest('poe-video-completed-v1:'+taskId)).slice(0,40);
}

export async function validateVideoHello(result,params,now){
  ensure(validVideoStartTarget(params));const t=params.target;
  ensure(exact(result,['state','request','request_json','generation','target_url','tab_id','document_id','deadline_ms','video_submission_allowed'])&&
    result.state==='CLAIMED'&&result.target_url===VIDEO_ENTRY&&result.tab_id===t.tab_id&&result.document_id===t.document_id&&
    validGeneration(result.generation)&&result.video_submission_allowed===false&&Number.isSafeInteger(result.deadline_ms)&&
    now<result.deadline_ms&&result.deadline_ms<=now+900000,'POE_VIDEO_NATIVE_HELLO_INVALID');
  const raw=result.request_json;
  ensure(typeof raw==='string'&&new TextEncoder().encode(raw).byteLength<=16384,'POE_VIDEO_REQUEST_INVALID');
  ensure(await digest(raw)===t.request_sha256,'POE_VIDEO_REQUEST_HASH_CHANGED');
  let bound;try{bound=JSON.parse(raw);}catch{throw videoError('POE_VIDEO_REQUEST_INVALID');}
  ensure(exact(bound,['format','payload'])&&bound.format==='poe_video_request_v1','POE_VIDEO_REQUEST_INVALID');
  const p=bound.payload;
  ensure(exact(p,['reference','bot_id','entry_url','capability','input_kind','question','output_kind','output_count',
    'delivery_kind','declared_budget_points']),'POE_VIDEO_REQUEST_INVALID');
  for(const [key,value] of Object.entries({bot_id:'Gemini-Omni-1.1-Flash',entry_url:VIDEO_ENTRY,capability:VIDEO_CAPABILITY,
    input_kind:'text',output_kind:'video',delivery_kind:'original_poe_page_link'}))ensure(p[key]===value,'POE_VIDEO_REQUEST_INVALID');
  ensure(p.output_count===1&&validVideoQuestion(p.question),'POE_VIDEO_REQUEST_INVALID');
  ensure(p.declared_budget_points===null||Number.isFinite(p.declared_budget_points)&&p.declared_budget_points>=0&&
    p.declared_budget_points<=Number.MAX_SAFE_INTEGER,'POE_VIDEO_REQUEST_INVALID');
  const ref=p.reference;
  ensure(exact(ref,['app_id','tenant_key','user_id','reply_chat_id','source_message_id','scope','task_id','session_id','snapshot_sha256'])&&
    ['app_id','tenant_key','user_id','reply_chat_id','source_message_id'].every(k=>matches(ref[k],/^[A-Za-z0-9_-]{1,128}$/))&&
    matches(ref.task_id,HEX32)&&matches(ref.session_id,HEX32)&&matches(ref.scope,HEX64)&&matches(ref.snapshot_sha256,HEX64)&&
    ref.task_id===t.task_id,'POE_VIDEO_REFERENCE_INVALID');
  // Scope.key uses Python's spaced JSON separators. Identifiers are ASCII.
  const scope={app_id:ref.app_id,chat_id:ref.reply_chat_id,tenant_key:ref.tenant_key,user_id:ref.user_id};
  const scopeJson='{'+Object.keys(scope).sort().map(k=>JSON.stringify(k)+': '+JSON.stringify(scope[k])).join(', ')+'}';
  ensure(await digest(scopeJson)===ref.scope,'POE_VIDEO_REFERENCE_INVALID');
  ensure(exact(result.request,['format','payload','request_sha256'])&&result.request.request_sha256===t.request_sha256&&
    equalVideoData({format:result.request.format,payload:result.request.payload},bound),'POE_VIDEO_REQUEST_CHANGED');
  return structuredClone(result);
}

export function videoEnvelope(reply,pending,nativeSession){
  encodeVideoFrame(reply);
  const completed=pending.action==='observe'&&reply?.ok===true&&reply.result?.state==='COMPLETED';
  if(exact(reply,['v','mode','ok','code','video_submission_allowed','file_selection_enabled','automatic_retry'])&&
    reply.v===VIDEO_VERSION&&reply.mode===VIDEO_MODE&&reply.ok===false&&reply.video_submission_allowed===false&&
    reply.file_selection_enabled===false&&reply.automatic_retry===false&&matches(reply.code,CODE))
    throw videoError(reply.code);
  ensure(exact(reply,['v','mode','capability','ok','nonce','seq','native_session','video_submission_allowed',
    'file_selection_enabled','automatic_retry','video_completion_verified','result'])&&reply.v===VIDEO_VERSION&&
    reply.mode===VIDEO_MODE&&reply.capability===VIDEO_CAPABILITY&&typeof reply.ok==='boolean'&&
    reply.nonce===pending.nonce&&reply.seq===pending.seq&&
    (nativeSession===null?matches(reply.native_session,HEX32):reply.native_session===nativeSession)&&
    reply.file_selection_enabled===false&&reply.automatic_retry===false&&reply.video_completion_verified===completed&&
    reply.video_submission_allowed===(pending.action==='submit_intent'&&reply.ok),'POE_VIDEO_NATIVE_RESPONSE_INVALID');
  return reply;
}

export function validateVideoObservation(action,value,hello,params,now,posted=null){
  const fields={prepare:['url','generation','empty_draft','attachment_count','message_count'],
    submit_intent:['url','generation','question','attachment_count','message_count'],
    submitted:['location_url','location_source','poe_user_message_id','question'],
    observe:['location_url','location_source','poe_user_message_id','question','video_count','completion_marker_visible']};
  ensure(Object.hasOwn(fields,action)&&exact(value,['tab_id','document_id','blocked','observed_at_ms',...fields[action]]),
    'POE_VIDEO_NATIVE_OBSERVATION_INVALID');
  const t=params.target;
  ensure(value.tab_id===t.tab_id&&value.document_id===t.document_id&&typeof value.blocked==='boolean'&&
    Number.isSafeInteger(value.observed_at_ms)&&value.observed_at_ms>=0&&value.observed_at_ms<=now&&
    now-value.observed_at_ms<=5000,'POE_VIDEO_NATIVE_OBSERVATION_INVALID');
  if(action==='prepare'||action==='submit_intent'){
    ensure(value.url===VIDEO_ENTRY&&validGeneration(value.generation)&&value.attachment_count===0&&value.message_count===0,
      'POE_VIDEO_BLANK_PAGE_REQUIRED');
    if(action==='prepare')ensure(value.empty_draft===true,'POE_VIDEO_DRAFT_NOT_EMPTY');
  }else{
    ensure(value.location_source==='browser_location'&&matches(value.location_url,CHAT)&&matches(value.poe_user_message_id,MID),
      'POE_VIDEO_LOCATION_SOURCE_REJECTED');
    if(posted)ensure(value.location_url===posted.location_url&&value.poe_user_message_id===posted.poe_user_message_id,
      'POE_VIDEO_QUESTION_CHANGED');
  }
  if(action!=='prepare')ensure(value.question===hello.request.payload.question,'POE_VIDEO_QUESTION_CHANGED');
  if(action==='observe')ensure(Number.isInteger(value.video_count)&&value.video_count>=0&&value.video_count<=1&&
    typeof value.completion_marker_visible==='boolean','POE_VIDEO_COMPLETION_OBSERVATION_INVALID');
  return structuredClone(value);
}

export function validateVideoResult(action,reply,deadline){
  const value=reply.result;
  if(reply.ok===false){
    ensure(exact(value,['state','code','automatic_retry','video_completion_verified','server_cancellation_verified','usage_restored'])&&
      ['NEEDS_REVIEW','CANCELLED'].includes(value.state)&&matches(value.code,CODE)&&value.automatic_retry===false&&
      value.video_completion_verified===false&&value.server_cancellation_verified===false&&value.usage_restored===false,
      'POE_VIDEO_NATIVE_RESULT_INVALID');
    return structuredClone(value);
  }
  if(action==='prepare')ensure(exact(value,['prepared','video_submission_allowed'])&&value.prepared===true&&value.video_submission_allowed===false);
  else if(action==='submit_intent')ensure(exact(value,['permit','deadline_ms','automatic_retry'])&&matches(value.permit,HEX32)&&
    value.deadline_ms===deadline&&value.automatic_retry===false);
  else if(action==='observe'&&value?.state==='COMPLETED')ensure(exact(value,['state','code','outbox_id','page_url',
    'video_completion_verified','already_committed','automatic_retry','usage_restored'])&&value.code==='POE_VIDEO_COMPLETED'&&
    matches(value.outbox_id,/^[0-9a-f]{40}$/)&&matches(value.page_url,CHAT)&&value.video_completion_verified===true&&
    reply.video_completion_verified===true&&value.already_committed===false&&value.automatic_retry===false&&value.usage_restored===false,
    'POE_VIDEO_NATIVE_RESULT_INVALID');
  else if(action==='submitted'||action==='observe')ensure(exact(value,['state','next_action','deadline_ms','video_completion_verified',
    action==='submitted'?'automatic_retry':'remaining_observations'])&&value.state==='SUBMITTED'&&value.next_action==='observe_only'&&
    value.deadline_ms===deadline&&value.video_completion_verified===false&&
    (action==='submitted'?value.automatic_retry===false:Number.isInteger(value.remaining_observations)&&value.remaining_observations>=0&&value.remaining_observations<180));
  else if(action==='stop')ensure(exact(value,['state','code','task_state','cleanup','active','video_submission_allowed','automatic_retry','video_completion_verified'])&&
    value.state==='CLOSED'&&value.code==='POE_VIDEO_NATIVE_STOPPED'&&['RUNNING','CANCELLED','NEEDS_REVIEW'].includes(value.task_state)&&
    ['CONFIRMED','REVIEW_WRITE_FAILED'].includes(value.cleanup)&&value.active===false&&value.video_submission_allowed===false&&
    (value.task_state!=='RUNNING'||value.cleanup==='REVIEW_WRITE_FAILED')&&value.automatic_retry===false&&value.video_completion_verified===false);
  else ensure(false,'POE_VIDEO_NATIVE_ACTION_INVALID');
  return structuredClone(value);
}
