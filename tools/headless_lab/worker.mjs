import {RUN_ID,HOST} from './headless-config.mjs';
const KEY='headlessLabRun';
let starting=false;
async function run(){
  if(starting||!navigator.userAgent.includes('HeadlessChrome/'))return;
  starting=true;
  if((await chrome.storage.local.get(KEY))[KEY]?.run_id===RUN_ID)return;
  await chrome.storage.local.set({[KEY]:{run_id:RUN_ID,state:'STARTED',at:Date.now()}});
  const port=chrome.runtime.connectNative(HOST),pending=new Map();let sequence=0;
  port.onMessage.addListener(value=>{
    const item=pending.get(value.id);if(!item)return;pending.delete(value.id);clearTimeout(item.timer);
    if(value.ok)item.resolve(value);else item.reject(new Error(value.code??'PROBE_HOST_REJECTED'));
  });
  port.onDisconnect.addListener(()=>{for(const item of pending.values()){clearTimeout(item.timer);item.reject(new Error('PROBE_HOST_DISCONNECTED'));}pending.clear();});
  const request=(op,extra={})=>new Promise((resolve,reject)=>{
    const id=++sequence,timer=setTimeout(()=>{pending.delete(id);reject(new Error('PROBE_HOST_TIMEOUT'));},8000);
    pending.set(id,{resolve,reject,timer});port.postMessage({id,run_id:RUN_ID,op,...extra});
  });
  const report={ok:false,mode:'isolated_headless_native',windows:[]};let made=null,finishedSuccessfully=false;
  let before=[];
  const compact=w=>({id:w.id,type:w.type,state:w.state,focused:w.focused,tabs:w.tabs?.map(t=>({id:t.id,windowId:t.windowId,active:t.active,status:t.status,frozen:t.frozen,discarded:t.discarded}))});
  try{
    const hello=await request('hello');
    before=await chrome.windows.getAll({populate:true});
    report.windows.push({stage:'before',values:before.map(compact)});
    made=await chrome.windows.create({url:hello.url,type:'normal',focused:false,state:'minimized'});
    if(!made?.id||made.tabs?.length!==1||before.some(w=>w.id===made.id))throw new Error('PROBE_WINDOW_UNCONFIRMED');
    const tabId=made.tabs[0].id;
    for(let i=0;i<50;i++){
      const tab=await chrome.tabs.get(tabId);
      if(tab.status==='complete'&&tab.url===hello.url)break;
      if(i===49)throw new Error('PROBE_PAGE_NOT_READY');
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    report.windows.push({stage:'created',values:[compact(await chrome.windows.get(made.id,{populate:true}))]});
    await chrome.tabs.update(tabId,{active:true});
    report.windows.push({stage:'tab_active',values:[compact(await chrome.windows.get(made.id,{populate:true}))]});
    const inputs=[];
    for(const file of hello.files){
      const chunks=[];let offset=0;
      while(offset<file.size){
        const chunk=await request('chunk',{file:file.index,offset});
        if(chunk.file!==file.index||chunk.offset!==offset||chunk.bytes<1||chunk.bytes>16384)throw new Error('PROBE_CHUNK_INVALID');
        const bytes=Uint8Array.from(atob(chunk.data),c=>c.charCodeAt(0));
        if(bytes.length!==chunk.bytes||offset+bytes.length>file.size)throw new Error('PROBE_CHUNK_LENGTH');
        chunks.push(chunk.data);offset+=bytes.length;
      }
      inputs.push({...file,chunks});
    }
    const results=await chrome.scripting.executeScript({target:{tabId},args:[inputs,hello.url],func:async function(files,url){
      if(location.href!==url)throw new Error('PROBE_PAGE_CHANGED');
      const search=document.getElementById('search'),reason=document.getElementById('reason');
      const question=document.getElementById('question'),input=document.getElementById('files');
      const events=[];for(const el of [search,reason,question,input])for(const type of ['input','change'])el.addEventListener(type,()=>events.push({id:el.id,type}));
      search.click();reason.value='low';reason.dispatchEvent(new Event('change',{bubbles:true}));
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(question,'synthetic native probe only');
      question.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:question.value}));
      const transfer=new DataTransfer();
      for(const file of files){
        const parts=file.chunks.map(chunk=>Uint8Array.from(atob(chunk),c=>c.charCodeAt(0)));
        const value=new File(parts,file.name,{type:'application/octet-stream'});
        if(value.size!==file.size)throw new Error('PROBE_FILE_SIZE');transfer.items.add(value);
      }
      input.files=transfer.files;input.dispatchEvent(new Event('change',{bubbles:true}));
      const upload=[];
      for(let i=0;i<input.files.length;i++){
        const response=await fetch(url.replace('page.html','upload/'+i),{method:'POST',body:input.files[i]});
        if(!response.ok)throw new Error('PROBE_UPLOAD_FAILED');upload.push(await response.json());
      }
      const selected=Array.from(input.files,f=>({name:f.name,size:f.size}));input.value='';question.value='';
      return {visibility:document.visibilityState,visibilityHistory:performance.getEntriesByType('visibility-state').map(e=>({name:e.name,startTime:e.startTime})),
        focused:document.hasFocus(),web_search:search.checked,reasoning_effort:reason.value,events,selected,upload,
        file_input_empty_after:input.files.length===0,question_empty_after:question.value==='',poe_visited:false};
    }});
    if(results.length!==1||!results[0].result?.file_input_empty_after)throw new Error('PROBE_RESULT_UNCONFIRMED');
    report.page=results[0].result;
    const current=await chrome.windows.get(made.id,{populate:true});
    if(current.tabs?.length!==1||current.tabs[0].id!==tabId||current.tabs[0].url!==hello.url)throw new Error('PROBE_WINDOW_CHANGED');
    await chrome.windows.remove(made.id);made=null;report.fixture_window_closed=true;
    report.ok=true;const finished=await request('finish',{report});
    if(!finished.recorded||!finished.ok)throw new Error('PROBE_COMPLETION_UNCONFIRMED');
    finishedSuccessfully=true;
    await chrome.storage.local.set({[KEY]:{run_id:RUN_ID,state:'COMPLETE',at:Date.now(),report}});
    port.disconnect();
    // Only close the originally observed blank windows of this dedicated probe.
    for(const original of before){
      const current=await chrome.windows.get(original.id,{populate:true});
      if(original.tabs?.length===1&&original.tabs[0].url==='about:blank'&&current.tabs?.length===1
        &&current.tabs[0].id===original.tabs[0].id&&current.tabs[0].url==='about:blank')await chrome.windows.remove(current.id);
    }
  }catch(error){
    report.code=String(error.message??'PROBE_FAILED').slice(0,180);
    if(finishedSuccessfully){
      await chrome.storage.local.set({[KEY]:{run_id:RUN_ID,state:'COMPLETE_EXIT_UNCONFIRMED',at:Date.now(),report}});
      return;
    }
    report.ok=false;
    if(made?.id){
      try{
        const current=await chrome.windows.get(made.id,{populate:true});
        if(current.tabs?.length===1&&current.tabs[0].id===made.tabs[0].id
          &&current.tabs[0].url?.startsWith('http://127.0.0.1:')){
          await chrome.windows.remove(made.id);report.fixture_window_closed=true;
        }
      }catch{}
    }
    try{await request('finish',{report});}catch{}
    await chrome.storage.local.set({[KEY]:{run_id:RUN_ID,state:'FAILED',at:Date.now(),report}});
    port.disconnect();
  }
}
chrome.runtime.onStartup.addListener(()=>{void run();});
void run();
