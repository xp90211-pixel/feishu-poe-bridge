import test from 'node:test';
import assert from 'node:assert/strict';
import {routerFixture} from './attachment_router_fixture.mjs';
import {until,encode} from './attachment_preview_fixture.mjs';

function clean(f,cleanup='CONFIRMED') {
  assert.equal(f.router.status().cleanup,cleanup);assert.equal(f.closes,1);
  assert.equal(f.router.status().file_selection_enabled,false);assert.equal(f.router.status().poe_send_enabled,false);
  assert.equal(f.time.timers.size,0);
  for(const call of f.calls){assert.deepEqual(call.target,{tabId:f.job.tab_id,documentIds:[f.job.document_id]});
    assert.equal(call.world,'ISOLATED');assert.equal(call.target.frameIds,undefined);assert.equal(call.target.allFrames,undefined);}
}
test('background router drives JSON through the bundled document receiver and closes after the receipt',async()=>{
  const f=await routerFixture({}, {contents:[encode('一号'),encode('second'),encode('third')]});
  const before=f.document.toString(),request=await f.ready();assert.equal(request.prepared_files,3);
  assert.equal(request.context_id,f.offer.context_id);assert.equal(f.calls.filter(c=>c.files).length,1);
  assert.equal((await f.router.receipt(f.receipt())).state,'RECORDED');clean(f);
  assert.equal(f.document.toString(),before);assert.equal(f.calls.filter(c=>c.args?.[0].action==='receipt').length,1);
});

test('wrong returned document or extra frame is rejected without any fallback injection target',async()=>{
  for(const variant of ['document','extra_frame']) {
    const f=await routerFixture();f.setHook(async(details,execute)=>{
      const result=await execute();if(details.files){if(variant==='document')result[0].documentId='other-document';else result.push({...result[0],frameId:1});}
      return result;
    });
    await assert.rejects(f.router.start(),{code:'ATTACHMENT_ROUTE_TARGET_MISMATCH'});
    clean(f,'UNCONFIRMED');assert.equal(f.calls.filter(c=>c.files).length,1);
  }
});

test('document replacement after injection dispatch never receives a task or replacement-target cleanup',async()=>{
  const f=await routerFixture();f.setHook(async(details,execute)=>{
    const result=await execute();if(details.files)f.location.href='https://poe.com/chat/changed1234';return result;
  });
  await assert.rejects(f.router.start(),{code:'ATTACHMENT_ROUTE_TAB_CHANGED'});clean(f,'UNCONFIRMED');
  assert.equal(f.calls.some(c=>c.args?.[0].action==='start'),false);
});

test('navigation while Files are held stops and confirms cleanup only from the original document',async()=>{
  const f=await routerFixture();await f.ready();f.location.href='https://poe.com/chat/replacement12';
  await assert.rejects(f.router.receipt(f.receipt()),{code:'ATTACHMENT_ROUTE_TAB_CHANGED'});clean(f);
  assert.equal(f.calls.some(c=>c.args?.[0].action==='receipt'),false);
});

test('lost cleanup acknowledgement stays unconfirmed without retrying or erasing the successful host journal',async()=>{
  const f=await routerFixture();await f.ready();f.setHook(async(details,execute)=>{
    const result=await execute();if(details.args?.[0].action==='cancel')throw new Error('private transport detail');return result;
  });
  await f.router.cancel();clean(f,'UNCONFIRMED');assert.equal(f.calls.filter(c=>c.args?.[0].action==='cancel').length,1);
  await f.router.cancel();assert.equal(f.calls.filter(c=>c.args?.[0].action==='cancel').length,1);
});

test('dropped receipt response cannot resend the receipt, reissue the intent or repeat file preparation',async()=>{
  const f=await routerFixture();await f.ready();f.setHook(async(details,execute)=>{
    const result=await execute();if(details.args?.[0].action==='receipt')throw new Error('PRIVATE_RESPONSE');return result;
  });
  await assert.rejects(f.router.receipt(f.receipt()),{code:'ATTACHMENT_PAGE_FAILED'});clean(f);
  assert.equal(f.calls.filter(c=>c.args?.[0].action==='receipt').length,1);
  await assert.rejects(f.router.pullIntent());assert.equal(f.calls.filter(c=>c.files).length,1);
});

test('changed page reply sequence, capability or intent metadata stops before reaching Host',async()=>{
  for(const kind of ['sequence','capability','intent']) {
    const f=await routerFixture();f.setHook(async(details,execute)=>{
      const result=await execute(),r=result[0].result;
      if(details.args?.[0].action==='take_intent'&&r.available){
        if(kind==='sequence')r.seq++;else if(kind==='capability')r.file_selection_enabled=true;else r.request.prepared_bytes++;
      }return result;
    });
    await assert.rejects(f.ready());clean(f);
    assert.equal(f.calls.some(c=>c.args?.[0].action==='receipt'),false);
  }
});

test('caller aliases cannot redirect injection after construction',async()=>{
  const f=await routerFixture(),original=f.job.document_id;f.job.document_id='mutated-input';f.offer.context_id='0'.repeat(64);
  // The synthetic Chrome result reports the real original document identity.
  f.setHook(async(_details,execute)=>{const result=await execute();result[0].documentId=original;return result;});
  await f.router.start();await f.router.cancel();
  assert.ok(f.calls.every(c=>c.target.documentIds[0]===original));assert.equal(f.closes,1);assert.equal(f.time.timers.size,0);
});

test('owner disconnect cancels document-held Files even without another frame request',async()=>{
  const f=await routerFixture();await f.ready();f.setCurrent(false);f.time.advance(250);
  await until(()=>f.closes===1);clean(f);assert.equal(f.router.status().code,'ATTACHMENT_ROUTE_OWNER_STOPPED');
});

test('cancel settles a hung tab lookup and never injects after a late lookup response',async()=>{
  const f=await routerFixture();let entered=false,resolve;
  f.setTabHook(()=>new Promise(r=>{entered=true;resolve=r;}));
  const pending=f.router.start();pending.catch(()=>{});await until(()=>entered);
  await f.router.cancel();await assert.rejects(pending,{code:'ATTACHMENT_ROUTE_CANCELLED'});clean(f,'NOT_REQUESTED');
  resolve({id:f.job.tab_id,url:f.job.target_url,status:'complete'});await new Promise(r=>setImmediate(r));assert.equal(f.calls.length,0);
});

test('concurrent route operations stop the original frame and late digest cannot create Files',async()=>{
  let held=false,entered=false,release;
  const cryptoApi={randomUUID:()=>crypto.randomUUID(),subtle:{digest:async(...args)=>{
    const result=await crypto.subtle.digest(...args);if(held){entered=true;await new Promise(r=>{release=r;});}return result;
  }}};
  const f=await routerFixture({}, {cryptoApi});await f.router.start();held=true;
  const pending=f.router.accept(f.frames[0]);pending.catch(()=>{});await until(()=>entered);
  await assert.rejects(f.router.accept(f.frames[1]));await assert.rejects(pending);
  held=false;release();await new Promise(r=>setImmediate(r));clean(f,'UNCONFIRMED');
});

test('a reentrant native-close callback runs once and cannot recurse into another cancellation',async()=>{
  let router,count=0;
  const f=await routerFixture({onClose:()=>{count++;if(count<4)void router.cancel();}});router=f.router;
  await f.ready();await f.router.receipt(f.receipt());assert.equal(count,1);assert.equal(f.time.timers.size,0);
});
