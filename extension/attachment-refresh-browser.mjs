// Independent read-only inspection. Never retarget an existing follow-up job.
import {attachmentCanonical as canonical} from './attachment-transfer.mjs';
import {validAttachmentFollowup} from './attachment-followup-contract.mjs';
const exact=(v,keys)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k));
const fail=code=>{throw Object.assign(new Error(code),{code});};
const doc=v=>typeof v==='string'&&/^[a-zA-Z0-9-]{1,80}$/.test(v);
const hex=(v,n)=>typeof v==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(v);
const uuid=v=>typeof v==='string'&&/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(v);
export const REFRESH_ACTION='inspect-attachment-refresh';
export const REFRESH_MODE='attachment_idle_refresh_inspection';
export const REFRESH_CAPABILITY='attachment_idle_refresh_inspection_v1';
export const REFRESH_PAGE_CODE='ATTACHMENT_REFRESH_PAGE_RECORDED';

export function validRefreshParams(p){
  return exact(p,['refresh_id','origin_task_id','review_sha256','tab_id','url'])&&hex(p.refresh_id,32)&&
    hex(p.origin_task_id,32)&&p.refresh_id!==p.origin_task_id&&hex(p.review_sha256,64)&&
    Number.isInteger(p.tab_id)&&p.tab_id>0&&p.tab_id<=2147483647&&
    typeof p.url==='string'&&/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(p.url);
}

export function validRefreshJob(job,command,now){
  const p=command.params,a=job?.args,link=a?.attachment_followup;
  return validRefreshParams(p)&&exact(job,['refresh_id','origin_task_id','command_id','expires_ms',
    'review_sha256','tab_id','old_document_id','args'])&&uuid(job.command_id)&&job.command_id===command.id&&
    job.refresh_id===p.refresh_id&&job.origin_task_id===p.origin_task_id&&job.review_sha256===p.review_sha256&&
    job.tab_id===p.tab_id&&doc(job.old_document_id)&&Number.isSafeInteger(job.expires_ms)&&
    job.expires_ms>now&&job.expires_ms<=now+90000&&
    exact(a,['task_id','question','target_url','history','attachment_followup'])&&a.task_id===p.refresh_id&&
    a.question==='Inspect completed attachment history only.'&&a.target_url===p.url&&
    Array.isArray(a.history)&&a.history.length>=1&&a.history.length<10&&
    validAttachmentFollowup(link,a)&&link.format==='attachment_text_followup_v1'&&
    link.origin_task_id===p.origin_task_id&&link.tab_id===p.tab_id&&link.document_id===job.old_document_id&&
    link.manifest.files.length===1&&(['text/plain','application/pdf'].includes(link.manifest.files[0]?.mime)||
      link.manifest.files[0]?.mime==='image/png'&&exact(link.ui.png_source,['format','id'])===true&&
      link.ui.png_source.format==='poe_png_source_v1'&&hex(link.ui.png_source.id,64));
}

const hash=async value=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(canonical(value)))))
  .map(n=>n.toString(16).padStart(2,'0')).join('');

export async function inspectAttachmentRefresh(chromeAPI,job,current=()=>{}){
  const tabId=job.tab_id;
  const checkTab=async()=>{
    current();
    const tab=await chromeAPI.tabs.get(tabId);
    current();
    if(!tab||tab.id!==tabId||tab.url!==job.args.target_url||tab.pendingUrl||tab.incognito||tab.status!=='complete')
      fail('ATTACHMENT_REFRESH_PAGE_CHANGED');
  };
  await checkTab();
  const loaded=await chromeAPI.scripting.executeScript({target:{tabId,frameIds:[0]},world:'ISOLATED',files:['attachment-followup-bundle.js']});
  current();
  if(loaded.length!==1||loaded[0].frameId!==0||!doc(loaded[0].documentId)||loaded[0].documentId===job.old_document_id||loaded[0].result?.ok!==true)
    fail('ATTACHMENT_REFRESH_NEW_DOCUMENT_REQUIRED');
  const documentId=loaded[0].documentId;
  const values=await chromeAPI.scripting.executeScript({target:{tabId,documentIds:[documentId]},world:'ISOLATED',
    func:async args=>globalThis.__feishuPoeAttachmentFollowupV1('inspect',args),args:[job.args]});
  current();
  if(values.length!==1||values[0].frameId!==0||values[0].documentId!==documentId)fail('POE_DOCUMENT_CHANGED');
  const value=values[0].result;
  if(value?.ok===false&&typeof value.code==='string'&&/^[A-Z][A-Z0-9_]{0,63}$/.test(value.code))fail(value.code);
  if(!exact(value,['ok','target_url','history_hash','empty_draft','attachment_evidence'])||value.ok!==true||value.empty_draft!==true||
    value.target_url!==job.args.target_url||value.history_hash!==await hash(job.args.history))fail('ATTACHMENT_REFRESH_PAGE_EVIDENCE_INVALID');
  const link=job.args.attachment_followup;
  const expected={format:link.capability,origin_task_id:link.origin_task_id,origin_sha256:link.origin_sha256,
    manifest_sha256:await hash(link.manifest),history_hash:value.history_hash,ui:link.ui};
  if(canonical(value.attachment_evidence)!==canonical(expected))fail('ATTACHMENT_REFRESH_PAGE_EVIDENCE_INVALID');
  await checkTab();
  // Verify the same document still exists after hashes and tab reads. Fixed read only.
  const final=await chromeAPI.scripting.executeScript({target:{tabId,documentIds:[documentId]},world:'ISOLATED',
    func:async args=>globalThis.__feishuPoeAttachmentFollowupV1('inspect',args),args:[job.args]});
  current();
  if(final.length!==1||final[0].frameId!==0||final[0].documentId!==documentId||canonical(final[0].result)!==canonical(value))
    fail('ATTACHMENT_REFRESH_PAGE_CHANGED');
  return {document_id:documentId,frame_id:0,tab_id:tabId,target_url:value.target_url,
    history_hash:value.history_hash,empty_draft:true,attachment_evidence:value.attachment_evidence};
}
