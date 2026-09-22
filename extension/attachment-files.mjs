// Inactive, page-independent File preparation. No DOM, input assignment,
// network, upload or submission. The trusted caller owns lifetime checks.
import {attachmentDigest,attachmentManifestValid,attachmentCanonical,attachmentFormatValid,attachmentPdfHeaderValid,attachmentPngHeaderValid} from './attachment-transfer.mjs';

const OFFER=['format','transfer_id','context_id','deadline_ms','manifest_sha256'];
const errors=new WeakSet();
const error=code=>{const e=Object.assign(new Error(code),{code});errors.add(e);return e;};
const require=(value,code)=>{if(!value)throw error(code);};
const hex=(v,n)=>typeof v==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(v);
const typed=Object.getPrototypeOf(Uint8Array.prototype);
const intrinsic=(prototype,name)=>Function.call.bind(Object.getOwnPropertyDescriptor(prototype,name).get);
const byteLength=intrinsic(typed,'byteLength'),byteOffset=intrinsic(typed,'byteOffset'),backing=intrinsic(typed,'buffer');
const bufferLength=intrinsic(ArrayBuffer.prototype,'byteLength');
const fill=Function.call.bind(Uint8Array.prototype.fill),set=Function.call.bind(Uint8Array.prototype.set);
const zero=bytes=>fill(bytes,0);
const copyBytes=source=>{const copy=new Uint8Array(byteLength(source));set(copy,source);return copy;};
function record(value,keys) {
  require(value!==null&&typeof value==='object'&&Object.getPrototypeOf(value)===Object.prototype,
    'ATTACHMENT_FILES_RECORD_INVALID');
  const descriptors=Object.getOwnPropertyDescriptors(value);
  require(Reflect.ownKeys(descriptors).length===keys.length&&keys.every(key=>
    Object.hasOwn(descriptors,key)&&descriptors[key].enumerable&&Object.hasOwn(descriptors[key],'value')),
    'ATTACHMENT_FILES_RECORD_INVALID');
  return Object.fromEntries(keys.map(key=>[key,descriptors[key].value]));
}
function array(value) {
  require(Array.isArray(value)&&Object.getPrototypeOf(value)===Array.prototype&&value.length>=1&&value.length<=3,
    'ATTACHMENT_FILES_BATCH_INVALID');
  const descriptors=Object.getOwnPropertyDescriptors(value);
  require(Reflect.ownKeys(descriptors).length===value.length+1&&Array.from({length:value.length},(_,i)=>String(i))
    .every(key=>Object.hasOwn(descriptors,key)&&descriptors[key].enumerable&&Object.hasOwn(descriptors[key],'value')),
    'ATTACHMENT_FILES_BATCH_INVALID');
  return Array.from({length:value.length},(_,i)=>descriptors[String(i)].value);
}
function offerCopy(value) {
  const offer=record(value,OFFER);
  require(attachmentFormatValid(offer.format)&&hex(offer.transfer_id,32)&&hex(offer.context_id,64)&&
    hex(offer.manifest_sha256,64)&&Number.isSafeInteger(offer.deadline_ms)&&offer.deadline_ms>0,
    'ATTACHMENT_FILES_OFFER_INVALID');
  return offer;
}

