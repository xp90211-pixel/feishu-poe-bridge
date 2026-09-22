// Read-only first-turn TXT answer inspector, grounded in the 2026-09-08
// synthetic Nano observation. Self-contained for an ISOLATED-world caller.
// This is post-submit evidence, NEVER a pre-submit upload receipt or permit.
// Used by the original-document attachment completion collector.
export function poeAttachmentAnswerDom(args, continuation=null, includePngSource=false) {
  const base={mode:'poe_attachment_answer_inspection',poe_send_enabled:false,
    file_selection_enabled:false,upload_verified:false,file_bytes_verified:false,
    pre_submit_upload_verified:false};
  const errors=new WeakSet();
  const require=(condition,code)=>{
    if(!condition){const e=new Error(code);errors.add(e);throw e;}
  };
  const record=(value,keys)=>{
    require(value!==null&&typeof value==='object'&&Object.getPrototypeOf(value)===Object.prototype,
      'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    const d=Object.getOwnPropertyDescriptors(value);
    require(Reflect.ownKeys(d).length===keys.length&&keys.every(k=>Object.hasOwn(d,k)&&
      d[k].enumerable&&Object.hasOwn(d[k],'value')),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    return Object.fromEntries(keys.map(k=>[k,d[k].value]));
  };
  const integer=(v,min,max)=>Number.isSafeInteger(v)&&v>=min&&v<=max;
  const hex=(v,n)=>typeof v==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(v);
  const mid=v=>typeof v==='string'&&/^message-[1-9][0-9]{0,23}$/.test(v);
  const text=(v,max)=>typeof v==='string'&&v.trim().length>0&&Array.from(v).length<=max&&
    !/[\x00-\x08\x0b-\x1f]/.test(v)&&Array.from(v).every(c=>c.length!==1||c.charCodeAt(0)<0xd800||c.charCodeAt(0)>0xdfff);
  const display=v=>v.replace(/[ \t\n\r\f\v\u00a0]+/g,' ').trim();
  try {
    require(typeof includePngSource==='boolean','POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    const a=record(args,['chat_url','question','manifest','prior']);
    require(typeof a.chat_url==='string'&&/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(a.chat_url)&&
      text(a.question,2000),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    const m=record(a.manifest,['files','total_bytes','chunk_bytes']);
    require(Array.isArray(m.files)&&Object.getPrototypeOf(m.files)===Array.prototype&&
      integer(m.files.length,1,3),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    const d=Object.getOwnPropertyDescriptors(m.files);
    require(Reflect.ownKeys(d).length===m.files.length+1&&Array.from({length:m.files.length},(_,i)=>String(i))
      .every(k=>Object.hasOwn(d,k)&&d[k].enumerable&&Object.hasOwn(d[k],'value')),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    const files=Array.from({length:m.files.length},(_,i)=>record(d[String(i)].value,['id','name','size','sha256','mime',
      ...(Object.getOwnPropertyDescriptor(d[String(i)].value??{},'mime')?.value==='image/png'?['width','height']:[])]));
    const names=new Set(),fileIds=new Set();let total=0;
    for(const f of files) {
      require(hex(f.id,32)&&hex(f.sha256,64)&&
        (f.mime==='text/plain'||['application/pdf','image/png'].includes(f.mime)&&files.length===1)&&integer(f.size,1,65536)&&
        typeof f.name==='string'&&Array.from(f.name).length>=1&&Array.from(f.name).length<=120&&
        f.name===f.name.trim()&&!/[ .]$|[<>:"/\\|?*]|\p{C}/u.test(f.name)&&
        (f.mime==='text/plain'?/\.txt$/i.test(f.name):f.mime==='application/pdf'?/\.pdf$/i.test(f.name):/\.png$/i.test(f.name))&&
        !/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(f.name.split('.')[0]),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
      const name=f.name.normalize('NFKC').toLowerCase();
      if(f.mime==='image/png')require(integer(f.width,1,1024)&&integer(f.height,1,1024)&&f.width*f.height<=262144,
        'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
      require(!names.has(name)&&!fileIds.has(f.id),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
      names.add(name);fileIds.add(f.id);total+=f.size;
    }
    require(m.chunk_bytes===16384&&m.total_bytes===total&&integer(total,1,131072),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    require(!includePngSource||files.length===1&&files[0].mime==='image/png','POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    let prior=null;
    if(a.prior!==null) {
      prior=record(a.prior,['user_message_id','assistant_message_id','answer']);
      require(mid(prior.user_message_id)&&mid(prior.assistant_message_id)&&
        prior.user_message_id!==prior.assistant_message_id&&text(prior.answer,4000),'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    }
    require(location.href===a.chat_url,'POE_ATTACHMENT_ANSWER_PAGE_CHANGED');
    const doc=document;
    const list=(root,selector)=>Array.from(root.querySelectorAll(selector));
    const has=(node,prefix)=>Array.from(node.classList??[])
      .some(token=>token.startsWith(prefix)&&/^[A-Za-z0-9_-]+$/.test(token.slice(prefix.length)));
    const cls=(root,prefix)=>list(root,'[class]').filter(n=>has(n,prefix));
    const visible=(node,opacityException=null)=>{
      if(!node?.isConnected)return false;
      for(let n=node;n;n=n.parentElement) {
        const s=getComputedStyle(n),aria=n.getAttribute('aria-hidden');
        if(n.hasAttribute('hidden')||n.hasAttribute('inert')||(aria!==null&&aria!=='false')||
          s.display==='none'||['hidden','collapse'].includes(s.visibility)||s.contentVisibility==='hidden'||
          (s.opacity!==undefined&&s.opacity!==''&&Number(s.opacity)===0&&n!==opacityException))return false;
      }
      return true;
    };
    const disabled=node=>node.hasAttribute('disabled')||node.disabled===true||
      (node.hasAttribute('aria-disabled')&&node.getAttribute('aria-disabled')!=='false')||
      node.closest('fieldset[disabled]')!==null;
    const one=(nodes,code='POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED')=>{
      require(nodes.length===1&&visible(nodes[0]),code);return nodes[0];
    };
    const role=(node,tag,prefix)=>{
      require(node?.localName===tag&&has(node,prefix)&&visible(node),'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      return node;
    };
    const children=(node,allowed)=>{
      require(Array.from(node.childNodes).every(n=>n.nodeType===8||(n.nodeType===3&&!n.textContent.trim())||
        (n.nodeType===1&&allowed.includes(n)))&&allowed.every(n=>n.parentElement===node&&visible(n)),
        'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
    };
    // Read-only prefix inspection for the separate opt-in follow-up adapter.
    // The normal first-turn inspector still requires an empty composer/two rows.
    if(continuation!==null)require(Number.isInteger(continuation.historyRows)&&continuation.historyRows>=2&&
      continuation.historyRows<=18&&prior!==null,'POE_ATTACHMENT_ANSWER_ARGS_INVALID');
    require(!list(doc,'[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open]').some(n=>visible(n)&&n!==continuation?.ownedPanel)&&
      !list(doc,'iframe').some(n=>/captcha|challenge/i.test((n.getAttribute('src')??'')+' '+(n.getAttribute('title')??''))),
      'POE_ATTACHMENT_ANSWER_PAGE_BLOCKED');
    const root=one(list(doc,'main'));
    const allRows=cls(root,'ChatMessage_chatMessage__');
    const rows=continuation?allRows.slice(0,2):allRows;
    require(allRows.length<=(continuation?continuation.historyRows+2:2)&&rows.length<=2&&rows.every(r=>r.localName==='div'&&visible(r))&&
      rows.every(r=>!rows.some(other=>other!==r&&other.contains(r))), 'POE_ATTACHMENT_ANSWER_HISTORY_CHANGED');
    const inRow=node=>allRows.some(r=>r===node||r.contains(node));
    const headings=list(root,'h2').filter(n=>!inRow(n)&&visible(n));
    require(headings.length===1&&headings[0].textContent.trim()==='GPT-5.4-Nano','POE_ATTACHMENT_ANSWER_BOT_CHANGED');
    const input=one(list(root,'textarea[placeholder="Message"]'));
    const send=one(list(root,'button[aria-label="Send message"]'));
    require(!inRow(input)&&!inRow(send)&&!disabled(input)&&!input.hasAttribute('readonly'),
      'POE_ATTACHMENT_ANSWER_COMPOSER_CHANGED');
    require((continuation!==null||input.value===''&&disabled(send))&&
      cls(root,'ChatMessageInputAttachments_container__').filter(n=>!inRow(n)).every(n=>n.childNodes.length===0),
      'POE_ATTACHMENT_ANSWER_COMPOSER_CHANGED');
    require(![root,...list(root,'progress,[role="progressbar"],[aria-busy]')].filter(n=>!inRow(n)).some(n=>
      n.localName==='progress'||n.getAttribute('role')==='progressbar'||
      (n.hasAttribute('aria-busy')&&n.getAttribute('aria-busy')!=='false'))&&
      !list(root,'[role="alert"],[role="status"],[aria-live]').filter(n=>!inRow(n)).some(n=>visible(n)&&n.textContent.trim()),
      'POE_ATTACHMENT_ANSWER_STATE_UNSETTLED');
    const signature=rows.map(r=>r.outerHTML).join('\n');
    require(signature.length<=200000,'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
    const stable=()=>require(document===doc&&location.href===a.chat_url&&document.querySelector('main')===root&&
      input.isConnected&&send.isConnected&&(continuation!==null||input.value===''&&disabled(send))&&
      (continuation?cls(root,'ChatMessage_chatMessage__').slice(0,2):cls(root,'ChatMessage_chatMessage__')).map(r=>r.outerHTML).join('\n')===signature,
      'POE_ATTACHMENT_ANSWER_PAGE_CHANGED');
    const pending=(posted=false)=>{
      require(prior===null,'POE_ATTACHMENT_ANSWER_CHANGED');stable();
      // No provisional message IDs escape; callers may pin only a complete pair.
      return {...base,ok:true,code:'POE_ATTACHMENT_ANSWER_PENDING',complete:false,posted_files_observed:posted};
    };
    if(rows.length===0)return pending();
    const user=rows[0];
    const bubble=(row,side)=>{
      const rights=cls(row,'Message_rightSideMessageBubble__'),lefts=cls(row,'Message_leftSideMessageBubble__');
      const rightWrappers=cls(row,'ChatMessage_rightSideMessageWrapper__');
      require(side==='user'?rights.length===1&&lefts.length===0&&rightWrappers.length===1:
        lefts.length===1&&rights.length===0&&rightWrappers.length===0,'POE_ATTACHMENT_ANSWER_ROLE_CHANGED');
      const b=one(side==='user'?rights:lefts);
      require(side!=='user'||rightWrappers[0].contains(b),'POE_ATTACHMENT_ANSWER_ROLE_CHANGED');
      return one(cls(b,'Message_bubbleContent__'));
    };
    const thinkingBlock=node=>{
      // Read the observed collapsed/expanded boundary without clicking it.
      // Expanded content stays separate from the external answer paragraph.
      role(node,'div','MarkdownThinkingBlock_root__');
      const [header,body]=Array.from(node.children);
      role(header,'button','MarkdownThinkingBlock_header__');children(node,body?[header,body]:[header]);
      const [label,arrow]=Array.from(header.children);
      role(label,'span','Button_label__');
      require(header.getAttribute('type')==='button'&&header.getAttribute('data-theme')==='ghost'&&
        !disabled(header)&&label.children.length===0&&label.textContent==='Thinking'&&
        arrow?.localName==='svg'&&arrow.getAttribute('class')===(body?'-rotate-180':'-rotate-90'),
        'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      children(header,[label,arrow]);
      const [path]=Array.from(arrow.children);
      require(path?.localName==='path'&&path.getAttribute('fill')==='currentColor'&&
        typeof path.getAttribute('d')==='string'&&path.getAttribute('d').length>0,
        'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      children(arrow,[path]);children(path,[]);
      for(const [element,allowed] of [[node,['class']],[header,['class','type','data-theme']],
        [label,['class']],[arrow,['class','xmlns','width','height','fill','viewBox','style']],
        [path,['fill','d']]]) {
        require(Array.from(element.attributes).every(a=>allowed.includes(a.name)),
          'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      }
      if(body) {
        // Keep equal to the shared reader; this function also runs serialized.
        role(body,'blockquote','MarkdownThinkingBlock_content__');
        const [heading,detail]=Array.from(body.children),emphasis=heading?.firstElementChild;
        require(body.children.length===2&&heading?.localName==='p'&&detail?.localName==='p',
          'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
        children(body,[heading,detail]);
        require(Array.from(body.childNodes).every(n=>n===heading||n===detail||n.nodeType===3&&!n.textContent.trim()),
          'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
        require(heading.children.length===1&&emphasis?.localName==='strong'&&detail.children.length===0,
          'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
        children(heading,[emphasis]);
        require(Array.from(heading.childNodes).every(n=>n===emphasis||n.nodeType===3&&!n.textContent.trim()),
          'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
        for(const element of [emphasis,detail])require(visible(element)&&element.textContent.trim().length>0&&
          Array.from(element.childNodes).every(n=>n.nodeType===3),'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
        require(Array.from(body.attributes).every(a=>a.name==='class')&&
          [heading,emphasis,detail].every(n=>n.attributes.length===0),'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      }
    };
    const read=(row,content,assistant=false)=>{
      const container=one(cls(row,'Message_messageTextContainer__'));
      const selectable=one(cls(row,'Message_selectableText__'));
      const markdown=one(cls(selectable,'Markdown_markdownContainer__'));
      const prose=one(cls(markdown,'Prose_prose__'));
      require(content.contains(container)&&container.contains(selectable),'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      children(container,[selectable]);
      children(selectable,[markdown]);children(markdown,[prose]);
      const metadata=cls(content,'Message_messageMetadataContainer__');
      require(metadata.length===1,'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      children(content,[container,...cls(content,'Attachments_attachments__'),...metadata]);
      const thinking=assistant?cls(prose,'MarkdownThinkingBlock_root__'):[];
      const paragraphs=list(prose,'p').filter(p=>!thinking.some(n=>n.contains(p)));
      const paragraph=paragraphs[0],strong=paragraph?.children[0];
      // Keep this grammar equal to the later-turn reader. This inspector is
      // serialized independently, so it cannot import that module's function.
      const singleStrong=assistant&&paragraph?.children.length===1&&strong.localName==='strong'&&
        strong.attributes.length===0&&strong.children.length===0&&visible(strong)&&
        Array.from(strong.childNodes).every(n=>n.nodeType===3)&&
        Array.from(paragraph.childNodes).every(n=>n===strong||n.nodeType===3&&!n.textContent.trim());
      require(paragraphs.length===1&&paragraphs[0].parentElement===prose&&(paragraphs[0].children.length===0||singleStrong)&&
        visible(paragraphs[0]),'POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED');
      require(thinking.length<=1,'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      if(thinking.length) {
        require(prose.children[0]===thinking[0]&&prose.children[1]===paragraphs[0],
          'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
        thinkingBlock(thinking[0]);
      }
      children(prose,[...thinking,...paragraphs]);
      return paragraphs[0].textContent;
    };
    const userContent=bubble(user,'user'),question=read(user,userContent);
    require(text(question,2000)&&display(question)===display(a.question),'POE_ATTACHMENT_QUESTION_MISMATCH');
    require(cls(user,'BotHeader_name__').length===0,'POE_ATTACHMENT_ANSWER_ROLE_CHANGED');
    const attachments=one(cls(user,'Attachments_attachments__'));
    require(attachments.parentElement===userContent,'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
    const cards=Array.from(attachments.children);
    require(cards.length===files.length&&cls(user,'FileInfo_fileInfo__').length===files.filter(f=>f.mime!=='image/png').length,
      'POE_ATTACHMENT_POSTED_COUNT_MISMATCH');
    children(attachments,cards);
    let roundedSizes=0,thumbnails=0,pngSource=null;
    for(let i=0;i<files.length;i++) {
      const f=files[i];
      if(f.mime==='image/png') {
        const card=role(cards[i],'img','FileInfo_interactiveImage__');children(card,[]);
        require(has(card,'Attachments_attachment__'),'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
        require(card.getAttribute('alt')===f.name,'POE_ATTACHMENT_POSTED_NAME_MISMATCH');
        require(/^blob:https:\/\/poe\.com\/[0-9a-f-]{36}$/.test(card.getAttribute('src')??''),
          'POE_ATTACHMENT_POSTED_LINK_UNVERIFIED');
        let cdn=null;try{cdn=new URL(card.getAttribute('data-cdn-url'));}catch{}
        require(cdn?.protocol==='https:'&&cdn.hostname==='pfst.cf2.poecdn.net'&&cdn.port===''&&
          cdn.username===''&&cdn.password===''&&/^\/base\/image\/[0-9a-f]{64}$/.test(cdn.pathname),
          'POE_ATTACHMENT_POSTED_LINK_UNVERIFIED');
        require(card.complete===true,'POE_ATTACHMENT_ANSWER_STATE_UNSETTLED');
        require(card.naturalWidth===f.width&&card.naturalHeight===f.height,'POE_ATTACHMENT_POSTED_DIMENSIONS_UNVERIFIED');
        // This is a validated page resource identifier, not the original byte hash.
        // Blob URLs are document-local; only the fixed CDN path identifies the source.
        if(includePngSource)pngSource={format:'poe_png_source_v1',id:cdn.pathname.slice('/base/image/'.length)};
        thumbnails++;continue;
      }
      const card=role(cards[i],'a','FileInfo_fileInfo__');
      require(has(card,'Attachments_attachment__'),'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      const href=card.getAttribute('href');let link=null;
      try{link=new URL(href);}catch{}
      require(typeof href==='string'&&link?.protocol==='https:'&&link.hostname==='pfst.cf2.poecdn.net'&&
        link.username===''&&link.password===''&&link.port===''&&card.getAttribute('target')==='_blank',
        'POE_ATTACHMENT_POSTED_LINK_UNVERIFIED');
      const [icon,pane]=Array.from(card.children);
      role(icon,'img','FileInfo_fileTypePreviewIcon__');role(pane,'div','FileInfo_textPane__');children(card,[icon,pane]);
      const [title,metadata]=Array.from(pane.children);
      role(title,'div','FileInfo_title__');role(metadata,'div','FileInfo_metadata__');children(pane,[title,metadata]);
      require(title.children.length===0&&title.textContent===f.name&&card.getAttribute('alt')===f.name&&
        icon.getAttribute('alt')===f.name,'POE_ATTACHMENT_POSTED_NAME_MISMATCH');
      require(metadata.children.length===1,'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      const type=role(metadata.children[0],'span','FileInfo_fileType__');
      const label=f.mime==='application/pdf'?'PDF':'TXT';
      require(type.children.length===0&&type.textContent===label,'POE_ATTACHMENT_POSTED_TYPE_MISMATCH');
      // Recheck only the known display pairs in this posted card itself.
      // Neither a rounded label nor an exact label verifies server file bytes.
      if(f.mime==='text/plain'&&f.size===65536&&metadata.textContent==='TXT · 66 kB'||
          f.mime==='text/plain'&&f.size===32768&&metadata.textContent==='TXT · 33 kB'||
          f.mime==='application/pdf'&&(f.size===1805||f.size===1929||f.size===1933)&&metadata.textContent==='PDF · 2 kB'||
          f.mime==='application/pdf'&&f.size===65536&&metadata.textContent==='PDF · 66 kB')roundedSizes++;
      else require(metadata.textContent===`${label} · ${f.size} byte`,'POE_ATTACHMENT_POSTED_SIZE_UNVERIFIED');
    }
    if(rows.length===1||user.getAttribute('data-complete')!=='true')return pending(true);
    const answerRow=rows[1],answerContent=bubble(answerRow,'assistant');
    require(cls(answerRow,'Attachments_attachments__').length===0&&cls(answerRow,'FileInfo_fileInfo__').length===0,
      'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
    const bot=one(cls(answerRow,'BotHeader_name__'));
    require(bot.textContent==='GPT-5.4-Nano'&&bot.children.length===0,'POE_ATTACHMENT_ANSWER_BOT_CHANGED');
    if(answerRow.getAttribute('data-complete')!=='true')return pending(true);
    const answer=read(answerRow,answerContent,true);
    require(text(answer,4000),'POE_ATTACHMENT_ANSWER_TEXT_INVALID');
    for(const label of ['Copy message','Follow up']) {
      const controls=list(answerRow,`button[aria-label="${label}"]`);
      require(controls.length===1,'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED');
      const control=controls[0],toolbar=control.parentElement;
      // The observed hover toolbar has opacity:0 when not hovered. Only that
      // known container may be transparent; content/ancestors must stay visible.
      const hover=has(toolbar,'MessageOverflowActions_overflowActionsWrapper__')&&
        has(toolbar,'MessageOverflowActions_hidden__')&&toolbar.parentElement===answerContent.parentElement?toolbar:null;
      require(visible(control,hover)&&!disabled(control),'POE_ATTACHMENT_ANSWER_STATE_UNSETTLED');
    }
    require(mid(user.id)&&mid(answerRow.id)&&user.id!==answerRow.id,'POE_ATTACHMENT_ANSWER_ID_INVALID');
    require([user.id,answerRow.id].every(id=>list(doc,`[id="${id}"]`).length===1),
      'POE_ATTACHMENT_ANSWER_ID_INVALID');
    const completed={user_message_id:user.id,assistant_message_id:answerRow.id,answer};
    require(prior===null||Object.keys(completed).every(k=>completed[k]===prior[k]),'POE_ATTACHMENT_ANSWER_CHANGED');
    stable();
    return {...base,ok:true,code:thumbnails?'POE_ATTACHMENT_ANSWER_OBSERVED_PNG_THUMBNAIL':roundedSizes?'POE_ATTACHMENT_ANSWER_OBSERVED_ROUNDED_SIZE':'POE_ATTACHMENT_ANSWER_OBSERVED',complete:true,chat_url:a.chat_url,
      posted_files_observed:true,posted_files:files.length,exact_metadata_match:roundedSizes===0&&thumbnails===0,
      ...(thumbnails?{thumbnail_files:thumbnails}:{}),
      ...(pngSource?{png_source:pngSource}:{}),
      ...(roundedSizes?{rounded_size_files:roundedSizes}:{}),...completed};
  }catch(e){
    return {...base,ok:false,code:errors.has(e)?e.message:'POE_ATTACHMENT_ANSWER_INSPECTION_FAILED',complete:false};
  }
}
