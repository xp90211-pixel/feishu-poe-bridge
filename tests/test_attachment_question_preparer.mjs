import assert from 'node:assert/strict';
import test from 'node:test';
import {AttachmentQuestionPreparer} from '../extension/attachment-question-preparer.mjs';
import {poeTextDom} from '../extension/poe-text-dom.mjs';
import {preparationFixture,preparationOptions} from './attachment_preparation_fixture.mjs';

test('native checkbox activation events do not cancel the preparer own parameter change',async()=>{
  const f=await preparationFixture({nativeCheckboxEvents:true}),p=new AttachmentQuestionPreparer(preparationOptions(f));
  try {
    const result=await p.prepare();assert.equal(result.panel_closed,true);
    assert.deepEqual(result.parameters,f.job.parameters);assert.equal(f.counts.checkbox,1);
    assert.equal(f.counts.send,0);assert.equal(f.counts.files,0);assert.equal(f.counts.fill,1);
  }finally{p.release();}
});

for(const kind of ['late','duplicate','other-target','wrong-value'])test(`trusted ${kind} input remains an intervention`,async()=>{
  const f=await preparationFixture({nativeCheckboxEvents:true});
  const emit=(target,type)=>{
    const event=new f.document.defaultView.Event(type,{bubbles:true});Object.defineProperty(event,'isTrusted',{value:true});
    target.dispatchEvent(event);
  };
  if(kind!=='late')f.checkbox.addEventListener('click',()=>{
    if(kind==='wrong-value')f.checkbox.checked=!f.job.parameters.web_search;
    emit(kind==='other-target'?f.input:f.checkbox,'input');
  });
  const actions=[];
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:async(action,args)=>{
    actions.push(action);
    const result=await poeTextDom(action,args);
    if(kind==='late'&&action==='parameters_set'&&args.parameter==='web_search')emit(f.checkbox,'change');
    return result;
  }}));
  try {
    await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_USER_INTERACTION/);
    // The foreign-target case deliberately emits one input event itself.
    // None of these cases may reach the actual question-fill operation.
    assert.equal(f.counts.fill,kind==='other-target'?1:0);assert.equal(f.input.value,'');
    assert.equal(actions.includes('fill'),false);assert.equal(f.counts.send,0);assert.equal(f.counts.files,0);
    assert.equal(globalThis.__feishuPoeOwnerTextV1?.[f.job.task_id]?.parameterAction,undefined);
  }finally{p.release();}
});

test('original-document preparation applies actual controls and closes once without sending or selecting',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f));
  try {
    const result=await p.prepare();assert.equal(result.format,'attachment_question_preparation_v1');
    assert.deepEqual(result.parameters,f.job.parameters);assert.equal(result.parameter_version,4);
    assert.equal(result.deadline_ms,f.selectionReceipt.deadline_ms);assert.equal(result.panel_closed,true);
    assert.equal(result.poe_send_enabled,false);assert.equal(result.upload_verified,false);
    assert.equal(f.input.value,f.job.question);assert.equal(f.wrapper.getAttribute('data-replicated-value'),f.job.question);
    assert.deepEqual(f.counts,{open:1,close:1,checkbox:1,select:2,fill:1,send:0,files:0});
    assert.equal(f.document.querySelectorAll('[role="dialog"]').length,0);
    assert.deepEqual(p.read(),result);assert.equal(p.status().state,'PREPARED');
    result.parameters.verbosity='high';assert.equal(p.read().parameters.verbosity,'low');
  }finally{p.release();}
});

test('prepare-only text state cannot be downgraded into a legacy send call',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f));
  try {
    await p.prepare();const a={...f.job,target_url:f.context.target_url,history:[],permit:'f'.repeat(32)};
    assert.equal((await poeTextDom('submit',{...a,prepare_only:true})).code,'POE_PREPARATION_MODE_REQUIRED');
    assert.equal((await poeTextDom('submit',a)).code,'POE_PREPARATION_MODE_CHANGED');
    assert.equal((await poeTextDom('fill',a)).code,'POE_PREPARATION_MODE_CHANGED');assert.equal(f.counts.send,0);
  }finally{p.release();}
});

test('closing transition is polled without another toggle or an early prepared receipt',async()=>{
  const f=await preparationFixture({slowClose:true});let closeReads=0;
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:async(action,args)=>{
    const r=await poeTextDom(action,args);
    if(action==='prepare_close'&&r.closing===true) {
      closeReads++;assert.equal(p.status().state,'ACTIVE');assert.equal(f.counts.close,1);
      if(closeReads===3){f.panel.style.display='none';f.panel.remove();}
    }
    return r;
  }}));
  try {await p.prepare();assert.equal(closeReads,3);assert.equal(f.counts.close,1);assert.equal(f.counts.send,0);}finally{p.release();}
});

