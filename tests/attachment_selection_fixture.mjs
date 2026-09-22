import {parseHTML} from 'linkedom';
import {fixture} from './attachment_preview_fixture.mjs';
import {AttachmentReceiver,attachmentCanonical,attachmentDigest} from '../extension/attachment-transfer.mjs';
import {PreparedAttachmentFiles} from '../extension/attachment-files.mjs';
import {FileInputTransfer} from '../extension/file-input-transfer.mjs';
import {PoeFileSelection} from '../extension/poe-file-selection.mjs';
import {pngImage} from './attachment_png_fixture.mjs';

export async function renderCards(document,files) {
  const wrapper=document.querySelector('[class^="GrowingTextArea_"]');
  let strip=document.querySelector('[class^="ChatMessageInputAttachments_container__"]');
  if(!strip){strip=document.createElement('div');strip.className='ChatMessageInputAttachments_container__fixture';wrapper.append(strip);}
  strip.replaceChildren();
  for(const file of files) {
    const card=document.createElement('div');card.className='Dismissable_dismissableContainer__fixture ChatMessageInputAttachments_attachment__fixture';
    card.innerHTML='<div class="FileInfo_fileInfo__fixture"><img class="FileInfo_fileTypePreviewIcon__fixture">'+
      '<div class="FileInfo_textPane__fixture"><div class="FileInfo_title__fixture"></div>'+
      '<div class="FileInfo_metadata__fixture"><span class="FileInfo_fileType__fixture">TXT</span></div></div></div>'+
      '<button class="Dismissable_dismissButton__fixture"><svg class="Dismissable_icon__fixture"><path d="M0 0"></path></svg></button>';
    if((file.type??file.mime)==='image/png'){
      let dimensions=file;
      if(!Number.isInteger(file.width)){
        const bytes=new DataView(await file.arrayBuffer());dimensions={...file,name:file.name,width:bytes.getUint32(16),height:bytes.getUint32(20)};
      }
      card.firstElementChild.replaceWith(pngImage(document,dimensions));strip.append(card);continue;
    }
    card.querySelector('img').setAttribute('alt',file.name);card.querySelector('[class^="FileInfo_title__"]').textContent=file.name;
    card.querySelector('[class^="FileInfo_fileType__"]').textContent=(file.type??file.mime)==='application/pdf'?'PDF':'TXT';
    card.querySelector('[class^="FileInfo_metadata__"]').append(document.createTextNode(` · ${file.size} byte`));strip.append(card);
  }
  document.querySelector('[aria-label="Send message"]').disabled=files.length===0;
}

export function nativeSelectionFixture(document,{autoCards=true}={}) {
  const window=document.defaultView,events=[],assigned=new WeakMap();let assignments=0,setterHook=null;
  const input=document.querySelector('input[type="file"]');
  class FileList {constructor(files=[]){this.values=files;}get length(){return this.values.length;}item(index){return this.values[index]??null;}}
  class DataTransferItemList {constructor(files){this.values=files;}add(file){this.values.push(file);return {kind:'file'};}}
  class DataTransfer {constructor(){this.values=[];this.list=new FileList(this.values);this.itemList=new DataTransferItemList(this.values);}
    get files(){return this.list;}get items(){return this.itemList;}}
  Object.defineProperty(window.HTMLInputElement.prototype,'files',{configurable:true,
    get(){return assigned.get(this)||new FileList();},set(list){assignments++;assigned.set(this,list);setterHook?.(this,list);}});
  const realm={HTMLInputElement:window.HTMLInputElement,Event:window.Event,EventTarget:window.EventTarget,
    File,Blob,FileList,DataTransfer,DataTransferItemList};
  for(const type of ['input','change'])input.addEventListener(type,event=>{
    events.push({type:event.type,bubbles:event.bubbles});
    if(type==='change'&&autoCards)renderCards(document,[...assigned.get(input).values]);
  });
  return {realm,events,input,get assignments(){return assignments;},setSetterHook:value=>{setterHook=value;},
    occupy:()=>assigned.set(input,new FileList([new File(['private draft'],'existing.txt')]))};
}

