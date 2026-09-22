import assert from 'node:assert/strict';
import test from 'node:test';
import {createHash} from 'node:crypto';
import {parseHTML} from 'linkedom';
import {poeTextDom} from '../extension/poe-text-dom.mjs';
const ENTRY='https://poe.com/GPT-5.4-Nano',CHAT='https://poe.com/chat/synthetic1234';
const hash=s=>createHash('sha256').update(s).digest('hex');
function fixture(){
  const {window}=parseHTML('<html><body><main><p>New chat</p><h2>GPT-5.4-Nano</h2><section id="messages"></section><textarea placeholder="Message"></textarea><button aria-label="Send message" disabled></button></main></body></html>');
  globalThis.document=window.document;globalThis.HTMLTextAreaElement=window.HTMLTextAreaElement;
  globalThis.Event=window.Event;globalThis.location={href:ENTRY};globalThis.getComputedStyle=e=>({
    display:e.style.display||'block',visibility:e.style.visibility||'visible',opacity:e.style.opacity||'1'});
  delete globalThis.__feishuPoeOwnerTextV1;
  const input=document.querySelector('textarea'),send=document.querySelector('button');let clicks=0;
  input.addEventListener('input',()=>{send.disabled=input.value.length===0;});
  send.addEventListener('click',()=>{clicks++;input.value='';send.disabled=true;});
  return {input,send,clicks:()=>clicks};
}
function args(question='记住代号：蓝鲸。',history=[],task='a') {return {task_id:task.repeat(32),question,history,target_url:history.length?CHAT:ENTRY};}
function message(id,role,text,{complete='true'}={}) {
  const node=document.createElement('div');node.id=id;node.className='ChatMessage_chatMessage__xkgHx';node.setAttribute('data-complete',complete);
  node.innerHTML=`<div class="${role==='user'?'ChatMessage_rightSideMessageWrapper__r0roB':'Message_leftSideMessageBubble__VPdk6'}"><div class="Message_selectableText__SQ8WH"></div><button aria-label="Copy message"></button>${role==='assistant'?'<button aria-label="Follow up"></button>':''}</div>`;
  node.querySelector('.Message_selectableText__SQ8WH').textContent=text;document.getElementById('messages').append(node);return node;
}
async function submit(a) {
  const p=await poeTextDom('inspect',a);assert.equal(p.ok,true,p.code);
  assert.equal((await poeTextDom('fill',a)).ok,true);assert.equal((await poeTextDom('ready',a)).send_enabled,true);
  assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).clicked,true);
}
async function first(a=args(),answer='记住了。') {
  await submit(a);location.href=CHAT;message('message-101','user',a.question);message('message-102','assistant',answer);
  assert.equal((await poeTextDom('observe',a)).answer,answer);
  return [{user_message_id:'message-101',assistant_message_id:'message-102',question_hash:hash(a.question),answer_hash:hash(answer)}];
}
test('two ordinary turns preserve history and read only the new corresponding answer',async()=>{
  const f=fixture(),history=await first();const next=args('刚才的代号是什么？',history,'b');
  const inspection=await poeTextDom('inspect',next);
  assert.equal(inspection.history_hash,hash(JSON.stringify(history.map(t=>Object.fromEntries(Object.entries(t).sort())))));
  await submit(next);message('message-103','user',next.question);message('message-104','assistant','蓝鲸');
  const result=await poeTextDom('observe',next);assert.equal(result.answer,'蓝鲸');assert.equal(result.user_message_id,'message-103');
  assert.equal((await poeTextDom('submit',{...next,permit:'e'.repeat(32)})).ok,false);assert.equal(f.clicks(),2);
});
test('plain multiline question display differences are normalized and answer paragraphs retain breaks',async()=>{
  fixture();const a=args('第一行\n第二行');await submit(a);location.href=CHAT;
  message('message-101','user','第一行\n\n第二行');const answer=message('message-102','assistant','');
  answer.querySelector('.Message_selectableText__SQ8WH').innerHTML='<p>第一段</p><p>第二段</p>';
  const proof=await poeTextDom('observe',a);assert.equal(proof.complete,true);assert.match(proof.answer,/第一段\n+第二段/);
});
test('changed history text IDs roles or extra messages cannot prepare a followup',async()=>{
  for(const change of [()=>{document.querySelector('.Message_selectableText__SQ8WH').textContent='changed';},
    ()=>{document.getElementById('message-102').id='message-999';},()=>message('message-103','assistant','extra'),
    ()=>document.getElementById('message-102').setAttribute('data-complete','false')]) {
    const f=fixture(),history=await first();change();assert.equal((await poeTextDom('inspect',args('追问',history,'b'))).code,'POE_HISTORY_CHANGED');assert.equal(f.clicks(),1);
  }
});
test('historical answers cannot stand in for an unfinished new answer',async()=>{
  fixture();const history=await first(),a=args('追问',history,'b');await submit(a);message('message-103','user',a.question);
  message('message-104','assistant','正在生成',{complete:'false'});const p=await poeTextDom('observe',a);
  assert.equal(p.submitted,true);assert.equal(p.complete,false);assert.equal(p.answer,undefined);
});
test('headings inside an answer are content, not competing bot identities',async()=>{
  fixture();const a=args();await submit(a);location.href=CHAT;message('message-101','user',a.question);
  const answer=message('message-102','assistant','');answer.querySelector('.Message_selectableText__SQ8WH').innerHTML='<h2>步骤</h2><p>先确认信息。</p>';
  const proof=await poeTextDom('observe',a);assert.equal(proof.complete,true);assert.match(proof.answer,/步骤/);assert.match(proof.answer,/先确认信息/);
});
test('message ID reuse or an unexpected question stops after the single click',async()=>{
  for(const [id,text] of [['message-101','追问'],['message-103','other question']]) {
    const f=fixture(),history=await first(),a=args('追问',history,'b');await submit(a);message(id,'user',text);
    assert.equal((await poeTextDom('observe',a)).ok,false);assert.equal(f.clicks(),2);
  }
});
test('new topics need a fresh empty page and cannot reuse a completed chat',async()=>{
  fixture();await first();assert.equal((await poeTextDom('inspect',args('新问题',[],'b'))).code,'POE_PAGE_CHANGED');
});

