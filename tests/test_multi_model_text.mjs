import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {parseHTML} from 'linkedom';
import {createHash,randomUUID} from 'node:crypto';
import {TEXT_CHANNELS,DEFAULT_TEXT_BOT,textChannel,isTextUrl} from '../extension/poe-text-channels.mjs';
import {OwnerTextClient,validTextJob} from '../extension/poe-text-client.mjs';
import {poeCandidateTextDom} from '../extension/poe-candidate-dom.mjs';
import {prepareTextPage} from '../extension/poe-text-navigation.mjs';
import {validDevCommand,createDevOperations} from '../extension/extension-dev-control.mjs';

const ids=TEXT_CHANNELS.map(c=>c.id),candidates=TEXT_CHANNELS.slice(1);
const CHAT='https://poe.com/chat/synthetic1234';
const hash=s=>createHash('sha256').update(s).digest('hex');
const observed=JSON.parse(readFileSync(new URL('./fixtures/poe-candidates-blank-observation.json',import.meta.url)));
function fixture(profile=candidates[0]) {
  const sample=observed.samples.find(s=>s.entry_id===profile.id);
  const {window}=parseHTML('<html><body><main><p>New chat</p><h2></h2><section id="messages"></section><textarea placeholder="Message"></textarea><button aria-label="Send message" disabled></button></main></body></html>');
  globalThis.document=window.document;globalThis.HTMLTextAreaElement=window.HTMLTextAreaElement;globalThis.Event=window.Event;
  globalThis.location={href:profile.url};globalThis.getComputedStyle=e=>({display:e.style.display||'block',visibility:e.style.visibility||'visible'});
  delete globalThis.__feishuPoeCandidateTextV1;
  document.querySelector('main').className=sample.observed.main.class;
  const heading=document.querySelector('h2');heading.textContent=sample.heading_text;heading.className=sample.observed.heading.class;
  const input=document.querySelector('textarea'),send=document.querySelector('button');let clicks=0;
  input.addEventListener('input',()=>{send.disabled=input.value.length===0;});
  send.addEventListener('click',()=>{clicks++;input.value='';send.disabled=true;});
  const job={mode:'poe_owner_text',bot_id:profile.id,entry_url:profile.url,target_url:profile.url,
    task_id:'a'.repeat(32),lease:'b'.repeat(32),deadline_ms:181000,question:'只回复数字 42。',history:[]};
  const args={task_id:job.task_id,question:job.question,target_url:job.target_url,history:[],
    bot_id:profile.id,entry_url:profile.url,allowed_bot_ids:ids};
  return {profile,input,send,heading,job,args,clicks:()=>clicks};
}
function row(id,side,body,{complete='true',thinking=false,profile=candidates[0]}={}) {
  // Deliberately synthetic answer grammar, not a captured candidate answer.
  const e=document.createElement('div');e.id=id;e.className='ChatMessage_chatMessage__xkgHx';e.setAttribute('data-complete',complete);
  const bubble=document.createElement('div');bubble.className=side==='user'?'ChatMessage_rightSideMessageWrapper__r0roB':'Message_leftSideMessageBubble__VPdk6';
  e.append(bubble);
  if(side==='assistant'){const name=document.createElement('span');name.className='BotHeader_name__synthetic';name.textContent=profile.label;bubble.append(name);}
  const selectable=document.createElement('div');selectable.className='Message_selectableText__SQ8WH';bubble.append(selectable);
  if(thinking) {
    const block=document.createElement('div');block.className='MarkdownThinkingBlock_root__synthetic';
    block.innerHTML='<button class="MarkdownThinkingBlock_header__synthetic"><span>Thinking</span><svg class="-rotate-90"></svg></button>';
    selectable.append(block);
  }
  const p=document.createElement('p');p.textContent=body;selectable.append(p);
  for(const label of (side==='assistant'?['Copy message','Follow up']:[])){
    const b=document.createElement('button');b.setAttribute('aria-label',label);bubble.append(b);
  }
  document.querySelector('#messages').append(e);return e;
}
async function submit(f,args=f.args) {
  const inspection=await poeCandidateTextDom('inspect',args);assert.equal(inspection.ok,true,JSON.stringify(inspection));
  assert.equal((await poeCandidateTextDom('fill',args)).ok,true);
  assert.equal((await poeCandidateTextDom('ready',args)).send_enabled,true);
  assert.equal((await poeCandidateTextDom('submit',{...args,permit:'f'.repeat(32)})).clicked,true);
}
async function answer(f,{thinking=false,complete='true'}={}) {
  await submit(f);location.href=CHAT;
  row('message-101','user',f.args.question,{profile:f.profile});
  return row('message-102','assistant','42',{thinking,complete,profile:f.profile});
}

