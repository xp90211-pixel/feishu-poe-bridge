// Offline byte-reassembly component. Not imported by the live extension.
// A trusted caller must pin the offer to its authorized frozen job/document.
const FORMAT='attachment_bytes_v1', CHUNK=16384, FILE_MAX=65536, TOTAL_MAX=131072;
const PDF_FORMAT='attachment_pdf_bytes_v1';
const PNG_FORMAT='attachment_png_bytes_v1';
export function attachmentFormatValid(format){return [FORMAT,PDF_FORMAT,PNG_FORMAT].includes(format);}
export function attachmentPngHeaderValid(bytes,file){
  // Envelope/dimension consistency only. The host verifies the full bounded
  // PNG structure; original-byte hashes are independently checked on both ends.
  if(!(bytes instanceof Uint8Array)||bytes.length<57||bytes.length>FILE_MAX)return false;
  const start=[137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82];
  const end=[0,0,0,0,73,69,78,68,174,66,96,130];
  const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  return start.every((v,i)=>bytes[i]===v)&&end.every((v,i)=>bytes[bytes.length-12+i]===v)&&
    [8,2,0,0,0].every((v,i)=>bytes[24+i]===v)&&
    view.getUint32(16)===file.width&&view.getUint32(20)===file.height&&
    integer(file.width,1,1024)&&integer(file.height,1,1024)&&file.width*file.height<=262144;
}
export function attachmentPdfHeaderValid(bytes){
  // Envelope check only. The host's pinned optional parser checks document
  // structure before bytes are frozen; the receiver independently checks hashes.
  return bytes instanceof Uint8Array&&bytes.length>0&&bytes.length<=FILE_MAX&&
    /^%PDF-1\.[0-7][\r\n]/.test(new TextDecoder('latin1').decode(bytes.subarray(0,10)))&&
    /%%EOF[\t\n\f\r ]*$/.test(new TextDecoder('latin1').decode(bytes.subarray(-1024)));
}
const encoder=new TextEncoder();
const hex=(s,n)=>typeof s==='string'&&new RegExp(`^[0-9a-f]{${n}}$`).test(s);
const integer=(v,min,max)=>Number.isSafeInteger(v)&&v>=min&&v<=max;
const exact=(o,keys)=>o!==null&&typeof o==='object'&&!Array.isArray(o)&&
  Object.getPrototypeOf(o)===Object.prototype&&Object.keys(o).length===keys.length&&keys.every(k=>Object.hasOwn(o,k));
const canonical=o=>JSON.stringify(o,(_k,v)=>v&&typeof v==='object'&&!Array.isArray(v)?
  Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])):v);