test('a provisional question ID can settle before the complete answer without another click',async()=>{
  const f=fixture(),history=await first(),a=args('追问',history,'b');await submit(a);
  const u=message('message-1234567','user',a.question);
  assert.equal((await poeTextDom('observe',a)).complete,false);
  u.id='message-496300000001';message('message-496300000002','assistant','蓝鲸');
  const proof=await poeTextDom('observe',a);assert.equal(proof.complete,true);assert.equal(proof.user_message_id,u.id);
  assert.equal(f.clicks(),2);
});

function sendFailure(node) {
  const status=document.createElement('div');
  status.innerHTML='<span>Message failed to send.</span><button aria-label="Retry">Retry</button>';
  node.append(status);return status;
}

test('visible failure on the submitted question stops before its provisional ID or completion settles',async()=>{
  for(const followup of [false,true]) {
    const f=fixture(),history=followup?await first():[],a=args('本地发送失败检查：枫叶72。',history,'b');
    await submit(a);
    const u=message('message-1234567','user',a.question,{complete:'false'}),status=sendFailure(u);
    let retries=0;status.querySelector('button').addEventListener('click',()=>retries++);
    assert.deepEqual(await poeTextDom('observe',a),{ok:false,code:'POE_SEND_FAILURE_VISIBLE'});
    // A later manual Retry/answer cannot revive this document's failed operation.
    status.remove();u.id='message-496300000001';u.setAttribute('data-complete','true');location.href=CHAT;
    message('message-496300000002','assistant','枫叶72');
    assert.equal((await poeTextDom('observe',a)).code,'POE_DOCUMENT_SESSION_LOST');
    assert.equal((await poeTextDom('submit',{...a,permit:'e'.repeat(32)})).ok,false);
    assert.equal(retries,0);assert.equal(f.clicks(),followup?2:1);
  }
});

