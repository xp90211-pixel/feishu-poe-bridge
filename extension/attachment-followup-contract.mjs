const exact=(v,keys)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k));
const hex=(v,n)=>typeof v==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(v);
export function validAttachmentFollowup(link,job) {
  const refreshed=link?.format==='attachment_text_followup_v2';
  return exact(link,['format','capability','opt_in_sha256','origin_task_id','origin_sha256','session_id','history',
    'chat_url','document_id','tab_id','manifest','question','ui',...(refreshed?['binding_id','binding_sha256','binding_generation']:[])])&&
    (refreshed?link.capability==='poe_attachment_followup_v2'&&hex(link.binding_id,32)&&hex(link.binding_sha256,64)&&link.binding_generation===1:
      link.format==='attachment_text_followup_v1'&&link.capability==='poe_attachment_followup_v1')&&hex(link.opt_in_sha256,64)&&hex(link.origin_task_id,32)&&
    hex(link.origin_sha256,64)&&hex(link.session_id,32)&&link.origin_task_id!==job.task_id&&
    typeof link.document_id==='string'&&/^[a-zA-Z0-9-]{1,80}$/.test(link.document_id)&&
    Number.isInteger(link.tab_id)&&link.tab_id>0&&link.tab_id<=2147483647&&job.history.length>0&&
    Array.isArray(link.history)&&link.history.length===job.history.length&&link.history.every((t,i)=>
      exact(t,['user_message_id','assistant_message_id','question_hash','answer_hash'])&&
      Object.keys(t).every(k=>t[k]===job.history[i][k]))&&link.chat_url===job.target_url&&
    typeof link.question==='string'&&!!link.question.trim()&&Array.from(link.question).length<=2000&&
    exact(link.manifest,['files','total_bytes','chunk_bytes'])&&Array.isArray(link.manifest.files)&&
    link.manifest.files.length>=1&&link.manifest.files.length<=3&&link.manifest.chunk_bytes===16384&&
    link.ui?.mode==='poe_attachment_answer_inspection'&&link.ui?.complete===true&&link.ui?.chat_url===job.target_url&&
    link.ui?.user_message_id===job.history[0].user_message_id&&link.ui?.assistant_message_id===job.history[0].assistant_message_id;
}
