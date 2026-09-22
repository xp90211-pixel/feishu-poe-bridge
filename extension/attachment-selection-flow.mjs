// Explicit v7 selection workflow. All transports are supplied by its trusted
// owner; importing this module installs no listener and performs no page action.
import {PreparedAttachmentFiles} from './attachment-files.mjs';
import {PoeFileSelection} from './poe-file-selection.mjs';
import {poeAttachmentDom} from './poe-attachment-dom.mjs';
import {attachmentCanonical} from './attachment-transfer.mjs';
import {pageCopy,pageContext,pageHex,pageRequire,pageError,pageDiagnostic} from './attachment-page-protocol.mjs';

const ended=s=>['RECORDED','FAILED','CANCELLED'].includes(s);
const emptyUI={mode:'poe_attachment_ui_inspection',poe_send_enabled:false,upload_verified:false,
  file_bytes_verified:false,context_verified:false,ok:true,code:'POE_ATTACHMENT_UI_EMPTY',
  draft_state:'empty',visible_files:0,exact_metadata_match:true,send_control_enabled:false};
const observedResult={ok:true,state:'OBSERVED',code:'POE_FILE_SELECTION_CARDS_OBSERVED',
  selection_attempted:true,input_bytes_verified:true,ui_cards_matched:true,events_dispatched:2,
  manual_review_required:true,prepared_files:0,buffered_bytes:0,file_selection_enabled:false,
  poe_send_enabled:false,upload_verified:false};

