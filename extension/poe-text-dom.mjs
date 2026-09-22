// Self-contained v4 DOM routine; selectors come from the verified Nano page.
// All persistent state belongs to this extension's ISOLATED world.
export async function poeTextDom(action,args,attachmentGuard=null) {
  const fail=code=>({ok:false,code});
  const ENTRY='https://poe.com/GPT-5.4-Nano',KEY='__feishuPoeOwnerTextV1';
  const CHAT=/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/;
  const HEX=/^[0-9a-f]{32}$/,HASH=/^[0-9a-f]{64}$/,MID=/^message-[1-9][0-9]{0,23}$/;
  const validText=(s,max)=>typeof s==='string'&&Array.from(s).length>0&&Array.from(s).length<=max&&!!s.trim()&&
    !/[\x00-\x08\x0b-\x1f]/.test(s)&&Array.from(s).every(c=>c.length!==1||c.charCodeAt(0)<0xd800||c.charCodeAt(0)>0xdfff);
  const sha=async text=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text))))
    .map(x=>x.toString(16).padStart(2,'0')).join('');
  const canonical=history=>JSON.stringify(history.map(turn=>Object.fromEntries(Object.entries(turn).sort(([a],[b])=>a.localeCompare(b)))));
  const questionDisplay=text=>text.replace(/[ \t\n\r\f\v\u00a0]+/g,' ').replace(/^ +| +$/g,'');
  try {
    if(location.href!==ENTRY&&!CHAT.test(location.href))return fail('POE_URL_REJECTED');
    if(!args||!HEX.test(args.task_id)||!validText(args.question,2000)||!Array.isArray(args.history)||args.history.length>=10||
      !['guard','inspect','fill','ready','submit','observe','cancel','parameters_open','parameters_set','parameters_read','prepare_close'].includes(action))return fail('POE_ACTION_REJECTED');
    const parameterKeys=['web_search','verbosity','reasoning_effort'];
    const hasParameters=Object.hasOwn(args,'parameters')||Object.hasOwn(args,'parameter_version');
    const validParameters=p=>p&&typeof p==='object'&&!Array.isArray(p)&&Object.keys(p).length===3&&parameterKeys.every(k=>Object.hasOwn(p,k))&&
      typeof p.web_search==='boolean'&&['low','medium','high'].includes(p.verbosity)&&['none','low','medium','high','xhigh'].includes(p.reasoning_effort);
    if(hasParameters&&(!validParameters(args.parameters)||!Number.isInteger(args.parameter_version)||args.parameter_version<1||args.parameter_version>2147483647)||
      action.startsWith('parameters_')&&!hasParameters)return fail('POE_PARAMETERS_JOB_INVALID');
    const prepareOnly=Object.hasOwn(args,'prepare_only');
    if(prepareOnly&&(args.prepare_only!==true||!hasParameters||['submit','observe'].includes(action))||
      action==='prepare_close'&&!prepareOnly)return fail('POE_PREPARATION_MODE_REQUIRED');
    const sameParameters=(a,b)=>validParameters(a)&&validParameters(b)&&parameterKeys.every(k=>a[k]===b[k]);
    const ids=new Set();
    for(const turn of args.history) {
      if(!turn||Object.keys(turn).length!==4||!['user_message_id','assistant_message_id','question_hash','answer_hash'].every(k=>Object.hasOwn(turn,k))||
        !HASH.test(turn.question_hash)||!HASH.test(turn.answer_hash))return fail('POE_HISTORY_INVALID');
      for(const key of ['user_message_id','assistant_message_id']) {
        if(!MID.test(turn[key])||ids.has(turn[key]))return fail('POE_HISTORY_INVALID');ids.add(turn[key]);
      }
    }
    if((args.history.length===0&&args.target_url!==ENTRY)||(args.history.length>0&&!CHAT.test(args.target_url)))return fail('POE_URL_REJECTED');
    const main=document.querySelector('main');
    const closed=e=>{for(let n=e;n;n=n.parentElement)if(getComputedStyle(n).display==='none')return true;return false;};
    const states=globalThis[KEY];let state=states?.[args.task_id];
    if(state&&Boolean(state.prepareOnly)!==prepareOnly)return fail('POE_PREPARATION_MODE_CHANGED');
    const dialogs=()=>Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"]')).filter(e=>!closed(e));
    const looksLikePanel=e=>e.matches('[role="dialog"][data-pdl-popover-overlay]')&&
      (e.getAttribute('data-status')==='open'||state?.phase==='parameters'&&state.panelReady===false&&e.getAttribute('data-status')==='initial'||
        ['closing','prepare_closing'].includes(state?.phase)&&e.getAttribute('data-status')==='close')&&
      e.querySelectorAll('.ChatMessageCustomUIButton_customUITopLevelContainer__BFywP').length===1;
    const ownedPanel=e=>state?.panelOpening===true&&looksLikePanel(e)&&(state.panel===null||state.panel===e);
    const blocked=()=>dialogs().some(e=>!ownedPanel(e))||
      !!document.querySelector('iframe[title*="captcha"], iframe[title*="challenge"]');
    if(blocked())return fail('POE_PAGE_BLOCKED');
    const needsVisible=['inspect','parameters_open','parameters_set','parameters_read','fill','ready','prepare_close','submit'].includes(action);
    if(needsVisible&&document.visibilityState==='hidden')return fail('POE_PAGE_NOT_VISIBLE');
    // Poe mounts its popover as "initial" before the opening transition. Pin
    // that first owned node before hashing yields; a replacement cannot inherit it.
    if(action==='parameters_read'&&state?.panelOpening&&state.panel===null) {
      const visible=dialogs();if(visible.length===1&&ownedPanel(visible[0]))state.panel=visible[0];
    }
    if(!main)return fail('POE_PAGE_LOADING');
    const headings=Array.from(main.querySelectorAll('h2')).filter(e=>!e.closest('.ChatMessage_chatMessage__xkgHx'));
    if(!headings.length)return fail('POE_PAGE_LOADING');
    if(headings.length!==1||headings[0].textContent.trim()!=='GPT-5.4-Nano')return fail('POE_BOT_NOT_CONFIRMED');
    const inputs=main.querySelectorAll('textarea[placeholder="Message"]'),buttons=main.querySelectorAll('button[aria-label="Send message"]');
    if(!inputs.length||!buttons.length)return fail('POE_PAGE_LOADING');
    if(inputs.length!==1||buttons.length!==1)return fail('POE_COMPOSER_NOT_READY');
    const input=inputs[0],send=buttons[0];
    const elements=()=>Array.from(main.querySelectorAll('.ChatMessage_chatMessage__xkgHx'));
    // Only the separately bundled adapter supplies this synchronous guard.
    // A text-only caller cannot silently ignore an attachment commitment.
    if(Object.hasOwn(args,'attachment_followup')&&typeof attachmentGuard!=='function')return fail('POE_ATTACHMENT_FOLLOWUP_ADAPTER_REQUIRED');
    const attachment=Object.hasOwn(args,'attachment_followup')?attachmentGuard(action,args):null;
    if(action==='guard') {
      if(input.value!=='')return fail('POE_DRAFT_NOT_EMPTY');
      if(elements().some(e=>e.getAttribute('data-complete')!=='true'))return fail('POE_PAGE_BUSY');
      return {ok:true,url:location.href};
    }
    if(action==='cancel') {
      // A prepare-only open may still be hashing before it installs state.
      // Record cancellation now so that the late call cannot open the panel.
      if(prepareOnly&&!state) {
        const bag=globalThis[KEY]??(globalThis[KEY]=Object.create(null));
        state=bag[args.task_id]={phase:'cancelled',prepareOnly:true};
      }
      if(state) {
        const wasClosing=['closing','prepare_closing'].includes(state.phase);
        state.phase='cancelled';
        if(!wasClosing&&state.panel?.isConnected&&!closed(state.panel)&&looksLikePanel(state.panel)&&state.opener?.isConnected&&location.href===state.target) {
          state.panelOpening=false;state.opener.click();
        }
      }
      return {ok:true,cancelled:true};
    }
    if(action!=='observe'&&location.href!==args.target_url)return fail('POE_PAGE_CHANGED');
    if(action==='observe'&&args.history.length>0&&location.href!==args.target_url)return fail('POE_PAGE_CHANGED');
    const read=e=>{
      const texts=e.querySelectorAll('.Message_selectableText__SQ8WH');
      const right=!!e.querySelector('.ChatMessage_rightSideMessageWrapper__r0roB');
      const left=!!e.querySelector('.Message_leftSideMessageBubble__VPdk6');
      const text=attachment?.texts.has(e.id)?attachment.texts.get(e.id):
        texts.length===1?(typeof texts[0].innerText==='string'?texts[0].innerText:texts[0].textContent):null;
      if(text!==null&&Array.from(text).length>4500)throw Error('POE_ANSWER_TOO_LONG');
      return {id:MID.test(e.id)?e.id:null,role:right&&!left?'user':left&&!right?'assistant':'unknown',text,
        complete:e.getAttribute('data-complete')==='true',
        copy:!!e.querySelector('button[aria-label="Copy message"]:not([disabled])'),
        follow:!!e.querySelector('button[aria-label="Follow up"]:not([disabled])')};
    };
    const rows=elements().map(read),base=args.history.length*2;
    if(rows.length<base||rows.length>(action==='observe'?base+2:base))return fail('POE_HISTORY_CHANGED');
    const signature=JSON.stringify(rows),url=location.href;
    for(let i=0;i<args.history.length;i++) {
      const prior=args.history[i],u=rows[i*2],a=rows[i*2+1];
      if(u.role!=='user'||a.role!=='assistant'||!u.complete||!a.complete||u.id!==prior.user_message_id||a.id!==prior.assistant_message_id||
        u.text===null||a.text===null||await sha(questionDisplay(u.text))!==prior.question_hash||await sha(a.text)!==prior.answer_hash)return fail('POE_HISTORY_CHANGED');
    }
    const historyHash=await sha(canonical(args.history));
    // Hashing yields. Re-read the same DOM before performing a mutation.
    if(blocked())return fail('POE_PAGE_BLOCKED');
    if(needsVisible&&document.visibilityState==='hidden')return fail('POE_PAGE_NOT_VISIBLE');
    if(location.href!==url||document.querySelector('main')!==main||!input.isConnected||!send.isConnected||
      JSON.stringify(elements().map(read))!==signature)return fail('POE_PAGE_CHANGED');
    if(attachment)attachment.recheck();
    if(prepareOnly) {
      state=globalThis[KEY]?.[args.task_id];
      if(state?.phase==='cancelled')return fail('POE_DOCUMENT_SESSION_LOST');
    }
    const fresh=args.history.length===0;
    if(action!=='observe'&&fresh&&!Array.from(main.querySelectorAll('p')).some(p=>p.textContent.trim()==='New chat'))return fail('POE_CHAT_NOT_EMPTY');
    if(action==='inspect') {
      if(input.value!=='')return fail('POE_DRAFT_NOT_EMPTY');
      if(state)return fail('POE_DOCUMENT_ALREADY_USED');
      return {ok:true,target_url:args.target_url,history_hash:historyHash,empty_draft:true,
        ...(attachment?{attachment_evidence:attachment.evidence}: {})};
    }
    const newState=phase=>{
      const bag=globalThis[KEY]??(globalThis[KEY]=Object.create(null));
      return bag[args.task_id]={phase,question:args.question,target:args.target_url,historyHash,userId:null,prepareOnly,
        ...(hasParameters?{parameters:{...args.parameters},parameterVersion:args.parameter_version,panelOpening:false,panel:null,panelReady:false,setKeys:[],verified:false}:{})};
    };
    const parameterState=()=>state&&state.phase!=='cancelled'&&state.question===args.question&&state.target===args.target_url&&state.historyHash===historyHash&&
      sameParameters(state.parameters,args.parameters)&&state.parameterVersion===args.parameter_version;
    const panelControls=()=>{
      const visible=dialogs();
      if(!state?.panelOpening||visible.length!==1||!ownedPanel(visible[0]))throw Error('POE_PARAMETERS_PANEL_CHANGED');
      const panel=visible[0];
      if(state.panel!==null&&state.panel!==panel)throw Error('POE_PARAMETERS_PANEL_CHANGED');
      if(panel.getAttribute('data-status')!=='open')throw Error('POE_PARAMETERS_PANEL_NOT_READY');
      const container=panel.querySelector('.ChatMessageCustomUIButton_customUITopLevelContainer__BFywP');
      const sections=Array.from(container.querySelectorAll('[data-pdl-collapsible-card-root]'));
      if(sections.length!==3||container.querySelectorAll('input,select,textarea').length!==3)throw Error('POE_PARAMETERS_CONTROLS_CHANGED');
      const fields=[['web_search','Web Search','Enable Web Search',null],['verbosity','Verbosity','Verbosity',['low','medium','high']],
        ['reasoning_effort','Reasoning','Reasoning Effort',['none','low','medium','high','xhigh']]];
      const controls={};
      for(const [key,heading,label,options] of fields) {
        const matches=sections.filter(s=>{
          const hs=s.querySelectorAll('button[data-pdl-collapsible-card-header]');
          return hs.length===1&&hs[0].textContent.trim()===heading;
        });
        if(matches.length!==1)throw Error('POE_PARAMETERS_CONTROLS_CHANGED');
        const section=matches[0],items=section.querySelectorAll('input,select,textarea');
        if(items.length!==1||!Array.from(section.querySelectorAll('label')).some(e=>e.textContent.trim()===label))throw Error('POE_PARAMETERS_CONTROLS_CHANGED');
        const control=items[0];
        if(control.disabled||closed(control)||!control.isConnected)throw Error('POE_PARAMETERS_CONTROL_DISABLED');
        if(options) {
          if(control.tagName!=='SELECT'||JSON.stringify(Array.from(control.querySelectorAll('option'),o=>o.value))!==JSON.stringify(options)||
            Array.from(control.querySelectorAll('option')).some(o=>o.disabled)||!options.includes(control.value))throw Error('POE_PARAMETERS_OPTIONS_CHANGED');
        }else if(control.tagName!=='INPUT'||control.getAttribute('type')!=='checkbox'||typeof control.checked!=='boolean')throw Error('POE_PARAMETERS_CONTROLS_CHANGED');
        controls[key]=control;
      }
      state.panel=panel;state.panelReady=true;return controls;
    };
    const readParameters=()=>{
      const controls=panelControls();
      return {web_search:controls.web_search.checked,verbosity:controls.verbosity.value,reasoning_effort:controls.reasoning_effort.value};
    };
    const requireReadback=()=>{
      if(!parameterState()||!state.verified||state.setKeys.length!==3)throw Error('POE_PARAMETERS_NOT_VERIFIED');
      const values=readParameters();
      if(!sameParameters(values,args.parameters))throw Error('POE_PARAMETERS_READBACK_MISMATCH');
      return {parameters:values,parameter_version:state.parameterVersion};
    };
    if(action==='parameters_open') {
      if(input.value!==''||state)return fail('POE_PREPARE_CHANGED');
      const openers=main.querySelectorAll('button[aria-label="Additional input"]');
      if(openers.length!==1||openers[0].disabled||closed(openers[0]))return fail('POE_PARAMETERS_PANEL_UNAVAILABLE');
      state=newState('parameters');state.opener=openers[0];state.panelOpening=true;
      state.opener.click();return {ok:true,opening:true};
    }
    if(action==='parameters_set'||action==='parameters_read') {
      if(!parameterState()||state.phase!=='parameters'||input.value!=='')return fail('POE_PREPARE_CHANGED');
      if(action==='parameters_read'&&state.panel===null&&dialogs().length===0)return {ok:true,panel_ready:false,verified:false};
      if(action==='parameters_read'&&state.panelReady===false) {
        const visible=dialogs();
        if(visible.length===1&&ownedPanel(visible[0])&&visible[0].getAttribute('data-status')==='initial') {
          state.panel=visible[0];return {ok:true,panel_ready:false,verified:false};
        }
      }
      if(action==='parameters_set') {
        if(!parameterKeys.includes(args.parameter)||state.setKeys.includes(args.parameter))return fail('POE_PARAMETERS_ALREADY_SET');
        const control=panelControls()[args.parameter],wanted=args.parameters[args.parameter];
        state.setKeys.push(args.parameter);state.verified=false;
        if(args.parameter==='web_search') {
          if(control.checked!==wanted) {
            // Native checkbox activation fires trusted input/change even when
            // click() itself was called by our code. This ownership exists only
            // during that synchronous call, for this control and expected value.
            const operation={control,wanted,events:new Map()};state.parameterAction=operation;
            try{control.click();}finally{if(state.parameterAction===operation)delete state.parameterAction;}
          }
        }
        else if(control.value!==wanted) {
          const setter=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value')?.set;
          if(!setter)return fail('POE_PARAMETERS_INPUT_UNSUPPORTED');
          setter.call(control,wanted);control.dispatchEvent(new Event('input',{bubbles:true}));control.dispatchEvent(new Event('change',{bubbles:true}));
        }
        return {ok:true,applied:true};
      }
      const values=readParameters();
      state.verified=state.setKeys.length===3&&sameParameters(values,args.parameters);
      return {ok:true,panel_ready:true,verified:state.verified,parameters:values,parameter_version:state.parameterVersion};
    }
    if(action==='fill') {
      if(input.value!==''||(hasParameters?state?.phase!=='parameters':!!state))return fail('POE_PREPARE_CHANGED');
      if(hasParameters)requireReadback();
      const setter=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')?.set;
      if(!setter)return fail('POE_INPUT_UNSUPPORTED');
      if(hasParameters)state.phase='filled';else state=newState('filled');
      setter.call(input,args.question);
      input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));
      return {ok:input.value===args.question,code:input.value===args.question?'POE_DRAFT_READY':'POE_DRAFT_MISMATCH'};
    }
    if(!state||state.phase==='cancelled'||state.question!==args.question||state.target!==args.target_url||state.historyHash!==historyHash)return fail('POE_DOCUMENT_SESSION_LOST');
    if(Boolean(state.parameters)!==hasParameters||hasParameters&&!parameterState())return fail('POE_PARAMETERS_JOB_INVALID');
    if(action==='prepare_close') {
      if(!prepareOnly||input.value!==args.question)return fail('POE_PREPARE_CHANGED');
      if(state.phase==='filled') {
        const proof=requireReadback();
        if(!state.opener?.isConnected||state.opener.disabled)return fail('POE_PARAMETERS_PANEL_CHANGED');
        state.preparedProof=proof;state.phase='prepare_closing';
        state.opener.click();return {ok:true,prepared:false,closing:true,poe_send_enabled:false};
      }
      if(!['prepare_closing','prepared_only'].includes(state.phase))return fail('POE_PREPARE_CHANGED');
      if(state.panel?.isConnected&&!closed(state.panel)) {
        if(state.phase==='prepared_only')return fail('POE_PARAMETERS_PANEL_CHANGED');
        return {ok:true,prepared:false,closing:true,poe_send_enabled:false};
      }
      if(dialogs().length||!state.opener?.isConnected||state.opener.disabled||
        state.opener.getAttribute('aria-expanded')==='true')return fail('POE_PARAMETERS_PANEL_CHANGED');
      state.panelOpening=false;state.phase='prepared_only';
      return {ok:true,prepared:true,closing:false,poe_send_enabled:false,...state.preparedProof};
    }
    if(action==='ready'||action==='submit') {
      if(action==='submit'&&hasParameters&&state.phase==='closing') {
        if(!parameterState()||input.value!==args.question||state.permit!==args.permit)return fail('POE_PREPARE_CHANGED');
        if(state.panel?.isConnected&&!closed(state.panel))return {ok:true,clicked:false,closing:true};
        if(dialogs().length||send.disabled)return fail('POE_SUBMIT_NOT_READY');
        state.panelOpening=false;state.phase='submit_intent';
        send.click();return {ok:true,clicked:true};
      }
      if(state.phase!=='filled'||input.value!==args.question)return fail('POE_PREPARE_CHANGED');
      const parameterProof=hasParameters?requireReadback():{};
      if(action==='ready')return {ok:true,target_url:args.target_url,question:input.value,send_enabled:!send.disabled,...parameterProof,
        ...(attachment?{attachment_evidence:attachment.evidence}: {})};
      if(send.disabled||!HEX.test(args.permit))return fail('POE_SUBMIT_NOT_READY');
      state.permit=args.permit;
      if(hasParameters) {
        if(!state.opener?.isConnected||state.opener.disabled)return fail('POE_PARAMETERS_PANEL_CHANGED');
        // Closing may animate. Further submit calls only wait for closure until
        // one call latches submit_intent and clicks; a click is never repeated.
        state.phase='closing';state.opener.click();
        return {ok:true,clicked:false,closing:true};
      }
      state.phase='submit_intent';
      send.click();return {ok:true,clicked:true};
    }
    if(state.phase!=='submit_intent')return fail('POE_NO_SUBMIT_INTENT');
    if(rows.length===base)return {ok:true,submitted:false,complete:false};
    const user=rows[base];
    // A visible failure is not proof that Poe did not receive the question.
    // Stop for host review; never activate Retry or accept a later manual retry.
    const visibleFailureUi=e=>{
      if(e.closest('.Message_selectableText__SQ8WH')||e.disabled||e.getAttribute('aria-disabled')==='true')return false;
      for(let n=e;n;n=n.parentElement) {
        const css=getComputedStyle(n);
        if(n.hidden||n.getAttribute('aria-hidden')==='true'||css.display==='none'||
          ['hidden','collapse'].includes(css.visibility)||css.opacity==='0')return false;
      }
      return true;
    };
    if(user.role==='user'&&user.text!==null&&questionDisplay(user.text)===questionDisplay(args.question)) {
      const row=elements()[base];
      const notices=Array.from(row.querySelectorAll('div,span,p')).filter(e=>e.childElementCount===0&&
        e.textContent.trim()==='Message failed to send.'&&visibleFailureUi(e));
      const retries=Array.from(row.querySelectorAll('button')).filter(e=>
        (e.getAttribute('aria-label')==='Retry'||e.textContent.trim()==='Retry')&&visibleFailureUi(e));
      if(notices.length===1&&retries.length===1) {
        state.phase='cancelled';return fail('POE_SEND_FAILURE_VISIBLE');
      }
    }
    if(!user.complete||!user.id||user.text===null||!CHAT.test(location.href))return {ok:true,submitted:false,complete:false};
    if(user.role!=='user'||questionDisplay(user.text)!==questionDisplay(args.question)||ids.has(user.id))return fail('POE_QUESTION_MISMATCH');
    // Poe can replace a provisional user ID while the response is pending.
    // Pin identity only once the corresponding complete answer is observable.
    if(state.userId!==null&&state.userId!==user.id)return fail('POE_QUESTION_ID_CHANGED');
    const proof={ok:true,submitted:true,chat_url:location.href,user_message_id:user.id,complete:false};
    if(rows.length!==base+2)return proof;
    const answer=rows[base+1];
    if(!answer.complete||!answer.id||!answer.copy||!answer.follow||!answer.text?.trim())return proof;
    if(answer.role!=='assistant'||answer.id===user.id||ids.has(answer.id))return fail('POE_ANSWER_ASSOCIATION_REJECTED');
    state.userId=user.id;
    return {...proof,complete:true,assistant_message_id:answer.id,answer:answer.text,data_complete:true};
  } catch(error) {
    return fail(error?.message==='POE_ANSWER_TOO_LONG'||/^POE_PARAMETERS_[A-Z_]{1,48}$/.test(error?.message)?error.message:'POE_DOM_CHANGED');
  }
}