test('failure requires both visible status and Retry outside message text',async()=>{
  const changes=[status=>status.querySelector('button').remove(),status=>status.querySelector('span').remove(),
    status=>{status.hidden=true;},status=>status.setAttribute('aria-hidden','true'),
    status=>{status.style.display='none';},status=>{status.style.visibility='hidden';},
    status=>{status.style.opacity='0';},status=>{status.querySelector('button').disabled=true;},
    status=>{status.querySelector('button').setAttribute('aria-disabled','true');}];
  for(const change of changes) {
    fixture();const a=args();await submit(a);location.href=CHAT;
    const u=message('message-103','user',a.question,{complete:'false'}),status=sendFailure(u);change(status);
    assert.equal((await poeTextDom('observe',a)).ok,true);
  }
  fixture();const a=args('Message failed to send.');await submit(a);location.href=CHAT;
  const u=message('message-103','user','');u.querySelector('.Message_selectableText__SQ8WH').innerHTML='<span>Message failed to send.</span>';
  u.insertAdjacentHTML('beforeend','<button aria-label="Retry">Retry</button>');
  assert.equal((await poeTextDom('observe',a)).ok,true);
});

test('an old row or unrelated page error is not attributed to the new question',async()=>{
  for(const target of ['old','outside']) {
    fixture();const history=await first(),a=args('追问',history,'b');await submit(a);
    message('message-103','user',a.question,{complete:'false'});
    sendFailure(target==='old'?document.getElementById('message-101'):document.querySelector('main'));
    assert.equal((await poeTextDom('observe',a)).ok,true);
  }
});

test('a duplicate user row revealed after reload blocks the next turn before any fill or send',async()=>{
  const f=fixture(),history=await first(),a=args('追问',history,'b');await submit(a);
  const retried=message('message-103','user',a.question);message('message-104','assistant','蓝鲸');
  assert.equal((await poeTextDom('observe',a)).complete,true);
  const completed=[...history,{user_message_id:'message-103',assistant_message_id:'message-104',question_hash:hash(a.question),answer_hash:hash('蓝鲸')}];
  const duplicate=message('message-1029','user',a.question);retried.before(duplicate);
  const next=args('下一题',completed,'c');
  assert.equal((await poeTextDom('inspect',next)).code,'POE_HISTORY_CHANGED');
  assert.equal((await poeTextDom('fill',next)).code,'POE_HISTORY_CHANGED');
  assert.equal(f.input.value,'');assert.equal(f.clicks(),2);
});

test('identity stays pinned once a complete corresponding answer is visible',async()=>{
  fixture();const a=args();await first(a);document.getElementById('message-101').id='message-999';
  assert.equal((await poeTextDom('observe',a)).code,'POE_QUESTION_ID_CHANGED');
});
test('drafts and in-progress messages prevent navigation guard',async()=>{
  const f=fixture(),a=args();f.input.value='我的草稿';assert.equal((await poeTextDom('guard',a)).code,'POE_DRAFT_NOT_EMPTY');
  f.input.value='';message('message-101','user','处理中',{complete:'false'});assert.equal((await poeTextDom('guard',a)).code,'POE_PAGE_BUSY');assert.equal(f.clicks(),0);
});
test('hidden ordinary modal is ignored; visible or challenge dialogs stop',async()=>{
  for(const [html,allowed] of [['<div style="display:none"><div role="alertdialog">Closed</div></div>',true],
    ['<div role="dialog"></div>',false],['<div style="display:none"><iframe title="captcha"></iframe></div>',false]]) {
    fixture();document.body.insertAdjacentHTML('beforeend',html);assert.equal((await poeTextDom('inspect',args())).ok,allowed);
  }
});
test('dialog arriving while hashing prevents the later DOM mutation',async()=>{
  const f=fixture(),pending=poeTextDom('fill',args());document.body.insertAdjacentHTML('beforeend','<div role="dialog">Challenge</div>');
  assert.equal((await pending).code,'POE_PAGE_BLOCKED');assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
});
test('cancel during async submit retains the latch and prevents a late click',async()=>{
  const f=fixture(),a=args();await poeTextDom('fill',a);const pending=poeTextDom('submit',{...a,permit:'f'.repeat(32)});
  await poeTextDom('cancel',a);assert.equal((await pending).ok,false);assert.equal(f.clicks(),0);
  assert.equal((await poeTextDom('fill',a)).ok,false);
});
test('off-origin and malformed or excessive history are rejected before page work',async()=>{
  fixture();location.href='https://poe.com.evil.test/GPT-5.4-Nano';assert.equal((await poeTextDom('inspect',args())).code,'POE_URL_REJECTED');
  fixture();assert.equal((await poeTextDom('inspect',args('q',Array(10).fill({})))).code,'POE_ACTION_REJECTED');
  assert.equal((await poeTextDom('inspect',args('q',[{}]))).code,'POE_HISTORY_INVALID');
});
test('overlong answers stop and embedded instructions remain ordinary text',async()=>{
  for(const answer of ['x'.repeat(4501),'<script>globalThis.injected=1</script>']) {
    fixture();const a=args();await submit(a);location.href=CHAT;message('message-101','user',a.question);message('message-102','assistant',answer);
    const p=await poeTextDom('observe',a);
    if(answer.length>4500)assert.equal(p.code,'POE_ANSWER_TOO_LONG');else assert.equal(p.answer,answer);
    assert.equal(globalThis.injected,undefined);
  }
});