test('a delayed owned panel can mount without repeating the open action',async()=>{
  const f=await preparationFixture({delayMount:true});let reads=0;
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:async(action,args)=>{
    const r=await poeTextDom(action,args);
    if(action==='parameters_read'&&r.panel_ready===false&&++reads===2)f.document.body.append(f.panel);
    return r;
  }}));
  try{await p.prepare();assert.equal(reads,2);assert.equal(f.counts.open,1);assert.equal(f.counts.send,0);}finally{p.release();}
});

test('visible initial popover settles before preparation touches any controls or question',async()=>{
  const f=await preparationFixture();let reads=0;
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:async(action,args)=>{
    const r=await poeTextDom(action,args);
    if(action==='parameters_open')f.panel.setAttribute('data-status','initial');
    if(action==='parameters_read'&&r.panel_ready===false){
      assert.equal(f.counts.checkbox,0);assert.equal(f.counts.select,0);assert.equal(f.counts.fill,0);
      if(++reads===3)f.panel.setAttribute('data-status','open');
    }
    return r;
  }}));
  try{const proof=await p.prepare();assert.equal(reads,3);assert.deepEqual(proof.parameters,f.job.parameters);
    assert.equal(f.counts.open,1);assert.equal(f.counts.close,1);assert.equal(f.counts.fill,1);assert.equal(f.counts.send,0);
  }finally{p.release();}
});

test('an initial popover that never opens times out without any parameter or question mutation',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:async(action,args)=>{
    const r=await poeTextDom(action,args);if(action==='parameters_open')f.panel.setAttribute('data-status','initial');return r;
  }}));
  try{await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_PANEL_TIMEOUT/);
    assert.equal(f.counts.open,1);assert.equal(f.counts.checkbox,0);assert.equal(f.counts.select,0);
    assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);assert.equal(f.counts.files,0);
  }finally{p.release();}
});

test('missing files, stale selection and occupied composer fail before touching parameters',async()=>{
  for(const change of [f=>f.cards[0].remove(),f=>f.input.value='personal draft',
    f=>f.selectionReceipt.manifest_sha256='0'.repeat(64)]) {
    const f=await preparationFixture();change(f);const p=new AttachmentQuestionPreparer(preparationOptions(f));
    await assert.rejects(p.prepare());assert.equal(f.counts.open,0);assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);
  }
});

test('user-owned panels and foreign dialogs are not closed or claimed',async()=>{
  for(const change of [f=>f.opener.click(),f=>f.document.body.insertAdjacentHTML('beforeend','<div role="dialog">Other</div>')]) {
    const f=await preparationFixture();change(f);const before=f.counts.open,p=new AttachmentQuestionPreparer(preparationOptions(f));
    await assert.rejects(p.prepare());assert.equal(f.counts.open,before);assert.equal(f.counts.close,0);assert.equal(f.counts.fill,0);
  }
});

test('an unknown or disabled control prevents question preparation',async()=>{
  for(const change of [f=>f.checkbox.disabled=true,
    f=>f.panel.querySelector('select').insertAdjacentHTML('beforeend','<option value="unexpected">Unexpected</option>')]) {
    const f=await preparationFixture();change(f);const p=new AttachmentQuestionPreparer(preparationOptions(f));
    await assert.rejects(p.prepare());assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);assert.equal(f.counts.checkbox,0);
  }
});

test('parameter values that revert during settling never fill or submit',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:async(action,args)=>{
    if(action==='parameters_read'&&f.counts.select===2)f.checkbox.checked=true;
    return poeTextDom(action,args);
  }}));
  await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_READBACK_UNSTABLE/);
  assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);assert.equal(f.counts.close,1);
});

test('file or document changes while applying controls abort before the next mutation',async()=>{
  for(const change of [f=>f.cards[0].remove(),f=>f.context.document_id='changed-document',
    f=>f.history.append(f.user)]) {
    const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:async(action,args)=>{
      const r=await poeTextDom(action,args);if(action==='parameters_set'&&args.parameter==='web_search')change(f);return r;
    }}));
    await assert.rejects(p.prepare());assert.equal(f.counts.checkbox,1);assert.equal(f.counts.select,0);assert.equal(f.counts.fill,0);
  }
});

test('cancellation before the asynchronous panel open settles prevents late opening',async()=>{
  const f=await preparationFixture();let pending;
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:(action,args)=>{
    const result=poeTextDom(action,args);
    if(action==='parameters_open'){pending=result;p.cancel();}
    return result;
  }}));
  await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_CANCELLED/);await pending;
  assert.equal(f.counts.open,0);assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);
});

