// Inactive single-assignment adapter. A trusted caller supplies a distinct
// selection permit after its durable intent. The old false receipt is rejected.
import {PreparedAttachmentFiles} from './attachment-files.mjs';
import {FileInputTransfer} from './file-input-transfer.mjs';
import {attachmentCanonical,attachmentDigest,attachmentFormatValid} from './attachment-transfer.mjs';
import {poeAttachmentDom,attachmentDraftUiMatches} from './poe-attachment-dom.mjs';
import {pageContext,pageCopy,pageExact,pageHex,pageRequire,pageDiagnostic,pageError} from './attachment-page-protocol.mjs';

const consumed=new WeakMap();
const terminal=state=>['OBSERVED','FAILED','CANCELLED'].includes(state);
export class PoeFileSelection {
  #prepared;#offer;#context;#permit;#readContext;#platform;#inspect;#doc;#input;#files=[];#scratch=null;#readArrays=new Set();
  #clock;#mono;#schedule;#unschedule;#wall;#monotonic;#wallEnd;#monoEnd;#watch=null;#waiters=new Set();
  #state='NEW';#code='POE_FILE_SELECTION_NOT_STARTED';#attempted=false;#inputVerified=false;#uiMatched=false;#events=0;
  constructor({prepared,offer,context,permit,readContext,platform=new FileInputTransfer(),inspect=poeAttachmentDom,
    doc=globalThis.document,clock=()=>Date.now(),monotonic=()=>performance.now(),
    schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id)}) {
    pageRequire(prepared instanceof PreparedAttachmentFiles&&typeof readContext==='function'&&typeof inspect==='function'&&
      doc?.querySelectorAll&&[clock,monotonic,schedule,unschedule].every(f=>typeof f==='function'),'POE_FILE_SELECTION_OPTIONS_INVALID');
    this.#prepared=prepared;this.#offer=pageCopy(offer);this.#context=pageContext(context);this.#permit=pageCopy(permit);
    this.#readContext=readContext;this.#platform=platform;this.#inspect=inspect;this.#doc=doc;
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;
  }
  status() {return {ok:this.#state==='OBSERVED',state:this.#state,code:this.#code,
    selection_attempted:this.#attempted,input_bytes_verified:this.#inputVerified,ui_cards_matched:this.#uiMatched,
    events_dispatched:this.#events,manual_review_required:this.#attempted,
    prepared_files:this.#files.length+(this.#prepared?.status().prepared_files||0),buffered_bytes:this.#scratch?.byteLength||0,
    file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};}
  #stop(code,state='FAILED') {
    if(terminal(this.#state))return;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    this.#prepared.cancel();this.#files=[];this.#scratch?.fill(0);this.#scratch=null;
    for(const files of this.#readArrays)files.length=0;this.#readArrays.clear();
    try{this.#platform.release();}catch{}
    if(state!=='OBSERVED')for(const reject of this.#waiters)reject(pageError(code));this.#waiters.clear();
  }
  cancel(){this.#stop('POE_FILE_SELECTION_CANCELLED','CANCELLED');return this.status();}
  #time() {
    const wall=this.#clock(),mono=this.#mono();
    pageRequire(Number.isSafeInteger(wall)&&wall>0&&Number.isFinite(mono)&&mono>=0&&
      wall>=this.#wall&&mono>=this.#monotonic,'POE_FILE_SELECTION_CLOCK_CHANGED');
    this.#wall=wall;this.#monotonic=mono;
    pageRequire(wall<this.#wallEnd&&mono<this.#monoEnd,'POE_FILE_SELECTION_EXPIRED');
  }
  #guard() {
    pageRequire(this.#state==='ACTIVE',this.#code);this.#time();
    const current=pageContext(this.#readContext());
    pageRequire(attachmentCanonical(current)===attachmentCanonical(this.#context)&&
      globalThis.document===this.#doc&&location.href===this.#context.target_url,'POE_FILE_SELECTION_DOCUMENT_CHANGED');
    pageRequire(this.#state==='ACTIVE',this.#code);this.#time();
    if(this.#input)pageRequire(this.#input.ownerDocument===this.#doc&&this.#input.isConnected&&
      this.#doc.querySelectorAll('input[type="file"]').length===1&&
      this.#doc.querySelector('input[type="file"]')===this.#input,'POE_FILE_SELECTION_INPUT_CHANGED');
    this.#time();
  }
  #watchNext() {this.#watch=this.#schedule(()=>{
    this.#watch=null;try{this.#guard();this.#watchNext();}catch(e){this.#stop(pageDiagnostic(e));}
  },200);}
  async #bounded(operation) {
    let rejectPending;
    const closed=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>this.#stop('POE_FILE_SELECTION_TIMEOUT'),5000);
    try{return await Promise.race([operation,closed]);}
    finally{this.#unschedule(timer);this.#waiters.delete(rejectPending);}
  }
  async #pause() {let timer;try{await this.#bounded(new Promise(resolve=>{timer=this.#schedule(resolve,200);}));}
    finally{this.#unschedule(timer);}}
  #ui(manifest) {
    this.#guard();const observed=pageCopy(this.#inspect({target_url:this.#context.target_url,manifest}));this.#guard();return observed;
  }
  #empty() {
    const ui=this.#ui(null);
    pageRequire(ui.ok===true&&ui.code==='POE_ATTACHMENT_UI_EMPTY'&&ui.visible_files===0&&
      ui.exact_metadata_match===true&&ui.send_control_enabled===false&&ui.upload_verified===false&&
      ui.poe_send_enabled===false,'POE_FILE_SELECTION_DRAFT_NOT_EMPTY');
    const inputs=this.#doc.querySelectorAll('input[type="file"]');
    pageRequire(inputs.length===1,'POE_FILE_SELECTION_INPUT_CHANGED');
    if(this.#input)pageRequire(inputs[0]===this.#input,'POE_FILE_SELECTION_INPUT_CHANGED');
    this.#input=inputs[0];this.#guard();
    pageRequire(this.#platform.empty(this.#input),'POE_FILE_SELECTION_INPUT_NOT_EMPTY');this.#guard();
  }
  async #verifyFiles(files,manifest) {
    pageRequire(Array.isArray(files)&&files.length===manifest.files.length,'POE_FILE_SELECTION_FILES_CHANGED');
    this.#readArrays.add(files);
    try {
    for(let i=0;i<files.length;i++) {
      this.#guard();const actual=this.#platform.describe(files[i]),expected=manifest.files[i];
      pageRequire(actual.name===expected.name&&actual.size===expected.size&&actual.type===expected.mime&&actual.lastModified===0,
        'POE_FILE_SELECTION_FILES_CHANGED');
      const buffer=await this.#platform.read(files[i]);
      pageRequire(buffer instanceof ArrayBuffer,'POE_FILE_SELECTION_FILES_CHANGED');
      const bytes=new Uint8Array(buffer);this.#scratch=bytes;
      try {
        pageRequire(bytes.length===expected.size,'POE_FILE_SELECTION_FILES_CHANGED');
        this.#guard();const hash=await attachmentDigest(bytes);this.#guard();
        pageRequire(hash===expected.sha256,'POE_FILE_SELECTION_BYTES_CHANGED');
      }finally{bytes.fill(0);if(this.#scratch===bytes)this.#scratch=null;}
    }
    }finally{files.length=0;this.#readArrays.delete(files);}
  }
  // The workflow needs this local selector's fixed failure, before comparing
  // the complete success receipt. select() still returns status for observers.
  async selectOrThrow() {
    const result=await this.select();
    if(!result.ok) {
      // Native FileList failures use a local FILE_INPUT namespace. Preserve
      // that cause within the existing page protocol's POE namespace.
      const code=result.code.startsWith('FILE_INPUT_')?'POE_'+result.code:result.code;
      throw pageError(code);
    }
    return result;
  }
  async select() {
    if(terminal(this.#state))return {...this.status(),ok:false,code:'POE_FILE_SELECTION_ALREADY_STARTED'};
    try {
      pageRequire(this.#state==='NEW','POE_FILE_SELECTION_ALREADY_STARTED');
      this.#state='ACTIVE';this.#wall=this.#clock();this.#monotonic=this.#mono();
      const p=this.#permit,o=this.#offer;
      pageRequire(pageExact(o,['format','transfer_id','context_id','deadline_ms','manifest_sha256'])&&
        attachmentFormatValid(o.format)&&pageHex(o.transfer_id,32)&&pageHex(o.context_id,64)&&pageHex(o.manifest_sha256,64)&&
        pageExact(p,['format','intent_id','selection_id','context_id','manifest_sha256','deadline_ms',
          'file_selection_enabled','poe_send_enabled','upload_verified'])&&p.format==='attachment_file_selection_permit_v1'&&
        pageHex(p.intent_id,32)&&pageHex(p.selection_id,32)&&p.context_id===o.context_id&&p.manifest_sha256===o.manifest_sha256&&
        p.deadline_ms===o.deadline_ms&&Number.isSafeInteger(p.deadline_ms)&&p.deadline_ms>this.#wall&&p.deadline_ms<=this.#wall+30000&&
        p.file_selection_enabled===true&&p.poe_send_enabled===false&&p.upload_verified===false,
        'POE_FILE_SELECTION_PERMIT_INVALID');
      this.#wallEnd=p.deadline_ms;this.#monoEnd=this.#monotonic+p.deadline_ms-this.#wall;this.#guard();
      const seen=consumed.get(this.#doc)||new Set();
      pageRequire(!seen.has(p.selection_id),'POE_FILE_SELECTION_PERMIT_USED');seen.add(p.selection_id);consumed.set(this.#doc,seen);
      this.#watchNext();this.#empty();const manifest=this.#prepared.manifest();
      pageRequire(await this.#bounded(attachmentDigest(new TextEncoder().encode(attachmentCanonical(manifest))))===o.manifest_sha256,
        'POE_FILE_SELECTION_MANIFEST_CHANGED');this.#guard();
      this.#files=this.#prepared.takeFiles();this.#platform.stage(this.#files);this.#guard();
      await this.#bounded(this.#verifyFiles(this.#platform.stagedFiles(),manifest));this.#guard();this.#empty();
      // The native setter is the first irreversible boundary. It may have had
      // an effect even if it throws. Never clear/reassign/retry on this path.
      this.#attempted=true;this.#platform.assign(this.#input);this.#guard();
      await this.#bounded(this.#verifyFiles(this.#platform.inputFiles(this.#input),manifest));this.#guard();this.#inputVerified=true;
      for(const type of ['input','change']) {this.#guard();this.#platform.emit(this.#input,type);this.#events++;this.#guard();}
      for(;;) {
        const ui=this.#ui(manifest);
        const exact=ui.code==='POE_ATTACHMENT_UI_MATCH'&&ui.exact_metadata_match===true;
        // Rounded UI text is only useful after the native FileList has been
        // read back with its exact lengths and complete SHA-256 digests.
        const rounded=this.#inputVerified&&ui.code==='POE_ATTACHMENT_UI_MATCH_ROUNDED_SIZE'&&
          ui.exact_metadata_match===false&&Number.isSafeInteger(ui.rounded_size_files)&&ui.rounded_size_files>0&&
          ui.rounded_size_files<=manifest.files.filter(file=>file.mime==='text/plain'&&(file.size===65536||file.size===32768)||
            file.mime==='application/pdf'&&(file.size===1805||file.size===1929||file.size===1933||file.size===65536)).length;
        const thumbnail=this.#inputVerified&&ui.code==='POE_ATTACHMENT_UI_MATCH_PNG_THUMBNAIL'&&attachmentDraftUiMatches(ui,manifest);
        if(ui.ok===true&&(exact||rounded||thumbnail)&&
          ui.visible_files===manifest.files.length&&ui.send_control_enabled===true&&ui.upload_verified===false&&ui.poe_send_enabled===false) {
          this.#uiMatched=true;this.#stop('POE_FILE_SELECTION_CARDS_OBSERVED','OBSERVED');return this.status();
        }
        pageRequire(ui.ok===false&&['POE_ATTACHMENT_COUNT_MISMATCH','POE_ATTACHMENT_STATE_UNSETTLED'].includes(ui.code),
          'POE_FILE_SELECTION_UI_UNVERIFIED');
        await this.#pause();this.#guard();
      }
    }catch(e){this.#stop(pageDiagnostic(e));return this.status();}
    finally{if(terminal(this.#state)&&this.#scratch){this.#scratch.fill(0);this.#scratch=null;}}
  }
}