test('compiled registry preserves exact entries and Muse display/ID difference; video and aliases are unavailable',()=>{
  assert.equal(TEXT_CHANNELS.length,5);assert.equal(textChannel('muse-spark-1-1').label,'Muse-Spark-1.1');
  for(const id of ['Muse-Spark-1.1','muse-spark-1.1','Grok-4.6/','Gemini-Omni-1.1-Flash','__proto__'])assert.equal(textChannel(id),undefined);
  for(const c of candidates){assert.equal(c.parameters,false);assert.equal(isTextUrl(c.url),false);assert.equal(isTextUrl(c.url,ids),true);}
});

for(const profile of candidates) {
  test(`${profile.id}: observed blank composer is inspectable without changes`,async()=>{
    const f=fixture(profile),sample=observed.samples.find(s=>s.entry_id===profile.id);
    assert.equal(sample.observed.answer_layout_observed,false);assert.equal(sample.observed.questions_sent,0);
    assert.equal(sample.observed.parameters_panel_opened,false);assert.equal(sample.observed.input.value,'');
    assert.equal((await poeCandidateTextDom('inspect',f.args)).ok,true);assert.equal(f.clicks(),0);assert.equal(f.input.value,'');
    assert.equal(validTextJob(f.job,1000,true,ids),true);assert.equal(validTextJob(f.job,1000,true),false);
    assert.equal(validTextJob({...f.job,parameters:{},parameter_version:1},1000,true,ids),false);
  });
  test(`${profile.id}: offline answer contract separates collapsed thinking, completes once and preserves next-turn history`,async()=>{
    const f=fixture(profile);await answer(f,{thinking:true});
    const result=await poeCandidateTextDom('observe',f.args);assert.equal(result.ok,true,JSON.stringify(result));
    assert.equal(result.complete,true);assert.equal(result.answer,'42');assert.equal(f.clicks(),1);
    assert.equal((await poeCandidateTextDom('submit',{...f.args,permit:'e'.repeat(32)})).ok,false);
    const history=[{user_message_id:'message-101',assistant_message_id:'message-102',question_hash:hash(f.args.question),answer_hash:hash('42')}];
    const next={...f.args,task_id:'c'.repeat(32),target_url:CHAT,history,question:'再回复 43。'};
    await submit(f,next);row('message-103','user',next.question,{profile});row('message-104','assistant','43',{profile});
    assert.equal((await poeCandidateTextDom('observe',next)).answer,'43');assert.equal(f.clicks(),2);
  });
  test(`${profile.id}: incomplete or expanded thinking cannot masquerade as a finished answer`,async()=>{
    const f=fixture(profile);const response=await answer(f,{complete:'false',thinking:true});
    assert.equal((await poeCandidateTextDom('observe',f.args)).complete,false);
    response.setAttribute('data-complete','true');response.querySelector('.MarkdownThinkingBlock_header__synthetic').setAttribute('aria-expanded','true');
    const result=await poeCandidateTextDom('observe',f.args);assert.equal(result.code,'POE_MULTI_THINKING_UNVERIFIED');assert.equal(result.answer,undefined);
    assert.equal(f.clicks(),1);
  });
}

test('arbitrary parameters, attachments, bot/URL swaps, titles and unknown layouts fail without a send',async()=>{
  for(const change of [f=>{f.args.bot_id='Muse-Spark-1.1';},f=>{f.args.entry_url='https://evil.test/';},
    f=>{f.args.allowed_bot_ids=[DEFAULT_TEXT_BOT];},f=>{f.args.parameters={};},f=>{f.args.attachment_followup={};},
    f=>{f.heading.textContent='Grok-4.6';},f=>{location.href=f.profile.url+'/';},
    f=>{const d=document.createElement('div');d.className='ChatMessageInputAttachments_container__synthetic';d.textContent='file';document.querySelector('main').append(d);},
    f=>{const d=document.createElement('div');d.setAttribute('role','dialog');document.body.append(d);}]) {
    const f=fixture();change(f);assert.equal((await poeCandidateTextDom('inspect',f.args)).ok,false);assert.equal(f.clicks(),0);
  }
});

test('changed historical content, a different answer author and unsupported rich layout are explicit failures',async()=>{
  for(const change of [e=>{e.querySelector('[class^="BotHeader_name__"]').textContent='Grok-4.6';},
    e=>{e.querySelector('p').innerHTML='<img src="synthetic">';},e=>{e.querySelector('p').style.display='none';},
    e=>{const unknown=document.createElement('div');unknown.className='ReasoningBlock_unknown';
      unknown.innerHTML='<p>private reasoning must not become the answer</p>';e.querySelector('.Message_selectableText__SQ8WH').prepend(unknown);},
    e=>{const extra=document.createElement('details');extra.textContent='unrecognized thinking';e.querySelector('.Message_selectableText__SQ8WH').append(extra);}]) {
    const f=fixture();const e=await answer(f);change(e);const proof=await poeCandidateTextDom('observe',f.args);
    assert.equal(proof.ok,false);assert.equal(proof.answer,undefined);assert.equal(f.clicks(),1);
  }
});

