import {poeTextDom} from './poe-text-dom.mjs';
import {poeAttachmentAnswerDom} from './poe-attachment-answer-dom.mjs';
import {validAttachmentFollowup} from './attachment-followup-contract.mjs';
import {readAttachmentPlainText} from './attachment-plain-text.mjs';

const canonical=v=>JSON.stringify(v,(_,item)=>item&&typeof item==='object'&&!Array.isArray(item)?
  Object.fromEntries(Object.keys(item).sort().map(k=>[k,item[k]])):item);
const sha=async v=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(canonical(v)))))
  .map(n=>n.toString(16).padStart(2,'0')).join('');
const require=(v,code='POE_ATTACHMENT_FOLLOWUP_HISTORY_CHANGED')=>{if(!v)throw Object.assign(new Error(code),{code});};

export async function poeAttachmentFollowupDom(action,args) {
  try {
    const link=args?.attachment_followup;
    require(validAttachmentFollowup(link,args),'POE_ATTACHMENT_FOLLOWUP_JOB_INVALID');
    const manifestHash=await sha(link.manifest),historyHash=await sha(args.history);
    const guard=()=>{
      require(location.href===link.chat_url,'POE_ATTACHMENT_FOLLOWUP_PAGE_CHANGED');
      const doc=document,root=doc.querySelector('main');require(root);
      const all=()=>Array.from(root.querySelectorAll('[class]')).filter(e=>Array.from(e.classList)
        .some(k=>k.startsWith('ChatMessage_chatMessage__')));
      const rows=all(),count=args.history.length*2;
      require(rows.length>=count&&rows.length<=(action==='observe'?count+2:count)&&
        rows.every(r=>r.matches('.ChatMessage_chatMessage__xkgHx')));
      const visible=node=>{for(let n=node;n;n=n.parentElement){const s=getComputedStyle(n);
        if(n.hasAttribute('hidden')||n.hasAttribute('inert')||n.getAttribute('aria-hidden')==='true'||
          s.display==='none'||s.visibility==='hidden'||s.visibility==='collapse'||s.contentVisibility==='hidden')return false;
      }return node.isConnected;};
      const state=globalThis.__feishuPoeOwnerTextV1?.[args.task_id];
      const ownedPanel=state?.panelOpening===true&&state.target===args.target_url?state.panel:null;
      const inspect=()=>poeAttachmentAnswerDom({chat_url:link.chat_url,question:link.question,manifest:link.manifest,
        prior:{user_message_id:link.ui.user_message_id,assistant_message_id:link.ui.assistant_message_id,answer:link.ui.answer}},
        {historyRows:count,ownedPanel},Object.hasOwn(link.ui,'png_source'));
      const ui=inspect();require(ui.ok===true&&ui.complete===true&&canonical(ui)===canonical(link.ui),
        ui.ok===false?ui.code:'POE_ATTACHMENT_FOLLOWUP_ORIGIN_CHANGED');
      // Only the first user row may contain the original frozen attachments.
      // Completed continuation answers use the same narrow grammar as the origin.
      // A verified collapsed header is not part of the answer or its history hash.
      const messageTexts=new Map([[link.ui.user_message_id,link.question],[link.ui.assistant_message_id,ui.answer]]);
      for(let i=2;i<rows.length;i++) {
        const row=rows[i];require(visible(row)&&!row.querySelector('[class*="Attachments_"],[class*="FileInfo_"],input[type="file"]'));
        if(row.getAttribute('data-complete')!=='true')continue;
        const texts=row.querySelectorAll('.Message_selectableText__SQ8WH');
        require(texts.length===1&&visible(texts[0]));
        const parsed=readAttachmentPlainText(texts[0],i%2===1);
        require(parsed.ok,'POE_ATTACHMENT_FOLLOWUP_LAYOUT_UNRECOGNIZED');
        messageTexts.set(row.id,parsed.text);
        if(i%2===1){const names=row.querySelectorAll('[class^="BotHeader_name__"]');
          require(names.length===1&&names[0].textContent==='GPT-5.4-Nano');}
      }
      const strips=root.querySelectorAll('[class*="Attachments_attachments__"],[class*="FileInfo_fileInfo__"],[class*="FileInfo_interactiveImage__"]');
      require(Array.from(strips).every(n=>rows[0].contains(n)));
      require(Array.from(root.querySelectorAll('input[type="file"]')).every(n=>!n.files?.length));
      const signature=rows.map(r=>r.outerHTML).join('\n');require(signature.length<400000);
      const evidence={format:link.capability,origin_task_id:link.origin_task_id,origin_sha256:link.origin_sha256,
        manifest_sha256:manifestHash,history_hash:historyHash,ui};
      if(link.format==='attachment_text_followup_v2')Object.assign(evidence,
        {binding_id:link.binding_id,binding_sha256:link.binding_sha256,binding_generation:1});
      return {evidence,texts:messageTexts,
        recheck:()=>{require(document===doc&&doc.querySelector('main')===root&&location.href===link.chat_url&&
          all().map(r=>r.outerHTML).join('\n')===signature,'POE_ATTACHMENT_FOLLOWUP_PAGE_CHANGED');
          require(canonical(inspect())===canonical(ui),'POE_ATTACHMENT_FOLLOWUP_ORIGIN_CHANGED');}};
    };
    // poeTextDom intentionally normalizes unexpected exceptions. Preserve only
    // failures from our own guard (including its post-hash consistency check).
    let guardFailure=null;
    const capture=fn=>(...values)=>{try{return fn(...values);}catch(error){guardFailure=error;throw error;}};
    const guarded=capture(()=>{const checked=guard();return {...checked,recheck:capture(checked.recheck)};});
    const result=await poeTextDom(action,args,guarded);
    if(guardFailure)throw guardFailure;
    return result;
  }catch(e){return {ok:false,code:/^POE_[A-Z0-9_]{1,59}$/.test(e?.code)?e.code:'POE_ATTACHMENT_FOLLOWUP_DOM_CHANGED'};}
}

export function installAttachmentFollowupDom() {
  globalThis.__feishuPoeAttachmentFollowupV1=poeAttachmentFollowupDom;
  return {ok:true,capability:'poe_attachment_followup_v1'};
}
