import {AttachmentAcceptanceClient} from '../extension/attachment-acceptance-client.mjs';
import {AttachmentRefreshClient} from '../extension/attachment-refresh-client.mjs';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
const VERSION=JSON.parse(readFileSync(new URL('../extension/manifest.json',import.meta.url),'utf8')).version;
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function memoryStorage(){
  const data={};
  return {async setAccessLevel(){},async set(value){Object.assign(data,structuredClone(value));},
    async get(key){return Object.hasOwn(data,key)?{[key]:structuredClone(data[key])}:{};}};
}

export function backgroundFixture(){
  const f={selectors:[],connects:0,queries:0,selftests:0,works:[],holdQuery:false,queryResolve:null,clients:[],permission:false};
  let listener;
  const api={permissions:{contains:async()=>f.permission},storage:{local:memoryStorage()},runtime:{id:'synthetic-extension',getURL:path=>'chrome-extension://synthetic-extension/'+path,
    getManifest:()=>({version:VERSION}),
    onMessage:{addListener:value=>{listener=value;}},connectNative:()=>{
      f.connects++;return {onDisconnect:{addListener(){}},disconnect(){}};
    }},tabs:{query:async()=>{
      f.queries++;
      if(f.holdQuery)await new Promise(resolve=>{f.queryResolve=resolve;});
      return [{id:12,url:'https://poe.com/GPT-5.4-Nano',status:'complete'}];
    }}};
  class Selector {
    constructor({reviewedRetest=false}){this.retest=reviewedRetest;}
    start(){return new Promise((resolve,reject)=>f.selectors.push({retest:this.retest,resolve,reject}));}
  }
  class OtherClient {constructor(){this.port=null;this.state='stopped';this.code='STOPPED';f.clients.push(this);}
    start(){this.port={};return {ok:true};}status(){return {ok:true,state:this.state,code:this.code};}}
  class Video {
    constructor(options){f.video=this;f.videoOptions=options;this.busy=false;this.starts=[];}
    async startBoundVideo(command){this.busy=true;this.starts.push(command);return {ok:true,code:'POE_VIDEO_START_ACCEPTED'};}
    acknowledgeStart(){return {ok:true,code:'POE_VIDEO_WORKFLOW_RUNNING'};}
    rejectStart(){this.busy=false;return {ok:false,code:'POE_VIDEO_CONTROL_ACK_UNCONFIRMED'};}
  }
  class Daily {
    constructor(options){f.daily=this;f.dailyOptions=options;this.busy=false;}
    install(){}
    async enable(){this.busy=true;return {ok:true,code:'DAILY_SERVICE_ENABLED'};}
    async disable(){this.busy=false;return {ok:true,code:'DAILY_SERVICE_DISABLED'};}
    async status(){return {ok:true,state:this.busy?'RUNNING':'STOPPED'};}
  }
  class Acceptance extends AttachmentAcceptanceClient {
    constructor(options){super({...options,workflowFactory:()=>{
      let resolve;
      const operation=new Promise(yes=>{resolve=yes;});
      const work={run:()=>operation,status:()=>({state:'RUNNING'}),cancel:async()=>resolve({state:'CANCELLED',code:'CANCELLED'})};
      f.works.push({resolve});return work;
    }});}
  }
  const source=readFileSync(new URL('./legacy-extension/background.js',import.meta.url),'utf8').replace(/^import .+;\r?$/gm,'');
  runInNewContext(source,{chrome:api,FileSelectionObservationClient:Selector,AttachmentAcceptanceClient:Acceptance,AttachmentRefreshClient,
    VideoPageWorkflow:Video,DailyController:Daily,createVideoPageAdapter:options=>{f.pageOptions=options;return {candidateAdapter:true};},
    ExtensionDevControl:class{constructor(options){f.dev=this;f.devOptions=options;}install(){}},
    createDevOperations:options=>{f.devOperations=options;return null;},POE_ORIGIN:{origins:['https://poe.com/*']},
    BrowserMockClient:OtherClient,PoeTextClient:OtherClient,OwnerTextClient:OtherClient,
    checkAttachmentPageFiles:async()=>{f.selftests++;return {ok:true};}});
  f.api=api;
  f.send=(action,extra={},sender={id:api.runtime.id,url:api.runtime.getURL('popup.html')})=>new Promise(resolve=>{
    listener({action,...extra},sender,resolve);
  });
  f.settle=async()=>{
    for(const s of f.selectors)s.resolve({ok:true});
    f.queryResolve?.();
    await tick();
    for(const w of f.works)w.resolve({state:'RECORDED',code:'ATTACHMENT_PAGE_CLIENT_RECORDED'});
    await tick();
  };
  return f;
}