test('page blockers or a changed composer during asynchronous hashing prevent filling',async()=>{
  for(const change of [()=>{const frame=document.createElement('iframe');frame.setAttribute('title','challenge');document.body.append(frame);},
    ()=>{document.querySelector('textarea').disabled=true;},
    ()=>{const extra=document.createElement('textarea');extra.setAttribute('placeholder','Message');document.querySelector('main').append(extra);},
    ()=>{const chip=document.createElement('div');chip.className='Attachments_attachments__synthetic';chip.textContent='new file';document.querySelector('main').append(chip);}]) {
    const f=fixture(),original=crypto.subtle.digest;
    crypto.subtle.digest=async function(...args){change();return original.apply(this,args);};
    try {assert.equal((await poeCandidateTextDom('fill',f.args)).code,'POE_PAGE_CHANGED');}
    finally {crypto.subtle.digest=original;}
    assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
  }
});

test('missing completion controls, visible stop and unstable IDs remain pending or fail closed',async()=>{
  for(const label of ['Copy message','Follow up']) {
    const f=fixture();const e=await answer(f);e.querySelector(`button[aria-label="${label}"]`).remove();
    assert.equal((await poeCandidateTextDom('observe',f.args)).complete,false);
  }
  const f=fixture();await answer(f);const stop=document.createElement('button');stop.setAttribute('aria-label','Stop generating');document.querySelector('main').append(stop);
  assert.equal((await poeCandidateTextDom('observe',f.args)).complete,false);stop.remove();
  assert.equal((await poeCandidateTextDom('observe',f.args)).complete,true);document.querySelector('#message-101').id='message-999';
  assert.equal((await poeCandidateTextDom('observe',f.args)).code,'POE_QUESTION_ID_CHANGED');
});

test('visible send failure is held, never retried; cancelled draft has no late submit',async()=>{
  const f=fixture();await answer(f);const retry=document.createElement('button');retry.textContent='Retry';document.querySelector('#message-101').append(retry);
  assert.equal((await poeCandidateTextDom('observe',f.args)).code,'POE_SEND_FAILURE_VISIBLE');assert.equal(f.clicks(),1);
  const g=fixture();await poeCandidateTextDom('fill',g.args);await poeCandidateTextDom('cancel',g.args);
  assert.equal((await poeCandidateTextDom('submit',{...g.args,permit:'f'.repeat(32)})).ok,false);assert.equal(g.clicks(),0);
});

test('navigation uses only the selected tab and grant whitelist while allowing cross-model FIFO',async()=>{
  const f=fixture();let tab={id:10,url:f.profile.url,status:'complete',active:true},updates=[];
  const target=candidates[1].url;
  const args={tabId:10,target,botIds:ids,getTab:async()=>({...tab}),updateTab:async(id,patch)=>{updates.push({id,...patch});Object.assign(tab,patch);},
    guard:async()=>({ok:true,url:tab.url}),pause:async()=>{},current:()=>{}};
  await prepareTextPage(args);assert.deepEqual(updates,[{id:10,url:target}]);
  await assert.rejects(prepareTextPage({...args,botIds:[DEFAULT_TEXT_BOT]}),/POE_URL_REJECTED/);
  await assert.rejects(prepareTextPage({...args,target:'https://poe.com/other'}),/POE_URL_REJECTED/);
});

test('cross-model navigation guard reads the current bot, preserves drafts and never runs candidate code for arbitrary Poe pages',async()=>{
  const f=fixture();const next={...f.args,bot_id:candidates[1].id,entry_url:candidates[1].url,target_url:candidates[1].url};
  assert.equal((await poeCandidateTextDom('guard',next)).ok,true);
  f.input.value='a user draft';assert.equal((await poeCandidateTextDom('guard',next)).code,'POE_DRAFT_NOT_EMPTY');
  f.input.value='';location.href='https://poe.com/other';assert.equal((await poeCandidateTextDom('guard',next)).code,'POE_URL_REJECTED');
});

