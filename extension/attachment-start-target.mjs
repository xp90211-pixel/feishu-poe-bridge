// Fixed business formats and a task target, never a script or popup request.
export const PNG_START_URL='https://poe.com/GPT-5.4-Nano';
export const ATTACHMENT_START_PROFILES=Object.freeze({'connect-png-attachment':'png_single_v1',
  'connect-txt-attachment':'txt_v1','connect-pdf-attachment':'pdf_single_v1'});
export function validAttachmentStartTarget(target){
  const keys=['tab_id','url','task_id','case_id','case_sha256'];
  return target!==null&&typeof target==='object'&&!Array.isArray(target)&&
    Object.keys(target).length===keys.length&&keys.every(key=>Object.hasOwn(target,key))&&
    Number.isInteger(target.tab_id)&&target.tab_id>0&&target.tab_id<2147483648&&target.url===PNG_START_URL&&
    ['task_id','case_id'].every(key=>typeof target[key]==='string'&&/^[0-9a-f]{32}$/.test(target[key]))&&
    typeof target.case_sha256==='string'&&/^[0-9a-f]{64}$/.test(target.case_sha256);
}
export const validPngStartTarget=validAttachmentStartTarget;
