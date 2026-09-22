import {AttachmentPreviewClient} from '../extension/attachment-preview-client.mjs';
import {attachmentDigest} from '../extension/attachment-transfer.mjs';

export const encode=s=>new TextEncoder().encode(s);
const canon=o=>JSON.stringify(o,(_k,v)=>v&&typeof v==='object'&&!Array.isArray(v)?
  Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])):v);
export class Signal {
  listeners=new Set();
  addListener(fn){this.listeners.add(fn);}
  removeListener(fn){this.listeners.delete(fn);}
  emit(value){for(const fn of [...this.listeners])fn(value);}
}
export class FakeTime {
  wall=1000;mono=0;elapsed=0;next=0;timers=new Map();
  schedule=(fn,ms)=>{const id=++this.next;this.timers.set(id,{fn,at:this.elapsed+ms});return id;};
  unschedule=id=>this.timers.delete(id);
  advance(ms,{wall=true,mono=true,fire=true}={}) {
    this.elapsed+=ms;if(wall)this.wall+=ms;if(mono)this.mono+=ms;
    if(fire)for(let count=0;count<1000;count++) {
      const item=[...this.timers].find(([,v])=>v.at<=this.elapsed);if(!item)break;
      this.timers.delete(item[0]);item[1].fn();
    }
  }
}
export async function fixture(contents=[encode('海星73。\n')],options={}) {
  const time=new FakeTime(),context={tab_id:12,document_id:'synthetic-document',
    target_url:'https://poe.com/GPT-5.4-Nano',history_sha256:'b'.repeat(64)};
  const job={task_id:'c'.repeat(32),...context};
  const manifest={files:[],total_bytes:contents.reduce((n,b)=>n+b.length,0),chunk_bytes:16384};
  for(let i=0;i<contents.length;i++)manifest.files.push({id:String(i+1).repeat(32),name:`合成-${i}.txt`,
    size:contents[i].length,sha256:await attachmentDigest(contents[i]),mime:'text/plain'});
  const offer={format:'attachment_bytes_v1',transfer_id:'d'.repeat(32),context_id:'e'.repeat(64),
    deadline_ms:31000,manifest_sha256:await attachmentDigest(encode(canon(manifest)))};
  let seq=0;
  const base=kind=>({format:offer.format,transfer_id:offer.transfer_id,context_id:offer.context_id,seq:seq++,kind});
  const frames=[{...base('begin'),deadline_ms:offer.deadline_ms,manifest}];
  for(let i=0;i<contents.length;i++)for(let offset=0;offset<contents[i].length;offset+=16384) {
    const part=contents[i].slice(offset,offset+16384);
    frames.push({...base('chunk'),file_id:manifest.files[i].id,offset,size:part.length,
      sha256:await attachmentDigest(part),data:Buffer.from(part).toString('base64')});
  }
  frames.push({...base('end'),manifest_sha256:offer.manifest_sha256});
  const port={onMessage:new Signal(),onDisconnect:new Signal(),requests:[],disconnects:0,hook:null,
    disconnect(){this.disconnects++;this.onDisconnect.emit();},
    postMessage(request) {
      this.requests.push(structuredClone(request));
      const value=request.action==='hello'?{session:'f'.repeat(32),run_id:'a'.repeat(32),capabilities:['attachment_bytes_v1']}:
        request.action==='start'?{offer}:request.action==='frame'?{frame:frames[request.frame_seq]}:
        {status:{state:'OPEN',code:'ATTACHMENT_HOST_READY',recovered_tasks:0,active:true,buffered_bytes:0}};
      const reply=structuredClone({v:5,ok:true,mode:'attachment_repository_preview',poe_send_enabled:false,
        nonce:request.nonce,seq:request.seq,...value});
      if(this.hook?.(request,reply)===false)return;
      this.onMessage.emit(reply);
    }};
  const client=new AttachmentPreviewClient({port,readContext:()=>({...context}),clock:()=>time.wall,monotonic:()=>time.mono,
    schedule:time.schedule,unschedule:time.unschedule,...options});
  return {client,port,time,context,job,offer,frames,contents};
}
export async function until(condition) {
  const deadline=Date.now()+3000;
  while(!condition()){if(Date.now()>=deadline)throw new Error('TEST_CONDITION_TIMEOUT');await new Promise(resolve=>setImmediate(resolve));}
}
