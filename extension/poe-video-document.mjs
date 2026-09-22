// Fixed scripts in the originally bound document. No fallback target,
// permission request, Native connection or runtime registration. The separate
// page adapter gates its one send click on the Host intent result.
import {poeVideoDom} from './poe-video-dom.mjs';
import {poeVideoPostedDom} from './poe-video-posted-dom.mjs';
import {VIDEO_ENTRY,validVideoIdentityTarget} from './poe-video-start-target.mjs';
import {exact,ensure,videoError,validGeneration,validVideoQuestion,equalVideoData,safeVideoCode} from './poe-video-wire.mjs';

const COMMON=['ok','code','url','model','blocked','empty_draft','attachment_count','message_count',
  'native_file_count_verified','file_selection_enabled','video_submission_allowed','video_completion_verified'];
const DOM_ERRORS=new Set(['POE_VIDEO_URL_REJECTED','POE_VIDEO_DOM_ACTION_REJECTED','POE_VIDEO_PAGE_NOT_VISIBLE',
  'POE_VIDEO_MODEL_UNVERIFIED','POE_VIDEO_PAGE_BLOCKED','POE_VIDEO_BLANK_PAGE_REQUIRED',
  'POE_VIDEO_COMPOSER_UNVERIFIED','POE_VIDEO_DRAFT_NOT_EMPTY','POE_VIDEO_DRAFT_UNSETTLED',
  'POE_VIDEO_ATTACHMENT_STATE_UNVERIFIED','POE_VIDEO_FILE_INPUT_UNVERIFIED','POE_VIDEO_NATIVE_FILES_UNVERIFIED',
  'POE_VIDEO_SEND_CONTROL_UNVERIFIED','POE_VIDEO_PARAMETERS_UNVERIFIED','POE_VIDEO_PARAMETERS_PANEL_UNVERIFIED',
  'POE_VIDEO_DOM_INSPECTION_FAILED','POE_VIDEO_PARAMETER_CLOCK_INVALID','POE_VIDEO_PARAMETER_ACTION_EXPIRED',
  'POE_VIDEO_PARAMETER_MODE_UNSUPPORTED','POE_VIDEO_PARAMETER_SETTER_UNAVAILABLE','POE_VIDEO_DRAFT_CLOCK_INVALID',
  'POE_VIDEO_DRAFT_ACTION_EXPIRED','POE_VIDEO_DRAFT_SETTER_UNAVAILABLE','POE_VIDEO_DRAFT_MISMATCH',
  'POE_VIDEO_POSTED_ACTION_REJECTED','POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED','POE_VIDEO_SEND_FAILURE_VISIBLE',
  'POE_VIDEO_QUESTION_CHANGED','POE_VIDEO_MEDIA_LAYOUT_UNVERIFIED','POE_VIDEO_SUBMIT_CLOCK_INVALID',
  'POE_VIDEO_SUBMIT_ACTION_EXPIRED','POE_VIDEO_SUBMIT_METHOD_UNAVAILABLE']);
const PARAMETER_ACTIONS=new Set(['parameters-open','parameters-resolution','parameters-close']);
const MUTATIONS=new Set([...PARAMETER_ACTIONS,'draft-write','submit-once']);
const POSTED_ACTIONS=new Set(['posted-read','progress-read']);
const chatUrl=value=>typeof value==='string'&&!/[\r\n]/.test(value)&&/^https:\/\/poe\.com\/chat\/[A-Za-z0-9]{8,64}$/.test(value);
export {validateObservation as validateVideoDomObservation};
const messageId=value=>typeof value==='string'&&!/[\r\n]/.test(value)&&/^message-[1-9][0-9]{0,23}$/.test(value);

