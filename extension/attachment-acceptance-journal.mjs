// Last-run diagnostics only. This never grants permission, refunds quota, or
// resumes a workflow. The Native task/case journal remains authoritative.
import {pageCopy,pageExact,pageRequire,pageError} from './attachment-page-protocol.mjs';
import {attachmentCanonical} from './attachment-transfer.mjs';

export const ACCEPTANCE_DIAGNOSTIC_KEY='attachmentAcceptanceLastDiagnosticV1';
export const ACCEPTANCE_PROBE_KEY='attachmentAcceptanceStorageProbeV1';
const VERSION='attachment_acceptance_diagnostic_v1';
const STATES=['IDLE','STARTING','RUNNING','ACTIVE','RECEIVING','WAITING','RECORDED','EMPTY','FAILED','CANCELLED','NEEDS_REVIEW','UNKNOWN'];
const code=value=>typeof value==='string'&&/^(?:ATTACHMENT|POE)_[A-Z0-9_]{1,90}$/.test(value)?value:'ATTACHMENT_DIAGNOSTIC_UNAVAILABLE';
const state=value=>STATES.includes(value)?value:'UNKNOWN';
const cleanup=value=>['NOT_REQUESTED','UNCONFIRMED','CONFIRMED'].includes(value)?value:'UNCONFIRMED';
function snapshot(value){
  const work=value?.workflow,route=work?.route;
  return {state:state(value?.state),code:code(value?.code),
    workflow:work?{state:state(work.state),code:code(work.code),page_cleanup:cleanup(work.page_cleanup),
      route:route?{state:state(route.state),code:code(route.code),page_state:state(route.page_state),cleanup:cleanup(route.cleanup)}:null}:null};
}
function validate(raw){
  const value=pageCopy(raw);
  pageRequire(pageExact(value,['format','updated_ms','status'])&&value.format===VERSION&&
    Number.isSafeInteger(value.updated_ms)&&value.updated_ms>0&&
    attachmentCanonical(snapshot(value.status))===attachmentCanonical(value.status),'ATTACHMENT_DIAGNOSTIC_RECORD_INVALID');
  return value;
}

export class AttachmentAcceptanceJournal {
  #storage;#clock;#tail=Promise.resolve();#schedule;#unschedule;
  constructor({storage,clock=()=>Date.now(),schedule=(fn,ms)=>setTimeout(fn,ms),unschedule=id=>clearTimeout(id)}){
    pageRequire(['get','set','setAccessLevel'].every(k=>typeof storage?.[k]==='function'),'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
    this.#storage=storage;this.#clock=clock;this.#schedule=schedule;this.#unschedule=unschedule;
  }
  async #bounded(operation){
    let timer;const timeout=new Promise((_resolve,reject)=>{
      timer=this.#schedule(()=>reject(pageError('ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE')),3000);
    });
    try{return await Promise.race([operation,timeout]);}finally{this.#unschedule(timer);}
  }
  save(status){
    // Capture before awaiting an older write, so a late running write cannot
    // overwrite a newer failure/cancellation. No arbitrary payload is stored.
    const record=validate({format:VERSION,updated_ms:this.#clock(),status:snapshot(status)});
    const operation=this.#tail.then(async()=>{
      try {
        await this.#bounded(this.#storage.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'}));
        await this.#bounded(this.#storage.set({[ACCEPTANCE_DIAGNOSTIC_KEY]:record}));
        const saved=await this.#bounded(this.#storage.get(ACCEPTANCE_DIAGNOSTIC_KEY));
        pageRequire(attachmentCanonical(validate(saved?.[ACCEPTANCE_DIAGNOSTIC_KEY]))===attachmentCanonical(record),
          'ATTACHMENT_DIAGNOSTIC_RECORD_UNVERIFIED');
      }catch{throw pageError('ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');}
    });
    this.#tail=operation.catch(()=>{});return operation;
  }
  probe(){
    // The bounded probe key never replaces a previous run's diagnostic.
    const record={format:'attachment_acceptance_storage_probe_v1',nonce:crypto.randomUUID()};
    const expected=attachmentCanonical(record);
    const operation=this.#tail.then(async()=>{
      try {
        await this.#bounded(this.#storage.setAccessLevel({accessLevel:'TRUSTED_CONTEXTS'}));
        await this.#bounded(this.#storage.set({[ACCEPTANCE_PROBE_KEY]:record}));
        const saved=await this.#bounded(this.#storage.get(ACCEPTANCE_PROBE_KEY));
        pageRequire(attachmentCanonical(pageCopy(saved?.[ACCEPTANCE_PROBE_KEY]))===expected,
          'ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');
        return {storage_verified:true,diagnostic_version:VERSION};
      }catch{throw pageError('ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');}
    });
    this.#tail=operation.catch(()=>{});return operation;
  }
  async read(){
    await this.#tail;
    try {
      const saved=await this.#bounded(this.#storage.get(ACCEPTANCE_DIAGNOSTIC_KEY));
      if(!Object.hasOwn(saved,ACCEPTANCE_DIAGNOSTIC_KEY))return null;
      return validate(saved[ACCEPTANCE_DIAGNOSTIC_KEY]);
    }catch{throw pageError('ATTACHMENT_DIAGNOSTIC_STORAGE_UNAVAILABLE');}
  }
}

export function restoredAcceptanceDiagnostic(record){
  const {status,updated_ms}=validate(record);
  const interrupted=['STARTING','RUNNING','ACTIVE','RECEIVING','WAITING'].includes(status.state);
  return {ok:!interrupted&&['RECORDED','EMPTY'].includes(status.state),
    state:interrupted?'NEEDS_REVIEW':status.state,
    code:interrupted?'ATTACHMENT_ACCEPTANCE_INTERRUPTED':status.code,
    mode:'synthetic_attachment_acceptance',poe_send_enabled:false,automatic_retry:false,
    workflow:status.workflow,diagnostic_source:'saved_last_run',diagnostic_only:true,
    recorded_state:status.state,recorded_code:status.code,recorded_at_ms:updated_ms};
}
