// Fixed local bundle only; no arbitrary script, upload, or URL navigation.
export async function invokeAttachmentFollowup(chromeAPI,tabId,documentId,action,args) {
  const link=args.attachment_followup;
  if(tabId!==link.tab_id||documentId!==null&&documentId!==link.document_id)
    throw Object.assign(new Error('POE_DOCUMENT_CHANGED'),{code:'POE_DOCUMENT_CHANGED'});
  const target={tabId,documentIds:[link.document_id]};
  const loaded=await chromeAPI.scripting.executeScript({target,world:'ISOLATED',files:['attachment-followup-bundle.js']});
  if(loaded.length!==1||loaded[0].frameId!==0||loaded[0].documentId!==link.document_id||loaded[0].result?.ok!==true)
    throw Object.assign(new Error('POE_DOCUMENT_CHANGED'),{code:'POE_DOCUMENT_CHANGED'});
  const values=await chromeAPI.scripting.executeScript({target,world:'ISOLATED',
    func:async(action,args)=>globalThis.__feishuPoeAttachmentFollowupV1(action,args),args:[action,args]});
  if(values.length!==1||values[0].frameId!==0||values[0].documentId!==link.document_id)
    throw Object.assign(new Error('POE_DOCUMENT_CHANGED'),{code:'POE_DOCUMENT_CHANGED'});
  return {documentId:values[0].documentId,result:values[0].result};
}
