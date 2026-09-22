import {FileInputTransfer} from '/extension/file-input-transfer.mjs';
import {attachmentDigest} from '/extension/attachment-transfer.mjs';
const result=document.getElementById('result'),input=document.getElementById('synthetic-input'),events=[];
let transfer,bytes,file;
const require=value=>{if(!value)throw new Error('CHECK_FAILED');};
try {
  const response=await fetch('/examples/attachment-test.txt');require(response.ok);
  bytes=new Uint8Array(await response.arrayBuffer());
  const expected='ab7a020c333c22a9d68acebd0153669af6c003ec5a31a030671824bce1e8162c';
  require(bytes.length===109&&await attachmentDigest(bytes)===expected);
  file=new File([bytes],'attachment-test.txt',{type:'text/plain',lastModified:0,endings:'transparent'});
  for(const type of ['input','change'])input.addEventListener(type,e=>events.push({type:e.type,bubbles:e.bubbles,composed:e.composed,trusted:e.isTrusted}));
  transfer=new FileInputTransfer();require(transfer.empty(input));transfer.stage([file]);
  for(const actual of transfer.stagedFiles()) {
    const readback=new Uint8Array(await transfer.read(actual));
    try{require(await attachmentDigest(readback)===expected);}finally{readback.fill(0);}
  }
  transfer.assign(input);const selected=transfer.inputFiles(input);require(selected.length===1);
  const metadata=transfer.describe(selected[0]);require(metadata.name==='attachment-test.txt'&&metadata.size===109&&metadata.type==='text/plain'&&metadata.lastModified===0);
  const readback=new Uint8Array(await transfer.read(selected[0]));
  try{require(await attachmentDigest(readback)===expected);}finally{readback.fill(0);}
  transfer.emit(input,'input');transfer.emit(input,'change');
  require(JSON.stringify(events)===JSON.stringify(['input','change'].map(type=>({type,bubbles:true,composed:true,trusted:false}))));
  // This input belongs solely to this synthetic local page, not the Poe site.
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'files').set.call(input,new DataTransfer().files);
  require(transfer.empty(input));selected.length=0;transfer.release();bytes.fill(0);file=null;
  result.textContent=JSON.stringify({ok:true,code:'CHROME_NATIVE_FILE_INPUT_PASSED',files:1,bytes:109,sha256:expected,
    events,input_files_after:0,real_poe_used:false,uploaded:false,question_sent:false},null,2);
}catch{result.textContent=JSON.stringify({ok:false,code:'CHROME_NATIVE_FILE_INPUT_FAILED',real_poe_used:false,uploaded:false});}
finally{transfer?.release();bytes?.fill(0);file=null;}