test('cancel or lost operation never resumes preparation when its promise arrives late',async()=>{
  const f=await preparationFixture();let release,started;
  const entered=new Promise(resolve=>started=resolve);
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:(action,args)=>{
    if(action==='parameters_set'){started();return new Promise(resolve=>release=resolve);}
    return poeTextDom(action,args);
  }}));
  const result=p.prepare();await entered;p.cancel();await assert.rejects(result,/ATTACHMENT_PREPARATION_CANCELLED/);
  release({ok:true,applied:true});await Promise.resolve();assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);
});

test('a stalled DOM response has a deadline and never retries the mutation',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f,{
    dom:(action,args)=>action==='parameters_set'?new Promise(()=>{}):poeTextDom(action,args),
    schedule:(fn,ms)=>setTimeout(fn,ms===5000?30:ms)}));
  await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_TIMEOUT/);assert.equal(f.counts.fill,0);assert.equal(f.counts.send,0);
});

test('an old deadline is never extended to make room for parameter preparation',async()=>{
  const f=await preparationFixture();let now=Date.now();
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{clock:()=>now,dom:async(action,args)=>{
    const r=await poeTextDom(action,args);if(action==='parameters_open')now=f.selectionReceipt.deadline_ms;return r;
  }}));
  await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_EXPIRED/);assert.equal(f.counts.checkbox,0);assert.equal(f.counts.fill,0);
});

test('reopening and reclosing parameters after preparation permanently invalidates the proof',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f));
  try {
    await p.prepare();f.opener.click();f.checkbox.checked=true;f.opener.click();
    assert.throws(()=>p.read(),/ATTACHMENT_PREPARATION_PARAMETERS_CHANGED/);assert.equal(p.status().state,'NEEDS_REVIEW');
    assert.equal(f.counts.send,0);
  }finally{p.release();}
});

test('a changed question after preparation is preserved and cannot yield a valid receipt',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f));
  try {
    await p.prepare();f.input.value='user edit';assert.throws(()=>p.read(),/ATTACHMENT_PREPARATION_DRAFT_CHANGED/);
    assert.equal(f.input.value,'user edit');assert.equal(f.counts.send,0);
    f.input.value=f.job.question;assert.throws(()=>p.read(),/ATTACHMENT_PREPARATION_DRAFT_CHANGED/);
    assert.equal(p.status().state,'NEEDS_REVIEW');
  }finally{p.release();}
});

test('same selection cannot prepare twice through simultaneous or replacement objects',async()=>{
  const f=await preparationFixture(),p=new AttachmentQuestionPreparer(preparationOptions(f));
  try {
    const first=p.prepare();await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_ALREADY_STARTED/);
    const other=new AttachmentQuestionPreparer(preparationOptions(f));
    await assert.rejects(other.prepare(),/ATTACHMENT_PREPARATION_ALREADY_USED/);
    // A second object's cancellation must not cancel the owning object's state.
    await first;assert.equal(f.counts.open,1);assert.equal(f.counts.fill,1);assert.equal(f.counts.send,0);
  }finally{p.release();}
});

test('caller mutations cannot alter the frozen question, controls, manifest or returned proof',async()=>{
  const f=await preparationFixture(),opts=preparationOptions(f),p=new AttachmentQuestionPreparer(opts);
  const original=f.job.question;opts.job.question='changed';opts.job.parameters.verbosity='high';opts.manifest.files[0].name='changed.txt';
  try{const proof=await p.prepare();assert.equal(f.input.value,original);assert.equal(proof.parameters.verbosity,'low');}finally{p.release();}
});

test('releasing an active preparation cancels its pending open instead of detaching the guard',async()=>{
  const f=await preparationFixture();let pending;
  const p=new AttachmentQuestionPreparer(preparationOptions(f,{dom:(action,args)=>{
    const result=poeTextDom(action,args);if(action==='parameters_open'){pending=result;p.release();}return result;
  }}));
  await assert.rejects(p.prepare(),/ATTACHMENT_PREPARATION_CANCELLED/);await pending;
  assert.equal(f.counts.open,0);assert.equal(f.counts.fill,0);
});

test('a different selection cannot own the same document during preparation',async()=>{
  const f=await preparationFixture(),first=new AttachmentQuestionPreparer(preparationOptions(f));
  try {
    const running=first.prepare(),other=preparationOptions(f);
    other.selectionReceipt={...other.selectionReceipt,selection_id:'9'.repeat(32)};
    await assert.rejects(new AttachmentQuestionPreparer(other).prepare(),/ATTACHMENT_PREPARATION_DOCUMENT_BUSY/);
    await running;assert.equal(f.counts.open,1);assert.equal(f.counts.fill,1);assert.equal(f.counts.send,0);
  }finally{first.release();}
});