// Used only by the attachment preparation's intervention guards. Pointer/key/
// click events and all late, duplicate, foreign-target or changed-value input
// events remain interventions. No time-based grace period is granted.
export function isOwnedPoeParameterEvent(event,job,doc) {
  if(event?.isTrusted!==true||!['input','change'].includes(event.type))return false;
  const state=globalThis.__feishuPoeOwnerTextV1?.[job?.task_id],operation=state?.parameterAction;
  const control=operation?.control;
  if(!operation||!control||state.prepareOnly!==true||state.phase!=='parameters'||
    state.question!==job.question||state.parameterVersion!==job.parameter_version||
    state.parameters?.web_search!==job.parameters?.web_search||operation.wanted!==job.parameters?.web_search||
    state.target!==globalThis.location?.href||doc!==globalThis.document||control.ownerDocument!==doc||
    event.target!==control||!control.isConnected||control.disabled||control.tagName!=='INPUT'||
    control.getAttribute('type')!=='checkbox'||control.checked!==operation.wanted||
    !state.panel?.isConnected||!state.panel.contains(control)||!(operation.events instanceof Map))return false;
  const previous=operation.events.get(event.type);
  if(previous)return previous===event;
  if(event.type==='input'&&operation.events.size!==0||event.type==='change'&&!operation.events.has('input'))return false;
  operation.events.set(event.type,event);return true;
}
