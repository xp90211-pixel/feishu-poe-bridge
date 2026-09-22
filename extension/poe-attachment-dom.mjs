// Read-only UI inspector for synthetic observations and frozen attachment drafts.
// Self-contained for executeScript in the ISOLATED world.
// A matching card is NOT an upload receipt, a content hash or a send permit.
export function poeAttachmentDom(args) {
  const base={mode:'poe_attachment_ui_inspection',poe_send_enabled:false,
    upload_verified:false,file_bytes_verified:false,context_verified:false};
  const errors=new WeakSet();
  const require=(condition,code)=>{
    if(!condition){const e=new Error(code);errors.add(e);throw e;}
  };
  const record=(value,keys)=>{
    require(value!==null&&typeof value==='object'&&Object.getPrototypeOf(value)===Object.prototype,
      'POE_ATTACHMENT_ARGS_INVALID');
    const d=Object.getOwnPropertyDescriptors(value);
    require(Reflect.ownKeys(d).length===keys.length&&keys.every(k=>Object.hasOwn(d,k)&&
      d[k].enumerable&&Object.hasOwn(d[k],'value')),'POE_ATTACHMENT_ARGS_INVALID');
    return Object.fromEntries(keys.map(k=>[k,d[k].value]));
  };
  const integer=(v,min,max)=>Number.isSafeInteger(v)&&v>=min&&v<=max;
  const hex=(v,n)=>typeof v==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(v);
  try {
    const withQuestion=args!==null&&typeof args==='object'&&Object.hasOwn(args,'expected_question');
    if(withQuestion)base.mode='poe_attachment_question_ui_inspection';
    const a=record(args,withQuestion?['target_url','manifest','expected_question']:['target_url','manifest']);
    require(typeof a.target_url==='string'&&(a.target_url==='https://poe.com/GPT-5.4-Nano'||
      /^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(a.target_url)),'POE_ATTACHMENT_ARGS_INVALID');
    if(withQuestion)require(a.manifest!==null&&typeof a.expected_question==='string'&&
      a.expected_question.trim().length>0&&Array.from(a.expected_question).length<=2000&&
      !/[\x00-\x08\x0b-\x1f\x7f]/.test(a.expected_question)&&Array.from(a.expected_question)
        .every(c=>c.length!==1||c.charCodeAt(0)<0xd800||c.charCodeAt(0)>0xdfff),
      'POE_ATTACHMENT_ARGS_INVALID');
    let expected=[];
    if(a.manifest!==null) {
      const m=record(a.manifest,['files','total_bytes','chunk_bytes']);
      require(Array.isArray(m.files)&&Object.getPrototypeOf(m.files)===Array.prototype&&
        integer(m.files.length,1,3),'POE_ATTACHMENT_ARGS_INVALID');
      const d=Object.getOwnPropertyDescriptors(m.files);
      require(Reflect.ownKeys(d).length===m.files.length+1&&Array.from({length:m.files.length},(_,i)=>String(i))
        .every(k=>Object.hasOwn(d,k)&&d[k].enumerable&&Object.hasOwn(d[k],'value')),'POE_ATTACHMENT_ARGS_INVALID');
      expected=Array.from({length:m.files.length},(_,i)=>record(d[String(i)].value,['id','name','size','sha256','mime',
        ...(Object.getOwnPropertyDescriptor(d[String(i)].value??{},'mime')?.value==='image/png'?['width','height']:[])]));
      const names=new Set(),ids=new Set();let total=0;
      for(const f of expected) {
        require(hex(f.id,32)&&hex(f.sha256,64)&&
          (f.mime==='text/plain'||['application/pdf','image/png'].includes(f.mime)&&expected.length===1)&&integer(f.size,1,65536)&&
          typeof f.name==='string'&&Array.from(f.name).length>=1&&Array.from(f.name).length<=120&&
          f.name===f.name.trim()&&!/[ .]$|[<>:"/\\|?*]|\p{C}/u.test(f.name)&&
          (f.mime==='text/plain'?/\.txt$/i.test(f.name):f.mime==='application/pdf'?/\.pdf$/i.test(f.name):/\.png$/i.test(f.name))&&
          !/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(f.name.split('.')[0]),'POE_ATTACHMENT_ARGS_INVALID');
        const name=f.name.normalize('NFKC').toLowerCase();
        if(f.mime==='image/png')require(integer(f.width,1,1024)&&integer(f.height,1,1024)&&f.width*f.height<=262144,
          'POE_ATTACHMENT_ARGS_INVALID');
        require(!names.has(name)&&!ids.has(f.id),'POE_ATTACHMENT_ARGS_INVALID');
        names.add(name);ids.add(f.id);total+=f.size;
      }
      require(m.chunk_bytes===16384&&integer(m.total_bytes,1,131072)&&m.total_bytes===total,
        'POE_ATTACHMENT_ARGS_INVALID');
    }
    require(location.href===a.target_url,'POE_ATTACHMENT_PAGE_CHANGED');
    const doc=document;
    const list=(root,selector)=>Array.from(root.querySelectorAll(selector));
    // Match complete CSS-module class tokens, allowing only their hash to vary.
    const has=(node,prefix)=>Array.from(node.classList??[])
      .some(token=>token.startsWith(prefix)&&/^[A-Za-z0-9_-]+$/.test(token.slice(prefix.length)));
    const ancestor=(node,prefix)=>{
      for(let n=node;n;n=n.parentElement)if(has(n,prefix))return n;
      return null;
    };
    const visible=node=>{
      if(!node?.isConnected)return false;
      for(let n=node;n;n=n.parentElement) {
        const s=getComputedStyle(n),aria=n.getAttribute('aria-hidden');
        if(n.hasAttribute('hidden')||n.hasAttribute('inert')||(aria!==null&&aria!=='false')||
          s.display==='none'||['hidden','collapse'].includes(s.visibility)||s.contentVisibility==='hidden'||
          (s.opacity!==undefined&&s.opacity!==''&&Number(s.opacity)===0))return false;
      }
      return true;
    };
    const disabled=node=>node.hasAttribute('disabled')||node.disabled===true||
      (node.hasAttribute('aria-disabled')&&node.getAttribute('aria-disabled')!=='false')||
      node.closest('fieldset[disabled]')!==null;
    const only=(root,selector,code)=>{
      const nodes=list(root,selector);require(nodes.length===1&&visible(nodes[0]),code);return nodes[0];
    };
    const children=(node,allowed,hidden=[])=>{
      require(Array.from(node.childNodes).every(n=>n.nodeType===8||
        (n.nodeType===3&&!n.textContent.trim())||(n.nodeType===1&&(allowed.includes(n)||hidden.includes(n)))),
      'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
      require(allowed.every(n=>n.parentElement===node&&visible(n)),'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
      require(hidden.every(n=>n.parentElement===node),'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
    };
    const role=(node,tag,prefix)=>{
      require(node?.localName===tag&&has(node,prefix)&&visible(node),'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
      return node;
    };
    const textOnly=node=>require(node.children.length===0,'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
    require(!list(doc,'[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open]').some(visible)&&
      !list(doc,'iframe').some(n=>/captcha|challenge/i.test(n.getAttribute('src')??'')),
      'POE_ATTACHMENT_PAGE_BLOCKED');
    const root=only(doc,'main','POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
    const headings=list(root,'h2').filter(n=>!ancestor(n,'ChatMessage_chatMessage__')&&visible(n));
    require(headings.length===1&&headings[0].textContent.trim()==='GPT-5.4-Nano','POE_ATTACHMENT_BOT_CHANGED');
    const input=only(root,'textarea[placeholder="Message"]','POE_ATTACHMENT_CONTROL_UNAVAILABLE');
    require(!disabled(input)&&!input.hasAttribute('readonly'),'POE_ATTACHMENT_CONTROL_UNAVAILABLE');
    const checkQuestion=()=>require(input.value===(withQuestion?a.expected_question:''),
      withQuestion?'POE_ATTACHMENT_QUESTION_MISMATCH':'POE_ATTACHMENT_DRAFT_NOT_EMPTY');
    checkQuestion();
    const wrappers=[];
    for(let n=input.parentElement;n&&n!==root;n=n.parentElement)if(has(n,'GrowingTextArea_growWrap__'))wrappers.push(n);
    require(wrappers.length===1&&has(wrappers[0],'ChatMessageInputContainer_textArea__')&&
      !ancestor(wrappers[0],'ChatMessage_chatMessage__'),'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
    const wrapper=role(wrappers[0],'div','GrowingTextArea_growWrap__');
    const checkMirror=()=>{
      // Observed with two selected files and explicit draft text on 2026-09-08.
      // This observed DOM attribute is a second UI readback, not upload evidence.
      if(withQuestion)require(wrapper.getAttribute('data-replicated-value')===a.expected_question,
        'POE_ATTACHMENT_QUESTION_UNSETTLED');
    };
    checkMirror();
    const currentUi=n=>!ancestor(n,'ChatMessage_chatMessage__');
    require(![root,...list(root,'progress,[role="progressbar"],[aria-busy]')].filter(currentUi).some(n=>
      n.localName==='progress'||n.getAttribute('role')==='progressbar'||
      (n.hasAttribute('aria-busy')&&n.getAttribute('aria-busy')!=='false'))&&
      !list(root,'[role="alert"],[role="status"],[aria-live]').filter(currentUi).some(n=>visible(n)&&n.textContent.trim()),
      'POE_ATTACHMENT_STATE_UNSETTLED');
    const send=only(root,'button[aria-label="Send message"]','POE_ATTACHMENT_CONTROL_UNAVAILABLE');
    const select=only(root,'button[aria-label="Select attachment"]','POE_ATTACHMENT_CONTROL_UNAVAILABLE');
    const uploads=list(doc,'input[type="file"]');
    require(!disabled(select)&&uploads.length===1&&!disabled(uploads[0])&&
      uploads[0].hasAttribute('multiple')&&uploads[0].getAttribute('accept')===null,
      'POE_ATTACHMENT_CONTROL_UNAVAILABLE');
    // Do not read input.files, choose files, click controls or change any DOM.
    const strips=list(wrapper,'[class]').filter(n=>has(n,'ChatMessageInputAttachments_container__'));
    require(strips.length<=1,'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
    const strip=strips.length?role(strips[0],'div','ChatMessageInputAttachments_container__'):null;
    // Observed on the empty and populated Nano composer: an empty text-sizing div.
    // Only this known invisible sibling is permitted; unknown children still fail.
    const mirrors=Array.from(wrapper.children).filter(n=>has(n,'GrowingTextArea_hidden__'));
    require(mirrors.length<=1&&mirrors.every(n=>n.localName==='div'&&n.classList.length===1&&
      n.childNodes.length===0&&n.getAttribute('role')===null&&!n.hasAttribute('aria-live')&&
      !n.hasAttribute('aria-busy')&&getComputedStyle(n).visibility==='hidden'),
      'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
    children(wrapper,strip?[input,strip]:[input],mirrors);
    const cards=strip?Array.from(strip.children):[];
    if(strip)children(strip,cards);
    require(cards.length===expected.length,'POE_ATTACHMENT_COUNT_MISMATCH');
    let roundedSizes=0,thumbnails=0;
    for(let i=0;i<cards.length;i++) {
      const card=role(cards[i],'div','ChatMessageInputAttachments_attachment__'),f=expected[i];
      require(has(card,'Dismissable_dismissableContainer__'),'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
      const [info,remove]=Array.from(card.children);
      role(remove,'button','Dismissable_dismissButton__');
      children(card,[info,remove]);
      if(f.mime==='image/png') {
        role(info,'img','FileInfo_image__');children(info,[]);
        require(info.getAttribute('alt')===f.name,'POE_ATTACHMENT_NAME_MISMATCH');
        require(/^blob:https:\/\/poe\.com\/[0-9a-f-]{36}$/.test(info.getAttribute('src')??''),'POE_ATTACHMENT_IMAGE_SOURCE_UNVERIFIED');
        require(info.complete===true,'POE_ATTACHMENT_STATE_UNSETTLED');
        require(info.naturalWidth===f.width&&info.naturalHeight===f.height,'POE_ATTACHMENT_IMAGE_DIMENSIONS_UNVERIFIED');
        thumbnails++;
      } else {
        role(info,'div','FileInfo_fileInfo__');
        const [icon,pane]=Array.from(info.children);
        role(icon,'img','FileInfo_fileTypePreviewIcon__');role(pane,'div','FileInfo_textPane__');
        children(info,[icon,pane]);
        const [title,metadata]=Array.from(pane.children);
        role(title,'div','FileInfo_title__');role(metadata,'div','FileInfo_metadata__');children(pane,[title,metadata]);
        textOnly(title);
        require(title.textContent===f.name&&icon.getAttribute('alt')===f.name,'POE_ATTACHMENT_NAME_MISMATCH');
        require(metadata.children.length===1,'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
        const type=role(metadata.children[0],'span','FileInfo_fileType__');textOnly(type);
        const label=f.mime==='application/pdf'?'PDF':'TXT';
        require(type.textContent===label,'POE_ATTACHMENT_TYPE_MISMATCH');
        const size=new RegExp('^'+label+' · ([1-9][0-9]*) byte$').exec(metadata.textContent);
        if(f.mime==='text/plain'&&f.size===65536&&metadata.textContent==='TXT · 66 kB'||
            f.mime==='text/plain'&&f.size===32768&&metadata.textContent==='TXT · 33 kB'||
            f.mime==='application/pdf'&&(f.size===1805||f.size===1929||f.size===1933)&&metadata.textContent==='PDF · 2 kB'||
            f.mime==='application/pdf'&&f.size===65536&&metadata.textContent==='PDF · 66 kB') {
          // Observed TXT: 64 KiB/66 kB, 32 KiB/33 kB; PDF: 1805/1929/1933 bytes/2 kB, 64 KiB/66 kB.
          // These are known display pairs, not a general rounding algorithm.
          roundedSizes++;
        } else {
          require(size!==null&&integer(Number(size[1]),1,65536),'POE_ATTACHMENT_SIZE_UNVERIFIED');
          require(Number(size[1])===f.size,'POE_ATTACHMENT_SIZE_MISMATCH');
        }
      }
      require(!disabled(remove),'POE_ATTACHMENT_REMOVE_UNAVAILABLE');
      require(remove.textContent.trim()===''&&!remove.getAttribute('aria-label')&&!remove.getAttribute('title'),
        'POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
      const svg=role(remove.children[0],'svg','Dismissable_icon__');children(remove,[svg]);
      require(svg.children.length===1&&svg.children[0].localName==='path','POE_ATTACHMENT_LAYOUT_UNRECOGNIZED');
      children(svg,[svg.children[0]]);children(svg.children[0],[]);
    }
    const enabled=!disabled(send);
    require(enabled===(cards.length>0),'POE_ATTACHMENT_STATE_UNSETTLED');
    require(document===doc&&location.href===a.target_url&&input.isConnected&&wrapper.isConnected,
      'POE_ATTACHMENT_PAGE_CHANGED');
    if(withQuestion){checkQuestion();checkMirror();}
    const code=thumbnails?(withQuestion?'POE_ATTACHMENT_QUESTION_UI_MATCH_PNG_THUMBNAIL':'POE_ATTACHMENT_UI_MATCH_PNG_THUMBNAIL'):
      withQuestion?(roundedSizes?'POE_ATTACHMENT_QUESTION_UI_MATCH_ROUNDED_SIZE':'POE_ATTACHMENT_QUESTION_UI_MATCH'):
      roundedSizes?'POE_ATTACHMENT_UI_MATCH_ROUNDED_SIZE':cards.length?'POE_ATTACHMENT_UI_MATCH':'POE_ATTACHMENT_UI_EMPTY';
    return {...base,ok:true,code,
      draft_state:withQuestion?'matching_question_and_files':cards.length?'matching_files':'empty',visible_files:cards.length,
      exact_metadata_match:roundedSizes===0&&thumbnails===0,send_control_enabled:enabled,
      ...(thumbnails?{thumbnail_files:thumbnails}:{}),
      ...(withQuestion?{question_matched:true}:{}),
      ...(roundedSizes?{rounded_size_files:roundedSizes}:{})};
  } catch(e) {
    return {...base,ok:false,code:errors.has(e)?e.message:'POE_ATTACHMENT_INSPECTION_FAILED',draft_state:'unknown'};
  }
}

// A rounded label remains UI evidence only. Callers must independently retain
// the committed original-byte selection and its frozen manifest binding.
export function attachmentDraftUiMatches(ui,manifest,question=false) {
  if(!ui||!Array.isArray(manifest?.files))return false;
  const rounded=Object.hasOwn(ui,'rounded_size_files')?ui.rounded_size_files:0;
  const thumbnails=Object.hasOwn(ui,'thumbnail_files')?ui.thumbnail_files:0;
  const png=manifest.files.length===1&&manifest.files[0].mime==='image/png';
  if(thumbnails!==(png?1:0)||!png&&Object.hasOwn(ui,'thumbnail_files')||png&&Object.hasOwn(ui,'rounded_size_files'))return false;
  if(!Number.isSafeInteger(rounded)||rounded<0||rounded>manifest.files.filter(f=>
    f.mime==='text/plain'&&(f.size===65536||f.size===32768)||f.mime==='application/pdf'&&(f.size===1805||f.size===1929||f.size===1933||f.size===65536)).length||
    rounded===0&&Object.hasOwn(ui,'rounded_size_files'))return false;
  const expected={mode:question?'poe_attachment_question_ui_inspection':'poe_attachment_ui_inspection',
    poe_send_enabled:false,upload_verified:false,file_bytes_verified:false,context_verified:false,ok:true,
    code:(question?'POE_ATTACHMENT_QUESTION_UI_MATCH':'POE_ATTACHMENT_UI_MATCH')+(thumbnails?'_PNG_THUMBNAIL':rounded?'_ROUNDED_SIZE':''),
    draft_state:question?'matching_question_and_files':'matching_files',visible_files:manifest.files.length,
    exact_metadata_match:rounded===0&&thumbnails===0,send_control_enabled:true,
    ...(thumbnails?{thumbnail_files:thumbnails}:{}),
    ...(question?{question_matched:true}:{}),...(rounded?{rounded_size_files:rounded}:{})};
  return Object.keys(ui).length===Object.keys(expected).length&&Object.keys(expected).every(k=>Object.hasOwn(ui,k)&&ui[k]===expected[k]);
}
