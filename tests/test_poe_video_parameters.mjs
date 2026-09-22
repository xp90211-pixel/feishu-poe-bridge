import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {VideoPageWorkflow} from '../extension/poe-video-workflow.mjs';
import {VIDEO_STARTED} from '../extension/poe-video-start-target.mjs';
import {fixture as nativeFixture} from './video_native_fixture.mjs';
import {fixture} from './video_parameter_fixture.mjs';

const reject=(promise,code)=>assert.rejects(promise,error=>error.code===code);
async function waitFor(predicate){
  for(let n=0;n<60;n++){if(predicate())return;await new Promise(resolve=>setImmediate(resolve));}
  assert.fail('synthetic parameter boundary was not reached');
}

test('parameters are prepared by fixed actions and a fresh readback without sending a draft',async()=>{
  const f=fixture();assert.deepEqual(f.calls,[]);
  const value=await f.prepare();
  assert.deepEqual(f.actions,['guard','parameters-open','parameters-read','parameters-resolution','parameters-read','parameters-close','guard']);
  assert.deepEqual(value,{tab_id:17,document_id:'synthetic-document',url:'https://poe.com/Gemini-Omni-1.1-Flash',
    blocked:false,observed_at_ms:150000,empty_draft:true,attachment_count:0,message_count:0,generation:f.context.generation});
  assert.equal(f.clicks,2);assert.equal(f.sets,1);assert.equal(f.changes,1);
  assert.equal(f.dom.input.value,'');assert.equal(f.dom.send.disabled,true);
  assert.equal(f.preparer.status().state,'PREPARED');assert.equal(f.preparer.status().cost_bound_verified,false);
  assert.equal(f.preparer.status().video_submission_allowed,false);assert.equal(f.preparer.busy,false);
});

test('an already selected 360p value is verified without writing it or dispatching change again',async()=>{
  const f=fixture();f.onOpen=()=>{f.dom.document.querySelectorAll('select')[1].options[0].selected=true;};
  await f.prepare();assert.equal(f.sets,0);assert.equal(f.changes,0);assert.equal(f.clicks,2);
  assert.equal(f.actions.includes('parameters-resolution'),false);
});

test('reference/edit modes or another aspect are not silently rewritten to the supported generation',async()=>{
  for(const choice of ['task','ratio']){
    const f=fixture();f.onOpen=()=>{
      if(choice==='task')f.dom.document.querySelector('select').options[1].selected=true;
      else for(const button of f.dom.document.querySelectorAll('[data-value]')){
        const selected=button.getAttribute('data-value')==='9:16';
        button.setAttribute('aria-checked',String(selected));button.setAttribute('data-state',selected?'on':'off');
      }
    };
    await reject(f.prepare(),'POE_VIDEO_PARAMETER_MODE_UNSUPPORTED');assert.equal(f.sets,0);assert.equal(f.clicks,1);
    assert.equal(f.preparer.status().page_cleanup,'NOT_REQUESTED');
  }
});

test('invalid context, unsupported desired settings and injected action arguments never access Chrome',async()=>{
  for(const patch of [{generation:{task:'Auto',resolution:'1080p',aspect_ratio:'16:9'}},
    {generation:{task:'Auto',resolution:'360p',aspect_ratio:'16:9',extra:1}}, {script:'SYNTHETIC'},
    {question:''},{question:'x'.repeat(2001)},{deadline_ms:NaN},{target:{tab_id:17}}]){
    const f=fixture();Object.assign(f.context,patch);await reject(f.prepare(),'POE_VIDEO_PARAMETER_CONTEXT_INVALID');assert.deepEqual(f.calls,[]);
  }
  const f=fixture();const result=f.action('parameters-open',{deadline_ms:f.now+5000,script:'SYNTHETIC'});
  assert.equal(result.code,'POE_VIDEO_DOM_ACTION_REJECTED');assert.equal(f.clicks,0);
});

test('one command is consumed once even after a preparation failure',async()=>{
  const f=fixture();f.permission=false;
  await reject(f.prepare(),'DEV_POE_PERMISSION_REQUIRED');f.permission=true;
  await reject(f.prepare(),'POE_VIDEO_PARAMETER_COMMAND_CONSUMED');assert.deepEqual(f.calls,['permission']);
  assert.equal(f.sets,0);assert.equal(f.clicks,0);
});

test('simultaneous preparations cannot start a second sequence of page actions',async()=>{
  const f=fixture();let release;f.before.permission=()=>new Promise(resolve=>{release=resolve;});
  const pending=f.prepare();await waitFor(()=>typeof release==='function');
  await reject(f.preparer.prepare({...f.context,target:{...f.target,command_id:randomUUID()}},f.abort.signal),'POE_VIDEO_PARAMETER_PREPARER_BUSY');
  f.before.permission=null;release();await pending;assert.equal(f.sets,1);assert.equal(f.clicks,2);
});