function validatePostedObservation(value,action,question,binding){
  if(exact(value,['ok','code'])&&value.ok===false&&DOM_ERRORS.has(value.code))throw videoError(value.code);
  const common=['ok','url','blocked','file_selection_enabled','video_submission_allowed',
    'video_completion_verified','completion_marker_visible','code','pending'];
  ensure(value?.ok===true&&typeof value.pending==='boolean'&&value.blocked===false&&
    value.file_selection_enabled===false&&value.video_submission_allowed===false&&
    value.video_completion_verified===false&&value.completion_marker_visible===false,'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  if(value.pending){
    ensure(action==='posted-read'&&exact(value,common)&&value.code==='POE_VIDEO_POSTED_PENDING'&&
      (value.url===VIDEO_ENTRY||chatUrl(value.url)),'POE_VIDEO_DOCUMENT_RESULT_INVALID');return;
  }
  ensure(exact(value,[...common,'question','poe_user_message_id','location_source','video_count'])&&
    value.code===(action==='posted-read'?'POE_VIDEO_POSTED_READ':'POE_VIDEO_PROGRESS_READ')&&
    chatUrl(value.url)&&messageId(value.poe_user_message_id)&&value.question===question&&
    value.location_source==='browser_location'&&Number.isInteger(value.video_count)&&value.video_count>=0&&value.video_count<=1,
    'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  if(binding)ensure(value.url===binding.location_url&&value.poe_user_message_id===binding.poe_user_message_id,
    'POE_VIDEO_QUESTION_CHANGED');
}

