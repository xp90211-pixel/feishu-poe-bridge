import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {ExtensionDevControl} from '../extension/extension-dev-control.mjs';
import {VideoPageWorkflow} from '../extension/poe-video-workflow.mjs';
import {VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';
import {fixture,flush} from './video_native_fixture.mjs';

const event=()=>{const handlers=[];return {addListener:fn=>handlers.push(fn),fire:value=>handlers.forEach(fn=>fn(value))};};
async function settle(){for(let i=0;i<15;i++)await flush();}
async function until(predicate){
  const deadline=Date.now()+2000;
  while(!predicate()&&Date.now()<deadline)await flush();
  assert.ok(predicate(),'synthetic event chain did not settle');
}
function setup(t){
  const f=fixture();f.data={projectDevControlV1:{enabled:true,instance_id:f.target.browser_instance}};
  f.controlMessages=[];f.commands=[];f.actions=[];f.executions=0;f.acks=0;f.rejections=0;
  f.dropAck=false;f.storageFail=false;f.controlConnects=0;f.ackTransform=null;
  const schedule=(fn,ms)=>{f.timers.set(++f.timer,{fn,ms});return f.timer;},cancel=id=>f.timers.delete(id);
  f.page={};
  for(const action of ['guard','prepare','writeDraft','submit','observe'])f.page[action]=async()=>{
    f.actions.push(action);
    if(action==='guard')return {tab_id:17,document_id:f.target.document_id,url:VIDEO_ENTRY,blocked:false,
      observed_at_ms:f.now,empty_draft:true,attachment_count:0,message_count:0};
    return f.observation({prepare:'prepare',writeDraft:'submit_intent',submit:'submitted',observe:'observe'}[action]);
  };
  f.flow=new VideoPageWorkflow({page:f.page,nativeOptions:{connect:()=>{f.connects++;return f.port;},nonce:randomUUID,requestTimeout:1000},
    identity:()=>({instance_id:f.ctrl.instanceId,boot_id:f.ctrl.bootId,extension_id:f.target.extension_id}),
    clock:()=>f.now,monotonic:()=>f.mono,schedule,cancel});
  const ack=f.flow.acknowledgeStart.bind(f.flow),reject=f.flow.rejectStart.bind(f.flow);
  f.flow.acknowledgeStart=(...args)=>{f.acks++;return ack(...args);};
  f.flow.rejectStart=(...args)=>{f.rejections++;return reject(...args);};
  f.api={storage:{local:{async get(key){return structuredClone({[key]:f.data[key]});},async set(value){
    if(f.storageFail)throw Error('synthetic storage failure');Object.assign(f.data,structuredClone(value));
  }}},alarms:{onAlarm:event(),get:async()=>({}),create:async()=>{},clear:async()=>{}},
    runtime:{onStartup:event(),onInstalled:event(),connectNative(){
      f.controlConnects++;
      const port={onMessage:event(),onDisconnect:event(),disconnect(){},postMessage(request){
        f.controlMessages.push(structuredClone(request));
        let response={v:10,ok:true,nonce:request.nonce,mode:'project_extension_dev'};
        if(request.action==='poll')Object.assign(response,{active:true,command:f.commands.shift()??null});
        if(request.action==='ack'){
          f.lastAck=response;if(f.ackTransform)response=f.ackTransform(response);
          if(f.dropAck)return;
        }
        queueMicrotask(()=>port.onMessage.fire(response));
      }};f.controlPort=port;return port;
    }}};
  f.ctrl=new ExtensionDevControl({chromeAPI:f.api,video:f.flow,report:async()=>({}),clock:()=>f.now,nonce:randomUUID,schedule,cancel,
    execute:async command=>{
      assert.ok(f.data.projectDevCommandsV1.some(row=>row.id===command.id));f.executions++;
      return command.action==='probe'?{ok:true,code:'DEV_PROBE_OK'}:f.flow.startBoundVideo(command);
    }});
  f.command.boot_id=f.ctrl.bootId;
  f.begin=async()=>{
    await f.ctrl.wake();await settle();f.commands.push(structuredClone(f.command));f.fire(1000);
    await until(()=>f.ctrl.port===null||f.controlMessages.some(v=>v.action==='ack')||f.drop==='hello'&&f.frames.length===1);
    await settle();
  };
  t.after(async()=>{f.ctrl.disconnect('TEST_FINISHED');f.flow.stop();await settle();assert.equal(f.timers.size,0);});
  return f;
}

test('confirmed control ACK crosses the real workflow barrier once, after durable journal and Native hello',async t=>{
  const f=setup(t);f.ackTransform=reply=>{assert.deepEqual(f.actions,['guard']);assert.deepEqual(f.frames.map(v=>v.action),['hello']);return reply;};
  await f.begin();assert.equal(f.flow.status().state,'OBSERVING');assert.equal(f.acks,1);
  assert.equal(f.rejections,0);assert.equal(f.actions.filter(v=>v==='submit').length,1);
  assert.equal(f.controlMessages.filter(v=>v.action==='ack').length,1);
});

test('a lost control ACK stops the original claimed task before any preparation or draft',async t=>{
  const f=setup(t);f.dropAck=true;await f.begin();assert.deepEqual(f.actions,['guard']);
  assert.equal(f.flow.status().waiting_for_control_ack,true);f.fire(10000);await settle();
  assert.equal(f.acks,0);assert.equal(f.rejections,1);assert.equal(f.flow.status().state,'FAILED');
  assert.equal(f.flow.status().code,'POE_VIDEO_CONTROL_ACK_UNCONFIRMED');assert.equal(f.connects,1);
});

test('malformed ACK or wrong nonce never enables the page workflow',async t=>{
  for(const change of [reply=>({...reply,extra:true}),reply=>({...reply,nonce:randomUUID()})]){
    const f=setup(t);f.ackTransform=change;await f.begin();
    assert.deepEqual(f.actions,['guard']);assert.equal(f.acks,0);assert.equal(f.rejections,1);assert.equal(f.ctrl.port,null);
  }
});

test('an ACK received after the workflow wait timed out cannot reopen that task',async t=>{
  const f=setup(t);f.dropAck=true;await f.begin();f.fire(8000);await settle();
  f.controlPort.onMessage.fire(f.lastAck);await settle();
  assert.equal(f.acks,1);assert.equal(f.rejections,1);assert.equal(f.flow.busy,false);
  assert.deepEqual(f.actions,['guard']);assert.equal(f.flow.status().code,'POE_VIDEO_CONTROL_ACK_UNCONFIRMED');
});

test('control disconnect during a pending Native hello closes that original task when the response arrives',async t=>{
  const f=setup(t);f.drop='hello';await f.begin();assert.equal(f.frames[0].action,'hello');
  const run=f.flow.run,native=run.native,cleanup=[],reject=f.flow.rejectStart;
  f.flow.rejectStart=(...args)=>{cleanup.push(args);return reject(...args);};
  assert.equal(f.ctrl.busy,true);
  f.ctrl.disconnect('SYNTHETIC_CONTROL_LOST');f.port.onMessage.fire(f.peer(f.frames[0]));
  // Late hello still awaits real hashes; event-loop turns are not completion.
  await until(()=>!f.ctrl.busy);
  assert.deepEqual(f.actions,['guard']);assert.equal(f.acks,0);assert.equal(f.rejections,1);assert.equal(f.flow.busy,false);
  assert.equal(f.flow.run,run);assert.equal(run.native,native);assert.equal(run.command.id,f.command.id);
  assert.deepEqual(cleanup,[[f.command.id,'POE_VIDEO_CONTROL_ACK_UNCONFIRMED']]);
  assert.deepEqual(f.frames.map(frame=>frame.action),['hello']);assert.equal(f.frames[0].task_id,f.target.task_id);
  assert.equal(native.port,null);assert.equal(f.disconnects,1);assert.equal(f.connects,1);assert.equal(f.executions,1);
  assert.equal(f.controlMessages.filter(frame=>frame.action==='ack').length,0);
  assert.equal(f.port.onMessage.size,0);assert.equal(f.port.onDisconnect.size,0);assert.equal(f.timers.size,0);
});

test('failed journal storage prevents Native and lifecycle hooks entirely',async t=>{
  const f=setup(t);f.storageFail=true;await f.begin();
  assert.equal(f.executions,0);assert.equal(f.connects,0);assert.equal(f.acks,0);assert.equal(f.rejections,0);
});

test('a replay denied by the durable journal cannot stop an already acknowledged video task',async t=>{
  const f=setup(t);await f.begin();assert.equal(f.flow.status().state,'OBSERVING');
  f.commands.push(structuredClone(f.command));f.fire(1000);await settle();
  assert.equal(f.executions,1);assert.equal(f.acks,1);assert.equal(f.rejections,0);
  assert.equal(f.flow.status().state,'OBSERVING');assert.equal(f.actions.filter(v=>v==='submit').length,1);
});

test('later control disconnect or duplicate ACK does not undo a previously delivered start',async t=>{
  const f=setup(t);await f.begin();f.controlPort.onMessage.fire(f.lastAck);await settle();
  assert.equal(f.ctrl.port,null);assert.equal(f.flow.status().state,'OBSERVING');assert.equal(f.rejections,0);
});

test('business cost rejection retains its first code and never reaches the ACK success hook',async t=>{
  const f=setup(t);f.transform=()=>({v:14,mode:'poe_owner_video',ok:false,code:'POE_VIDEO_COST_BOUND_UNAVAILABLE',
    video_submission_allowed:false,file_selection_enabled:false,automatic_retry:false});
  await f.begin();assert.equal(f.acks,0);assert.equal(f.rejections,1);assert.deepEqual(f.actions,['guard']);
  assert.equal(f.flow.status().code,'POE_VIDEO_COST_BOUND_UNAVAILABLE');
});

test('missing video lifecycle blocks execution while ordinary probe remains compatible',async t=>{
  const f=setup(t);f.ctrl.video=null;await f.begin();assert.equal(f.executions,0);assert.equal(f.connects,0);
  assert.equal(f.controlMessages.at(-1).result.code,'POE_VIDEO_CONTROL_LIFECYCLE_UNAVAILABLE');
  f.commands.push({id:randomUUID(),action:'probe',boot_id:f.ctrl.bootId,deadline_ms:f.now+30000,params:{}});
  f.fire(1000);await settle();assert.equal(f.executions,1);assert.equal(f.controlMessages.at(-1).result.code,'DEV_PROBE_OK');
});

test('expired workflow acknowledgement terminates the original claim despite a stored control receipt',async t=>{
  const f=setup(t);f.ackTransform=reply=>{f.advance(30000);return reply;};await f.begin();
  assert.equal(f.acks,1);assert.equal(f.rejections,1);assert.deepEqual(f.actions,['guard']);
  assert.equal(f.flow.status().code,'POE_VIDEO_WORKFLOW_EXPIRED');
});

test('a throwing or asynchronous acknowledgement hook is not treated as delivered',async t=>{
  for(const replacement of [()=>{throw Error('synthetic hook detail');},async()=>{throw Error('synthetic asynchronous hook detail');}]){
    const f=setup(t);f.flow.acknowledgeStart=replacement;await f.begin();
    assert.equal(f.rejections,1);assert.deepEqual(f.actions,['guard']);assert.equal(f.ctrl.port,null);
  }
});

test('an unconfirmed cleanup keeps control reserved and prevents automatic reconnection',async t=>{
  for(const replacement of [()=>undefined,()=>{throw Error('synthetic cleanup error');},()=>({ok:false,code:'BAD\n'})]){
    const f=setup(t);f.dropAck=true;f.flow.rejectStart=replacement;await f.begin();f.fire(10000);await settle();
    assert.equal(f.ctrl.code,'DEV_VIDEO_CLEANUP_UNCONFIRMED');assert.equal(f.ctrl.busy,true);
    await f.ctrl.wake();assert.equal(f.controlConnects,1);assert.deepEqual(f.actions,['guard']);
  }
});