test('a panel that never opens is not clicked again',async()=>{
  const f=fixture();f.dom.open=()=>{};
  await reject(f.prepare(),'POE_VIDEO_PARAMETERS_PANEL_UNVERIFIED');assert.equal(f.clicks,1);assert.equal(f.sets,0);
  assert.deepEqual(f.actions,['guard','parameters-open','parameters-read']);
});

test('a controlled select that reverts on change fails readback with no second setting or cleanup',async()=>{
  const f=fixture();f.onChange=()=>{f.dom.document.querySelectorAll('select')[1].options[2].selected=true;};
  await reject(f.prepare(),'POE_VIDEO_PARAMETER_READBACK_MISMATCH');assert.equal(f.sets,1);assert.equal(f.changes,1);assert.equal(f.clicks,1);
  assert.equal(f.actions.at(-1),'parameters-read');assert.equal(f.preparer.status().page_cleanup,'NOT_REQUESTED');
});

test('missing native setter is refused without an alternate event or property assignment',async()=>{
  const f=fixture();delete f.scope.HTMLSelectElement;
  await reject(f.prepare(),'POE_VIDEO_PARAMETER_SETTER_UNAVAILABLE');assert.equal(f.sets,0);assert.equal(f.changes,0);assert.equal(f.clicks,1);
});

test('a native setter failure retains the first error and does not retry',async()=>{
  const f=fixture();class ThrowingSelect {}
  Object.defineProperty(ThrowingSelect.prototype,'value',{set(){f.sets++;throw Error('SYNTHETIC PRIVATE DETAIL');}});
  f.scope.HTMLSelectElement=ThrowingSelect;
  await reject(f.prepare(),'POE_VIDEO_DOM_INSPECTION_FAILED');assert.equal(f.sets,1);assert.equal(f.changes,0);assert.equal(f.clicks,1);
});

test('a closing click that does not close the panel cannot produce a prepared blank page',async()=>{
  const f=fixture();f.before.inject=()=>{
    if(f.spec.args[0]==='parameters-close')f.dom.document.getElementById('synthetic-panel').remove=()=>{};
  };
  await reject(f.prepare(),'POE_VIDEO_PAGE_BLOCKED');assert.equal(f.clicks,2);assert.equal(f.sets,1);
});

test('unexpected dialog or parameter structure is never dismissed by the preparer',async()=>{
  const f=fixture();f.onChange=()=>f.dom.add('<div role="dialog">Synthetic new modal</div>');
  await reject(f.prepare(),'POE_VIDEO_PARAMETERS_PANEL_UNVERIFIED');assert.equal(f.clicks,1);assert.equal(f.sets,1);
  assert.equal(f.dom.document.querySelectorAll('[role="dialog"]').length,2);
});

test('a script that starts after its five-second deadline cannot click or set anything',async()=>{
  const f=fixture();f.before.inject=()=>{
    if(f.spec.args[0]==='parameters-open')f.scope.Date={now:()=>f.now+5000};
  };
  await reject(f.prepare(),'POE_VIDEO_PARAMETER_ACTION_EXPIRED');assert.equal(f.clicks,0);assert.equal(f.sets,0);
});

test('expired, oversized and regressed DOM action clocks are checked before changing controls',()=>{
  for(const deadline of [149999,150000,155001,NaN,'155000']){
    const f=fixture();assert.equal(f.action('parameters-open',{deadline_ms:deadline}).code,'POE_VIDEO_PARAMETER_ACTION_EXPIRED');
    assert.equal(f.clicks,0);
  }
  const f=fixture();let calls=0;f.scope.Date={now:()=>150000-(calls++?1:0)};
  assert.equal(f.action('parameters-open').code,'POE_VIDEO_PARAMETER_CLOCK_INVALID');assert.equal(f.clicks,0);
});

test('cancellation after opening stops before resolution change and leaves cleanup explicit',async()=>{
  const f=fixture();f.before.permission=()=>{if(f.actions?.at(-1)==='parameters-read')f.abort.abort();};
  await reject(f.prepare(),'POE_VIDEO_DOCUMENT_ABORTED');assert.equal(f.sets,0);assert.equal(f.clicks,1);
  assert.equal(f.preparer.status().page_cleanup,'NOT_REQUESTED');assert.equal(f.dom.opener.getAttribute('aria-expanded'),'true');
});

test('pending mutation IPC keeps the preparer busy through cancellation until the original call settles',async()=>{
  const f=fixture();let release;f.before.inject=()=>{
    if(f.spec.args[0]==='parameters-open')return new Promise(resolve=>{release=resolve;});
  };
  let settled=false;const pending=f.prepare();pending.then(()=>settled=true,()=>settled=true);
  await waitFor(()=>typeof release==='function');f.abort.abort();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(settled,false);assert.equal(f.preparer.busy,true);
  release();await reject(pending,'POE_VIDEO_DOCUMENT_ABORTED');assert.equal(f.preparer.busy,false);
  // The already-dispatched script may still have clicked. Cancellation is not
  // advertised as undoing that action, and no follow-up or message is sent.
  assert.equal(f.clicks,1);assert.equal(f.sets,0);assert.equal(f.actions.at(-1),'parameters-open');
});

