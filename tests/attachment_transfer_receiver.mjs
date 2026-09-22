// Offline Windows stdio test harness. No Chrome APIs, network or files.
import {AttachmentReceiver,attachmentDigest} from '../extension/attachment-transfer.mjs';
let raw=Buffer.alloc(0),receiver;
function output(value) {
  const body=Buffer.from(JSON.stringify(value)),head=Buffer.alloc(4);
  head.writeUInt32LE(body.length);process.stdout.write(Buffer.concat([head,body]));
}
try {
  for await(const part of process.stdin) {
    if(raw.length+part.length>512*1024)throw Object.assign(new Error(),{code:'TRANSFER_TEST_INPUT_LIMIT'});
    raw=Buffer.concat([raw,part]);
  }
  let offset=0,first=true,frameCount=0;
  while(offset<raw.length) {
    if(raw.length-offset<4)throw Object.assign(new Error(),{code:'TRANSFER_TEST_FRAME_TRUNCATED'});
    const size=raw.readUInt32LE(offset);offset+=4;
    if(size===0||size>32768||offset+size>raw.length)throw Object.assign(new Error(),{code:'TRANSFER_TEST_FRAME_INVALID'});
    const frame=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(raw.subarray(offset,offset+size)));offset+=size;
    if(first) {
      receiver=new AttachmentReceiver(frame.offer,{clock:()=>frame.now_ms,schedule:()=>0,unschedule:()=>{}});
      first=false;
    } else {await receiver.accept(frame);frameCount++;}
  }
  const files=receiver.takeFiles(),descriptions=[];
  for(const f of files) {
    descriptions.push({name:f.name,size:f.bytes.length,sha256:await attachmentDigest(f.bytes)});
    f.bytes.fill(0);
  }
  output({ok:true,files:descriptions,frame_count:frameCount,buffered_bytes:receiver.bufferedBytes});
} catch(e) {
  output({ok:false,code:typeof e.code==='string'&&/^TRANSFER_[A-Z_]+$/.test(e.code)?e.code:'TRANSFER_TEST_FAILED',
          buffered_bytes:receiver?.bufferedBytes??0});process.exitCode=2;
}