export async function attachmentDigest(bytes) {
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),n=>n.toString(16).padStart(2,'0')).join('');
}
const error=code=>Object.assign(new Error(code),{code});
function validName(name,mime) {
  return typeof name==='string'&&Array.from(name).length>=1&&Array.from(name).length<=120&&
    name===name.trim()&&!/[ .]$|[<>:"/\\|?*]|\p{C}/u.test(name)&&
    (mime==='text/plain'?/\.txt$/i.test(name):mime==='application/pdf'?/\.pdf$/i.test(name):mime==='image/png'&&/\.png$/i.test(name))&&
    !/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i.test(name.split('.')[0]);
}
function validManifest(m,format=null) {
  if(!exact(m,['files','total_bytes','chunk_bytes'])||m.chunk_bytes!==CHUNK||
    !integer(m.total_bytes,1,TOTAL_MAX)||!Array.isArray(m.files)||!integer(m.files.length,1,3))return false;
  const mime=m.files[0]?.mime;
  const expectedFormat={'text/plain':FORMAT,'application/pdf':PDF_FORMAT,'image/png':PNG_FORMAT}[mime];
  if(!expectedFormat||mime!=='text/plain'&&m.files.length!==1||format!==null&&format!==expectedFormat)return false;
  const ids=new Set(),names=new Set();let total=0;
  for(const f of m.files) {
    if(!exact(f,['id','name','size','sha256','mime',...(mime==='image/png'?['width','height']:[])])||!hex(f.id,32)||!validName(f.name,f.mime)||
      !integer(f.size,1,FILE_MAX)||!hex(f.sha256,64)||f.mime!==mime)return false;
    if(mime==='image/png'&&(!integer(f.width,1,1024)||!integer(f.height,1,1024)||f.width*f.height>262144))return false;
    const name=f.name.normalize('NFKC').toLowerCase();
    if(ids.has(f.id)||names.has(name))return false;
    ids.add(f.id);names.add(name);total+=f.size;
  }
  return total===m.total_bytes&&total<=TOTAL_MAX;
}
export {validManifest as attachmentManifestValid, canonical as attachmentCanonical};

export class AttachmentReceiver {
  #offer;#clock;#schedule;#unschedule;#timer=null;#state='NEW';#buffers=[];#manifest=null;
  #seq=0;#file=0;#offset=0;#received=0;#busy=false;#epoch=0;
  constructor(offer,{clock=()=>Date.now(),schedule=(f,ms)=>setTimeout(f,ms),unschedule=id=>clearTimeout(id)}={}) {
    const now=clock();
    if(!exact(offer,['format','transfer_id','context_id','deadline_ms','manifest_sha256'])||
      !attachmentFormatValid(offer.format)||!hex(offer.transfer_id,32)||!hex(offer.context_id,64)||
      !hex(offer.manifest_sha256,64)||!integer(offer.deadline_ms,now+1,now+30000))throw error('TRANSFER_OFFER_INVALID');
    this.#offer={...offer};this.#clock=clock;this.#schedule=schedule;this.#unschedule=unschedule;
  }
  get state(){return this.#state;}
  get bufferedBytes(){return this.#buffers.reduce((n,b)=>n+b.byteLength,0);}
  status(){return {state:this.#state,received_bytes:this.#received,buffered_bytes:this.bufferedBytes};}
  #clear(state) {
    this.#epoch++;this.#state=state;
    if(this.#timer!==null){this.#unschedule(this.#timer);this.#timer=null;}
    for(const b of this.#buffers)b.fill(0);
    this.#buffers=[];this.#manifest=null;
  }
  #fail(code){this.#clear(code==='TRANSFER_EXPIRED'?'EXPIRED':'FAILED');throw error(code);}
  #live(epoch) {
    if(epoch!==this.#epoch||!['NEW','RECEIVING','DONE'].includes(this.#state))throw error('TRANSFER_CLOSED');
    if(this.#clock()>=this.#offer.deadline_ms)this.#fail('TRANSFER_EXPIRED');
  }
  cancel(){if(this.#state!=='TAKEN')this.#clear('CANCELLED');}
  async accept(frame) {
    if(this.#busy)this.#fail('TRANSFER_CONCURRENT_FRAME');
    if(this.#state==='DONE')this.#fail('TRANSFER_CLOSED');
    if(!['NEW','RECEIVING'].includes(this.#state))throw error('TRANSFER_CLOSED');
    this.#busy=true;const epoch=this.#epoch;
    try {
      this.#live(epoch);
      if(!frame||frame.format!==this.#offer.format||frame.transfer_id!==this.#offer.transfer_id||
        frame.context_id!==this.#offer.context_id)this.#fail('TRANSFER_BINDING_MISMATCH');
      if(!integer(frame.seq,0,12)||frame.seq!==this.#seq)this.#fail('TRANSFER_SEQUENCE_INVALID');
      const base=['format','transfer_id','context_id','seq','kind'];
      if(frame.kind==='abort') {
        if(!exact(frame,[...base,'code'])||frame.code!=='TRANSFER_CANCELLED')this.#fail('TRANSFER_FRAME_INVALID');
        this.#seq++;this.#clear('CANCELLED');return this.status();
      }
      if(this.#state==='NEW') {
        if(frame.kind!=='begin'||!exact(frame,[...base,'deadline_ms','manifest'])||
          frame.deadline_ms!==this.#offer.deadline_ms||!validManifest(frame.manifest,this.#offer.format))this.#fail('TRANSFER_MANIFEST_INVALID');
        // Copy before awaiting so a caller cannot mutate an accepted manifest.
        const manifest=JSON.parse(canonical(frame.manifest));
        const actual=await attachmentDigest(encoder.encode(canonical(manifest)));this.#live(epoch);
        if(actual!==this.#offer.manifest_sha256)this.#fail('TRANSFER_MANIFEST_CHANGED');
        this.#manifest=manifest;this.#buffers=manifest.files.map(f=>new Uint8Array(f.size));
        this.#state='RECEIVING';
        this.#timer=this.#schedule(()=>this.#clear('EXPIRED'),this.#offer.deadline_ms-this.#clock());
      } else if(frame.kind==='chunk') {
        if(!exact(frame,[...base,'file_id','offset','size','sha256','data'])||
          this.#file>=this.#manifest.files.length)this.#fail('TRANSFER_FRAME_INVALID');
        const f=this.#manifest.files[this.#file];
        const expected=Math.min(CHUNK,f.size-this.#offset);
        if(frame.file_id!==f.id||frame.offset!==this.#offset||frame.size!==expected||
          !hex(frame.sha256,64)||typeof frame.data!=='string'||frame.data.length!==4*Math.ceil(expected/3)||
          !/^[A-Za-z0-9+/]*={0,2}$/.test(frame.data))this.#fail('TRANSFER_CHUNK_INVALID');
        let decoded;try{decoded=atob(frame.data);}catch{this.#fail('TRANSFER_CHUNK_INVALID');}
        if(decoded.length!==expected||btoa(decoded)!==frame.data)this.#fail('TRANSFER_CHUNK_INVALID');
        const bytes=Uint8Array.from(decoded,ch=>ch.charCodeAt(0));
        const expectedHash=frame.sha256;
        try {
          const hash=await attachmentDigest(bytes);this.#live(epoch);
          if(hash!==expectedHash)this.#fail('TRANSFER_CHUNK_CHANGED');
          this.#buffers[this.#file].set(bytes,this.#offset);
        } finally {bytes.fill(0);}
        this.#received+=expected;this.#offset+=expected;
        if(this.#offset===f.size){this.#file++;this.#offset=0;}
      } else if(frame.kind==='end') {
        if(!exact(frame,[...base,'manifest_sha256'])||frame.manifest_sha256!==this.#offer.manifest_sha256||
          this.#file!==this.#manifest.files.length||this.#received!==this.#manifest.total_bytes)this.#fail('TRANSFER_INCOMPLETE');
        for(let i=0;i<this.#buffers.length;i++) {
          const hash=await attachmentDigest(this.#buffers[i]);this.#live(epoch);
          if(hash!==this.#manifest.files[i].sha256)this.#fail('TRANSFER_FILE_CHANGED');
          if(this.#offer.format===PDF_FORMAT){
            if(!attachmentPdfHeaderValid(this.#buffers[i]))this.#fail('TRANSFER_PDF_REJECTED');
            continue;
          }
          if(this.#offer.format===PNG_FORMAT){
            if(!attachmentPngHeaderValid(this.#buffers[i],this.#manifest.files[i]))this.#fail('TRANSFER_PNG_REJECTED');
            continue;
          }
          let text;try{text=new TextDecoder('utf-8',{fatal:true}).decode(this.#buffers[i]);}
          catch{this.#fail('TRANSFER_UTF8_REQUIRED');}
          if(!text.trim()||/\p{C}/u.test(text.replace(/[\t\r\n]/g,'')))this.#fail('TRANSFER_TEXT_REJECTED');
        }
        this.#state='DONE';
      } else this.#fail('TRANSFER_FRAME_INVALID');
      this.#seq++;return this.status();
    } catch(e) {
      if(!['CANCELLED','EXPIRED','FAILED'].includes(this.#state))this.#clear('FAILED');
      throw error(typeof e?.code==='string'&&/^TRANSFER_[A-Z_]+$/.test(e.code)?e.code:'TRANSFER_FAILED');
    } finally {this.#busy=false;}
  }
  takeBatch() {
    this.#live(this.#epoch);
    if(this.#state!=='DONE')this.#fail('TRANSFER_INCOMPLETE');
    const files=this.#manifest.files.map((f,i)=>({name:f.name,mime:f.mime,sha256:f.sha256,bytes:this.#buffers[i]}));
    const batch={offer:{...this.#offer},manifest:JSON.parse(canonical(this.#manifest)),files};
    // Transfer ownership only after every file passed. Never expose partial data.
    if(this.#timer!==null){this.#unschedule(this.#timer);this.#timer=null;}
    this.#buffers=[];this.#manifest=null;this.#state='TAKEN';this.#epoch++;
    return batch;
  }
  takeFiles(){return this.takeBatch().files;}
}
