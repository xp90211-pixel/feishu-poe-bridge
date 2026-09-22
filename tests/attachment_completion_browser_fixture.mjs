import {readFileSync} from 'node:fs';
import {createContext,runInContext} from 'node:vm';
import {flowFixture} from './attachment_completion_flow_fixture.mjs';
import {postAnswer} from './attachment_completion_fixture.mjs';
import {Signal} from './attachment_preview_fixture.mjs';
import {AttachmentCompletionBrowserClient} from '../extension/attachment-completion-browser-client.mjs';
import {attachmentCanonical,attachmentDigest} from '../extension/attachment-transfer.mjs';

export const completionBundle=readFileSync(new URL('../extension/attachment-completion-bundle.js',import.meta.url),'utf8');
export async function completionBrowserFixture({delayAnswer=0,contents,post=postAnswer,nativeCheckboxEvents=true,...extra}={}){
  const f=await flowFixture({contents,nativeCheckboxEvents}),calls=[],timers=new Set();let hook=null,tabHook=null,answerTimer=null;
  const schedule=(fn,ms)=>{const timer=setTimeout(()=>{timers.delete(timer);fn();},ms);timers.add(timer);return timer;};
  const unschedule=timer=>{clearTimeout(timer);timers.delete(timer);};
  const location=globalThis.location,job={...f.job,...f.context,history:[]};
  const context=createContext({document:f.document,location,TextEncoder,TextDecoder,ArrayBuffer,Uint8Array,SharedArrayBuffer,
    AbortController,crypto,Date,performance,atob,btoa,File,Blob,URL,...f.native.realm,
    HTMLTextAreaElement:f.window.HTMLTextAreaElement,HTMLSelectElement:f.window.HTMLSelectElement,
    getComputedStyle:globalThis.getComputedStyle,setTimeout:schedule,clearTimeout:unschedule});
  f.send.addEventListener('click',()=>{
    if(delayAnswer)answerTimer=schedule(()=>{answerTimer=null;post(f,f.manifest.files,f.job.question);},delayAnswer);
    else post(f,f.manifest.files,f.job.question);
  });
  const chromeAPI={tabs:{get:async id=>tabHook?tabHook(id):({id,url:location.href,status:'complete'})},
    scripting:{executeScript:async details=>{
      calls.push(details);
      const execute=async()=>{
        let result;
        if(details.files){if(details.files[0]!=='attachment-completion-bundle.js')throw Error('unexpected bundle');result=runInContext(completionBundle,context);}
        else {
          context.argsJson=JSON.stringify(details.args||[]);
          result=await runInContext('('+details.func.toString()+')(...JSON.parse(argsJson))',context);
        }
        return [{frameId:0,documentId:f.context.document_id,result:JSON.parse(JSON.stringify(result))}];
      };
      return hook?hook(details,execute):execute();
    }}};
  const candidate=Object.fromEntries(['task_id','question','history','target_url','history_sha256','parameters','parameter_version'].map(k=>[k,job[k]]));
  const port={onMessage:new Signal(),onDisconnect:new Signal(),requests:[],disconnects:0,hook:null,
    disconnect(){this.disconnects++;this.onDisconnect.emit();},
    postMessage(request){
      this.requests.push(structuredClone(request));
      const make=async()=>{
        let payload;
        if(request.action==='hello')payload={session:'1'.repeat(32),run_id:'2'.repeat(32),capabilities:[...request.capabilities]};
        else if(request.action==='candidate')payload={candidate};
        else if(request.action==='start')payload={job,offer:f.offer};
        else if(request.action==='frame')payload={frame:f.frames[request.frame_seq]};
        else if(request.action==='browser_failure')payload={receipt:{format:'attachment_browser_failure_receipt_v1',
          request_sha256:await attachmentDigest(new TextEncoder().encode(attachmentCanonical(request.request))),
          recorded:true,poe_send_enabled:false,file_selection_enabled:false}};
        else {
          const result=await f.options.exchange(request.action,request.request,new AbortController().signal);
          payload=['selection_permit','question_submit'].includes(request.action)?{permit:result}:{receipt:result};
        }
        const reply=structuredClone({v:9,ok:true,mode:'attachment_answer_completion_preview',poe_send_enabled:false,
          file_selection_enabled:false,seq:request.seq,nonce:request.nonce,...payload});
        if(await this.hook?.(request,reply)===false)return;
        this.onMessage.emit(reply);
        if(request.action==='answer_complete')this.onDisconnect.emit();
      };
      void make().catch(()=>this.onDisconnect.emit());
    }};
  const client=new AttachmentCompletionBrowserClient({port,chromeAPI,schedule,unschedule,...extra});
  const dispose=async()=>{
    await client.cancel();f.dispose();if(answerTimer!==null)unschedule(answerTimer);
    for(const timer of [...timers])unschedule(timer);
  };
  return {...f,job,candidate,port,client,calls,timers,context,location,chromeAPI,dispose,
    setHook:value=>{hook=value;},setTabHook:value=>{tabHook=value;},
    pageStatus:()=>JSON.parse(JSON.stringify(runInContext('globalThis.__feishuPoeAttachmentCompletionPageV1',context)?.version))};
}
