import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {randomUUID} from 'node:crypto';
import {VideoNativeClient} from '../extension/poe-video-native-client.mjs';
import {VIDEO_ACTION,VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const localPython=path.join(root,'.venv','Scripts','python.exe');
const result=spawnSync(existsSync(localPython)?localPython:'python',['-X','utf8','tests/video_client_fixture.py'],
  {cwd:root,encoding:'utf8',windowsHide:true,maxBuffer:1024*1024});
assert.equal(result.status,0,result.stderr);const examples=JSON.parse(result.stdout);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const event=()=>{const handlers=new Set();return {addListener:fn=>handlers.add(fn),removeListener:fn=>handlers.delete(fn),
  fire:value=>[...handlers].forEach(fn=>fn(value)),get size(){return handlers.size;}};};

function fixture(example=examples[0]){
  const f={now:150000,mono:100,connects:0,disconnects:0,frames:[],timers:new Map(),timer:0,drop:null,transform:null};
  f.hello=structuredClone(example);
  f.target={task_id:'1'.repeat(32),request_sha256:f.hello.request.request_sha256,grant_id:'3'.repeat(32),
    case_id:'4'.repeat(32),run_id:'5'.repeat(32),command_id:randomUUID(),browser_instance:randomUUID(),
    extension_id:'a'.repeat(32),source_sha256:'6'.repeat(64),tab_id:17,document_id:'synthetic-document'};
  f.command={id:f.target.command_id,boot_id:randomUUID(),action:VIDEO_ACTION,deadline_ms:180000,
    params:{url:VIDEO_ENTRY,intake_id:'7'.repeat(32),plan_sha256:'8'.repeat(64),target:f.target}};
  f.peer=request=>{
    const replies={hello:f.hello,prepare:{prepared:true,video_submission_allowed:false},
      submit_intent:{permit:'c'.repeat(32),deadline_ms:200000,automatic_retry:false},
      submitted:{state:'SUBMITTED',next_action:'observe_only',deadline_ms:200000,video_completion_verified:false,automatic_retry:false},
      observe:{state:'SUBMITTED',next_action:'observe_only',deadline_ms:200000,remaining_observations:179,video_completion_verified:false},
      stop:{state:'CLOSED',code:'POE_VIDEO_NATIVE_STOPPED',task_state:f.frames.some(r=>r.action==='submit_intent')?'NEEDS_REVIEW':'CANCELLED',
        cleanup:'CONFIRMED',active:false,video_submission_allowed:false,automatic_retry:false,video_completion_verified:false}};
    return {v:14,mode:'poe_owner_video',capability:'poe_video_link_v1',ok:true,nonce:request.nonce,seq:request.seq,
      native_session:'d'.repeat(32),video_submission_allowed:request.action==='submit_intent',file_selection_enabled:false,
      automatic_retry:false,video_completion_verified:false,result:structuredClone(replies[request.action])};
  };
  f.port={onMessage:event(),onDisconnect:event(),disconnect(){f.disconnects++;},postMessage(request){
    f.frames.push(structuredClone(request));if(request.action===f.drop)return;
    let reply=f.peer(request);if(f.transform)reply=f.transform(reply,request);
    queueMicrotask(()=>f.port.onMessage.fire(reply));
  }};
  f.client=new VideoNativeClient({connect:()=>{f.connects++;return f.port;},clock:()=>f.now,monotonic:()=>f.mono,nonce:randomUUID,
    schedule:(fn,ms)=>{f.timers.set(++f.timer,{fn,ms});return f.timer;},cancel:id=>f.timers.delete(id)});
  f.fire=ms=>{const [id,timer]=[...f.timers].find(([,timer])=>timer.ms===ms)??[];assert.ok(timer,`no timer ${ms}`);
    f.timers.delete(id);timer.fn();};
  f.advance=ms=>{f.now+=ms;f.mono+=ms;};
  f.observation=(action,changes={})=>{
    const value={tab_id:17,document_id:'synthetic-document',blocked:false,observed_at_ms:f.now};
    if(action==='prepare'||action==='submit_intent')Object.assign(value,{url:VIDEO_ENTRY,generation:f.hello.generation,
      attachment_count:0,message_count:0},action==='prepare'?{empty_draft:true}:{question:f.hello.request.payload.question});
    else Object.assign(value,{location_url:'https://poe.com/chat/SyntheticOmni01',location_source:'browser_location',
      poe_user_message_id:'message-21',question:f.hello.request.payload.question},
      action==='observe'?{video_count:0,completion_marker_visible:false}:{});
    return {...value,...changes};
  };
  f.open=()=>f.client.open(f.command);
  f.prepared=async()=>{await f.open();await f.client.prepare(f.observation('prepare'));};
  f.intent=async()=>{await f.prepared();return f.client.submitIntent(f.observation('submit_intent'));};
  f.posted=async()=>{await f.intent();return f.client.submitted(f.observation('submitted'));};
  return f;
}

export {fixture,examples,flush};
