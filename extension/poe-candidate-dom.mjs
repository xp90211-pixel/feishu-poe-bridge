// Self-contained ISOLATED-world routine. Blank composers were sampled in the
// original Chrome on 2026-09-11. Answer grammar is an OFFLINE acceptance
// contract, not observed candidate evidence; unsupported layouts stop for review.
export async function poeCandidateTextDom(action,args) {
  const fail=code=>({ok:false,code});
  const require=(value,code)=>{if(!value)throw Object.assign(new Error(code),{code});};
  const labels=Object.freeze({'GPT-5.4-Nano':'GPT-5.4-Nano','Claude-Fable-5.1':'Claude-Fable-5.1',
    'Gemini-3.8-Flash':'Gemini-3.8-Flash','Grok-4.6':'Grok-4.6','muse-spark-1-1':'Muse-Spark-1.1'});
  const CHAT=/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/;
  const HEX=/^[0-9a-f]{32}$/,HASH=/^[0-9a-f]{64}$/,MID=/^message-[1-9][0-9]{0,23}$/;
  const KEY='__feishuPoeCandidateTextV1';
  const text=(s,max)=>typeof s==='string'&&s.trim().length>0&&Array.from(s).length<=max&&
    !/[\x00-\x08\x0b-\x1f]/.test(s)&&Array.from(s).every(c=>c.length!==1||c.charCodeAt(0)<0xd800||c.charCodeAt(0)>0xdfff);
  const display=s=>s.replace(/[ \t\n\r\f\v\u00a0]+/g,' ').trim();
  const sha=async s=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(s))))
    .map(n=>n.toString(16).padStart(2,'0')).join('');
  const list=(root,selector)=>Array.from(root.querySelectorAll(selector));
  const cls=(root,prefix)=>list(root,'[class]').filter(e=>Array.from(e.classList).some(k=>k.startsWith(prefix)));
  const visible=e=>{
    if(!e?.isConnected)return false;
    for(let n=e;n;n=n.parentElement){const s=getComputedStyle(n);
      if(n.hidden||n.hasAttribute('inert')||n.getAttribute('aria-hidden')==='true'||s.display==='none'||
        ['hidden','collapse'].includes(s.visibility)||s.contentVisibility==='hidden')return false;}
    return true;
  };
  const disabled=e=>e.disabled||e.hasAttribute('disabled')||e.getAttribute('aria-disabled')==='true';
  try {
    require(args&&['guard','inspect','fill','ready','submit','observe','cancel'].includes(action)&&
      HEX.test(args.task_id)&&text(args.question,2000)&&Array.isArray(args.history)&&args.history.length<10,
      'POE_MULTI_ACTION_REJECTED');
    const bot=args.bot_id,allowed=args.allowed_bot_ids;
    require(typeof bot==='string'&&Object.hasOwn(labels,bot)&&args.entry_url==='https://poe.com/'+bot&&
      Array.isArray(allowed)&&allowed[0]==='GPT-5.4-Nano'&&allowed.length<=5&&new Set(allowed).size===allowed.length&&
      allowed.includes(bot)&&allowed.every(id=>typeof id==='string'&&Object.hasOwn(labels,id)), 'POE_MULTI_BOT_REJECTED');
    require(action==='guard'||bot!=='GPT-5.4-Nano','POE_MULTI_BOT_REJECTED');
    require(action==='guard'||!Object.hasOwn(args,'parameters')&&!Object.hasOwn(args,'parameter_version')&&
      !Object.hasOwn(args,'attachment_followup')&&!Object.hasOwn(args,'prepare_only'),'POE_MULTI_CAPABILITY_UNVERIFIED');
    require(args.history.length?CHAT.test(args.target_url):args.target_url===args.entry_url,'POE_URL_REJECTED');
    const url=location.href;
    require(CHAT.test(url)||allowed.some(id=>url==='https://poe.com/'+id),'POE_URL_REJECTED');
    const doc=document,main=doc.querySelector('main');
    require(main&&doc.querySelectorAll('main').length===1,'POE_PAGE_LOADING');
    const blocked=()=>list(doc,'[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open]').some(visible)||
      list(doc,'iframe').some(e=>/captcha|challenge/i.test((e.getAttribute('title')??'')+' '+(e.getAttribute('src')??'')));
    require(!blocked(),'POE_PAGE_BLOCKED');
    const elements=()=>cls(main,'ChatMessage_chatMessage__');
    const rows=elements();
    require(rows.length<=20&&rows.every(e=>e.matches('div.ChatMessage_chatMessage__xkgHx')&&visible(e)&&
      !rows.some(other=>other!==e&&other.contains(e))),'POE_MULTI_ANSWER_LAYOUT_UNVERIFIED');
    const inRow=e=>rows.some(row=>row.contains(e));
    const headings=list(main,'h2').filter(e=>!inRow(e)&&visible(e));
    require(headings.length===1,'POE_BOT_NOT_CONFIRMED');
    const observedBot=allowed.find(id=>labels[id]===headings[0].textContent.trim());
    require(observedBot&&(CHAT.test(url)||url==='https://poe.com/'+observedBot)&&
      (action==='guard'||observedBot===bot),'POE_BOT_NOT_CONFIRMED');
    const inputs=list(main,'textarea[placeholder="Message"]'),buttons=list(main,'button[aria-label="Send message"]');
    require(inputs.length===1&&buttons.length===1,'POE_COMPOSER_NOT_READY');
    const input=inputs[0],send=buttons[0];
    require(visible(input)&&visible(send)&&!inRow(input)&&!inRow(send)&&!disabled(input)&&!input.readOnly,
      'POE_COMPOSER_NOT_READY');
    const attachments=()=>list(main,'input[type="file"]').some(e=>e.files?.length)||
      cls(main,'Attachments_attachments__').some(e=>e.children.length||e.textContent.trim())||
      cls(main,'ChatMessageInputAttachments_container__').some(e=>e.children.length||e.textContent.trim());
    require(!attachments(),'POE_MULTI_ATTACHMENTS_UNAVAILABLE');
    if(action==='guard') {
      require(input.value==='','POE_DRAFT_NOT_EMPTY');
      require(rows.every(e=>e.getAttribute('data-complete')==='true')&&
        !list(main,'button[aria-label="Stop message"],button[aria-label="Stop generating"]').some(visible),'POE_PAGE_BUSY');
      return {ok:true,url};
    }
    const state=globalThis[KEY]?.[args.task_id];
    if(action==='cancel') {
      const bag=globalThis[KEY]??(globalThis[KEY]=Object.create(null));
      if(state)state.phase='cancelled';else bag[args.task_id]={phase:'cancelled'};
      return {ok:true,cancelled:true};
    }
    require(action==='observe'&&!args.history.length||url===args.target_url,'POE_PAGE_CHANGED');
    require(action==='observe'||doc.visibilityState!=='hidden','POE_PAGE_NOT_VISIBLE');
    const base=args.history.length*2;
    require(rows.length>=base&&rows.length<=(action==='observe'?base+2:base),'POE_HISTORY_CHANGED');
    const ids=new Set();
    for(const turn of args.history) {
      require(turn&&Object.keys(turn).length===4&&HASH.test(turn.question_hash)&&HASH.test(turn.answer_hash), 'POE_HISTORY_INVALID');
      for(const key of ['user_message_id','assistant_message_id']) {
        require(MID.test(turn[key])&&!ids.has(turn[key]),'POE_HISTORY_INVALID');ids.add(turn[key]);
      }
    }
    const read=row=>{
      const left=cls(row,'Message_leftSideMessageBubble__'),right=cls(row,'ChatMessage_rightSideMessageWrapper__');
      require(left.length===1&&right.length===0||right.length===1&&left.length===0,'POE_MULTI_ROLE_UNVERIFIED');
      const assistant=left.length===1,complete=row.getAttribute('data-complete')==='true';
      const result={id:MID.test(row.id)?row.id:null,role:assistant?'assistant':'user',complete,text:null,copy:false,follow:false};
      if(!complete)return result;
      const texts=cls(row,'Message_selectableText__');
      require(texts.length===1&&visible(texts[0]),'POE_MULTI_ANSWER_LAYOUT_UNVERIFIED');
      const container=texts[0];
      // Accept only visible plain paragraphs, optionally following the fixed
      // collapsed Thinking header. Expanded/unknown thinking never becomes text.
      const thinking=cls(container,'MarkdownThinkingBlock_root__');
      require(thinking.length<=(assistant?1:0)&&cls(row,'MarkdownThinkingBlock_root__').length===thinking.length,
        'POE_MULTI_THINKING_UNVERIFIED');
      if(thinking.length) {
        const block=thinking[0],header=block.firstElementChild;
        require(visible(block)&&block.children.length===1&&header?.matches('button')&&
          Array.from(header.classList).some(k=>k.startsWith('MarkdownThinkingBlock_header__'))&&
          header.getAttribute('aria-expanded')!=='true'&&!disabled(header)&&
          header.textContent.trim()==='Thinking'&&header.querySelector('svg.-rotate-90')&&
          !block.querySelector('p,pre,details,[role="region"]'),'POE_MULTI_THINKING_UNVERIFIED');
      }
      const paragraphs=list(container,'p').filter(e=>!thinking.some(t=>t.contains(e)));
      require(paragraphs.length>0&&paragraphs.every(p=>p.children.length===0&&visible(p)),'POE_MULTI_ANSWER_LAYOUT_UNVERIFIED');
      for(const node of list(container,'*')) {
        if(thinking.some(t=>t===node||t.contains(node))||paragraphs.includes(node))continue;
        require(node.tagName==='DIV'&&visible(node)&&list(node,'p').length>0&&
          Array.from(node.classList).some(k=>k.startsWith('Markdown_markdownContainer__')||k.startsWith('Prose_prose__')),
          'POE_MULTI_ANSWER_LAYOUT_UNVERIFIED');
      }
      const permittedText=node=>node.nodeType===3?(!node.textContent.trim()||paragraphs.some(p=>p.contains(node))||
        thinking.some(t=>t.contains(node))):node.nodeType!==1||Array.from(node.childNodes).every(permittedText);
      require(permittedText(container),'POE_MULTI_ANSWER_LAYOUT_UNVERIFIED');
      const body=paragraphs.map(p=>p.textContent).join('\n\n');
      require(text(body,assistant?4500:2000),'POE_ANSWER_TOO_LONG');
      if(assistant) {
        const names=cls(row,'BotHeader_name__');
        require(names.length===1&&visible(names[0])&&names[0].textContent.trim()===labels[bot],'POE_BOT_NOT_CONFIRMED');
        for(const [key,label] of [['copy','Copy message'],['follow','Follow up']]) {
          const controls=list(row,'button').filter(e=>e.getAttribute('aria-label')===label);
          result[key]=controls.length===1&&!disabled(controls[0]);
        }
      }
      result.text=body;return result;
    };
    const before=rows.map(r=>r.outerHTML).join('\n');
    require(before.length<400000,'POE_MULTI_ANSWER_LAYOUT_UNVERIFIED');
    // A visible send failure is an unknown submission, even if a retry is offered.
    if(rows.length>base&&list(rows[base],'button').some(e=>visible(e)&&
      (e.getAttribute('aria-label')==='Retry'||e.textContent.trim()==='Retry')))
      return fail('POE_SEND_FAILURE_VISIBLE');
    const messages=rows.map(read);
    for(let i=0;i<args.history.length;i++) {
      const prior=args.history[i],u=messages[i*2],a=messages[i*2+1];
      require(u.role==='user'&&a.role==='assistant'&&u.complete&&a.complete&&u.id===prior.user_message_id&&a.id===prior.assistant_message_id&&
        await sha(display(u.text))===prior.question_hash&&await sha(a.text)===prior.answer_hash,'POE_HISTORY_CHANGED');
    }
    const historyHash=await sha(JSON.stringify(args.history.map(turn=>Object.fromEntries(Object.entries(turn).sort(([a],[b])=>a.localeCompare(b))))));
    require(document===doc&&location.href===url&&doc.querySelector('main')===main&&input.isConnected&&send.isConnected&&
      headings[0].isConnected&&headings[0].textContent.trim()===labels[bot]&&
      list(main,'h2').filter(e=>!inRow(e)&&visible(e)).length===1&&!blocked()&&!attachments()&&
      visible(input)&&visible(send)&&!disabled(input)&&!input.readOnly&&
      list(main,'textarea[placeholder="Message"]').length===1&&list(main,'button[aria-label="Send message"]').length===1&&
      (action==='observe'||doc.visibilityState!=='hidden')&&
      elements().map(r=>r.outerHTML).join('\n')===before,'POE_PAGE_CHANGED');
    require(!args.history.length&&action==='observe'||args.history.length||
      list(main,'p').some(e=>!inRow(e)&&visible(e)&&e.textContent.trim()==='New chat'),'POE_CHAT_NOT_EMPTY');
    const signature=JSON.stringify({bot,question:args.question,target:args.target_url,historyHash});
    if(action==='inspect') {
      require(input.value==='','POE_DRAFT_NOT_EMPTY');require(!state,'POE_DOCUMENT_ALREADY_USED');
      return {ok:true,target_url:args.target_url,history_hash:historyHash,empty_draft:true};
    }
    if(action==='fill') {
      require(input.value===''&&!globalThis[KEY]?.[args.task_id],'POE_PREPARE_CHANGED');
      const setter=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')?.set;
      require(setter,'POE_INPUT_UNSUPPORTED');
      const bag=globalThis[KEY]??(globalThis[KEY]=Object.create(null));
      bag[args.task_id]={phase:'filled',signature,userId:null};
      setter.call(input,args.question);input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));
      require(input.value===args.question,'POE_DRAFT_MISMATCH');return {ok:true};
    }
    require(state&&globalThis[KEY]?.[args.task_id]===state&&state.phase!=='cancelled'&&state.signature===signature,'POE_DOCUMENT_SESSION_LOST');
    if(action==='ready'||action==='submit') {
      require(state.phase==='filled'&&input.value===args.question,'POE_PREPARE_CHANGED');
      if(action==='ready')return {ok:true,target_url:args.target_url,question:input.value,send_enabled:!disabled(send)};
      require(HEX.test(args.permit)&&!disabled(send),'POE_SUBMIT_NOT_READY');
      state.phase='submit_intent';send.click();return {ok:true,clicked:true};
    }
    require(state.phase==='submit_intent','POE_NO_SUBMIT_INTENT');
    if(messages.length===base)return {ok:true,submitted:false,complete:false};
    const u=messages[base];
    if(!u.complete||!u.id||!CHAT.test(url))return {ok:true,submitted:false,complete:false};
    require(u.role==='user'&&display(u.text)===display(args.question)&&!ids.has(u.id),'POE_QUESTION_MISMATCH');
    require(state.userId===null||state.userId===u.id,'POE_QUESTION_ID_CHANGED');
    const proof={ok:true,submitted:true,complete:false,chat_url:url,user_message_id:u.id};
    const a=messages[base+1];
    if(!a||!a.complete||!a.id||!a.copy||!a.follow||
      list(main,'button[aria-label="Stop message"],button[aria-label="Stop generating"]').some(visible))return proof;
    require(a.role==='assistant'&&a.id!==u.id&&!ids.has(a.id),'POE_ANSWER_ASSOCIATION_REJECTED');
    state.userId=u.id;return {...proof,complete:true,assistant_message_id:a.id,answer:a.text,data_complete:true};
  }catch(e){return fail(/^POE_[A-Z0-9_]{1,59}$/.test(e?.code)?e.code:'POE_MULTI_DOM_CHANGED');}
}
