// Only the explicit popup confirmation may start this fixed one-file UI test.
// No real task, Native mode, file path, cookie, answer or arbitrary file is read.
import {OBSERVATION_ID,OBSERVATION_VERSION,OBSERVATION_PAGE_VERSION,OBSERVATION_KEY,OBSERVATION_ENTRY,OBSERVATION_HASH,RETEST_OBSERVATION_ID,RETEST_OBSERVATION_KEY,observationPreflightCode} from './file-selection-observation-protocol.mjs';
import {pageCopy,pageContext,pageRequire,pageExact,pageHex,pageDiagnostic} from './attachment-page-protocol.mjs';
import {attachmentCanonical,attachmentDigest} from './attachment-transfer.mjs';

const snapshot=value=>attachmentCanonical(pageCopy(value));

const inspect=()=>{
  const api=globalThis.__feishuPoeSyntheticSelectionV1;
  return api?.version==='synthetic_file_selection_page_0_6_5'?api.inspect():{ok:false,code:'RELOAD_NANO_PAGE_REQUIRED'};
};
const run=request=>{
  const api=globalThis.__feishuPoeSyntheticSelectionV1;
  return api?.version==='synthetic_file_selection_page_0_6_5'?api.run(request):{ok:false,code:'RELOAD_NANO_PAGE_REQUIRED'};
};
const RESPONSE=['ok','code','mode','observation_id','selection_attempted','input_bytes_verified','ui_cards_matched',
  'removal_attempted','draft_removed','native_input_empty_after','prepared_files','buffered_bytes','file_count','file_bytes','file_sha256',
  'poe_send_enabled','upload_verified','server_deletion_verified'];
