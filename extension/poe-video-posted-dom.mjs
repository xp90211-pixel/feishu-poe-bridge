// Read-only candidate chat profile. Message row selectors are from the existing
// Nano adapter, not an observed Omni submitted/video page. Never confirms video
// completion, plays/downloads media, follows body links or clicks retry.
export function poeVideoPostedDom(action,args){
  const fail=code=>({ok:false,code});
  const require=(value,code)=>{if(!value)throw Error(code);};
  const ENTRY='https://poe.com/Gemini-Omni-1.1-Flash';
  const CHAT=/^https:\/\/poe\.com\/chat\/[A-Za-z0-9]{8,64}$/;
  const MID=/^message-[1-9][0-9]{0,23}$/;
  const match=(value,re)=>typeof value==='string'&&!/[\r\n]/.test(value)&&re.test(value);
  try{
    const progress=action==='progress-read';
    require((action==='posted-read'||progress)&&args&&typeof args==='object'&&!Array.isArray(args)&&
      Object.keys(args).length===(progress?3:1)&&Object.hasOwn(args,'question')&&
      typeof args.question==='string'&&args.question.trim().length>0&&Array.from(args.question).length<=2000&&
      !/[\x00-\x08\x0b-\x1f\x7f]/.test(args.question)&&
      !Array.from(args.question).some(ch=>ch.length===1&&ch.charCodeAt(0)>=0xd800&&ch.charCodeAt(0)<=0xdfff)&&
      (!progress||match(args.location_url,CHAT)&&match(args.poe_user_message_id,MID)),
      'POE_VIDEO_POSTED_ACTION_REJECTED');
    const url=location.href;
    require(progress?url===args.location_url:url===ENTRY||match(url,CHAT),'POE_VIDEO_URL_REJECTED');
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
    require(list(document,'iframe').length===0&&!list(document,
      '[role="dialog"],[role="alertdialog"],[aria-modal="true"],[role="alert"]').some(visible),'POE_VIDEO_PAGE_BLOCKED');
    const rows=list(document,'.ChatMessage_chatMessage__xkgHx');
    const headings=list(document,'h2').filter(node=>visible(node)&&!node.closest('.ChatMessage_chatMessage__xkgHx'));
    require(one(headings,'POE_VIDEO_MODEL_UNVERIFIED').textContent.trim()==='Gemini-Omni-1.1-Flash','POE_VIDEO_MODEL_UNVERIFIED');
    require(rows.length<=2&&list(document,'[id^="message-"]').length===rows.length&&
      new Set(rows.map(row=>row.id)).size===rows.length&&rows.every(row=>match(row.id,MID)&&visible(row)),
      'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
    if(rows.length){
      const main=one(list(document,'main'),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
      require(rows.every(row=>main.contains(row)),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
    }
    require(!list(document,'[class]').some(node=>has(node,'ChatMessageInputAttachments_container__')||
      has(node,'ChatMessageInputAttachments_attachment__')),'POE_VIDEO_ATTACHMENT_STATE_UNVERIFIED');
    const input=one(list(document,'textarea[placeholder="Message"]'),'POE_VIDEO_COMPOSER_UNVERIFIED');
    require(has(input,'GrowingTextArea_textArea__')&&visible(input)&&input.isConnected,'POE_VIDEO_COMPOSER_UNVERIFIED');
    require(input.value===''||!progress&&input.value===args.question,'POE_VIDEO_DRAFT_MISMATCH');
    const uploads=list(document,'input[type="file"]');
    require(uploads.length===1&&uploads[0].files&&typeof uploads[0].files==='object'&&
      uploads[0].files.length===0&&typeof uploads[0].files.item==='function','POE_VIDEO_NATIVE_FILES_UNVERIFIED');
    const buttons=list(document,'button').filter(node=>visible(node)&&!node.closest('.Message_selectableText__SQ8WH'));
    require(!buttons.some(node=>['Retry','Try again','重试'].includes((node.getAttribute('aria-label')??node.textContent).trim())),
      'POE_VIDEO_SEND_FAILURE_VISIBLE');
    const common={ok:true,url,blocked:false,file_selection_enabled:false,video_submission_allowed:false,
      video_completion_verified:false,completion_marker_visible:false};
    const pending=()=>{
      require(!progress,'POE_VIDEO_QUESTION_CHANGED');
      return {...common,code:'POE_VIDEO_POSTED_PENDING',pending:true};
    };
    if(!rows.length){require(!document.querySelector('video'),'POE_VIDEO_MEDIA_LAYOUT_UNVERIFIED');return pending();}
    const user=rows[0],userBodies=list(user,'.Message_selectableText__SQ8WH');
    require(list(user,'.ChatMessage_rightSideMessageWrapper__r0roB').length===1&&
      !user.querySelector('.Message_leftSideMessageBubble__VPdk6')&&userBodies.length===1&&
      !user.querySelector('img,video,audio,input,iframe')&&visible(userBodies[0]),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
    // Only a literal text-node body belongs to this candidate profile. Do not
    // normalize whitespace through layout-dependent innerText or accept hidden
    // markup as part of the original frozen question. Rich bodies need evidence.
    require(Array.from(userBodies[0].childNodes).every(node=>node.nodeType===3),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
    const displayed=userBodies[0].textContent;
    require(displayed===args.question,'POE_VIDEO_QUESTION_CHANGED');
    require(['true','false'].includes(user.getAttribute('data-complete')),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
    if(progress)require(user.id===args.poe_user_message_id,'POE_VIDEO_QUESTION_CHANGED');
    const assistant=rows[1];
    if(assistant)require(list(assistant,'.Message_leftSideMessageBubble__VPdk6').length===1&&
      !assistant.querySelector('.ChatMessage_rightSideMessageWrapper__r0roB'),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
    // A native video element is an observation, never a completion marker.
    // Source URLs, metadata, text claims and action buttons are not completion evidence.
    const videos=list(document,'video');
    require(videos.length<=1&&videos.every(node=>assistant?.contains(node)),'POE_VIDEO_MEDIA_LAYOUT_UNVERIFIED');
    if(url===ENTRY||user.getAttribute('data-complete')!=='true'||input.value!=='')return pending();
    return {...common,code:progress?'POE_VIDEO_PROGRESS_READ':'POE_VIDEO_POSTED_READ',pending:false,
      question:args.question,poe_user_message_id:user.id,location_source:'browser_location',video_count:videos.length};
  }catch(error){return fail(/^[A-Z][A-Z0-9_]{0,63}$/.test(error?.message??'')?error.message:'POE_VIDEO_DOM_INSPECTION_FAILED');}
}
