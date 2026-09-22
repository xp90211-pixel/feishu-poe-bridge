import test from 'node:test';
import assert from 'node:assert/strict';
import {createVideoPostedReader} from '../extension/poe-video-document.mjs';
import {poeVideoPostedDom} from '../extension/poe-video-posted-dom.mjs';
import {validateVideoObservation} from '../extension/poe-video-wire.mjs';
import {VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';
import {fixture as documentFixture} from './video_document_fixture.mjs';
import {fixture as nativeFixture} from './video_native_fixture.mjs';

const CHAT='https://poe.com/chat/SyntheticOmni01';
const reject=(promise,code)=>assert.rejects(promise,error=>error.code===code);
function fixture(){
  const f=documentFixture();f.context={...f.context,question:'Only synthetic green hills.',
    generation:{task:'Auto',resolution:'360p',aspect_ratio:'16:9'}};
  const document=f.dom.document,main=document.createElement('main');
  while(document.body.firstChild)main.append(document.body.firstChild);document.body.append(main);f.main=main;
  f.goto=url=>{f.tab.url=url;f.scope.location.href=url;};
  f.user=(question=f.context.question)=>{
    const row=document.createElement('div');row.id='message-21';row.className='ChatMessage_chatMessage__xkgHx';
    row.setAttribute('data-complete','true');row.innerHTML='<div class="ChatMessage_rightSideMessageWrapper__r0roB"><div class="Message_selectableText__SQ8WH"></div></div>';
    row.querySelector('.Message_selectableText__SQ8WH').textContent=question;main.append(row);f.userRow=row;return row;
  };
  f.assistant=()=>{
    const row=document.createElement('div');row.id='message-22';row.className='ChatMessage_chatMessage__xkgHx';
    row.setAttribute('data-complete','false');row.innerHTML='<div class="Message_leftSideMessageBubble__VPdk6"><span>Generating synthetic video</span></div>';
    main.append(row);f.assistantRow=row;return row;
  };
  f.ready=()=>{f.goto(CHAT);f.user();f.assistant();};
  f.reader=createVideoPostedReader({chromeAPI:f.api,clock:()=>f.now,monotonic:()=>f.mono});
  f.read=()=>f.reader.readPosted(f.context,f.abort.signal);
  f.progress=binding=>f.reader.readProgress(f.context,f.abort.signal,binding);
  f.counts={clicks:0,input:0,submit:0};document.addEventListener('click',()=>f.counts.clicks++);
  document.addEventListener('input',()=>f.counts.input++);document.addEventListener('submit',()=>f.counts.submit++);
  return f;
}

test('blank page observation is pending and cannot become a submitted Native observation',async()=>{
  const f=fixture(),n=nativeFixture();const r=await f.read();
  assert.equal(r.pending,true);assert.equal(r.url,VIDEO_ENTRY);assert.equal(Object.hasOwn(r,'location_url'),false);
  assert.throws(()=>validateVideoObservation('submitted',r,n.hello,n.command.params,f.now),{code:'POE_VIDEO_NATIVE_OBSERVATION_INVALID'});
  assert.equal(Object.isFrozen(f.reader),true);assert.deepEqual(Object.keys(f.reader),['readPosted','readProgress']);
  assert.deepEqual(f.counts,{clicks:0,input:0,submit:0});
});

test('candidate original user row returns only exact browser location and Native-compatible fields',async()=>{
  const f=fixture(),n=nativeFixture();f.context.question=n.hello.request.payload.question;f.ready();
  const value=await f.read();assert.equal(value.location_url,CHAT);assert.equal(value.poe_user_message_id,'message-21');
  assert.deepEqual(validateVideoObservation('submitted',value,n.hello,n.command.params,f.now),value);
  assert.equal(value.location_source,'browser_location');assert.equal(Object.hasOwn(value,'video_count'),false);
  assert.equal(f.spec.func,poeVideoPostedDom);assert.deepEqual(f.spec.target,{tabId:17,documentIds:['synthetic-document']});
  assert.equal(f.spec.world,'ISOLATED');assert.deepEqual(f.spec.args,['posted-read',{question:f.context.question}]);
  assert.deepEqual(f.counts,{clicks:0,input:0,submit:0});
});

test('URL transition and question appearance are separate pending observations',async()=>{
  for(const state of ['chat-empty','entry-question','incomplete-question','retained-draft']){
    const f=fixture();
    if(state==='chat-empty')f.goto(CHAT);
    else{f.user();if(state!=='entry-question')f.goto(CHAT);}
    if(state==='incomplete-question')f.userRow.setAttribute('data-complete','false');
    if(state==='retained-draft')f.dom.input.value=f.context.question;
    const r=await f.read();assert.equal(r.pending,true,state);assert.equal(Object.hasOwn(r,'poe_user_message_id'),false);
  }
});

test('entry to chat during the first observation is allowed only when the final tab matches',async()=>{
  const f=fixture();f.before.inject=()=>{f.ready();};
  assert.equal((await f.read()).location_url,CHAT);
  const moved=fixture();moved.ready();moved.before.tab2=()=>moved.goto('https://poe.com/chat/OtherOmni02');
  await reject(moved.read(),'DEV_POE_TAB_CHANGED');
  const middle=fixture();middle.ready();middle.before.inject=()=>middle.goto('https://poe.com/chat/OtherOmni02');
  await reject(middle.read(),'DEV_POE_TAB_CHANGED');
});

test('progress binds original chat, document and original question ID',async()=>{
  const f=fixture(),n=nativeFixture();f.context.question=n.hello.request.payload.question;f.ready();const bound=await f.read();
  f.now+=5000;f.mono+=5000;const result=await f.progress(bound);
  assert.deepEqual(validateVideoObservation('observe',result,n.hello,n.command.params,f.now,bound),result);
  assert.equal(result.video_count,0);assert.equal(result.completion_marker_visible,false);assert.equal(result.observed_at_ms,155000);
  assert.deepEqual(f.spec.args,['progress-read',{question:f.context.question,location_url:CHAT,poe_user_message_id:'message-21'}]);
  f.userRow.id='message-23';await reject(f.progress(bound),'POE_VIDEO_QUESTION_CHANGED');
});

test('a valid-looking body or share link never replaces the actual page location',async()=>{
  const f=fixture();f.ready();f.assistantRow.insertAdjacentHTML('beforeend','<a href="https://poe.com/chat/OtherOmni02">result</a><a href="https://poe.com/s/Synthetic123">share</a>');
  const value=await f.read();assert.equal(value.location_url,CHAT);assert.equal(JSON.stringify(value).includes('OtherOmni02'),false);
  f.goto('https://poe.com/s/Synthetic123');await reject(f.read(),'DEV_POE_TAB_CHANGED');
  assert.equal(f.counts.clicks,0);
});

test('non-Poe, modified and malformed page locations are rejected before injection',async()=>{
  for(const url of ['https://other.example/chat/SyntheticOmni01',CHAT+'?x=1',CHAT+'#x',CHAT+'\n','https://poe.com/chat/short','https://poe.com/chat/Synthetic/Omni01']){
    const f=fixture();f.goto(url);await reject(f.read(),'DEV_POE_TAB_CHANGED');assert.equal(f.calls.includes('inject'),false);
  }
});

test('unknown or mismatched data cannot become a progress binding',async()=>{
  const f=fixture();f.ready();const bound=await f.read(),before=f.calls.length;
  for(const value of [null,{}, {...bound,pending:false},{...bound,blocked:true},{...bound,tab_id:18},
    {...bound,document_id:'other'},{...bound,question:'different'},{...bound,location_source:'message_body'},
    {...bound,location_url:VIDEO_ENTRY},{...bound,poe_user_message_id:'message-0'}]){
    await reject(f.progress(value),'POE_VIDEO_POSTED_BINDING_REQUIRED');assert.equal(f.calls.length,before);
  }
});

test('wrong context or detached AbortSignal cannot reach Chrome',async()=>{
  const f=fixture();
  for(const context of [{...f.context,extra:true},{...f.context,question:''},{...f.context,generation:{...f.context.generation,resolution:'4K'}},
    {...f.context,target:{...f.target,document_id:''}}]){
    await reject(f.reader.readPosted(context,f.abort.signal),'POE_VIDEO_POSTED_CONTEXT_INVALID');
  }
  await reject(f.reader.readPosted(f.context,{}),'POE_VIDEO_DOCUMENT_CONTEXT_INVALID');assert.deepEqual(f.calls,[]);
});

test('new user draft is not cleared and cannot be confused with the submitted prompt',async()=>{
  const f=fixture();f.ready();f.dom.input.value='Another user draft';
  await reject(f.read(),'POE_VIDEO_DRAFT_MISMATCH');assert.equal(f.dom.input.value,'Another user draft');assert.equal(f.counts.input,0);
});

test('question comparison is exact including Unicode and line breaks',async()=>{
  const f=fixture();f.context.question='雪山🌲\n合成白云';f.ready();assert.equal((await f.read()).question,f.context.question);
  f.userRow.querySelector('.Message_selectableText__SQ8WH').textContent='雪山🌲 合成白云';
  await reject(f.read(),'POE_VIDEO_QUESTION_CHANGED');
});

test('nested or hidden question markup is not accepted as the literal-text candidate profile',async()=>{
  for(const tag of ['span','p','a']){
    const f=fixture();f.ready();const body=f.userRow.querySelector('.Message_selectableText__SQ8WH');
    const child=f.dom.document.createElement(tag);child.textContent=f.context.question;body.replaceChildren(child);
    await reject(f.read(),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
  }
});

test('extra history, duplicate IDs, hidden rows and ambiguous roles are rejected',async()=>{
  for(const mutate of [f=>f.user(),f=>{f.assistantRow.id=f.userRow.id;},f=>{f.userRow.hidden=true;},
    f=>{f.userRow.insertAdjacentHTML('beforeend','<div class="Message_leftSideMessageBubble__VPdk6"></div>');},
    f=>{f.assistantRow.className='unrecognized';},f=>{f.userRow.querySelector('.Message_selectableText__SQ8WH').remove();},
    f=>{f.userRow.removeAttribute('data-complete');}]){
    const f=fixture();f.ready();mutate(f);await reject(f.read(),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
  }
});

test('rows moved outside the candidate main container are not accepted as the original question',async()=>{
  const f=fixture();f.ready();f.dom.document.body.append(f.userRow);
  await reject(f.read(),'POE_VIDEO_QUESTION_LAYOUT_UNVERIFIED');
});

test('missing or conflicting model headings are rejected',async()=>{
  for(const mutate of [f=>f.dom.document.querySelector('h2').remove(),f=>{f.dom.document.querySelector('h2').textContent='GPT-5.4-Nano';},
    f=>f.main.insertAdjacentHTML('beforeend','<h2>Gemini-Omni-1.1-Flash</h2>')]){
    const f=fixture();f.ready();mutate(f);await reject(f.read(),'POE_VIDEO_MODEL_UNVERIFIED');
  }
});

test('challenge frames, visible dialogs and alerts stop observation without any clicks',async()=>{
  for(const html of ['<iframe title="challenge"></iframe>','<div role="dialog">Verify</div>','<div role="alert">Failed</div>']){
    const f=fixture();f.ready();f.main.insertAdjacentHTML('beforeend',html);await reject(f.read(),'POE_VIDEO_PAGE_BLOCKED');assert.equal(f.counts.clicks,0);
  }
});

test('a visible retry button fails instead of being clicked or reported as a successful submission',async()=>{
  const f=fixture();f.ready();f.main.insertAdjacentHTML('beforeend','<button aria-label="Retry">Retry</button>');
  await reject(f.read(),'POE_VIDEO_SEND_FAILURE_VISIBLE');assert.equal(f.counts.clicks,0);
});

test('attachment cards and missing or nonempty native FileList remain rejected',async()=>{
  const card=fixture();card.ready();card.main.insertAdjacentHTML('beforeend','<div class="ChatMessageInputAttachments_container__synthetic"></div>');
  await reject(card.read(),'POE_VIDEO_ATTACHMENT_STATE_UNVERIFIED');
  for(const files of [undefined,{length:0},{length:1,item:()=>null}]){
    const f=fixture();f.ready();Object.defineProperty(f.dom.file,'files',{value:files});
    await reject(f.read(),'POE_VIDEO_NATIVE_FILES_UNVERIFIED');
  }
});

test('a single native video node is only an observation and never completion or a returned media URL',async()=>{
  const f=fixture();f.ready();const bound=await f.read();
  f.assistantRow.insertAdjacentHTML('beforeend','<video src="https://cdn.example/synthetic.mp4"></video>');
  const r=await f.progress(bound);assert.equal(r.video_count,1);assert.equal(r.completion_marker_visible,false);
  assert.equal(JSON.stringify(r).includes('cdn.example'),false);assert.deepEqual(f.counts,{clicks:0,input:0,submit:0});
});

test('text completion claims and assistant data-complete cannot confirm a video',async()=>{
  const f=fixture();f.ready();const bound=await f.read();f.assistantRow.setAttribute('data-complete','true');
  f.assistantRow.querySelector('span').textContent='Video completed successfully';
  const r=await f.progress(bound);assert.equal(r.video_count,0);assert.equal(r.completion_marker_visible,false);
});

test('multiple or unrelated video nodes fail rather than taking the first result',async()=>{
  for(const outside of [true,false]){
    const f=fixture();f.ready();
    if(outside)f.main.insertAdjacentHTML('beforeend','<video></video>');
    else f.assistantRow.insertAdjacentHTML('beforeend','<video></video><video></video>');
    await reject(f.read(),'POE_VIDEO_MEDIA_LAYOUT_UNVERIFIED');
  }
});

test('progress cannot revert to a blank or incomplete original question',async()=>{
  for(const missing of [true,false]){
    const f=fixture();f.ready();const bound=await f.read();
    if(missing){f.userRow.remove();f.assistantRow.remove();}else f.userRow.setAttribute('data-complete','false');
    await reject(f.progress(bound),'POE_VIDEO_QUESTION_CHANGED');
  }
});

test('document replacement and injected result claims are refused',async()=>{
  const f=fixture();f.ready();await f.read();const good=await f.api.scripting.executeScript(f.spec);
  for(const results of [[],[...good,...good],[{...good[0],documentId:'replacement'}],[{...good[0],frameId:1}],
    [{...good[0],result:{...good[0].result,video_completion_verified:true}}],
    [{...good[0],result:{...good[0].result,location_source:'message_body'}}],
    [{...good[0],result:{...good[0].result,arbitrary:'data'}}]]){
    f.results=results;await reject(f.read(),'POE_VIDEO_DOCUMENT_RESULT_INVALID');
  }
});

test('permission loss and extension replacement do not select a fallback target',async()=>{
  const f=fixture();f.permission=false;await reject(f.read(),'DEV_POE_PERMISSION_REQUIRED');assert.deepEqual(f.calls,['permission']);
  const moved=fixture();moved.before.inject=()=>{moved.api.runtime.id='b'.repeat(32);};
  await reject(moved.read(),'POE_VIDEO_START_CLIENT_CHANGED');
});

test('wall and monotonic freshness include time spent inside the injected observation',async()=>{
  for(const type of ['wall','mono']){
    const f=fixture();f.ready();f.before.inject=()=>{if(type==='wall')f.now+=5001;else f.mono+=5001;};
    await reject(f.read(),'POE_VIDEO_DOCUMENT_OBSERVATION_STALE');
  }
});

test('an unresolved Chrome read stays pending after abort until the original IPC settles',async()=>{
  const f=fixture();let release,entered;
  const started=new Promise(resolve=>{entered=resolve;});
  f.before.inject=()=>{entered();return new Promise(resolve=>{release=resolve;});};
  let settled=false;const result=f.read().finally(()=>{settled=true;});const rejected=reject(result,'POE_VIDEO_DOCUMENT_ABORTED');
  await started;f.abort.abort();await new Promise(resolve=>setImmediate(resolve));assert.equal(settled,false);
  release();await rejected;assert.equal(settled,true);assert.equal(f.calls.filter(call=>call==='inject').length,1);
});