function validateObservation(value,action,question){
  if(exact(value,['ok','code'])&&value.ok===false&&DOM_ERRORS.has(value.code))throw videoError(value.code);
  if(action==='draft-write'||action==='submit-once'){
    ensure(exact(value,['ok','code','mutation_attempted','file_selection_enabled','video_submission_allowed','video_completion_verified'])&&
      value.ok===true&&value.code===(action==='draft-write'?'POE_VIDEO_DRAFT_WRITE_ATTEMPTED':'POE_VIDEO_SUBMIT_CLICK_ATTEMPTED')&&value.mutation_attempted===true&&
      value.file_selection_enabled===false&&value.video_submission_allowed===false&&value.video_completion_verified===false,
      'POE_VIDEO_DOCUMENT_RESULT_INVALID');return;
  }
  if(PARAMETER_ACTIONS.has(action)){
    ensure(exact(value,['ok','code','action','mutation_attempted','parameters_applied','cost_bound_verified',
      'file_selection_enabled','video_submission_allowed'])&&value.ok===true&&value.code==='POE_VIDEO_PARAMETER_ACTION_ATTEMPTED'&&
      value.action===action&&typeof value.mutation_attempted==='boolean'&&(action==='parameters-resolution'||value.mutation_attempted)&&
      value.parameters_applied===false&&value.cost_bound_verified===false&&value.file_selection_enabled===false&&
      value.video_submission_allowed===false,'POE_VIDEO_DOCUMENT_RESULT_INVALID');return;
  }
  const parameters=action==='parameters-read',draft=action==='draft-read';
  ensure(exact(value,parameters?[...COMMON,'generation','matches_supported_generation','parameters_applied','cost_bound_verified']:
    draft?[...COMMON,'question','send_enabled']:COMMON)&&
    value.ok===true&&value.code===(parameters?'POE_VIDEO_PARAMETERS_READ':draft?'POE_VIDEO_DRAFT_READ':'POE_VIDEO_BLANK_PAGE_INSPECTED')&&
    value.url===VIDEO_ENTRY&&value.model==='Gemini-Omni-1.1-Flash'&&value.blocked===false&&
    value.empty_draft===!draft&&(!draft||value.question===question&&value.send_enabled===true)&&value.attachment_count===0&&value.message_count===0&&
    value.native_file_count_verified===true&&value.file_selection_enabled===false&&
    value.video_submission_allowed===false&&value.video_completion_verified===false,'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  if(parameters){
    const g=value.generation;
    ensure(exact(g,['task','resolution','aspect_ratio'])&&
      ['Auto','Use references','First and last frame (2 images)','Extend scene'].includes(g.task)&&
      ['360p','720p','1080p','4K'].includes(g.resolution)&&['16:9','9:16'].includes(g.aspect_ratio)&&
      value.matches_supported_generation===(g.task==='Auto'&&g.resolution==='360p'&&g.aspect_ratio==='16:9')&&
      value.parameters_applied===false&&value.cost_bound_verified===false,'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  }
}

function createDocumentAccess({chromeAPI,clock=()=>Date.now(),monotonic=()=>performance.now()}){
  ensure(typeof chromeAPI?.permissions?.contains==='function'&&typeof chromeAPI?.tabs?.get==='function'&&
    typeof chromeAPI?.scripting?.executeScript==='function'&&typeof clock==='function'&&typeof monotonic==='function',
    'POE_VIDEO_DOCUMENT_CONFIGURATION_INVALID');
  async function inspect(context,signal,action,question,binding=null){
    ensure(exact(context,['target','deadline_ms'])&&validVideoIdentityTarget(context.target)&&
      Number.isSafeInteger(context.deadline_ms)&&signal instanceof AbortSignal&&
      (!['draft-write','draft-read','submit-once',...POSTED_ACTIONS].includes(action)||validVideoQuestion(question)),
      'POE_VIDEO_DOCUMENT_CONTEXT_INVALID');
    const fixed=structuredClone(context),t=fixed.target;
    let wall=clock(),mono=monotonic();
    ensure(Number.isSafeInteger(wall)&&wall>=0&&Number.isFinite(mono)&&mono>=0,'POE_VIDEO_DOCUMENT_CLOCK_INVALID');
    ensure(fixed.deadline_ms>wall&&fixed.deadline_ms<=wall+900000,'POE_VIDEO_DOCUMENT_EXPIRED');
    const monoDeadline=mono+fixed.deadline_ms-wall;
    function check(){
      ensure(!signal.aborted,'POE_VIDEO_DOCUMENT_ABORTED');
      const now=clock(),elapsed=monotonic();
      ensure(Number.isSafeInteger(now)&&now>=wall&&Number.isFinite(elapsed)&&elapsed>=mono,'POE_VIDEO_DOCUMENT_CLOCK_INVALID');
      ensure(now<fixed.deadline_ms&&elapsed<monoDeadline,'POE_VIDEO_DOCUMENT_EXPIRED');
      ensure(chromeAPI.runtime?.id===t.extension_id,'POE_VIDEO_START_CLIENT_CHANGED');
      wall=now;mono=elapsed;
    }
    // Do not race IPC against an abort promise. Until the original call settles,
    // the parent workflow must retain its reservation, even after its timeout.
    async function ipc(operation){
      check();let result;
      try{result=await operation();}
      catch{check();throw videoError('POE_VIDEO_DOCUMENT_ACCESS_FAILED');}
      check();return result;
    }
    const posted=POSTED_ACTIONS.has(action);
    function checkTab(tab,observedUrl=null,afterClick=false){
      const urlAllowed=afterClick?tab?.url===VIDEO_ENTRY||chatUrl(tab?.url):observedUrl!==null?tab?.url===observedUrl:binding?tab?.url===binding.location_url:
        posted?tab?.url===VIDEO_ENTRY||chatUrl(tab?.url):tab?.url===VIDEO_ENTRY;
      ensure(tab?.id===t.tab_id&&urlAllowed&&tab.status==='complete'&&
        tab.incognito===false&&!tab.pendingUrl,'DEV_POE_TAB_CHANGED');
    }
    ensure(await ipc(()=>chromeAPI.permissions.contains({origins:['https://poe.com/*']}))===true,'DEV_POE_PERMISSION_REQUIRED');
    const tabBefore=await ipc(()=>chromeAPI.tabs.get(t.tab_id));checkTab(tabBefore);
    const urlBefore=tabBefore.url;
    const observed=wall,observedMono=mono;
    const results=await ipc(()=>chromeAPI.scripting.executeScript({target:{tabId:t.tab_id,documentIds:[t.document_id]},
      world:'ISOLATED',func:posted?poeVideoPostedDom:poeVideoDom,args:[action,{
        ...(MUTATIONS.has(action)?{deadline_ms:Math.min(fixed.deadline_ms,observed+5000)}:{}),
        ...(['draft-write','draft-read','submit-once',...POSTED_ACTIONS].includes(action)?{question}:{}),
        ...(binding?{location_url:binding.location_url,poe_user_message_id:binding.poe_user_message_id}:{})}]}));
    ensure(Array.isArray(results)&&results.length===1&&exact(results[0],['frameId','documentId','result'])&&
      results[0].frameId===0&&results[0].documentId===t.document_id,'POE_VIDEO_DOCUMENT_RESULT_INVALID');
    if(posted)validatePostedObservation(results[0].result,action,question,binding);
    else validateObservation(results[0].result,action,question);
    const value=structuredClone(results[0].result);
    if(posted&&urlBefore!==VIDEO_ENTRY)ensure(value.url===urlBefore,'DEV_POE_TAB_CHANGED');
    checkTab(await ipc(()=>chromeAPI.tabs.get(t.tab_id)),posted?value.url:null,action==='submit-once');
    check();ensure(wall-observed<=5000&&mono-observedMono<=5000,'POE_VIDEO_DOCUMENT_OBSERVATION_STALE');
    const bound={tab_id:t.tab_id,document_id:t.document_id,url:VIDEO_ENTRY,blocked:false,observed_at_ms:observed,
      empty_draft:true,attachment_count:0,message_count:0};
    if(posted){
      const identity={tab_id:t.tab_id,document_id:t.document_id,blocked:false,observed_at_ms:observed};
      if(value.pending)return {...identity,pending:true,url:value.url};
      return {...identity,location_url:value.url,location_source:'browser_location',
        poe_user_message_id:value.poe_user_message_id,question:value.question,
        ...(action==='progress-read'?{video_count:value.video_count,completion_marker_visible:false}:{})};
    }
    if(MUTATIONS.has(action))return {...value,observed_at_ms:observed};
    if(action==='draft-read')return {...bound,empty_draft:false,question:value.question,send_enabled:true};
    return action==='guard'?bound:{...bound,generation:value.generation,
      matches_supported_generation:value.matches_supported_generation,parameters_applied:false,cost_bound_verified:false};
  }
  return inspect;
}

export function createVideoDocumentReader(options){
  const inspect=createDocumentAccess(options);
  return Object.freeze({guard:(context,signal)=>inspect(context,signal,'guard'),
    readParameters:(context,signal)=>inspect(context,signal,'parameters-read')});
}

export function createVideoPostedReader(options){
  const inspect=createDocumentAccess(options);
  async function read(context,signal,action,binding=null){
    ensure(exact(context,['target','deadline_ms','question','generation'])&&validVideoIdentityTarget(context.target)&&
      Number.isSafeInteger(context.deadline_ms)&&validGeneration(context.generation)&&validVideoQuestion(context.question),
      'POE_VIDEO_POSTED_CONTEXT_INVALID');
    if(action==='progress-read'){
      ensure(exact(binding,['tab_id','document_id','blocked','observed_at_ms','location_url','location_source','poe_user_message_id','question'])&&
        binding.tab_id===context.target.tab_id&&binding.document_id===context.target.document_id&&binding.blocked===false&&
        Number.isSafeInteger(binding.observed_at_ms)&&binding.observed_at_ms>=0&&binding.question===context.question&&
        chatUrl(binding.location_url)&&messageId(binding.poe_user_message_id)&&binding.location_source==='browser_location',
        'POE_VIDEO_POSTED_BINDING_REQUIRED');
    }
    return inspect({target:structuredClone(context.target),deadline_ms:context.deadline_ms},signal,action,context.question,
      binding?structuredClone(binding):null);
  }
  return Object.freeze({readPosted:(context,signal)=>read(context,signal,'posted-read'),
    readProgress:(context,signal,binding)=>read(context,signal,'progress-read',binding)});
}

export function createVideoParameterPreparer({chromeAPI,clock=()=>Date.now(),monotonic=()=>performance.now()}){
  const inspect=createDocumentAccess({chromeAPI,clock,monotonic}),seen=new Set();
  let busy=false,state='IDLE',code='POE_VIDEO_PARAMETERS_NOT_STARTED',attempted=0,commandId=null;
  const status=()=>({busy,state,code,command_id:commandId,parameter_action_attempts:attempted,
    page_cleanup:'NOT_REQUESTED',automatic_retry:false,video_submission_allowed:false,cost_bound_verified:false});
  async function prepare(context,signal){
    ensure(!busy,'POE_VIDEO_PARAMETER_PREPARER_BUSY');
    ensure(exact(context,['target','deadline_ms','question','generation'])&&validVideoIdentityTarget(context.target)&&
      Number.isSafeInteger(context.deadline_ms)&&validGeneration(context.generation)&&
      validVideoQuestion(context.question)&&
      signal instanceof AbortSignal,'POE_VIDEO_PARAMETER_CONTEXT_INVALID');
    ensure(!seen.has(context.target.command_id),'POE_VIDEO_PARAMETER_COMMAND_CONSUMED');
    ensure(seen.size<256,'POE_VIDEO_PARAMETER_HISTORY_FULL');
    const fixed=structuredClone(context);seen.add(fixed.target.command_id);
    busy=true;state='PREPARING';code='POE_VIDEO_PARAMETERS_PREPARING';commandId=fixed.target.command_id;attempted=0;
    let wall=clock(),mono=monotonic();const startMono=mono,startWall=wall;
    const bound={target:fixed.target,deadline_ms:Math.min(fixed.deadline_ms,startWall+10000)};
    function check(){
      ensure(!signal.aborted,'POE_VIDEO_DOCUMENT_ABORTED');
      const now=clock(),elapsed=monotonic();
      ensure(Number.isSafeInteger(now)&&now>=wall&&Number.isFinite(elapsed)&&elapsed>=mono,'POE_VIDEO_DOCUMENT_CLOCK_INVALID');
      ensure(now<bound.deadline_ms&&elapsed-startMono<bound.deadline_ms-startWall,'POE_VIDEO_DOCUMENT_EXPIRED');
      wall=now;mono=elapsed;
    }
    async function step(action){
      check();if(PARAMETER_ACTIONS.has(action))attempted++;
      const result=await inspect(bound,signal,action);check();return result;
    }
    try{
      await step('guard');await step('parameters-open');
      const initial=await step('parameters-read');
      ensure(initial.generation.task==='Auto'&&initial.generation.aspect_ratio==='16:9','POE_VIDEO_PARAMETER_MODE_UNSUPPORTED');
      if(!initial.matches_supported_generation)await step('parameters-resolution');
      const observedMono=mono,readback=await step('parameters-read');
      ensure(readback.matches_supported_generation,'POE_VIDEO_PARAMETER_READBACK_MISMATCH');
      await step('parameters-close');const final=await step('guard');
      ensure(wall-readback.observed_at_ms<=5000&&mono-observedMono<=5000,'POE_VIDEO_DOCUMENT_OBSERVATION_STALE');
      state='PREPARED';code='POE_VIDEO_PARAMETERS_PREPARED';
      return {...final,observed_at_ms:readback.observed_at_ms,generation:structuredClone(readback.generation)};
    }catch(error){state='FAILED';code=safeVideoCode(error?.code);throw videoError(code);}
    finally{busy=false;}
  }
  return Object.freeze({prepare,status,get busy(){return busy;}});
}

export function createVideoPagePreparer({chromeAPI,clock=()=>Date.now(),monotonic=()=>performance.now()}){
  const options={chromeAPI,clock,monotonic},reader=createVideoDocumentReader(options),parameters=createVideoParameterPreparer(options);
  const inspect=createDocumentAccess(options);let prepared=null,busy=false,state='IDLE',code='POE_VIDEO_PAGE_PREPARATION_NOT_STARTED';
  const valid=context=>exact(context,['target','deadline_ms','question','generation'])&&validVideoIdentityTarget(context.target)&&
    Number.isSafeInteger(context.deadline_ms)&&validGeneration(context.generation)&&validVideoQuestion(context.question);
  const status=()=>({busy,state,code,command_id:prepared?.context.target.command_id??null,
    draft_write_requested:prepared?.consumed??false,draft_cleanup:'NOT_REQUESTED',automatic_retry:false,
    video_submission_allowed:false,video_completion_verified:false,cost_bound_verified:false});
  async function prepare(context,signal){
    ensure(!busy,'POE_VIDEO_PAGE_PREPARER_BUSY');
    ensure(valid(context)&&signal instanceof AbortSignal,'POE_VIDEO_PAGE_PREPARATION_CONTEXT_INVALID');
    ensure(!prepared||prepared.consumed,'POE_VIDEO_PREVIOUS_PREPARATION_PENDING');
    const fixed=structuredClone(context),proofMono=monotonic();busy=true;prepared=null;state='PREPARING';
    try{
      const observation=await parameters.prepare(fixed,signal);
      prepared={context:fixed,observation:structuredClone(observation),proofMono,wall:clock(),mono:monotonic(),consumed:false};
      state='PREPARED';code='POE_VIDEO_PARAMETERS_PREPARED';return observation;
    }catch(error){state='FAILED';code=safeVideoCode(error?.code);throw videoError(code);}
    finally{busy=false;}
  }
  async function writeDraft(context,signal){
    ensure(!busy,'POE_VIDEO_PAGE_PREPARER_BUSY');
    ensure(prepared&&!prepared.consumed&&valid(context)&&equalVideoData(context,prepared.context)&&signal instanceof AbortSignal,
      'POE_VIDEO_DRAFT_PREPARATION_REQUIRED');
    const r=prepared;r.consumed=true;busy=true;state='WRITING_DRAFT';
    const bound={target:r.context.target,deadline_ms:r.context.deadline_ms};
    function check(){
      ensure(!signal.aborted,'POE_VIDEO_DOCUMENT_ABORTED');
      const now=clock(),mono=monotonic();
      ensure(Number.isSafeInteger(now)&&now>=r.wall&&Number.isFinite(mono)&&mono>=r.mono,'POE_VIDEO_DOCUMENT_CLOCK_INVALID');
      ensure(now<bound.deadline_ms,'POE_VIDEO_DOCUMENT_EXPIRED');
      ensure(now-r.observation.observed_at_ms<=5000&&mono-r.proofMono<=5000,'POE_VIDEO_DRAFT_PARAMETERS_STALE');
      r.wall=now;r.mono=mono;
    }
    async function step(action){check();const result=await inspect(bound,signal,action,r.context.question);check();return result;}
    try{
      await step('guard');await step('draft-write');const draft=await step('draft-read');
      state='DRAFT_READY';code='POE_VIDEO_DRAFT_READY';
      return {tab_id:draft.tab_id,document_id:draft.document_id,url:draft.url,blocked:false,
        // The Host requires this observation after its PREPARED barrier. The
        // older parameter proof keeps its separate five-second checks above.
        observed_at_ms:draft.observed_at_ms,question:draft.question,
        generation:structuredClone(r.observation.generation),attachment_count:0,message_count:0};
    }catch(error){state='FAILED';code=safeVideoCode(error?.code);throw videoError(code);}
    finally{busy=false;}
  }
  return Object.freeze({guard:reader.guard,prepare,writeDraft,status,get busy(){return busy;}});
}

// Only the trusted VideoPageWorkflow supplies the third submit argument, after
// VideoNativeClient validates the original Host intent/permit response. The
// permit stays in extension memory and is never sent into the page or status.
export function createVideoPageAdapter({chromeAPI,clock=()=>Date.now(),monotonic=()=>performance.now(),
  schedule=(fn,ms)=>setTimeout(fn,ms),cancel=id=>clearTimeout(id)}){
  ensure(typeof schedule==='function'&&typeof cancel==='function','POE_VIDEO_PAGE_ADAPTER_CONFIGURATION_INVALID');
  const options={chromeAPI,clock,monotonic},preparer=createVideoPagePreparer(options),reader=createVideoPostedReader(options);
  const inspect=createDocumentAccess(options),permits=new Set();let run=null,busy=false;
  const valid=context=>exact(context,['target','deadline_ms','question','generation'])&&validVideoIdentityTarget(context.target)&&
    Number.isSafeInteger(context.deadline_ms)&&validGeneration(context.generation)&&validVideoQuestion(context.question);
  const status=()=>({busy,state:run?.state??'IDLE',code:run?.code??'POE_VIDEO_PAGE_ADAPTER_NOT_STARTED',
    command_id:run?.context.target.command_id??null,submission_consumed:run?.consumed??false,
    submit_click_requested:run?.clickRequested??false,question_reads:run?.reads??0,progress_reads:run?.progressReads??0,
    automatic_retry:false,draft_cleanup:'NOT_REQUESTED',video_submission_allowed:false,video_completion_verified:false});
  function bound(context,signal,state){
    ensure(!busy,'POE_VIDEO_PAGE_ADAPTER_BUSY');
    ensure(run&&valid(context)&&equalVideoData(context,run.context)&&signal===run.signal&&run.state===state,
      'POE_VIDEO_PAGE_ADAPTER_PHASE_INVALID');return run;
  }
  function check(r,{fresh=false,deadline=r.context.deadline_ms,monoDeadline=Infinity}={}){
    ensure(!r.signal.aborted,'POE_VIDEO_DOCUMENT_ABORTED');
    const wall=clock(),mono=monotonic();
    ensure(Number.isSafeInteger(wall)&&wall>=r.wall&&Number.isFinite(mono)&&mono>=r.mono,'POE_VIDEO_DOCUMENT_CLOCK_INVALID');
    ensure(wall<deadline&&mono<Math.min(monoDeadline,r.monoDeadline),'POE_VIDEO_DOCUMENT_EXPIRED');
    if(fresh)ensure(wall-r.preparation.observed_at_ms<=5000&&mono-r.proofMono<=5000&&
      wall-r.draft.observed_at_ms<=5000,'POE_VIDEO_DRAFT_PARAMETERS_STALE');
    r.wall=wall;r.mono=mono;
  }
  async function operate(r,operation){
    busy=true;
    try{return await operation();}
    catch(error){r.code=safeVideoCode(error?.code);r.state=r.consumed?'NEEDS_REVIEW':'FAILED';throw videoError(r.code);}
    finally{busy=false;}
  }
  async function prepare(context,signal){
    ensure(!busy,'POE_VIDEO_PAGE_ADAPTER_BUSY');
    ensure(valid(context)&&signal instanceof AbortSignal,'POE_VIDEO_PAGE_ADAPTER_CONTEXT_INVALID');
    ensure(!run||run.signal.aborted,'POE_VIDEO_PREVIOUS_ADAPTER_PENDING');
    const r={context:structuredClone(context),signal,state:'PREPARING',code:'POE_VIDEO_PARAMETERS_PREPARING',
      wall:clock(),mono:monotonic(),proofMono:monotonic(),consumed:false,clickRequested:false,reads:0,progressReads:0,
      preparation:null,draft:null,posted:null};r.proofMono=r.mono;r.monoDeadline=r.mono+r.context.deadline_ms-r.wall;run=r;
    return operate(r,async()=>{check(r);r.preparation=structuredClone(await preparer.prepare(r.context,signal));check(r);
      r.state='PREPARED';r.code='POE_VIDEO_PARAMETERS_PREPARED';return structuredClone(r.preparation);});
  }
  async function writeDraft(context,signal){
    const r=bound(context,signal,'PREPARED');
    return operate(r,async()=>{check(r);r.state='WRITING_DRAFT';
      r.draft=structuredClone(await preparer.writeDraft(r.context,signal));check(r,{fresh:true});
      r.state='DRAFT_READY';r.code='POE_VIDEO_DRAFT_READY';return structuredClone(r.draft);});
  }
  async function pause(r,ms){
    let timer,onAbort;
    try{await new Promise((resolve,reject)=>{
      onAbort=()=>reject(videoError('POE_VIDEO_DOCUMENT_ABORTED'));
      r.signal.addEventListener('abort',onAbort,{once:true});
      if(r.signal.aborted){onAbort();return;}timer=schedule(resolve,ms);
    });}finally{if(timer!==undefined)cancel(timer);r.signal.removeEventListener('abort',onAbort);}
  }
  async function submit(context,signal,intent){
    const r=bound(context,signal,'DRAFT_READY');
    ensure(exact(intent,['permit','deadline_ms','automatic_retry'])&&typeof intent.permit==='string'&&
      /^[0-9a-f]{32}$/.test(intent.permit)&&!/[\r\n]/.test(intent.permit)&&intent.deadline_ms===r.context.deadline_ms&&
      intent.automatic_retry===false&&!permits.has(intent.permit)&&permits.size<256,'POE_VIDEO_PAGE_INTENT_REQUIRED');
    permits.add(intent.permit);r.consumed=true;r.state='SUBMITTING';
    return operate(r,async()=>{
      check(r,{fresh:true});
      const until=Math.min(r.context.deadline_ms,r.wall+9000),monoUntil=r.mono+until-r.wall;
      const draftBound={target:r.context.target,deadline_ms:Math.min(until,r.preparation.observed_at_ms+5000)};
      await inspect(draftBound,signal,'draft-read',r.context.question);check(r,{fresh:true,deadline:until,monoDeadline:monoUntil});
      r.clickRequested=true;
      await inspect(draftBound,signal,'submit-once',r.context.question);check(r,{deadline:until,monoDeadline:monoUntil});
      const readContext={...r.context,deadline_ms:until};let candidate=null;
      for(let count=0;count<20;count++){
        check(r,{deadline:until,monoDeadline:monoUntil});r.reads++;
        const value=await reader.readPosted(readContext,signal);check(r,{deadline:until,monoDeadline:monoUntil});
        if(candidate){
          ensure(value.pending!==true&&value.location_url===candidate.value.location_url&&
            value.poe_user_message_id===candidate.value.poe_user_message_id,'POE_VIDEO_QUESTION_CHANGED');
          ensure(value.observed_at_ms>=candidate.value.observed_at_ms+400&&r.mono>=candidate.mono+400,
            'POE_VIDEO_QUESTION_OBSERVATION_TOO_SOON');
          r.posted=structuredClone(value);r.lastProgressWall=r.wall;r.lastProgressMono=r.mono;
          r.state='SUBMITTED';r.code='POE_VIDEO_ORIGINAL_QUESTION_OBSERVED';return structuredClone(value);
        }
        if(value.pending!==true)candidate={value,mono:r.mono};
        if(count<19)await pause(r,400);
      }
      throw videoError('POE_VIDEO_ORIGINAL_QUESTION_UNCONFIRMED');
    });
  }
  async function observe(context,signal){
    const r=bound(context,signal,'SUBMITTED');
    return operate(r,async()=>{
      check(r);ensure(r.wall-r.lastProgressWall>=5000&&r.mono-r.lastProgressMono>=5000,'POE_VIDEO_OBSERVATION_TOO_SOON');
      ensure(r.progressReads<180,'POE_VIDEO_OBSERVATION_LIMIT');r.progressReads++;
      const value=await reader.readProgress(r.context,signal,r.posted);check(r);
      r.lastProgressWall=r.wall;r.lastProgressMono=r.mono;return value;
    });
  }
  return Object.freeze({guard:preparer.guard,prepare,writeDraft,submit,observe,status,get busy(){return busy;}});
}