test('Native candidate connection needs explicit exact ID and keeps file startup restricted to Nano',async()=>{
  const now=Date.now(),boot=randomUUID();
  for(const p of candidates) {
    const command={id:randomUUID(),action:'connect-owner-text',boot_id:boot,deadline_ms:now+60000,params:{tab_id:10,url:p.url,bot_id:p.id}};
    assert.equal(validDevCommand(command,boot,now),true);
    assert.equal(validDevCommand({...command,params:{tab_id:10,url:p.url}},boot,now),false);
    assert.equal(validDevCommand({...command,params:{...command.params,bot_id:DEFAULT_TEXT_BOT}},boot,now),false);
    const calls=[],api={permissions:{contains:async()=>true},tabs:{get:async()=>({id:10,url:p.url,status:'complete',incognito:false})}};
    const execute=createDevOperations({chromeAPI:api,ownerText:{port:null,start:async(...a)=>{calls.push(a);return {ok:true,code:'POE_TEXT_READY'};}},otherBusy:()=>false,clock:()=>now});
    assert.equal((await execute(command)).ok,true);assert.deepEqual(calls,[[10,{expectedBotId:p.id}]]);
    api.tabs.get=async()=>({id:10,url:p.url,status:'complete',pendingUrl:p.url});
    assert.equal((await execute(command)).code,'DEV_POE_TAB_CHANGED');assert.equal(calls.length,1);
  }
});

function clientFixture({grantIds=ids,domFailure=null,jobBot=candidates[0].id}={}) {
  let now=1000,listener;const requests=[],actions=[];
  const profile=textChannel(jobBot),job={mode:'poe_owner_text',task_id:'a'.repeat(32),lease:'b'.repeat(32),deadline_ms:181000,
    bot_id:jobBot,entry_url:profile.url,target_url:profile.url,question:'synthetic',history:[]};
  const replies={hello:{session:'c'.repeat(32),run_id:'d'.repeat(32),max_messages:4,expires_at:86401,parameter_support:true,text_bot_ids:grantIds},
    claim:{job,available:true,blocked:false},prepare:{prepared:true},submit_intent:{permit:'e'.repeat(32)},submitted:{submitted:true},complete:{completed:true},fail:{held:true}};
  const client=new OwnerTextClient({multiModelEnabled:true,parametersEnabled:true,clock:()=>now,
    connect:()=>({onMessage:{addListener:f=>{listener=f;}},onDisconnect:{addListener(){}},disconnect(){},postMessage:m=>{
      requests.push(m);queueMicrotask(()=>listener({v:4,ok:true,mode:'poe_owner_text',poe_send_enabled:true,nonce:m.nonce,seq:m.seq,...replies[m.action]}));}}),
    preparePage:async()=>{},schedule:()=>1,cancel:()=>{},pause:async ms=>{now+=ms;},invoke:async(tab,doc,action,args)=>{
      actions.push(action);assert.equal(args.bot_id,profile.id);assert.deepEqual(args.allowed_bot_ids,grantIds);assert.equal(Object.hasOwn(args,'parameters'),false);
      const results={inspect:{ok:true,target_url:profile.url,empty_draft:true,history_hash:'f'.repeat(64)},fill:{ok:true},ready:{ok:true,target_url:profile.url,question:job.question,send_enabled:true},
        submit:{ok:true,clicked:true},observe:{ok:true,submitted:true,complete:true,chat_url:CHAT,user_message_id:'message-101',assistant_message_id:'message-102',answer:'42',data_complete:true},cancel:{ok:true}};
      return {documentId:'synthetic-document',result:action==='observe'&&domFailure?{ok:false,code:domFailure}:results[action]};
    }});
  return {client,requests,actions,job};
}
test('candidate Native/client protocol applies no Nano parameters and persists intent before one submission',async()=>{
  const f=clientFixture();await f.client.start(10,{expectedBotId:candidates[0].id});await f.client.step();
  assert.equal(f.client.completed,1);assert.deepEqual(f.requests[0].capabilities,['poe_parameters_v1','poe_multi_text_v1']);
  assert.deepEqual(f.requests.map(r=>r.action),['hello','claim','prepare','submit_intent','submitted','complete']);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);assert.equal(f.actions.some(a=>a.startsWith('parameters_')),false);
  assert.equal(Object.hasOwn(f.requests.find(r=>r.action==='submit_intent'),'parameters'),false);
});
test('unverified answer layout is held by the client with no completion or automatic resubmit',async()=>{
  const f=clientFixture({domFailure:'POE_MULTI_THINKING_UNVERIFIED'});await f.client.start(10);await f.client.step();
  assert.equal(f.client.code,'POE_MULTI_THINKING_UNVERIFIED');assert.equal(f.requests.at(-1).action,'fail');
  assert.equal(f.requests.some(r=>r.action==='complete'),false);assert.equal(f.actions.filter(a=>a==='submit').length,1);
  const count=f.requests.length;await f.client.step();assert.equal(f.requests.length,count);
});
test('a candidate command cannot connect against a Nano-only authorization',async()=>{
  const f=clientFixture({grantIds:[DEFAULT_TEXT_BOT]});await f.client.start(10,{expectedBotId:candidates[0].id});
  assert.equal(f.client.code,'POE_TEXT_BOT_NOT_ENABLED');assert.equal(f.actions.length,0);assert.equal(f.requests.length,1);
});
