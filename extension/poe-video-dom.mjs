// Observed Omni blank composer and parameter controls. One fixed submit click
// is callable only by the intent-gated adapter. No file selection, grants or
// completion selectors. Read actions never mutate.
// Composer and parameter structure observed in original Chrome on 2026-09-13.
export function poeVideoDom(action,args){
  const fail=code=>({ok:false,code});
  const require=(value,code)=>{if(!value)throw Error(code);};
  const ENTRY='https://poe.com/Gemini-Omni-1.1-Flash';
  try{
    if(location.href!==ENTRY)return fail('POE_VIDEO_URL_REJECTED');
    const submit=action==='submit-once';
    const draftWrite=action==='draft-write',draftRead=action==='draft-read'||submit,draft=draftWrite||draftRead;
    const mutation=submit||draftWrite||['parameters-open','parameters-resolution','parameters-close'].includes(action);
    if(!['guard','parameters-read'].includes(action)&&!mutation&&!draftRead||!args||typeof args!=='object'||Array.isArray(args)||
      Object.keys(args).length!==Number(mutation)+Number(draft)||mutation&&!Object.hasOwn(args,'deadline_ms')||
      draft&&(!Object.hasOwn(args,'question')||typeof args.question!=='string'||!args.question.trim()||Array.from(args.question).length>2000||
        /[\x00-\x08\x0b-\x1f\x7f]/.test(args.question)||Array.from(args.question).some(ch=>ch.length===1&&ch.charCodeAt(0)>=0xd800&&ch.charCodeAt(0)<=0xdfff)))
      return fail('POE_VIDEO_DOM_ACTION_REJECTED');
    const started=mutation?Date.now():0,startedMono=mutation?performance.now():0;
    const checkMutation=()=>{
      const now=Date.now(),mono=performance.now();
      require(Number.isSafeInteger(started)&&Number.isSafeInteger(now)&&now>=started&&Number.isFinite(startedMono)&&
        Number.isFinite(mono)&&mono>=startedMono,submit?'POE_VIDEO_SUBMIT_CLOCK_INVALID':draftWrite?'POE_VIDEO_DRAFT_CLOCK_INVALID':'POE_VIDEO_PARAMETER_CLOCK_INVALID');
      require(Number.isSafeInteger(args.deadline_ms)&&started<args.deadline_ms&&args.deadline_ms<=started+5000&&
        now<args.deadline_ms&&mono-startedMono<args.deadline_ms-started,submit?'POE_VIDEO_SUBMIT_ACTION_EXPIRED':draftWrite?'POE_VIDEO_DRAFT_ACTION_EXPIRED':'POE_VIDEO_PARAMETER_ACTION_EXPIRED');
    };
    if(mutation)checkMutation();
    const attempted=changed=>({ok:true,code:'POE_VIDEO_PARAMETER_ACTION_ATTEMPTED',action,mutation_attempted:changed,
      parameters_applied:false,cost_bound_verified:false,file_selection_enabled:false,video_submission_allowed:false});
    require(document.visibilityState==='visible','POE_VIDEO_PAGE_NOT_VISIBLE');
    const list=(root,selector)=>Array.from(root.querySelectorAll(selector));
    const has=(node,prefix)=>Array.from(node.classList).some(name=>name.startsWith(prefix));
    const visible=node=>{
      for(let current=node;current;current=current.parentElement){
        const css=getComputedStyle(current);
        if(current.hidden||current.getAttribute('aria-hidden')==='true'||css.display==='none'||
          ['hidden','collapse'].includes(css.visibility)||css.opacity==='0')return false;
      }
      return true;
    };
    const one=(values,code)=>{require(values.length===1,code);return values[0];};
    const headings=list(document,'h2').filter(node=>has(node,'BotInfoCardHeader_botName__')&&visible(node));
    const heading=one(headings,'POE_VIDEO_MODEL_UNVERIFIED');
    require(heading.textContent.trim()==='Gemini-Omni-1.1-Flash','POE_VIDEO_MODEL_UNVERIFIED');
    require(list(document,'iframe').length===0,'POE_VIDEO_PAGE_BLOCKED');
    require(list(document,'[id^="message-"]').length===0,'POE_VIDEO_BLANK_PAGE_REQUIRED');
    const input=one(list(document,'textarea[placeholder="Message"]'),'POE_VIDEO_COMPOSER_UNVERIFIED');
    require(has(input,'GrowingTextArea_textArea__')&&visible(input)&&input.isConnected&&!input.disabled&&
      input.getAttribute('readonly')===null,'POE_VIDEO_COMPOSER_UNVERIFIED');
    require(input.value===(draftRead?args.question:''),draftRead?'POE_VIDEO_DRAFT_MISMATCH':'POE_VIDEO_DRAFT_NOT_EMPTY');
    const wrap=input.parentElement,container=wrap?.parentElement,footer=container?.parentElement;
    require(wrap?.tagName==='DIV'&&has(wrap,'GrowingTextArea_growWrap__')&&has(wrap,'ChatMessageInputContainer_textArea__')&&
      container?.tagName==='DIV'&&has(container,'ChatMessageInputContainer_inputContainer__')&&
      footer?.tagName==='DIV'&&has(footer,'ChatMessageInputFooter_footer__'),'POE_VIDEO_COMPOSER_UNVERIFIED');
    require(container.getAttribute('data-input-is-empty')===(draftRead?'false':'true'),'POE_VIDEO_DRAFT_UNSETTLED');
    const children=Array.from(wrap.children),mirror=children.find(node=>node!==input);
    require(children.length===2&&children[0]===input&&mirror?.tagName==='DIV'&&
      mirror.classList.length===1&&has(mirror,'GrowingTextArea_hidden__')&&
      (mirror.childNodes.length===0||draftRead&&Array.from(mirror.childNodes).every(node=>node.nodeType===3)&&mirror.textContent===args.question)&&
      getComputedStyle(mirror).visibility==='hidden','POE_VIDEO_ATTACHMENT_STATE_UNVERIFIED');
    require(!list(document,'[class]').some(node=>has(node,'ChatMessageInputAttachments_container__')||
      has(node,'ChatMessageInputAttachments_attachment__')),'POE_VIDEO_ATTACHMENT_STATE_UNVERIFIED');
    const uploads=list(document,'input[type="file"]');
    require(uploads.length===1&&container.contains(uploads[0])&&!uploads[0].disabled&&uploads[0].hasAttribute('multiple')&&
      uploads[0].getAttribute('accept')===null,'POE_VIDEO_FILE_INPUT_UNVERIFIED');
    // The browser tool's read-only mirror did not expose FileList. Never infer
    // zero there; a real supported document must supply its native empty list.
    require(uploads[0].files&&typeof uploads[0].files==='object'&&uploads[0].files.length===0&&
      typeof uploads[0].files.item==='function','POE_VIDEO_NATIVE_FILES_UNVERIFIED');
    const send=one(list(container,'button[data-button-send="true"]'),'POE_VIDEO_SEND_CONTROL_UNVERIFIED');
    require(send.getAttribute('aria-label')==='Send message'&&send.disabled===!draftRead&&visible(send),'POE_VIDEO_SEND_CONTROL_UNVERIFIED');
    const opener=one(list(container,'button[data-button-custom-ui="true"]'),'POE_VIDEO_PARAMETERS_UNVERIFIED');
    require(opener.getAttribute('aria-label')==='Additional input'&&opener.getAttribute('aria-haspopup')==='dialog'&&
      !opener.disabled&&visible(opener),'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const dialogs=list(document,'[role="dialog"],[role="alertdialog"],[aria-modal="true"]').filter(visible);
    const common={ok:true,code:'POE_VIDEO_BLANK_PAGE_INSPECTED',url:ENTRY,model:'Gemini-Omni-1.1-Flash',blocked:false,
      empty_draft:true,attachment_count:0,message_count:0,native_file_count_verified:true,
      file_selection_enabled:false,video_submission_allowed:false,video_completion_verified:false};
    if(action==='guard'||action==='parameters-open'||draft){
      require(dialogs.length===0&&opener.getAttribute('aria-expanded')==='false','POE_VIDEO_PAGE_BLOCKED');
      if(action==='parameters-open'){checkMutation();opener.click();return attempted(true);}
      if(draftWrite){
        const setter=typeof HTMLTextAreaElement==='function'?Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')?.set:null;
        require(typeof setter==='function','POE_VIDEO_DRAFT_SETTER_UNAVAILABLE');
        checkMutation();setter.call(input,args.question);input.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
        return {ok:true,code:'POE_VIDEO_DRAFT_WRITE_ATTEMPTED',mutation_attempted:true,
          file_selection_enabled:false,video_submission_allowed:false,video_completion_verified:false};
      }
      if(submit){
        const click=typeof HTMLElement==='function'?HTMLElement.prototype.click:null;
        require(typeof click==='function','POE_VIDEO_SUBMIT_METHOD_UNAVAILABLE');
        checkMutation();click.call(send);
        return {ok:true,code:'POE_VIDEO_SUBMIT_CLICK_ATTEMPTED',mutation_attempted:true,
          file_selection_enabled:false,video_submission_allowed:false,video_completion_verified:false};
      }
      if(draftRead)return {...common,code:'POE_VIDEO_DRAFT_READ',empty_draft:false,question:input.value,send_enabled:true};
      return common;
    }
    const panel=one(dialogs,'POE_VIDEO_PARAMETERS_PANEL_UNVERIFIED');
    require(opener.getAttribute('aria-expanded')==='true'&&panel.id!==''&&opener.getAttribute('aria-controls')===panel.id&&
      document.getElementById(panel.id)===panel&&panel.getAttribute('role')==='dialog'&&
      panel.hasAttribute('data-pdl-popover-overlay')&&panel.getAttribute('data-status')==='open',
      'POE_VIDEO_PARAMETERS_PANEL_UNVERIFIED');
    const header=one(list(panel,'button[data-pdl-collapsible-card-header]'),'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const section=document.getElementById(header.getAttribute('aria-controls')??'');
    require(header.textContent.trim()==='Generation'&&header.getAttribute('aria-expanded')==='true'&&
      section&&panel.contains(section),'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const controls=one(list(section,'[class]').filter(node=>has(node,'ChatMessageCustomUIButton_controlsContainer__')),
      'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const components=list(controls,'[class]').filter(node=>has(node,'ChatMessageCustomUIButton_component__'));
    require(list(panel,'input,select,textarea').length===2,'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const selects={};
    const readSelect=(label,options)=>{
      const component=one(components.filter(node=>list(node,'label').some(item=>item.textContent.trim()===label)),
        'POE_VIDEO_PARAMETERS_UNVERIFIED');
      const select=one(list(component,'select'),'POE_VIDEO_PARAMETERS_UNVERIFIED');
      require(!select.disabled&&visible(select),'POE_VIDEO_PARAMETERS_UNVERIFIED');
      const actual=Array.from(select.options).map(option=>[option.value,option.textContent.trim()]);
      require(JSON.stringify(actual)===JSON.stringify(options)&&Number.isInteger(select.selectedIndex)&&
        select.selectedIndex>=0&&select.selectedIndex<options.length&&select.value===options[select.selectedIndex][0],
        'POE_VIDEO_PARAMETERS_UNVERIFIED');
      selects[label]=select;return options[select.selectedIndex][1];
    };
    const task=readSelect('Task',[['auto','Auto'],['reference_to_video','Use references'],
      ['image_to_video','First and last frame (2 images)'],['extend','Extend scene']]);
    const resolution=readSelect('Resolution',[['360p','360p'],['720p','720p'],['1080p','1080p'],['4k','4K']]);
    const group=one(list(controls,'[role="group"][data-pdl-toggle-group]'),'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const ratios=list(group,'button');
    require(ratios.length===2&&['16:9','9:16'].every((value,index)=>ratios[index].getAttribute('data-value')===value&&
      ratios[index].textContent.trim()===value&&ratios[index].hasAttribute('data-pdl-toggle-group-item')&&
      !ratios[index].disabled&&visible(ratios[index])),'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const selected=ratios.filter(node=>node.getAttribute('aria-checked')==='true'&&node.getAttribute('data-state')==='on');
    require(selected.length===1&&ratios.filter(node=>node!==selected[0]).every(node=>node.getAttribute('aria-checked')==='false'&&
      node.getAttribute('data-state')==='off'),'POE_VIDEO_PARAMETERS_UNVERIFIED');
    const aspect_ratio=selected[0].getAttribute('data-value');
    if(mutation){
      // Do not silently turn a reference/edit job or another aspect into a new
      // video. Only the observed native resolution selector is writable here.
      require(task==='Auto'&&aspect_ratio==='16:9','POE_VIDEO_PARAMETER_MODE_UNSUPPORTED');
      if(action==='parameters-resolution'){
        if(resolution==='360p'){checkMutation();return attempted(false);}
        const setter=typeof HTMLSelectElement==='function'?Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value')?.set:null;
        require(typeof setter==='function','POE_VIDEO_PARAMETER_SETTER_UNAVAILABLE');
        checkMutation();setter.call(selects.Resolution,'360p');
        selects.Resolution.dispatchEvent(new Event('change',{bubbles:true}));return attempted(true);
      }
      require(action==='parameters-close'&&resolution==='360p','POE_VIDEO_PARAMETERS_UNVERIFIED');
      checkMutation();opener.click();return attempted(true);
    }
    return {...common,code:'POE_VIDEO_PARAMETERS_READ',generation:{task,resolution,aspect_ratio},
      matches_supported_generation:task==='Auto'&&resolution==='360p'&&aspect_ratio==='16:9',parameters_applied:false,cost_bound_verified:false};
  }catch(error){return fail(/^[A-Z][A-Z0-9_]{0,63}$/.test(error?.message??'')?error.message:'POE_VIDEO_DOM_INSPECTION_FAILED');}
}