function parameterFixture({slowClose=false}={}) {
  const f=fixture();globalThis.HTMLSelectElement=document.defaultView.HTMLSelectElement;
  const descriptor=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value');
  // Linkedom lacks the browser's native select setter and checkbox activation.
  Object.defineProperty(HTMLSelectElement.prototype,'value',{...descriptor,set(value){
    for(const option of this.querySelectorAll('option')) {if(option.value===value)option.setAttribute('selected','');else option.removeAttribute('selected');}
  }});
  const opener=document.createElement('button');opener.setAttribute('aria-label','Additional input');document.querySelector('main').append(opener);
  const panel=document.createElement('div');panel.setAttribute('role','dialog');panel.setAttribute('data-pdl-popover-overlay','');panel.setAttribute('data-status','unmounted');panel.style.display='none';
  const section=(title,label,control)=>`<div data-pdl-collapsible-card-root><button data-pdl-collapsible-card-header>${title}</button><label><span>${label}</span></label>${control}</div>`;
  const select=(options,selected)=>`<select>${options.map(value=>`<option value="${value}" ${value===selected?'selected':''}>${value}</option>`).join('')}</select>`;
  panel.innerHTML='<div class="ChatMessageCustomUIButton_customUITopLevelContainer__BFywP">'+
    section('Web Search','Enable Web Search','<label><input type="checkbox"></label>')+
    section('Verbosity','Verbosity',select(['low','medium','high'],'medium'))+
    section('Reasoning','Reasoning Effort',select(['none','low','medium','high','xhigh'],'none'))+'</div>';
  document.body.append(panel);
  const checkbox=panel.querySelector('input');checkbox.checked=true;let checkboxClicks=0,selectChanges=0,openClicks=0;
  checkbox.addEventListener('click',()=>{checkboxClicks++;checkbox.checked=!checkbox.checked;});
  for(const s of panel.querySelectorAll('select'))s.addEventListener('change',()=>{selectChanges++;});
  opener.addEventListener('click',()=>{
    openClicks++;
    if(panel.getAttribute('data-status')==='open') {panel.setAttribute('data-status','close');if(!slowClose)panel.style.display='none';}
    else {panel.setAttribute('data-status','open');panel.style.display='block';}
  });
  return {...f,opener,panel,checkbox,checkboxClicks:()=>checkboxClicks,selectChanges:()=>selectChanges,openClicks:()=>openClicks};
}
function parameterArgs(){return {...args('十一加七'),parameters:{web_search:false,verbosity:'low',reasoning_effort:'low'},parameter_version:4};}
async function applyParameters(a) {
  assert.equal((await poeTextDom('inspect',a)).ok,true);
  assert.equal((await poeTextDom('parameters_open',a)).ok,true);
  assert.equal((await poeTextDom('parameters_read',a)).panel_ready,true);
  for(const parameter of ['web_search','verbosity','reasoning_effort']) {
    const result=await poeTextDom('parameters_set',{...a,parameter});assert.equal(result.ok,true,result.code);
  }
  const result=await poeTextDom('parameters_read',a);assert.equal(result.verified,true,result.code);
  assert.deepEqual(result.parameters,a.parameters);
}

