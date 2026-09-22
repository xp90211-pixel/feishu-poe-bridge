import assert from 'node:assert/strict';
import test from 'node:test';
import {selectionFixture} from './attachment_selection_fixture.mjs';
import {PoeFileSelection} from '../extension/poe-file-selection.mjs';
import {FileInputTransfer} from '../extension/file-input-transfer.mjs';
import {poeAttachmentDom} from '../extension/poe-attachment-dom.mjs';
import {until,encode} from './attachment_preview_fixture.mjs';

const clean=f=>{assert.equal(f.selector.status().prepared_files,0);assert.equal(f.selector.status().buffered_bytes,0);assert.equal(f.time.timers.size,0);};
const roundedCards=f=>f.input.addEventListener('change',()=>{
  f.document.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
});

test('1805-byte PDF displayed as 2 kB still needs exact original bytes and only one file assignment',async()=>{
  const head='%PDF-1.4\n',tail='\n%%EOF\n';
  for(const kind of ['matched','corrupt_bytes','neighbor_size','invalid_count']) {
    const size=kind==='neighbor_size'?1806:1805,bytes=encode(head+'x'.repeat(size-head.length-tail.length)+tail);
    const inspect=args=>{const ui=poeAttachmentDom(args);if(kind==='invalid_count')ui.rounded_size_files=2;return ui;};
    const f=await selectionFixture({contents:[bytes],profile:'pdf',options:{inspect}});
    f.input.addEventListener('change',()=>document.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB');
    if(kind==='corrupt_bytes')f.setSetterHook((_input,list)=>{
      const altered=bytes.slice();altered[20]=121;
      list.values[0]=new File([altered],list.values[0].name,{type:'application/pdf',lastModified:0});
    });
    const result=await f.selector.select();assert.equal(f.assignments,1);
    assert.equal(result.upload_verified,false);assert.equal(result.poe_send_enabled,false);
    if(kind==='matched') {
      assert.equal(result.ok,true,result.code);assert.equal(result.input_bytes_verified,true);assert.equal(result.ui_cards_matched,true);
      const ui=poeAttachmentDom({target_url:f.context.target_url,manifest:f.frames[0].manifest});
      assert.equal(ui.exact_metadata_match,false);assert.equal(ui.file_bytes_verified,false);
    } else if(kind==='corrupt_bytes') {
      assert.equal(result.code,'POE_FILE_SELECTION_BYTES_CHANGED');assert.equal(result.input_bytes_verified,false);assert.equal(f.events.length,0);
    } else {assert.equal(result.code,'POE_FILE_SELECTION_UI_UNVERIFIED');assert.equal(result.input_bytes_verified,true);}
    clean(f);
    assert.equal((await f.selector.select()).code,'POE_FILE_SELECTION_ALREADY_STARTED');assert.equal(f.assignments,1);
  }
});

test('1933-byte PDF rounded card requires an exact FileList byte readback and one assignment',async()=>{
  const head='%PDF-1.4\n',tail='\n%%EOF\n';
  for(const kind of ['matched','corrupt_bytes','neighbor_size','invalid_count']) {
    const size=kind==='neighbor_size'?1932:1933,bytes=encode(head+'x'.repeat(size-head.length-tail.length)+tail);
    const inspect=args=>{const ui=poeAttachmentDom(args);if(kind==='invalid_count')ui.rounded_size_files=2;return ui;};
    const f=await selectionFixture({contents:[bytes],profile:'pdf',options:{inspect}});
    f.input.addEventListener('change',()=>document.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 2 kB');
    if(kind==='corrupt_bytes')f.setSetterHook((_input,list)=>{
      const altered=bytes.slice();altered[20]=121;
      list.values[0]=new File([altered],list.values[0].name,{type:'application/pdf',lastModified:0});
    });
    const result=await f.selector.select();assert.equal(f.assignments,1);
    assert.equal(result.upload_verified,false);assert.equal(result.poe_send_enabled,false);
    if(kind==='matched') {
      assert.equal(result.ok,true,result.code);assert.equal(result.input_bytes_verified,true);assert.equal(result.ui_cards_matched,true);
      const ui=poeAttachmentDom({target_url:f.context.target_url,manifest:f.frames[0].manifest});
      assert.equal(ui.exact_metadata_match,false);assert.equal(ui.file_bytes_verified,false);
    } else if(kind==='corrupt_bytes') {
      assert.equal(result.code,'POE_FILE_SELECTION_BYTES_CHANGED');assert.equal(result.input_bytes_verified,false);assert.equal(f.events.length,0);
    } else {assert.equal(result.code,'POE_FILE_SELECTION_UI_UNVERIFIED');assert.equal(result.input_bytes_verified,true);}
    clean(f);
  }
});
test('the observed 64 KiB display can match only alongside exact native byte readback',async()=>{
  const f=await selectionFixture({contents:[encode('x'.repeat(65536)),encode('small file')]});roundedCards(f);
  const result=await f.selector.select();assert.equal(result.ok,true,result.code);
  assert.equal(result.input_bytes_verified,true);assert.equal(result.ui_cards_matched,true);
  assert.equal(result.upload_verified,false);assert.equal(result.poe_send_enabled,false);assert.equal(f.assignments,1);
  const ui=poeAttachmentDom({target_url:f.context.target_url,manifest:f.frames[0].manifest});
  assert.equal(ui.exact_metadata_match,false);assert.equal(ui.file_bytes_verified,false);assert.equal(ui.rounded_size_files,1);clean(f);
});
test('three rounded cards still require every original byte and one FileList assignment',async()=>{
  const contents=[65536,32768,32768].map((size,i)=>encode(String(i).repeat(size)));
  for(const corrupt of [false,true]) {
    const f=await selectionFixture({contents});
    f.input.addEventListener('change',()=>document.querySelectorAll('[class^="FileInfo_metadata__"]').forEach(
      (node,i)=>node.lastChild.textContent=` · ${i===0?66:33} kB`));
    if(corrupt)f.setSetterHook((_input,list)=>{
      list.values[2]=new File(['z'.repeat(32768)],list.values[2].name,{type:'text/plain',lastModified:0});
    });
    const result=await f.selector.select();assert.equal(f.assignments,1);
    assert.equal(result.input_bytes_verified,!corrupt);assert.equal(result.ui_cards_matched,!corrupt);
    assert.equal(result.upload_verified,false);assert.equal(result.poe_send_enabled,false);
    if(corrupt){assert.equal(result.code,'POE_FILE_SELECTION_BYTES_CHANGED');assert.equal(f.events.length,0);}
    else {assert.equal(result.ok,true,result.code);assert.equal(f.input.files.length,3);}
    clean(f);
  }
});

test('a rounded card cannot rescue corrupt native bytes of the same length',async()=>{
  const f=await selectionFixture({contents:[encode('x'.repeat(65536))]});roundedCards(f);
  f.setSetterHook((_input,list)=>{list.values[0]=new File(['y'.repeat(65536)],list.values[0].name,{type:'text/plain',lastModified:0});});
  const result=await f.selector.select();assert.equal(result.code,'POE_FILE_SELECTION_BYTES_CHANGED');
  assert.equal(result.input_bytes_verified,false);assert.equal(result.ui_cards_matched,false);
  assert.equal(f.assignments,1);assert.equal(f.events.length,0);clean(f);
});
test('unknown rounded sizes and invalid rounded counters cannot produce an observed result',async()=>{
  for(const kind of ['unobserved_size','count_zero','count_too_large','count_string','exact_claim']) {
    const size=kind==='unobserved_size'?65000:65536;
    const inspect=args=>{
      const ui=poeAttachmentDom(args);if(ui.code!=='POE_ATTACHMENT_UI_MATCH_ROUNDED_SIZE')return ui;
      if(kind==='count_zero')ui.rounded_size_files=0;
      if(kind==='count_too_large')ui.rounded_size_files=2;
      if(kind==='count_string')ui.rounded_size_files='1';
      if(kind==='exact_claim')ui.exact_metadata_match=true;
      return ui;
    };
    const f=await selectionFixture({contents:[encode('x'.repeat(size))],options:{inspect}});roundedCards(f);
    const result=await f.selector.select();assert.equal(result.code,'POE_FILE_SELECTION_UI_UNVERIFIED');
    assert.equal(result.input_bytes_verified,true);assert.equal(result.ui_cards_matched,false);assert.equal(f.assignments,1);clean(f);
  }
});
test('one batch uses one native file setter and input/change events; matching UI does not grant submission',async()=>{
  const f=await selectionFixture({contents:[encode('海星73。'),encode('Second\r\n')]});
  const result=await f.selector.select();assert.equal(result.ok,true);assert.equal(result.state,'OBSERVED');
  assert.equal(result.input_bytes_verified,true);assert.equal(result.ui_cards_matched,true);
  assert.equal(result.upload_verified,false);assert.equal(result.poe_send_enabled,false);assert.equal(result.file_selection_enabled,false);
  assert.equal(result.manual_review_required,true);assert.equal(f.assignments,1);
  assert.deepEqual(f.events,[{type:'input',bubbles:true},{type:'change',bubbles:true}]);
  assert.equal(f.input.files.length,2);assert.equal(document.querySelector('textarea').value,'');clean(f);
  assert.equal((await f.selector.select()).ok,false);assert.equal(f.assignments,1);
});
test('the original false receipt and changed permit bindings fail before assignment',async()=>{
  for(const field of [{file_selection_enabled:false},{poe_send_enabled:true},{upload_verified:true},{selection_id:'bad'},
    {context_id:'0'.repeat(64)},{deadline_ms:999999},{format:'attachment_upload_intent_record_v1'}]) {
    const f=await selectionFixture();
    const selector=new PoeFileSelection({prepared:f.prepared,offer:f.offer,context:f.context,permit:{...f.permit,...field},
      readContext:()=>f.context,platform:f.platform,clock:()=>f.time.wall,monotonic:()=>f.time.mono});
    assert.equal((await selector.select()).ok,false);assert.equal(f.assignments,0);assert.equal(f.prepared.status().prepared_files,0);
  }
});
test('a pre-existing native FileList is rejected without reading the user file or replacing it',async()=>{
  const f=await selectionFixture();f.occupy();let reads=0;f.platform.read=()=>{reads++;throw Error('NO_READ');};
  assert.equal((await f.selector.select()).code,'POE_FILE_SELECTION_INPUT_NOT_EMPTY');
  assert.equal(reads,0);assert.equal(f.assignments,0);assert.equal(f.input.files.length,1);clean(f);
});
test('draft text and blocked page stop before any file setter or event',async()=>{
  for(const blocked of [false,true]) {
    const f=await selectionFixture();if(blocked){const dialog=document.createElement('div');dialog.setAttribute('role','dialog');document.body.append(dialog);}
    else document.querySelector('textarea').value='existing question';
    assert.equal((await f.selector.select()).ok,false);assert.equal(f.assignments,0);assert.equal(f.events.length,0);clean(f);
  }
});
test('staged bytes are read back before assignment and corruption prevents selection',async()=>{
  const f=await selectionFixture(),read=f.platform.read.bind(f.platform);
  f.platform.read=async file=>{const bytes=await read(file);new Uint8Array(bytes)[0]^=1;return bytes;};
  assert.equal((await f.selector.select()).code,'POE_FILE_SELECTION_BYTES_CHANGED');assert.equal(f.assignments,0);clean(f);
});
test('an effect followed by a throwing native setter remains unknown and is never undone or retried',async()=>{
  const f=await selectionFixture();f.setSetterHook(()=>{throw Error('secret exception');});
  const result=await f.selector.select();assert.equal(result.ok,false);assert.equal(result.selection_attempted,true);
  assert.equal(f.input.files.length,1);assert.equal(f.assignments,1);assert.equal(f.events.length,0);
  assert.equal(JSON.stringify(result).includes('secret'),false);await f.selector.select();assert.equal(f.assignments,1);clean(f);
});
test('readback changed by the setter fails before events and leaves the uncertain selected input for review',async()=>{
  const f=await selectionFixture();f.setSetterHook((_input,list)=>{list.values[0]=new File(['bad'],list.values[0].name,{type:'text/plain',lastModified:0});});
  assert.equal((await f.selector.select()).ok,false);assert.equal(f.assignments,1);assert.equal(f.events.length,0);clean(f);
});
test('a changed document, native disconnect or backwards clock during staged hashing cannot assign',async()=>{
  for(const kind of ['url','disconnect','clock']) {
    const f=await selectionFixture(),read=f.platform.read.bind(f.platform);
    f.platform.read=async file=>{const bytes=await read(file);
      if(kind==='url')location.href='https://poe.com/chat/changed123';
      if(kind==='disconnect')f.selector.cancel();if(kind==='clock')f.time.wall--;return bytes;};
    assert.equal((await f.selector.select()).ok,false);assert.equal(f.assignments,0);clean(f);
  }
});
test('a replaced file input after the last readback cannot be selected by fallback',async()=>{
  const f=await selectionFixture(),read=f.platform.read.bind(f.platform);
  f.platform.read=async file=>{const bytes=await read(file);f.input.replaceWith(f.input.cloneNode());return bytes;};
  assert.equal((await f.selector.select()).ok,false);assert.equal(f.assignments,0);clean(f);
});
test('late readback after cancellation is zeroed without dispatching files or events',async()=>{
  const f=await selectionFixture(),read=f.platform.read.bind(f.platform);let release,buffer;
  f.platform.read=async file=>{buffer=await read(file);return new Promise(resolve=>{release=()=>resolve(buffer);});};
  const pending=f.selector.select();await until(()=>!!release);f.selector.cancel();assert.equal((await pending).ok,false);
  release();await until(()=>new Uint8Array(buffer).every(v=>v===0));assert.equal(f.assignments,0);clean(f);
});
test('UI may settle later but no second input assignment occurs while observing',async()=>{
  const f=await selectionFixture({autoCards:false});const pending=f.selector.select();await until(()=>f.events.length===2);
  f.time.advance(200);assert.equal(f.assignments,1);f.render(f.frames[0].manifest.files);f.time.advance(200);
  assert.equal((await pending).ok,true);assert.equal(f.assignments,1);clean(f);
});
test('a missing card times out with a review result and does not submit a question',async()=>{
  const f=await selectionFixture({autoCards:false});const pending=f.selector.select();await until(()=>f.events.length===2);
  f.time.advance(30000);const result=await pending;assert.equal(result.ok,false);assert.equal(result.selection_attempted,true);
  assert.equal(f.assignments,1);assert.equal(f.input.files.length,1);assert.equal(document.querySelector('textarea').value,'');clean(f);
});
test('a changed card name stops without deleting an unverified card',async()=>{
  const f=await selectionFixture({autoCards:false});const pending=f.selector.select();await until(()=>f.events.length===2);
  f.render([{...f.frames[0].manifest.files[0],name:'different.txt'}]);f.time.advance(200);
  assert.equal((await pending).ok,false);assert.equal(document.querySelectorAll('[class^="Dismissable_dismissableContainer__"]').length,1);clean(f);
});
test('one consumed permit cannot be reused in another adapter for the same document',async()=>{
  const f=await selectionFixture();assert.equal((await f.selector.select()).ok,true);
  const other=new PoeFileSelection({prepared:f.prepared,offer:f.offer,context:f.context,permit:f.permit,platform:f.platform,
    readContext:()=>f.context,clock:()=>f.time.wall,monotonic:()=>f.time.mono});
  assert.equal((await other.select()).code,'POE_FILE_SELECTION_PERMIT_USED');assert.equal(f.assignments,1);clean(f);
});
test('missing browser native APIs are a fixed unsupported result, not a guessed file setter',()=>{
  assert.throws(()=>new FileInputTransfer({}),/FILE_INPUT_PLATFORM_UNAVAILABLE/);
});
test('a late readback with the wrong length is also zeroed after cancellation',async()=>{
  const f=await selectionFixture();let release;const buffer=new Uint8Array([1,2,3]).buffer;
  f.platform.read=()=>new Promise(resolve=>{release=()=>resolve(buffer);});
  const pending=f.selector.select();await until(()=>!!release);f.selector.cancel();await pending;
  release();await until(()=>new Uint8Array(buffer).every(v=>v===0));assert.equal(f.assignments,0);clean(f);
});
test('a slow final empty-input check cannot cross the permit deadline and then assign',async()=>{
  const f=await selectionFixture(),empty=f.platform.empty.bind(f.platform);let checks=0;
  f.platform.empty=input=>{const result=empty(input);if(++checks===2)f.time.advance(30000,{fire:false});return result;};
  assert.equal((await f.selector.select()).ok,false);assert.equal(checks,2);assert.equal(f.assignments,0);clean(f);
});