export class PreparedAttachmentFiles {
  #offer;#check;#File;#state='NEW';#code='ATTACHMENT_FILES_NOT_STARTED';#sources=[];#buffers=[];#files=[];#scratch=null;#manifest=null;
  constructor({offer,check,fileConstructor=globalThis.File}) {
    this.#offer=offerCopy(offer);
    require(typeof check==='function','ATTACHMENT_FILES_CHECK_REQUIRED');
    require(typeof fileConstructor==='function','ATTACHMENT_FILES_UNSUPPORTED');
    this.#check=check;this.#File=fileConstructor;
  }
  status(){return {state:this.#state,code:this.#code,poe_send_enabled:false,
    buffered_bytes:[...this.#sources,...this.#buffers].reduce((n,b)=>n+byteLength(b),0)+(this.#scratch?byteLength(this.#scratch):0),
    prepared_files:this.#files.length};}
  #clear(state,code) {
    this.#state=state;this.#code=code;
    for(const bytes of [...this.#sources,...this.#buffers])zero(bytes);
    this.#sources=[];this.#buffers=[];if(this.#scratch)zero(this.#scratch);this.#scratch=null;
    // File/Blob bytes are immutable. Drop owned references, not a claim of
    // erasing browser internals or File objects already handed to a caller.
    this.#files=[];this.#manifest=null;
  }
  #live() {
    require(['PREPARING','READY'].includes(this.#state),'ATTACHMENT_FILES_CLOSED');
    try{require(this.#check()===true,'ATTACHMENT_FILES_CONTEXT_CHANGED');}
    catch(e){throw errors.has(e)?e:error('ATTACHMENT_FILES_CHECK_FAILED');}
  }
  cancel(){if(this.#state!=='TAKEN')this.#clear('CANCELLED','ATTACHMENT_FILES_CANCELLED');}
  async prepare(value) {
    try {
      require(this.#state==='NEW','ATTACHMENT_FILES_ALREADY_STARTED');
      this.#state='PREPARING';this.#code='ATTACHMENT_FILES_PREPARING';
      const batch=record(value,['offer','manifest','files']);
      const files=array(batch.files).map(file=>record(file,['name','mime','sha256','bytes']));
      // These are owned Uint8Arrays from AttachmentReceiver, never SharedArrayBuffer,
      // subviews, Buffer subclasses or arbitrary byte-provider callbacks.
      require(files.every(file=>ArrayBuffer.isView(file.bytes)&&Object.getPrototypeOf(file.bytes)===Uint8Array.prototype&&
        Object.getPrototypeOf(backing(file.bytes))===ArrayBuffer.prototype&&byteOffset(file.bytes)===0&&
        byteLength(file.bytes)===bufferLength(backing(file.bytes))&&byteLength(file.bytes)>0&&byteLength(file.bytes)<=65536),
        'ATTACHMENT_FILES_BUFFER_INVALID');
      // The receiver has already handed these arrays off. Own recognized
      // sources before rejecting binding/lifetime so that rejection clears them.
      this.#sources=files.map(file=>file.bytes);this.#live();
      const offer=offerCopy(batch.offer);
      require(OFFER.every(key=>offer[key]===this.#offer[key]),'ATTACHMENT_FILES_BINDING_CHANGED');
      const manifest=record(batch.manifest,['files','total_bytes','chunk_bytes']);
      manifest.files=array(manifest.files).map(file=>record(file,['id','name','size','sha256','mime',
        ...(Object.getOwnPropertyDescriptor(file??{},'mime')?.value==='image/png'?['width','height']:[])]));
      require(attachmentManifestValid(manifest,offer.format),'ATTACHMENT_FILES_MANIFEST_INVALID');
      require(files.length===manifest.files.length,'ATTACHMENT_FILES_BATCH_INVALID');
      require(files.every((file,i)=>['name','mime','sha256'].every(key=>file[key]===manifest.files[i][key])&&
        byteLength(file.bytes)===manifest.files[i].size),'ATTACHMENT_FILES_METADATA_CHANGED');
      // Detach mutable caller aliases before the first await.
      this.#buffers=this.#sources.map(copyBytes);
      for(const bytes of this.#sources)zero(bytes);
      this.#sources=[];
      const digest=await attachmentDigest(new TextEncoder().encode(attachmentCanonical(manifest)));this.#live();
      require(digest===offer.manifest_sha256,'ATTACHMENT_FILES_MANIFEST_CHANGED');
      for(let i=0;i<this.#buffers.length;i++) {
        const bytes=this.#buffers[i],description=manifest.files[i];
        const digest=await attachmentDigest(bytes);this.#live();
        require(digest===description.sha256,'ATTACHMENT_FILES_BYTES_CHANGED');
        if(description.mime==='application/pdf')require(attachmentPdfHeaderValid(bytes),'ATTACHMENT_FILES_PDF_INVALID');
        else if(description.mime==='image/png')require(attachmentPngHeaderValid(bytes,description),'ATTACHMENT_FILES_PNG_INVALID');
        else {
          let text;
          try{text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);}catch{throw error('ATTACHMENT_FILES_TEXT_INVALID');}
          require(text.trim()&&!/\p{C}/u.test(text.replace(/[\t\r\n]/g,'')),'ATTACHMENT_FILES_TEXT_INVALID');
        }
        const file=new this.#File([bytes],description.name,{type:description.mime,lastModified:0,endings:'transparent'});
        this.#live();
        require(file instanceof this.#File&&file.name===description.name&&file.size===description.size&&
          file.type===description.mime&&file.lastModified===0,'ATTACHMENT_FILES_RESULT_INVALID');
        const readback=await file.arrayBuffer();
        // Retain the readback before checking cancellation so a late result
        // is zeroed by the same cleanup path instead of leaking a new buffer.
        require(readback instanceof ArrayBuffer&&bufferLength(readback)===description.size,'ATTACHMENT_FILES_RESULT_INVALID');
        this.#scratch=new Uint8Array(readback);this.#live();
        const actual=await attachmentDigest(this.#scratch);this.#live();
        require(actual===description.sha256,'ATTACHMENT_FILES_RESULT_CHANGED');
        zero(this.#scratch);this.#scratch=null;zero(bytes);this.#files.push(file);
      }
      this.#buffers=[];this.#live();this.#manifest=manifest;
      this.#state='READY';this.#code='ATTACHMENT_FILES_READY';return this.status();
    } catch(e) {
      const code=['CANCELLED','FAILED'].includes(this.#state)?this.#code:
        errors.has(e)?e.code:'ATTACHMENT_FILES_PREPARATION_FAILED';
      this.#clear(this.#state==='CANCELLED'?'CANCELLED':'FAILED',code);throw error(code);
    }
  }
  manifest() {
    try {
      this.#live();require(this.#state==='READY','ATTACHMENT_FILES_NOT_READY');
      // Only verified metadata leaves this method; File objects stay owned here.
      return {files:this.#manifest.files.map(file=>({...file})),total_bytes:this.#manifest.total_bytes,
        chunk_bytes:this.#manifest.chunk_bytes};
    } catch(e) {
      const code=errors.has(e)?e.code:'ATTACHMENT_FILES_PREPARATION_FAILED';
      this.#clear(this.#state==='CANCELLED'?'CANCELLED':'FAILED',code);throw error(code);
    }
  }
  takeFiles() {
    try {
      this.#live();require(this.#state==='READY','ATTACHMENT_FILES_NOT_READY');
      const files=Object.freeze([...this.#files]);this.#files=[];this.#manifest=null;
      this.#state='TAKEN';this.#code='ATTACHMENT_FILES_TAKEN';
      return files;
    } catch(e) {
      const code=errors.has(e)?e.code:'ATTACHMENT_FILES_PREPARATION_FAILED';
      this.#clear('FAILED',code);throw error(code);
    }
  }
}
