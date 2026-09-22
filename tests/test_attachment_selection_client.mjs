import test from 'node:test';
import assert from 'node:assert/strict';
import {selectionNativeFixture} from './attachment_selection_native_fixture.mjs';
import {encode} from './attachment_preview_fixture.mjs';

function clean(f) {
  assert.equal(f.port.disconnects,1);assert.equal(f.port.onMessage.listeners.size,0);
  assert.equal(f.port.onDisconnect.listeners.size,0);assert.equal(f.time.timers.size,0);
  assert.equal(f.client.status().poe_send_enabled,false);assert.equal(f.client.status().upload_verified,false);
}
async function stopped(f) {
  await assert.rejects(f.client.run(f.job.tab_id));clean(f);
  assert.ok(f.native.assignments<=1);
}

test('the complete v7 bundle records a known rounded 64 KiB card without claiming server upload',async()=>{
  const f=await selectionNativeFixture({contents:[encode('x'.repeat(65536))]});
  f.native.input.addEventListener('change',()=>{
    f.document.querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 66 kB';
  });
  const result=await f.client.run(f.job.tab_id);assert.equal(result.state,'RECORDED');clean(f);
  const observed=f.port.requests.at(-1).request.result;
  assert.equal(observed.input_bytes_verified,true);assert.equal(observed.ui_cards_matched,true);
  assert.equal(observed.upload_verified,false);assert.equal(observed.poe_send_enabled,false);
  assert.equal(f.native.assignments,1);assert.equal(f.native.input.files.item(0).size,65536);
  assert.equal(f.document.querySelector('textarea').value,'');
});

test('v7 native client and bundled original document select once and return a separately bound observation',async()=>{
  const f=await selectionNativeFixture();
  const result=await f.client.run(f.job.tab_id);
  assert.equal(result.state,'RECORDED');assert.equal(result.page_cleanup,'CONFIRMED');clean(f);
  assert.equal(f.native.assignments,1);assert.deepEqual(f.native.events.map(e=>e.type),['input','change']);
  assert.equal(f.document.querySelector('textarea').value,'');
  assert.deepEqual(f.port.requests.slice(-3).map(r=>r.action),['intent','selection_permit','selection_result']);
  assert.equal(f.port.requests.at(-1).request.result.input_bytes_verified,true);
  assert.equal(f.port.requests.at(-1).request.result.upload_verified,false);
  assert.equal(f.port.requests.at(-1).request.result.prepared_files,0);
  for(const call of f.calls.slice(1))assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
  assert.equal(f.native.input.files.length,f.frames[0].manifest.files.length); // Website draft is retained for review.
});

test('an old false intent receipt cannot serve as the distinct file selection permit',async()=>{
  const f=await selectionNativeFixture();f.port.hook=(r,reply)=>{if(r.action==='selection_permit')reply.permit=f.receipt();};
  await stopped(f);assert.equal(f.native.assignments,0);assert.equal(f.port.requests.at(-1).action,'selection_permit');
});

test('lost permit response cannot select files or reissue a permit request',async()=>{
  const f=await selectionNativeFixture();f.port.hook=(r)=>{
    if(r.action==='selection_permit'){f.port.onDisconnect.emit();return false;}
  };
  await stopped(f);assert.equal(f.native.assignments,0);
  assert.equal(f.port.requests.filter(r=>r.action==='selection_permit').length,1);
});

test('loss of result acknowledgement leaves selected draft and never assigns again',async()=>{
  const f=await selectionNativeFixture();f.port.hook=r=>{
    if(r.action==='selection_result'){f.port.onDisconnect.emit();return false;}
  };
  await stopped(f);assert.equal(f.native.assignments,1);assert.ok(f.native.input.files.length>0);
  await assert.rejects(f.client.run(f.job.tab_id));assert.equal(f.native.assignments,1);
});

test('foreign selection permit binding stops before the native input setter',async()=>{
  const f=await selectionNativeFixture();f.port.hook=(r,reply)=>{if(r.action==='selection_permit')reply.permit.context_id='0'.repeat(64);};
  await stopped(f);assert.equal(f.native.assignments,0);
});

test('changed original document on permit return is not replaced with a new injection target',async()=>{
  const f=await selectionNativeFixture();let replaced=false;
  f.port.hook=r=>{if(r.action==='selection_permit')replaced=true;};
  f.setScriptHook(async(details,execute)=>{
    const result=await execute();if(replaced)result[0].documentId='replacement';return result;
  });
  await stopped(f);assert.equal(f.client.status().page_cleanup,'UNCONFIRMED');
  for(const call of f.calls.slice(1))assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
});

test('existing native files are neither read nor overwritten even if visible cards are absent',async()=>{
  const f=await selectionNativeFixture();f.native.occupy();
  await stopped(f);assert.equal(f.native.assignments,0);assert.equal(f.native.input.files.item(0).name,'existing.txt');
});

test('setter exception after assignment retains the possible effect and no successful result',async()=>{
  const f=await selectionNativeFixture();f.native.setSetterHook(()=>{throw new Error('synthetic effect then throw');});
  await stopped(f);assert.equal(f.native.assignments,1);assert.ok(f.native.input.files.length>0);
  assert.equal(f.port.requests.filter(r=>r.action==='selection_result').length,0);
});

test('same URL navigation cannot inherit a permit after a failed document receipt',async()=>{
  const f=await selectionNativeFixture();let changed=false;
  f.setScriptHook(async(details,execute)=>{
    const result=await execute();
    if(details.args?.[0]?.action==='receipt'&&details.args[0].receipt?.format==='attachment_file_selection_permit_v1') {
      changed=true;result[0].documentId='new-same-url-document';
    }
    return result;
  });
  await stopped(f);assert.equal(changed,true);assert.equal(f.native.assignments,1);
  assert.equal(f.port.requests.filter(r=>r.action==='selection_result').length,0);
});

test('result receipt cannot claim upload completion or allow question sending',async()=>{
  const f=await selectionNativeFixture();f.port.hook=(r,reply)=>{if(r.action==='selection_result')reply.receipt.upload_verified=true;};
  await stopped(f);assert.equal(f.native.assignments,1);
});

test('new draft text appearing before permit delivery stops the file assignment',async()=>{
  const f=await selectionNativeFixture();f.port.hook=r=>{if(r.action==='selection_permit')f.document.querySelector('textarea').value='user draft';};
  await stopped(f);assert.equal(f.native.assignments,0);assert.equal(f.document.querySelector('textarea').value,'user draft');
});

test('page hide during the first intent releases Files and does not request permission',async()=>{
  const f=await selectionNativeFixture();f.port.hook=r=>{if(r.action==='intent')f.event('pagehide');};
  await stopped(f);assert.equal(f.native.assignments,0);assert.equal(f.port.requests.filter(r=>r.action==='selection_permit').length,0);
});

test('disconnect delivered from the native setter cannot complete or repeat the selection',async()=>{
  const f=await selectionNativeFixture();f.native.setSetterHook(()=>{f.port.onDisconnect.emit();});
  await stopped(f);assert.equal(f.native.assignments,1);
  assert.equal(f.port.requests.filter(r=>r.action==='selection_result').length,0);
});

test('a duplicate Native permit response cancels the pending workflow without a second assignment',async()=>{
  const f=await selectionNativeFixture();f.port.hook=(r,reply)=>{
    if(r.action==='selection_permit')f.port.onMessage.emit(reply);
  };
  await stopped(f);assert.equal(f.native.assignments,0);
});