export async function selectionFixture({contents,options={},autoCards=true,profile='txt'}={}) {
  const f=await fixture(contents),events=[],assigned=new WeakMap();let assignments=0,setterHook=null;
  if(profile==='pdf') {
    f.offer.format='attachment_pdf_bytes_v1';
    for(const file of f.frames[0].manifest.files){file.name='followup-stock.pdf';file.mime='application/pdf';}
    f.offer.manifest_sha256=await attachmentDigest(new TextEncoder().encode(attachmentCanonical(f.frames[0].manifest)));
    for(const frame of f.frames)frame.format=f.offer.format;
    f.frames.at(-1).manifest_sha256=f.offer.manifest_sha256;
  } else if(profile!=='txt')throw new Error('Unsupported selection fixture profile');
  const {window}=parseHTML('<html><body><main><p>New chat</p><h2>GPT-5.4-Nano</h2>'+
    '<div class="GrowingTextArea_growWrap__fixture ChatMessageInputContainer_textArea__fixture"><textarea placeholder="Message"></textarea></div>'+
    '<button aria-label="Select attachment"></button><button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
  const document=window.document,input=document.querySelector('input[type="file"]');
  globalThis.document=document;globalThis.location={href:f.context.target_url};
  globalThis.getComputedStyle=e=>({display:e.style.display||'block',visibility:e.style.visibility||'visible',opacity:e.style.opacity||'1'});
  class FileList {constructor(files=[]){this.values=files;}get length(){return this.values.length;}item(index){return this.values[index]??null;}}
  class DataTransferItemList {constructor(files){this.values=files;}add(file){this.values.push(file);return {kind:'file'};}}
  class DataTransfer {constructor(){this.values=[];this.list=new FileList(this.values);this.itemList=new DataTransferItemList(this.values);}
    get files(){return this.list;}get items(){return this.itemList;}}
  Object.defineProperty(window.HTMLInputElement.prototype,'files',{configurable:true,
    get(){return assigned.get(this)||new FileList();},set(list){assignments++;assigned.set(this,list);setterHook?.(this,list);}});
  const realm={HTMLInputElement:window.HTMLInputElement,Event:window.Event,EventTarget:window.EventTarget,
    File,Blob,FileList,DataTransfer,DataTransferItemList};
  const platform=new FileInputTransfer(realm);
  for(const type of ['input','change'])input.addEventListener(type,event=>{
    events.push({type:event.type,bubbles:event.bubbles});if(type==='change'&&autoCards)renderCards(document,f.frames[0].manifest.files);
  });
  const receiver=new AttachmentReceiver(f.offer,{clock:()=>f.time.wall,schedule:f.time.schedule,unschedule:f.time.unschedule});
  for(const frame of f.frames)await receiver.accept(frame);
  const prepared=new PreparedAttachmentFiles({offer:f.offer,check:()=>true});await prepared.prepare(receiver.takeBatch());
  const permit={format:'attachment_file_selection_permit_v1',intent_id:'4'.repeat(32),selection_id:'5'.repeat(32),
    context_id:f.offer.context_id,manifest_sha256:f.offer.manifest_sha256,deadline_ms:f.offer.deadline_ms,
    file_selection_enabled:true,poe_send_enabled:false,upload_verified:false};
  const selector=new PoeFileSelection({prepared,offer:f.offer,context:f.context,permit,readContext:()=>({...f.context}),platform,
    clock:()=>f.time.wall,monotonic:()=>f.time.mono,schedule:f.time.schedule,unschedule:f.time.unschedule,...options});
  return {...f,document,window,input,realm,platform,prepared,permit,selector,events,get assignments(){return assignments;},
    setSetterHook:value=>{setterHook=value;},render:files=>renderCards(document,files),
    occupy:()=>assigned.set(input,new FileList([new File(['private draft'],'existing.txt')]))};
}