test('a hidden page cannot inspect for execution, open controls, change values, fill or submit',async()=>{
  for(const action of ['inspect','parameters_open']) {
    const f=parameterFixture(),a=parameterArgs();
    Object.defineProperty(document,'visibilityState',{value:'hidden',configurable:true,writable:true});
    assert.equal((await poeTextDom(action,a)).code,'POE_PAGE_NOT_VISIBLE');
    assert.equal(f.openClicks(),0);assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
    assert.equal((await poeTextDom('guard',a)).ok,true);
  }
  const f=parameterFixture(),a=parameterArgs();await applyParameters(a);
  Object.defineProperty(document,'visibilityState',{value:'hidden',configurable:true,writable:true});
  assert.equal((await poeTextDom('parameters_set',{...a,parameter:'web_search'})).code,'POE_PAGE_NOT_VISIBLE');
  assert.equal((await poeTextDom('parameters_read',a)).code,'POE_PAGE_NOT_VISIBLE');
  assert.equal((await poeTextDom('fill',a)).code,'POE_PAGE_NOT_VISIBLE');
  assert.equal(f.checkboxClicks(),1);assert.equal(f.input.value,'');
  document.visibilityState='visible';await poeTextDom('fill',a);document.visibilityState='hidden';
  assert.equal((await poeTextDom('ready',a)).code,'POE_PAGE_NOT_VISIBLE');
  assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).code,'POE_PAGE_NOT_VISIBLE');
  assert.equal(f.clicks(),0);assert.equal(f.openClicks(),1);
  assert.equal((await poeTextDom('cancel',a)).cancelled,true);assert.equal(f.openClicks(),2);
});