export class FileSelectionObservationClient {
  #api;#busy=false;#reserved=false;#clock;#id;#schedule;#unschedule;#retest;#key;#observation;
  constructor({chromeAPI,reviewedRetest=false,clock=()=>Date.now(),id=()=>crypto.randomUUID().replaceAll('-',''),
    schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=value=>clearTimeout(value)}) {
    pageRequire(typeof reviewedRetest==='boolean','SYNTHETIC_SELECTION_CONFIGURATION_INVALID');
    this.#api=chromeAPI;this.#clock=clock;this.#id=id;this.#schedule=schedule;this.#unschedule=unschedule;
    this.#retest=reviewedRetest;this.#key=reviewedRetest?RETEST_OBSERVATION_KEY:OBSERVATION_KEY;
    this.#observation=reviewedRetest?RETEST_OBSERVATION_ID:OBSERVATION_ID;
  }
  async #bounded(operation,ms=7000) {let timer;const failure=new Promise((_resolve,reject)=>{
    timer=this.#schedule(()=>reject(new Error('TIMEOUT')),ms);});
    try{return await Promise.race([operation,failure]);}finally{this.#unschedule(timer);}}
  async #originalForReview() {
    const raw=await this.#bounded(this.#api.storage.local.get(OBSERVATION_KEY));
    pageRequire(Object.hasOwn(raw,OBSERVATION_KEY),'SYNTHETIC_SELECTION_REVIEW_SOURCE_INVALID');
    const value=pageCopy(raw[OBSERVATION_KEY]);
    pageRequire(pageExact(value,['format','observation_id','consumed','created_ms','request','result'])&&
      value.format===OBSERVATION_VERSION&&value.observation_id===OBSERVATION_ID&&value.consumed===true&&value.result===null&&
      Number.isSafeInteger(value.created_ms)&&value.created_ms>0,'SYNTHETIC_SELECTION_REVIEW_SOURCE_INVALID');
    const req=value.request;
    pageRequire(pageExact(req,['v','observation_id','intent_id','selection_id','context','deadline_ms'])&&
      req.v===1&&req.observation_id===OBSERVATION_ID&&pageHex(req.intent_id,32)&&pageHex(req.selection_id,32)&&
      req.intent_id!==req.selection_id&&req.deadline_ms===value.created_ms+30000,'SYNTHETIC_SELECTION_REVIEW_SOURCE_INVALID');
    const context=pageContext(req.context);
    pageRequire(context.target_url===OBSERVATION_ENTRY&&
      context.history_sha256==='4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945',
      'SYNTHETIC_SELECTION_REVIEW_SOURCE_INVALID');
    pageRequire(value.created_ms+60000<=this.#clock(),'SYNTHETIC_SELECTION_REVIEW_SOURCE_ACTIVE');
    return snapshot(value);
  }
  #result(input) {
    const value=pageCopy(input);
    pageRequire(pageExact(value,RESPONSE)&&value.mode===OBSERVATION_VERSION&&value.observation_id===this.#observation&&
      typeof value.ok==='boolean'&&typeof value.code==='string'&&/^[A-Z_]{1,90}$/.test(value.code)&&
      RESPONSE.slice(4,10).every(k=>typeof value[k]==='boolean')&&
      value.file_count===1&&value.file_bytes===109&&value.file_sha256===OBSERVATION_HASH&&
      value.prepared_files===0&&value.buffered_bytes===0&&value.poe_send_enabled===false&&value.upload_verified===false&&
      value.server_deletion_verified===false,'SYNTHETIC_SELECTION_RESULT_INVALID');
    if(value.ok)pageRequire(value.code==='SYNTHETIC_FILE_SELECTION_OBSERVATION_PASSED'&&
      RESPONSE.slice(4,10).every(k=>value[k]===true),'SYNTHETIC_SELECTION_RESULT_INVALID');
    return value;
  }
  async status() {
    try {
      const stored=await this.#bounded(this.#api.storage.local.get(this.#key));
      if(!Object.hasOwn(stored,this.#key))return {ok:true,code:'SYNTHETIC_SELECTION_UNUSED',poe_send_enabled:false};
      const value=stored[this.#key];
      if(value?.result)return {...this.#result(value.result),observation_consumed:true};
      return {ok:false,code:'SYNTHETIC_SELECTION_CONSUMED_REVIEW_REQUIRED',observation_consumed:true,poe_send_enabled:false};
    }catch{return {ok:false,code:'SYNTHETIC_SELECTION_STATUS_UNAVAILABLE',poe_send_enabled:false};}
  }
  async start({confirmed=false,reviewConfirmed=false}={}) {
    if(confirmed!==true)return {ok:false,code:'LOCAL_UPLOAD_CONFIRMATION_REQUIRED',poe_send_enabled:false};
    if(this.#retest&&reviewConfirmed!==true)return {ok:false,code:'LOCAL_RETEST_CONFIRMATION_REQUIRED',poe_send_enabled:false};
    if(this.#busy)return {ok:false,code:'SYNTHETIC_SELECTION_RUNNING',poe_send_enabled:false};
    if(this.#reserved)return {ok:false,code:'SYNTHETIC_SELECTION_ALREADY_USED',observation_consumed:true,poe_send_enabled:false};
    this.#busy=true;let marker=null,consumed=false;
    try {
      await this.#bounded(this.#api.storage.local.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'}));
      const stored=await this.#bounded(this.#api.storage.local.get(this.#key));
      pageRequire(!Object.hasOwn(stored,this.#key),'SYNTHETIC_SELECTION_ALREADY_USED');
      const reviewed=this.#retest?await this.#originalForReview():null;
      const tabs=await this.#bounded(this.#api.tabs.query({active:true,lastFocusedWindow:true}));
      pageRequire(tabs.length===1&&Number.isInteger(tabs[0].id),'SYNTHETIC_SELECTION_TAB_UNAVAILABLE');
      pageRequire(tabs[0].url===OBSERVATION_ENTRY,'SELECT_NANO_ENTRY_TAB');
      const tabId=tabs[0].id;
      const check=async()=>{
        const tab=await this.#bounded(this.#api.tabs.get(tabId));
        pageRequire(tab.id===tabId&&tab.url===OBSERVATION_ENTRY&&tab.status==='complete','SYNTHETIC_SELECTION_PAGE_CHANGED');
        if(this.#retest)pageRequire(await this.#originalForReview()===reviewed,'SYNTHETIC_SELECTION_REVIEW_SOURCE_CHANGED');
      };
      await check();
      // This installs definitions only. No file selection or permission is issued.
      const values=await this.#bounded(this.#api.scripting.executeScript({target:{tabId,frameIds:[0]},world:'ISOLATED',
        files:['file-selection-observation-bundle.js']}));
      pageRequire(values.length===1&&values[0].frameId===0&&typeof values[0].documentId==='string',
        'SYNTHETIC_SELECTION_DOCUMENT_UNVERIFIED');
      const documentId=values[0].documentId,target={tabId,documentIds:[documentId]};
      const one=rows=>{pageRequire(rows.length===1&&rows[0].frameId===0&&rows[0].documentId===documentId,
        'SYNTHETIC_SELECTION_DOCUMENT_CHANGED');return rows[0].result;};
      const installed=values[0].result;
      pageRequire(installed?.ok===true&&installed.version===OBSERVATION_PAGE_VERSION||
        installed?.ok===false&&installed.code==='SYNTHETIC_SELECTION_ALREADY_INSTALLED','SYNTHETIC_SELECTION_INSTALL_FAILED');
      await check();const observed=pageCopy(one(await this.#bounded(this.#api.scripting.executeScript({target,world:'ISOLATED',func:inspect}))));
      if(observed.ok===false) {
        pageRequire(pageExact(observed,['ok','code']),'SYNTHETIC_SELECTION_PREFLIGHT_UNRECOGNIZED');
        pageRequire(false,observationPreflightCode(observed.code));
      }
      pageRequire(pageExact(observed,['ok','target_url','history_sha256','empty_draft'])&&observed.ok===true&&
        observed.target_url===OBSERVATION_ENTRY&&observed.empty_draft===true,'SYNTHETIC_SELECTION_PREFLIGHT_UNRECOGNIZED');
      const context=pageContext({tab_id:tabId,document_id:documentId,target_url:OBSERVATION_ENTRY,history_sha256:observed.history_sha256});
      const now=this.#clock(),intent_id=this.#id(),selection_id=this.#id();
      pageRequire(Number.isSafeInteger(now)&&now>0&&pageHex(intent_id,32)&&pageHex(selection_id,32)&&intent_id!==selection_id,
        'SYNTHETIC_SELECTION_LOCAL_ID_INVALID');
      marker={format:OBSERVATION_VERSION,observation_id:this.#observation,consumed:true,created_ms:now,
        request:{v:1,observation_id:this.#observation,intent_id,selection_id,context,deadline_ms:now+30000},result:null};
      if(this.#retest)marker.review_of=await attachmentDigest(new TextEncoder().encode(reviewed));
      await check();
      // Persist before the first selector call; never clear the marker or retry
      // on unknown storage/Chrome results. Only fixed bounded metadata is stored.
      this.#reserved=true;consumed=true;
      const expected=snapshot(marker);
      await this.#bounded(this.#api.storage.local.set({[this.#key]:marker}));
      const saved=await this.#bounded(this.#api.storage.local.get(this.#key));
      pageRequire(Object.hasOwn(saved,this.#key)&&snapshot(saved[this.#key])===expected,'SYNTHETIC_SELECTION_MARKER_UNVERIFIED');
      await check();pageRequire(this.#clock()>=now&&this.#clock()<marker.request.deadline_ms,'SYNTHETIC_SELECTION_EXPIRED');
      const response=this.#result(one(await this.#bounded(this.#api.scripting.executeScript({target,world:'ISOLATED',func:run,args:[marker.request]}),35000)));
      await check();marker.result=response;
      await this.#bounded(this.#api.storage.local.set({[this.#key]:marker}));
      return {...response,observation_consumed:true};
    }catch(e){return {ok:false,code:pageDiagnostic(e),observation_consumed:consumed,manual_review_required:consumed,poe_send_enabled:false};}
    finally{this.#busy=false;}
  }
}
