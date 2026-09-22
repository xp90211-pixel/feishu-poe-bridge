// Bounded JSON messages shared by the inactive page endpoint and its router.
export const ATTACHMENT_PAGE_KEY='__feishuPoeAttachmentPageV1';
export const ATTACHMENT_PAGE_VERSION='attachment_page_preview_v1';
export const ATTACHMENT_SELECTION_PAGE_VERSION='attachment_selection_page_preview_v1';
const errors=new WeakSet();
export function pageError(code){const error=Object.assign(new Error(code),{code});errors.add(error);return error;}
export function pageRequire(value,code){if(!value)throw pageError(code);}
export function pageDiagnostic(error){return errors.has(error)?error.code:'ATTACHMENT_PAGE_FAILED';}
export const pageHex=(value,length)=>typeof value==='string'&&new RegExp(`^[0-9a-f]{${length}}$`).test(value);
export const pageExact=(value,keys)=>value!==null&&typeof value==='object'&&!Array.isArray(value)&&
  Object.getPrototypeOf(value)===Object.prototype&&Object.keys(value).length===keys.length&&keys.every(k=>Object.hasOwn(value,k));
export function pageCopy(value) {
  let bytes=0;
  const add=n=>{bytes+=n;pageRequire(bytes<=32768,'ATTACHMENT_PAGE_MESSAGE_TOO_LARGE');};
  const string=value=>{
    pageRequire(value.length<=32768&&!/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(value),
      'ATTACHMENT_PAGE_JSON_INVALID');
    add(new TextEncoder().encode(JSON.stringify(value)).length);return value;
  };
  const copy=(value,depth)=>{
    pageRequire(depth<=8,'ATTACHMENT_PAGE_JSON_INVALID');
    if(typeof value==='string')return string(value);
    if(value===null||typeof value==='boolean'||typeof value==='number'&&Number.isFinite(value)) {
      add(JSON.stringify(value).length);return value;
    }
    pageRequire(value!==null&&typeof value==='object'&&Object.getOwnPropertySymbols(value).length===0,'ATTACHMENT_PAGE_JSON_INVALID');
    const array=Array.isArray(value);
    pageRequire(Object.getPrototypeOf(value)===(array?Array.prototype:Object.prototype),'ATTACHMENT_PAGE_JSON_INVALID');
    const descriptors=Object.getOwnPropertyDescriptors(value),keys=Object.keys(descriptors).filter(k=>!(array&&k==='length'));
    pageRequire(keys.length<=(array?128:32),'ATTACHMENT_PAGE_JSON_INVALID');
    if(array)pageRequire(value.length===keys.length&&keys.every((k,i)=>k===String(i)),'ATTACHMENT_PAGE_JSON_INVALID');
    add(2+Math.max(0,keys.length-1));
    const values=keys.map(key=>{
      const d=descriptors[key];pageRequire(d.enumerable&&Object.hasOwn(d,'value'),'ATTACHMENT_PAGE_JSON_INVALID');
      if(!array){string(key);add(1);}return [key,copy(d.value,depth+1)];
    });
    return array?values.map(v=>v[1]):Object.fromEntries(values);
  };
  return copy(value,0);
}
export function pageContext(value) {
  const keys=['tab_id','document_id','target_url','history_sha256'];
  pageRequire(pageExact(value,keys)&&Number.isInteger(value.tab_id)&&value.tab_id>0&&value.tab_id<=2147483647&&
    typeof value.document_id==='string'&&/^[a-zA-Z0-9-]{1,80}$/.test(value.document_id)&&
    typeof value.target_url==='string'&&(value.target_url==='https://poe.com/GPT-5.4-Nano'||
    /^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(value.target_url))&&pageHex(value.history_sha256,64),
    'ATTACHMENT_PAGE_CONTEXT_INVALID');
  return Object.fromEntries(keys.map(k=>[k,value[k]]));
}
