import {readFileSync} from 'node:fs';
import {createContext,runInContext} from 'node:vm';
import {parseHTML} from 'linkedom';
import {attachmentDigest,attachmentCanonical} from '../extension/attachment-transfer.mjs';
import {fixture,encode} from './attachment_preview_fixture.mjs';

export const pageBundle=readFileSync(new URL('../extension/attachment-page-bundle.js',import.meta.url),'utf8');
export async function pageFixture({contents,history=[],documentHtml,fileConstructor=File,cryptoApi=crypto,autoInstall=true,realTime=false}={}) {
  const f=await fixture(contents),listeners=new Map();
  if(realTime) {
    const timers=new Map();
    f.time={get wall(){return Date.now();},get mono(){return performance.now();},timers,
      schedule:(fn,ms)=>{const id=setTimeout(()=>{timers.delete(id);fn();},ms);timers.set(id,true);return id;},
      unschedule:id=>{clearTimeout(id);timers.delete(id);}};
    f.offer.deadline_ms=Date.now()+30000;f.frames[0].deadline_ms=f.offer.deadline_ms;
  }
  const {document}=parseHTML(documentHtml||'<html><body><main><p>New chat</p><h2>GPT-5.4-Nano</h2><section id="messages"></section>'+
    '<div class="GrowingTextArea_growWrap__fixture ChatMessageInputContainer_textArea__fixture">'+
    '<textarea placeholder="Message"></textarea></div><button aria-label="Select attachment"></button>'+
    '<button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
  const job={...f.job,question:'只读取测试附件。',history,history_sha256:await attachmentDigest(encode(attachmentCanonical(history)))};
  if(history.length)job.target_url='https://poe.com/chat/synthetic1234';
  const location={href:job.target_url};
  class FixtureDate extends Date {static now(){return f.time.wall;}}
  const context=createContext({document,location,File:fileConstructor,TextEncoder,TextDecoder,ArrayBuffer,Uint8Array,SharedArrayBuffer,
    AbortController,crypto:cryptoApi,Date:FixtureDate,performance:{now:()=>f.time.mono},atob,btoa,
    setTimeout:f.time.schedule,clearTimeout:f.time.unschedule,
    getComputedStyle:node=>({display:node.style.display||'block',visibility:node.style.visibility||'visible',opacity:node.style.opacity||'1'}),
    addEventListener:(type,fn)=>{if(!listeners.has(type))listeners.set(type,new Set());listeners.get(type).add(fn);},
    removeEventListener:(type,fn)=>listeners.get(type)?.delete(fn)});
  const install=()=>JSON.parse(JSON.stringify(runInContext(pageBundle,context)));
  const installed=autoInstall?install():null;let sequence=0;const channel='9'.repeat(32);
  const dispatch=async request=>{
    context.fixtureJson=JSON.stringify(request);
    return JSON.parse(JSON.stringify(await runInContext('globalThis.__feishuPoeAttachmentPageV1.dispatch(JSON.parse(fixtureJson))',context)));
  };
  const call=(action,fields={})=>dispatch({v:1,action,channel,seq:++sequence,...fields});
  const start=()=>call('start',{offer:f.offer,job});
  const transfer=async()=>{for(const frame of f.frames){const result=await call('frame',{frame});if(!result.ok)throw new Error(result.code);}};
  const intent=async()=>{
    let result;
    const deadline=Date.now()+3000;
    while(Date.now()<deadline){result=await call('take_intent');if(!result.ok||result.available)return result;
      await new Promise(resolve=>setImmediate(resolve));}
    throw new Error('PAGE_FIXTURE_INTENT_TIMEOUT');
  };
  const receipt=()=>({ok:true,code:'ATTACHMENT_UPLOAD_INTENT_RECORDED',intent_id:'8'.repeat(32),context_id:f.offer.context_id,
    manifest_sha256:f.offer.manifest_sha256,deadline_ms:f.offer.deadline_ms,file_selection_enabled:false,
    poe_send_enabled:false,upload_verified:false});
  return {...f,job,document,location,context,listeners,installed,install,dispatch,call,start,transfer,intent,receipt,
    event:type=>{for(const fn of [...(listeners.get(type)||[])])fn();}};
}