test('a page hidden while inspection hashes are pending cannot open its parameter panel',async()=>{
  const f=parameterFixture(),a=parameterArgs();
  Object.defineProperty(document,'visibilityState',{value:'visible',configurable:true,writable:true});
  const opening=poeTextDom('parameters_open',a);document.visibilityState='hidden';
  assert.equal((await opening).code,'POE_PAGE_NOT_VISIBLE');
  assert.equal(f.openClicks(),0);assert.equal(f.clicks(),0);
});
test('real control fixture sets and reads all three native values, then sends exactly once after panel closure',async()=>{
  const f=parameterFixture(),a=parameterArgs();await applyParameters(a);
  assert.equal(f.checkboxClicks(),1);assert.equal(f.selectChanges(),2);
  assert.equal((await poeTextDom('fill',a)).ok,true);
  assert.deepEqual((await poeTextDom('ready',a)).parameters,a.parameters);
  assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).closing,true);
  assert.equal(f.clicks(),0);
  assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).clicked,true);
  assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).ok,false);
  assert.equal(f.clicks(),1);assert.equal(f.openClicks(),2);
});
test('controls are matched by section and labels, independent of order',async()=>{
  const f=parameterFixture(),a=parameterArgs(),container=f.panel.firstElementChild;
  container.prepend(container.lastElementChild);await applyParameters(a);
  assert.equal(f.checkbox.checked,false);
});
test('unknown options, missing labels, extra controls, duplicate sections and disabled controls stop before fill',async()=>{
  for(const change of [f=>f.panel.querySelector('select').insertAdjacentHTML('beforeend','<option value="custom">Custom</option>'),
    f=>{f.panel.querySelector('label').textContent='Unknown';},f=>f.panel.firstElementChild.insertAdjacentHTML('beforeend','<input>'),
    f=>f.panel.firstElementChild.append(f.panel.querySelector('[data-pdl-collapsible-card-root]').cloneNode(true)),
    f=>{f.checkbox.disabled=true;}]) {
    const f=parameterFixture(),a=parameterArgs();await poeTextDom('parameters_open',a);change(f);
    assert.equal((await poeTextDom('parameters_set',{...a,parameter:'web_search'})).ok,false);
    assert.equal(f.checkboxClicks(),0);assert.equal(f.clicks(),0);assert.equal(f.input.value,'');
  }
});
test('a pre-existing user panel or foreign dialog cannot be claimed as the job panel',async()=>{
  const f=parameterFixture(),a=parameterArgs();f.opener.click();
  assert.equal((await poeTextDom('inspect',a)).code,'POE_PAGE_BLOCKED');
  assert.equal((await poeTextDom('parameters_open',a)).code,'POE_PAGE_BLOCKED');assert.equal(f.openClicks(),1);
  f.opener.click();await poeTextDom('parameters_open',a);
  document.body.insertAdjacentHTML('beforeend','<div role="dialog">Other</div>');
  assert.equal((await poeTextDom('parameters_read',a)).code,'POE_PAGE_BLOCKED');assert.equal(f.checkboxClicks(),0);
});
test('replaced panel, frozen version change and duplicate mutation never continue',async()=>{
  let f=parameterFixture(),a=parameterArgs();await applyParameters(a);
  assert.equal((await poeTextDom('parameters_set',{...a,parameter:'web_search'})).code,'POE_PARAMETERS_ALREADY_SET');
  assert.equal((await poeTextDom('fill',{...a,parameter_version:5})).ok,false);assert.equal(f.input.value,'');
  f.panel.replaceWith(f.panel.cloneNode(true));assert.equal((await poeTextDom('fill',a)).ok,false);assert.equal(f.clicks(),0);
});
test('manual change after ready is caught by the final readback',async()=>{
  const f=parameterFixture(),a=parameterArgs();await applyParameters(a);await poeTextDom('fill',a);await poeTextDom('ready',a);
  f.checkbox.checked=true;
  assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).code,'POE_PARAMETERS_READBACK_MISMATCH');assert.equal(f.clicks(),0);
});
test('closing animation can be polled without re-toggling or sending early',async()=>{
  const f=parameterFixture({slowClose:true}),a=parameterArgs();await applyParameters(a);await poeTextDom('fill',a);
  for(let i=0;i<4;i++)assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).closing,true);
  assert.equal(f.openClicks(),2);assert.equal(f.clicks(),0);
  f.panel.style.display='none';assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).clicked,true);assert.equal(f.clicks(),1);
});
test('draft or page changes during panel closure cannot submit',async()=>{
  for(const change of [f=>{f.input.value='user draft';},()=>{location.href='https://poe.com/chat/another1234';},
    ()=>document.body.insertAdjacentHTML('beforeend','<div role="alertdialog">Challenge</div>')]) {
    const f=parameterFixture(),a=parameterArgs();await applyParameters(a);await poeTextDom('fill',a);
    await poeTextDom('submit',{...a,permit:'f'.repeat(32)});change(f);
    assert.equal((await poeTextDom('submit',{...a,permit:'f'.repeat(32)})).ok,false);assert.equal(f.clicks(),0);
  }
});
test('cancel during asynchronous parameter mutation prevents further work and preserves a single toggle',async()=>{
  const f=parameterFixture(),a=parameterArgs();await poeTextDom('parameters_open',a);
  await poeTextDom('parameters_read',a);
  const pending=poeTextDom('parameters_set',{...a,parameter:'web_search'});await poeTextDom('cancel',a);
  assert.equal((await pending).ok,false);assert.equal(f.checkboxClicks(),0);assert.equal(f.clicks(),0);
});
test('delayed panel mounting only causes read-only waiting and never another open click',async()=>{
  const f=parameterFixture(),a=parameterArgs();await poeTextDom('parameters_open',a);f.panel.remove();
  for(let i=0;i<3;i++)assert.equal((await poeTextDom('parameters_read',a)).panel_ready,false);
  document.body.append(f.panel);assert.equal((await poeTextDom('parameters_read',a)).panel_ready,true);assert.equal(f.openClicks(),1);
});