test('mutation of the caller context cannot change the original document or target settings',async()=>{
  const f=fixture();f.before.permission=()=>{
    f.context.target.document_id='another-document';f.context.generation.resolution='4K';f.context.deadline_ms=1;
  };
  const result=await f.prepare();assert.equal(result.document_id,'synthetic-document');assert.equal(result.generation.resolution,'360p');
});

test('a fresh final guard cannot refresh an old parameter observation',async()=>{
  const f=fixture();let delayed=false;
  f.before.permission=()=>{if(!delayed&&f.actions?.at(-1)==='parameters-close'){delayed=true;f.now+=5001;f.mono+=5001;}};
  await reject(f.prepare(),'POE_VIDEO_DOCUMENT_OBSERVATION_STALE');assert.equal(f.clicks,2);assert.equal(f.sets,1);
});

test('monotonic freshness includes time inside readback even when the wall clock remains unchanged',async()=>{
  const f=fixture();let reads=0,delayed=false;
  f.before.inject=()=>{if(f.spec.args[0]==='parameters-read'&&++reads===2)f.mono+=3000;};
  f.before.permission=()=>{if(!delayed&&f.actions?.at(-1)==='parameters-close'){delayed=true;f.mono+=3000;}};
  await reject(f.prepare(),'POE_VIDEO_DOCUMENT_OBSERVATION_STALE');
  assert.equal(f.now,150000);assert.equal(f.mono,6100);assert.equal(f.clicks,2);assert.equal(f.sets,1);
});

test('a page or extension change after setting prevents all later reads and close clicks',async()=>{
  for(const key of ['extension','page']){
    const f=fixture();f.before.permission=()=>{
      if(f.actions?.at(-1)==='parameters-resolution'){
        if(key==='extension')f.api.runtime.id='b'.repeat(32);else f.tab.url='https://poe.com/GPT-5.4-Nano';
      }
    };
    await reject(f.prepare(),key==='extension'?'POE_VIDEO_START_CLIENT_CHANGED':'DEV_POE_TAB_CHANGED');
    assert.equal(f.clicks,1);assert.equal(f.sets,1);assert.equal(f.actions.at(-1),'parameters-resolution');
  }
});

test('mutation receipts cannot claim parameters applied, spending bounded or video submission allowed',async()=>{
  for(const patch of [{parameters_applied:true},{cost_bound_verified:true},{video_submission_allowed:true},{action:'submit'},
    {mutation_attempted:'true'},{extra:true}]){
    const f=fixture();f.before.inject=()=>{
      if(f.spec.args[0]==='parameters-open')f.results=[{frameId:0,documentId:'synthetic-document',result:{ok:true,
        code:'POE_VIDEO_PARAMETER_ACTION_ATTEMPTED',action:'parameters-open',mutation_attempted:true,
        parameters_applied:false,cost_bound_verified:false,file_selection_enabled:false,video_submission_allowed:false,...patch}}];
    };
    await reject(f.prepare(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');assert.equal(f.sets,0);assert.equal(f.actions.at(-1),'parameters-open');
  }
});

test('the actual workflow does no parameter mutation before ACK, then prepares without submitting',async()=>{
  const n=nativeFixture(),f=fixture();f.context.target=n.target;
  const page={guard:f.reader.guard,prepare:f.preparer.prepare,writeDraft:async()=>{
    throw Object.assign(Error('SYNTHETIC_DRAFT_UNIMPLEMENTED'),{code:'SYNTHETIC_DRAFT_UNIMPLEMENTED'});
  },submit:async()=>assert.fail('must not submit'),observe:async()=>assert.fail('must not observe video')};
  const flow=new VideoPageWorkflow({nativeOptions:{connect:()=>{n.connects++;return n.port;}},page,
    identity:()=>({instance_id:n.target.browser_instance,boot_id:n.command.boot_id,extension_id:n.target.extension_id}),
    clock:()=>n.now,monotonic:()=>n.mono,schedule:(fn,ms)=>{n.timers.set(++n.timer,{fn,ms});return n.timer;},cancel:id=>n.timers.delete(id)});
  assert.equal((await flow.startBoundVideo(n.command)).ok,true);assert.equal(f.clicks,0);assert.equal(f.sets,0);
  assert.equal(flow.acknowledgeStart(n.command,{ok:true,code:VIDEO_STARTED}).ok,true);
  await waitFor(()=>flow.status().state==='FAILED');await flow.waitForIdle();
  assert.equal(flow.status().code,'SYNTHETIC_DRAFT_UNIMPLEMENTED');assert.equal(f.clicks,2);assert.equal(f.sets,1);
  assert.deepEqual(n.frames.map(frame=>frame.action),['hello','prepare']);assert.equal(n.timers.size,0);
  assert.equal(f.dom.input.value,'');assert.equal(f.dom.send.disabled,true);
});