export class AttachmentSelectionFlow {
  #offer;#context;#read;#exchange;#platform;#inspect;#doc;#prepared;#selector;#clock;#mono;#schedule;#unschedule;#id;
  #state='NEW';#code='ATTACHMENT_SELECTION_NOT_STARTED';#intent='NOT_REQUESTED';#permit=null;
  #wall;#monotonic;#wallEnd;#monoEnd;#watch=null;#waiters=new Set();#abort=new AbortController();
  constructor({offer,context,readContext,exchange,platform,inspect=poeAttachmentDom,doc=globalThis.document,
    fileConstructor=globalThis.File,requestId=()=>crypto.randomUUID().replaceAll('-',''),
    clock=()=>Date.now(),monotonic=()=>performance.now(),schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id)}) {
    pageRequire([readContext,exchange,inspect,clock,monotonic,schedule,unschedule,requestId].every(f=>typeof f==='function')&&
      doc?.querySelectorAll,'ATTACHMENT_SELECTION_OPTIONS_INVALID');
    this.#offer=pageCopy(offer);this.#context=pageContext(pageCopy(context));this.#read=readContext;
    this.#exchange=exchange;this.#platform=platform;this.#inspect=inspect;this.#doc=doc;
    this.#clock=clock;this.#mono=monotonic;this.#schedule=schedule;this.#unschedule=unschedule;this.#id=requestId;
    this.#prepared=new PreparedAttachmentFiles({offer:this.#offer,fileConstructor,check:()=>{this.#guard();return true;}});
  }
  status() {
    const p=this.#prepared.status(),s=this.#selector?.status();
    return {state:this.#state,code:this.#code,intent_state:this.#intent,
      prepared_files:s?.prepared_files??p.prepared_files,buffered_bytes:(s?.buffered_bytes||0)+p.buffered_bytes,
      selection_attempted:s?.selection_attempted||false,file_cards_observed:s?.ui_cards_matched||false,
      selection_permit_received:this.#permit!==null,file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};
  }
  #stop(code,state='FAILED') {
    if(ended(this.#state))return;
    this.#state=state;this.#code=code;
    if(this.#watch!==null){this.#unschedule(this.#watch);this.#watch=null;}
    this.#abort.abort();this.#selector?.cancel();this.#prepared.cancel();
    if(state!=='RECORDED')for(const reject of this.#waiters)reject(pageError(code));this.#waiters.clear();
  }
  cancel(){this.#stop('ATTACHMENT_SELECTION_CANCELLED','CANCELLED');return this.status();}
  #time() {
    const w=this.#clock(),m=this.#mono();
    pageRequire(Number.isSafeInteger(w)&&w>0&&Number.isFinite(m)&&m>=0&&w>=this.#wall&&m>=this.#monotonic,
      'ATTACHMENT_SELECTION_CLOCK_CHANGED');
    this.#wall=w;this.#monotonic=m;
    pageRequire(w<this.#wallEnd&&m<this.#monoEnd,'ATTACHMENT_SELECTION_EXPIRED');
  }
  #guard() {
    pageRequire(this.#state==='ACTIVE',this.#code);this.#time();
    const current=pageContext(pageCopy(this.#read()));
    pageRequire(attachmentCanonical(current)===attachmentCanonical(this.#context)&&
      document===this.#doc&&location.href===this.#context.target_url,'ATTACHMENT_SELECTION_DOCUMENT_CHANGED');
    pageRequire(this.#state==='ACTIVE',this.#code);this.#time();
  }
  #watchNext() {this.#watch=this.#schedule(()=>{
    this.#watch=null;try{this.#guard();this.#watchNext();}catch(e){this.#stop(pageDiagnostic(e));}
  },200);}
  async #bounded(operation) {
    let rejectPending;
    const stopped=new Promise((_resolve,reject)=>{rejectPending=reject;this.#waiters.add(reject);});
    const timer=this.#schedule(()=>this.#stop('ATTACHMENT_SELECTION_TIMEOUT'),5000);
    try{return await Promise.race([operation,stopped]);}
    finally{this.#waiters.delete(rejectPending);this.#unschedule(timer);}
  }
  #same(value,expected,code) {
    pageRequire(attachmentCanonical(pageCopy(value))===attachmentCanonical(expected),code);
  }
  #empty() {
    this.#guard();const ui=pageCopy(this.#inspect({target_url:this.#context.target_url,manifest:null}));this.#guard();
    this.#same(ui,emptyUI,'ATTACHMENT_SELECTION_DRAFT_NOT_EMPTY');return ui;
  }
  async #request(action,request) {
    this.#guard();const reply=await this.#bounded(Promise.resolve(this.#exchange(action,pageCopy(request),this.#abort.signal)));
    this.#guard();return pageCopy(reply);
  }
  async run(batch) {
    if(this.#state!=='NEW')throw pageError('ATTACHMENT_SELECTION_ALREADY_STARTED');
    try {
      this.#state='ACTIVE';this.#code='ATTACHMENT_SELECTION_RUNNING';
      this.#wall=this.#clock();this.#monotonic=this.#mono();
      this.#wallEnd=Math.min(this.#offer.deadline_ms,this.#wall+30000);
      this.#monoEnd=this.#monotonic+Math.min(30000,this.#offer.deadline_ms-this.#wall);
      const preparation=this.#prepared.prepare(batch);
      // Consume recognized byte buffers before the first supervisor can fail.
      const outcome=preparation.then(()=>true,()=>false);this.#watchNext();
      pageRequire(await this.#bounded(outcome),'ATTACHMENT_SELECTION_FILES_INVALID');this.#guard();
      const manifest=this.#prepared.manifest(),id=this.#id();pageRequire(pageHex(id,32),'ATTACHMENT_SELECTION_REQUEST_INVALID');
      const request={format:'attachment_upload_intent_request_v1',request_id:id,
        transfer_id:this.#offer.transfer_id,context_id:this.#offer.context_id,manifest_sha256:this.#offer.manifest_sha256,
        prepared_state:'FILES_READY',prepared_files:manifest.files.length,prepared_bytes:manifest.total_bytes,
        ...this.#context,ui:this.#empty()};
      this.#intent='UNKNOWN';const receipt=await this.#request('intent',request);
      pageRequire(pageHex(receipt.intent_id,32),'ATTACHMENT_SELECTION_INTENT_INVALID');
      const binding={intent_id:receipt.intent_id,context_id:this.#offer.context_id,
        manifest_sha256:this.#offer.manifest_sha256,deadline_ms:this.#offer.deadline_ms};
      this.#same(receipt,{ok:true,code:'ATTACHMENT_UPLOAD_INTENT_RECORDED',...binding,
        file_selection_enabled:false,poe_send_enabled:false,upload_verified:false},'ATTACHMENT_SELECTION_INTENT_INVALID');
      this.#intent='RECORDED';this.#empty();const selectionId=this.#id();
      pageRequire(pageHex(selectionId,32)&&selectionId!==id,'ATTACHMENT_SELECTION_REQUEST_INVALID');
      const permit=await this.#request('selection_permit',{format:'attachment_file_selection_request_v1',
        request_id:selectionId,...binding,...this.#context});
      pageRequire(pageHex(permit.selection_id,32),'ATTACHMENT_SELECTION_PERMIT_INVALID');
      this.#same(permit,{format:'attachment_file_selection_permit_v1',...binding,selection_id:permit.selection_id,
        file_selection_enabled:true,poe_send_enabled:false,upload_verified:false},'ATTACHMENT_SELECTION_PERMIT_INVALID');
      this.#permit=permit;this.#guard();
      this.#selector=new PoeFileSelection({prepared:this.#prepared,offer:this.#offer,context:this.#context,permit,
        readContext:()=>{this.#guard();return {...this.#context};},platform:this.#platform,inspect:this.#inspect,doc:this.#doc,
        clock:this.#clock,monotonic:this.#mono,schedule:this.#schedule,unschedule:this.#unschedule});
      const selected=await this.#bounded(this.#selector.selectOrThrow());this.#guard();
      this.#same(selected,observedResult,'ATTACHMENT_SELECTION_RESULT_UNVERIFIED');
      const reportBinding={...binding,selection_id:permit.selection_id};
      const saved=await this.#request('selection_result',{format:'attachment_file_selection_result_v1',
        ...reportBinding,...this.#context,result:selected});
      this.#same(saved,{ok:true,code:'ATTACHMENT_FILE_SELECTION_RECORDED',...reportBinding,file_cards_observed:true,
        file_selection_enabled:false,poe_send_enabled:false,upload_verified:false},'ATTACHMENT_SELECTION_RECEIPT_INVALID');
      this.#guard();this.#stop('ATTACHMENT_SELECTION_RECORDED','RECORDED');return this.status();
    } catch(e) {
      this.#stop(pageDiagnostic(e));throw pageError(this.#code);
    }
  }
}