test('an owned initial popover is pinned and read-only until that same panel opens',async()=>{
  const f=parameterFixture(),a=parameterArgs();await poeTextDom('parameters_open',a);
  f.panel.setAttribute('data-status','initial');
  for(let i=0;i<3;i++)assert.deepEqual(await poeTextDom('parameters_read',a),{ok:true,panel_ready:false,verified:false});
  assert.equal((await poeTextDom('parameters_set',{...a,parameter:'web_search'})).ok,false);
  assert.equal(f.checkboxClicks(),0);assert.equal(f.selectChanges(),0);assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
  f.panel.setAttribute('data-status','open');assert.equal((await poeTextDom('parameters_read',a)).panel_ready,true);
  for(const parameter of ['web_search','verbosity','reasoning_effort'])assert.equal((await poeTextDom('parameters_set',{...a,parameter})).ok,true);
  assert.equal((await poeTextDom('parameters_read',a)).verified,true);assert.equal(f.openClicks(),1);
});

test('an initial popover never permits a foreign dialog, replacement, challenge or backward transition',async()=>{
  for(const change of [f=>f.panel.replaceWith(f.panel.cloneNode(true)),
    ()=>document.body.insertAdjacentHTML('beforeend','<div role="dialog">Foreign</div>'),
    ()=>document.body.insertAdjacentHTML('beforeend','<iframe title="captcha"></iframe>'),
    f=>f.panel.setAttribute('data-status','unexpected')]) {
    const f=parameterFixture(),a=parameterArgs();await poeTextDom('parameters_open',a);f.panel.setAttribute('data-status','initial');
    assert.equal((await poeTextDom('parameters_read',a)).panel_ready,false);change(f);
    assert.equal((await poeTextDom('parameters_read',a)).code,'POE_PAGE_BLOCKED');assert.equal(f.checkboxClicks(),0);assert.equal(f.clicks(),0);
  }
  const f=parameterFixture(),a=parameterArgs();await poeTextDom('parameters_open',a);
  assert.equal((await poeTextDom('parameters_read',a)).panel_ready,true);f.panel.setAttribute('data-status','initial');
  assert.equal((await poeTextDom('parameters_read',a)).code,'POE_PAGE_BLOCKED');assert.equal(f.checkboxClicks(),0);
});

test('a pre-existing initial popover is not adopted by a new task',async()=>{
  const f=parameterFixture(),a=parameterArgs();f.opener.click();f.panel.setAttribute('data-status','initial');
  assert.equal((await poeTextDom('parameters_open',a)).code,'POE_PAGE_BLOCKED');assert.equal(f.openClicks(),1);
  assert.equal(f.checkboxClicks(),0);assert.equal(f.input.value,'');
});

test('initial popover identity is pinned before the hash continuation yields',async()=>{
  const f=parameterFixture(),a=parameterArgs();await poeTextDom('parameters_open',a);f.panel.setAttribute('data-status','initial');
  const pending=poeTextDom('parameters_read',a);f.panel.replaceWith(f.panel.cloneNode(true));
  assert.equal((await pending).code,'POE_PAGE_BLOCKED');assert.equal(f.checkboxClicks(),0);assert.equal(f.input.value,'');
});
test('page reverting a changed value fails readback and cannot fill a question',async()=>{
  const f=parameterFixture(),a=parameterArgs();await applyParameters(a);f.checkbox.checked=true;
  assert.equal((await poeTextDom('parameters_read',a)).verified,false);
  assert.equal((await poeTextDom('fill',a)).ok,false);assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
});
test('dropping the parameter fields after fill cannot downgrade the final send guard',async()=>{
  const f=parameterFixture(),a=parameterArgs();await applyParameters(a);await poeTextDom('fill',a);
  const {parameters,parameter_version,...legacy}=a;
  assert.equal((await poeTextDom('submit',{...legacy,permit:'f'.repeat(32)})).code,'POE_PARAMETERS_JOB_INVALID');assert.equal(f.clicks(),0);
});
