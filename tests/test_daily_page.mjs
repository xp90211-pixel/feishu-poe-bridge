import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {parseHTML} from 'linkedom';
import {createDailyPageAdapter} from '../extension/daily-page.mjs';

const ENTRY = 'https://poe.com/GPT-5.4-Nano', CHAT = 'https://poe.com/chat/synthetic1234';
// Candidate bundles can be checked away from an actively loaded extension.
const bundleFile=process.env.DAILY_PAGE_BUNDLE_FOR_TESTS??new URL('../extension/daily-page-bundle.js',import.meta.url);
const catalog = JSON.parse(readFileSync(new URL('../config/models.example.json', import.meta.url), 'utf8'));
const selected = new WeakMap();
function job({candidate = false, files = [], ...changes} = {}) {
  const model = candidate ? {id: 'Grok-4.6', url: 'https://poe.com/Grok-4.6', profile: 'candidate', parameters: {}}
    : structuredClone(catalog.find(model => model.id === 'GPT-5.4-Nano'));
  return {task_id: 'task-1', session_id: 'topic-1', model, target_url: model.url,
    last_question_id: null, last_answer_id: null, question: '记住：蓝鲸。',
    parameters: candidate ? {} : {web_search: false, verbosity: 'high', reasoning_effort: 'low'},
    files: files.map((file, index) => ({file_id: (index + 1).toString(16).padStart(32, '0'), name: file.name,
      mime: file.type, actual_size: file.size, declared_size: file.size, complete: true})), ...changes};
}
function fixture({candidate = false, clearFileList = false, upload = true, drawer = false, delayClose = false, locale = 'en'} = {}) {
  const {window: dom} = parseHTML('<html><body><main><p id="new-chat">New chat</p><h2></h2><section id="messages"></section>'
    + '<div class="GrowingTextArea_growWrap__fixture ChatMessageInputContainer_textArea__fixture">'
    + '<textarea placeholder="Message"></textarea><div class="ChatMessageInputAttachments_container__fixture"></div></div>'
    + '<button aria-label="Select attachment"></button><button aria-label="Additional input" aria-expanded="false"></button>'
    + '<button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
  const doc = dom.document, location = {href: candidate ? 'https://poe.com/Grok-4.6' : ENTRY};
  doc.querySelector('h2').textContent = candidate ? 'Grok-4.6' : 'GPT-5.4-Nano';
  Object.defineProperty(dom.HTMLInputElement.prototype, 'files', {configurable: true,
    get() { return selected.get(this) ?? []; }, set(files) { selected.set(this, [...files]); }});
  const selectDescriptor = Object.getOwnPropertyDescriptor(dom.HTMLSelectElement.prototype, 'value');
  Object.defineProperty(dom.HTMLSelectElement.prototype, 'value', {...selectDescriptor, configurable: true,
    // Linkedom's option.selected=false also deselects the current sibling.
    // Model the browser select setter with one final selected option instead.
    set(value) {
      const options = [...this.querySelectorAll('option')];
      for (const option of options) option.removeAttribute('selected');
      options.find(option => option.value === value)?.setAttribute('selected', '');
    }});
  class DataTransfer {
    files = [];
    items = {add: file => { this.files.push(file); return {kind: 'file'}; }};
  }
  const win = {document: doc, location, File, Blob, DataTransfer, Event: dom.Event,
    HTMLInputElement: dom.HTMLInputElement, HTMLTextAreaElement: dom.HTMLTextAreaElement,
    HTMLSelectElement: dom.HTMLSelectElement,
    getComputedStyle: node => ({display: node.style.display || 'block', visibility: node.style.visibility || 'visible',
      opacity: node.style.opacity || '1',position: node.style.position,width: node.style.width,
      height: node.style.height,overflow: node.style.overflow,clip: node.style.clip})};
  const input = doc.querySelector('textarea'), fileInput = doc.querySelector('input[type="file"]');
  Object.defineProperty(fileInput, 'multiple', {value: true});
  const send = doc.querySelector('[aria-label="Send message"]'), opener = doc.querySelector('[aria-label="Additional input"]');
  const strip = doc.querySelector('.ChatMessageInputAttachments_container__fixture');
  let clicks = 0, selections = 0, openClicks = 0, closeClicks = 0;
  const updateSend = () => { send.disabled = !input.value && strip.children.length === 0; };
  input.addEventListener('input', updateSend);
  function card(name) {
    const node = doc.createElement('div');
    node.className = 'ChatMessageInputAttachments_attachment__fixture Dismissable_dismissableContainer__fixture';
    node.innerHTML = '<div class="FileInfo_fileInfo__fixture"><div class="FileInfo_title__fixture"></div></div>'
      + '<button class="Dismissable_dismissButton__fixture"><svg></svg></button>';
    node.querySelector('.FileInfo_title__fixture').textContent = name;
    node.querySelector('button').addEventListener('click', () => { node.remove(); updateSend(); });
    strip.append(node);
    updateSend();
    return node;
  }
  fileInput.addEventListener('change', () => {
    selections++;
    if (upload) for (const file of fileInput.files) card(file.name);
    if (clearFileList) selected.set(fileInput, []);
  });
  send.addEventListener('click', () => {
    clicks++; input.value = ''; send.disabled = true; strip.replaceChildren(); selected.set(fileInput, []);
  });
  const panel = doc.createElement('div');
  panel.setAttribute('role', 'dialog'); panel.setAttribute('data-pdl-popover-overlay', '');
  panel.setAttribute('data-status', 'close'); panel.style.display = 'none';
  const section = (heading, label, control) => `<div data-pdl-collapsible-card-root><button data-pdl-collapsible-card-header>${heading}</button><label>${label}</label>${control}</div>`;
  panel.innerHTML = '<div class="ChatMessageCustomUIButton_customUITopLevelContainer__fixture">'
    + section('Web Search', 'Enable Web Search', '<input type="checkbox">')
    + section('Verbosity', 'Verbosity', '<select><option value="low" selected>low</option><option value="medium">medium</option><option value="high">high</option></select>')
    + section('Reasoning', 'Reasoning Effort', '<select><option value="none">none</option><option value="low">low</option><option value="medium">medium</option><option value="high" selected>high</option><option value="xhigh">xhigh</option></select>') + '</div>';
  const checkbox = panel.querySelector('input'); checkbox.checked = true;
  checkbox.addEventListener('click', () => { checkbox.checked = !checkbox.checked; });
  let background=null,titleBackground=null,closer=null;
  const restoreBackground=()=>{
    for(const node of [background,titleBackground]){node?.removeAttribute('aria-hidden');node?.removeAttribute('data-floating-ui-inert');}
  };
  const finishClose=({restore=true}={})=>{
    panel.style.display='none';panel.setAttribute('data-status','close');opener.setAttribute('aria-expanded','false');
    if(restore)restoreBackground();
  };
  if(drawer) {
    panel.removeAttribute('data-pdl-popover-overlay');
    panel.setAttribute('data-pdl-drawer-overlay','');panel.setAttribute('data-modal','true');
    panel.setAttribute('data-size','full');panel.setAttribute('data-placement','bottom');panel.setAttribute('data-position','fixed');
    panel.className='Drawer_drawer_overlay__fixture';
    const content=panel.firstElementChild;
    panel.innerHTML='<div data-pdl-drawer-scroll-container><div data-pdl-drawer-content><div data-pdl-drawer-body></div></div></div>'
      +'<button data-pdl-drawer-close data-pdl-drawer-trigger data-action="close" class="Drawer_drawer_close__fixture">Close</button>';
    panel.querySelector('[data-pdl-drawer-body]').append(content);
    closer=panel.querySelector('[data-pdl-drawer-close]');
    closer.addEventListener('click',()=>{closeClicks++;panel.setAttribute('data-status','close');if(!delayClose)finishClose();});
    background=doc.createElement('div');background.className='ChatPageMainColumn_scrollSectionOverflow__fixture';
    const main=doc.querySelector('main');
    while(main.firstChild)background.append(main.firstChild);
    const header=doc.createElement('header');header.className='HeaderBar_header__fixture BaseNavbar_chatTitleNavbar__fixture';
    titleBackground=doc.createElement('div');titleBackground.className='BaseNavbar_chatTitleItem__fixture';
    const title=background.querySelector('#new-chat');title.className='ChatHeader_titleText__fixture';
    titleBackground.append(title);header.append(titleBackground);main.append(header,background);
  }
  doc.body.append(panel);
  opener.addEventListener('click', () => {
    openClicks++;
    const opening = panel.style.display === 'none';
    panel.style.display = opening ? 'block' : 'none'; panel.setAttribute('data-status', opening ? 'open' : 'close');
    opener.setAttribute('aria-expanded', String(opening));
    if(drawer&&opening)for(const node of [background,titleBackground]){
      node.setAttribute('data-floating-ui-inert','');node.setAttribute('aria-hidden','true');
    }
  });
  if(locale==='zh-CN'){
    input.setAttribute('placeholder','信息');send.setAttribute('aria-label','发送信息');
    opener.setAttribute('aria-label','额外输入');doc.querySelector('#new-chat').textContent='新建聊天';
  }
  const adapter = createDailyPageAdapter({document: doc, window: win, location});
  function message(id, role, body, {complete = true, html = false} = {}) {
    const row = doc.createElement('div'); row.id = id; row.className = 'ChatMessage_chatMessage__fixture';
    row.setAttribute('data-complete', String(complete));
    row.innerHTML = `<div class="${role === 'user' ? 'ChatMessage_rightSideMessageWrapper__fixture' : 'Message_leftSideMessageBubble__fixture'}">`
      + '<div class="Message_selectableText__fixture"></div>' + (role === 'assistant' ? '<span class="BotHeader_name__fixture"></span>'
        + '<button aria-label="Copy message"></button><button aria-label="Follow up"></button>' : '') + '</div>';
    const text = row.querySelector('.Message_selectableText__fixture');
    if (html) text.innerHTML = body; else text.textContent = body;
    if (role === 'assistant') row.querySelector('.BotHeader_name__fixture').textContent = doc.querySelector('h2').textContent;
    if(role==='assistant'&&locale==='zh-CN'){
      row.querySelector('[aria-label="Copy message"]').setAttribute('aria-label','复制信息');
      row.querySelector('[aria-label="Follow up"]').setAttribute('aria-label','跟进');
    }
    doc.querySelector('#messages').append(row);
    return row;
  }
  return {adapter, doc, win, location, input, fileInput, strip, send, opener, panel, checkbox,
    card, message, clicks: () => clicks, selections: () => selections, openClicks: () => openClicks,
    background,titleBackground,closer,finishClose,restoreBackground,closeClicks:()=>closeClicks};
}
async function prepare(f, j) {
  assert.equal((await f.adapter.inspect(j)).ok, true);
  for (let index = 0; index < 4; index++) {
    const result = await f.adapter.prepare(j);
    assert.equal(result.ok, true, result.code);
    if (result.prepared) return;
  }
  assert.fail('parameter preparation did not settle');
}

const seedanceWelcome='Real faces are typically blocked by the model. To work around this, generate a starting image with Seedream-5.0-Pro and upload that here. Only freshly generated images pass, and edited images (even edited with Seedream) may be blocked.';
function seedanceFixture({files=[],version=1,deferConditional=false,batchSettings=false,...options}={}) {
  const f=fixture(options),model=structuredClone(catalog.find(m=>m.id==='Seedance-2.5-EL'));
  if(version===1){model.profile='seedance-25-el-video-v1';for(const key of ['draft','custom','format','seed','negative'])delete model.parameters[key];
    model.parameters.aspect_ratio.options=model.parameters.aspect_ratio.options.filter(x=>x!=='auto');}
  f.location.href=model.url;f.doc.querySelector('h2').textContent=model.id;
  f.win.KeyboardEvent=class extends f.win.Event {constructor(type,init){super(type,init);this.key=init.key;this.code=init.code;}};
  const container=f.panel.querySelector('[class^="ChatMessageCustomUIButton_customUITopLevelContainer__"]');
  container.innerHTML='<div data-pdl-collapsible-card-root><button data-pdl-collapsible-card-header>Video Settings</button>'
    +'<button role="tab" class="Tab_tab__fixture Tab_isActive__fixture">Basic</button>'
    +'<button role="tab" class="Tab_tab__fixture">Advanced</button><section id="seedance-fields"></section></div>';
  const data={task:'auto',draft:'off',resolution:'720p',aspect_ratio:null,custom:true,duration:'5',
    generate_audio:true,format:'mov',seed:'12345',negative:'old negative'};
  let activeTab='Basic',writes=0,pendingRender=false,pendingSettings=null;
  const conditionalRender=()=>{if(deferConditional)pendingRender=true;else render();};
  const basic=[['task','Mode',['auto','t2v','i2v_first','i2v_both','reference']],['draft','Draft Mode',['off','draft','final']],
    ['resolution','Resolution',['480p','720p','1080p']],['aspect_ratio','Aspect Ratio','ratio'],
    ['custom','Custom Duration','checkbox'],['duration','Duration (seconds)','slider'],['draft_id','Draft ID','input']];
  const advanced=[['generate_audio','Generate Audio','checkbox'],['format','Output Format',['mp4','mov']],
    ['seed','Seed','input'],['negative','Negative Prompt (advisory)','textarea']];
  function render(tab=activeTab) {
    activeTab=tab;
    const rendered={...data};
    const change=(key,value)=>{
      writes++;
      // Upstream event handlers can replace settings captured by this render.
      // Several writes before publication then keep only the last replacement.
      if(batchSettings) pendingSettings={...rendered,[key]:value};
      else data[key]=value;
    };
    for(const button of container.querySelectorAll('[role="tab"]'))button.classList.toggle('Tab_isActive__fixture',button.textContent===tab);
    const fields=container.querySelector('#seedance-fields');fields.replaceChildren();
    for(const [key,label,kind] of tab==='Basic'?basic:advanced) {
      if(key==='resolution'&&data.draft!=='off'||key==='duration'&&!data.custom||key==='draft_id'&&data.draft!=='final')continue;
      const field=f.doc.createElement('div');field.className=kind==='checkbox'?'ChatMessageCustomUIButton_toggleSwitch__fixture':'ChatMessageCustomUIButton_component__fixture';
      field.innerHTML='<label class="Label_label__fixture">'+label+'</label>';
      let control;
      if(Array.isArray(kind)) {
        control=f.doc.createElement('select');control.innerHTML=kind.map(v=>`<option value="${v}"${v===data[key]?' selected':''}>${v}</option>`).join('');
        control.addEventListener('change',()=>{change(key,control.value);if(key==='draft'&&!batchSettings)conditionalRender();});
      } else if(kind==='ratio') {
        control=f.doc.createElement('div');control.setAttribute('data-pdl-toggle-group','');control.setAttribute('role','group');
        for(const value of ['21:9','16:9','4:3','1:1','3:4','9:16']) {
          const b=f.doc.createElement('button');b.textContent=value;b.setAttribute('data-value',value);b.setAttribute('data-pdl-toggle-group-item','');
          b.setAttribute('aria-checked',String(data[key]===value));b.setAttribute('data-state',data[key]===value?'on':'off');control.append(b);
          b.addEventListener('click',()=>{const next=data[key]===value?null:value;change(key,next);for(const other of control.children){const selected=other.getAttribute('data-value')===next;other.setAttribute('aria-checked',String(selected));other.setAttribute('data-state',selected?'on':'off');}});
        }
      } else if(kind==='slider') {
        control=f.doc.createElement('span');control.focus=()=>{};
        for(const [k,v] of Object.entries({role:'slider','data-pdl-slider-thumb':'','aria-valuemin':'4','aria-valuemax':'30',
          'aria-orientation':'horizontal','aria-valuenow':data[key]}))control.setAttribute(k,v);
        control.addEventListener('keydown',event=>{
          const previous=Number(batchSettings?rendered[key]:control.getAttribute('aria-valuenow'));
          const next=event.key==='Home'?'4':event.key==='End'?'30':String(Math.max(4,Math.min(30,previous+(event.key==='ArrowLeft'?-1:1))));
          change(key,next);control.setAttribute('aria-valuenow',next);
        });
      } else {
        control=f.doc.createElement(kind==='textarea'?'textarea':'input');
        if(kind!=='textarea')control.type=kind==='checkbox'?'checkbox':'text';
        if(kind==='checkbox') {
          control.checked=data[key];control.addEventListener('click',()=>{control.checked=!control.checked;change(key,control.checked);if(key==='custom'&&!batchSettings)conditionalRender();});
        } else {control.value=data[key]??'';control.addEventListener('change',()=>change(key,control.value));}
      }
      control.setAttribute('data-fixture-key',key);field.append(control);fields.append(field);
    }
  }
  for(const tab of container.querySelectorAll('[role="tab"]'))tab.addEventListener('click',()=>render(tab.textContent));
  render();
  const j=job({model,target_url:model.url,files,parameters:Object.fromEntries(Object.entries(model.parameters).map(([k,v])=>[k,v.default]))});
  const welcome=f.message('message-404733374','assistant',seedanceWelcome);
  return {f,j,data,render,welcome,writes:()=>writes,
    flushSettings:()=>{if(pendingSettings){Object.assign(data,pendingSettings);pendingSettings=null;render();}},
    flushConditional:()=>{if(pendingRender){pendingRender=false;render();}}};
}
async function prepareSeedance(f,j) {
  assert.equal((await f.adapter.inspect(j)).ok,true);
  for(let i=0;i<32;i++) {
    const result=await f.adapter.prepare(j);assert.equal(result.ok,true,result.code);
    if(result.prepared)return;
  }
  assert.fail('Seedance tabs did not settle');
}

test('Seedance v2 applies text settings, MOV, adaptive ratio and automatic duration',async()=>{
  for(const draft of ['off','draft']) {
    const {f,j,data,render}=seedanceFixture({version:2});data.aspect_ratio='9:16';render();
    Object.assign(j.parameters,{draft,format:'mov',seed:'900719925474099312345',negative:'不要文字\n不要模糊',aspect_ratio:'auto',custom:false});
    await prepareSeedance(f,j);
    assert.equal(data.aspect_ratio,null);assert.equal(data.custom,false);assert.equal(data.format,'mov');
    assert.equal(data.seed,j.parameters.seed);assert.equal(data.negative,j.parameters.negative);assert.equal(data.draft,draft);
    assert.equal((await f.adapter.fill(j)).ok,true);assert.equal((await f.adapter.ready(j)).ready,true);
  }
});

test('Seedance retains every setting when upstream batches replacements from one render',async()=>{
  const {f,j,data,flushSettings}=seedanceFixture({version:2,batchSettings:true});
  Object.assign(j.parameters,{task:'Text-to-Video',aspect_ratio:'16:9',duration:'8',seed:'67890',negative:'new guidance'});
  assert.equal((await f.adapter.inspect(j)).ok,true);
  let prepared=false;
  for(let i=0;i<32;i++) {
    const result=await f.adapter.prepare(j);assert.equal(result.ok,true,result.code);
    flushSettings();
    if(result.prepared){prepared=true;break;}
  }
  assert.equal(prepared,true);
  assert.deepEqual(data,{...j.parameters,task:'t2v'});
  assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
});

test('Seedance slider waits for publication between keys in both directions and at bounds',async()=>{
  for(const [previous,wanted] of [['4','8'],['30','4'],['4','30'],['30','17']]) {
    const {f,j,data,render,flushSettings}=seedanceFixture({version:2,batchSettings:true});
    Object.assign(data,j.parameters,{task:'auto',duration:previous});render();j.parameters.duration=wanted;
    assert.equal((await f.adapter.inspect(j)).ok,true);
    let result;
    for(let i=0;i<32;i++) {
      result=await f.adapter.prepare(j);assert.equal(result.ok,true,result.code);flushSettings();
      if(result.prepared)break;
    }
    assert.equal(result.prepared,true);assert.equal(data.duration,wanted);assert.equal(f.clicks(),0);
  }
});

test('Seedance v2 rejects invalid text contracts and an unbound final before touching the page',async()=>{
  for(const kind of ['seed','negative','final']) {
    const {f,j,writes}=seedanceFixture({version:2});
    if(kind==='seed')j.parameters.seed='1.5';
    if(kind==='negative')j.parameters.negative=42;
    if(kind==='final')Object.assign(j.parameters,{draft:'final',resolution:'1080p'});
    assert.equal((await f.adapter.inspect(j)).ok,false);assert.equal(writes(),0);assert.equal(f.clicks(),0);
  }
});

test('Seedance v2 final requires exact previous draft and fills its explicit ID',async()=>{
  const {f,j,data}=seedanceFixture({version:2});
  Object.assign(j.parameters,{draft:'final',resolution:'1080p',custom:false});
  j.target_url=CHAT;j.last_question_id='message-500';j.last_answer_id='message-501';
  j.seedance_draft={source_task_id:'e'.repeat(32),question_id:j.last_question_id,answer_id:j.last_answer_id,draft_id:'draft-test_123'};
  f.location.href=CHAT;f.doc.querySelector('#new-chat').remove();
  f.message(j.last_question_id,'user','original draft');f.message(j.last_answer_id,'assistant','draft result');
  await prepareSeedance(f,j);assert.equal(data.draft,'final');assert.equal(data.draft_id,'draft-test_123');
  assert.equal(data.custom,false);
});

test('Seedance final binds an older explicit draft separately from the current conversation position',async()=>{
  const {f,j,data}=seedanceFixture({version:2});
  Object.assign(j.parameters,{draft:'final',resolution:'1080p'});
  j.target_url=CHAT;j.last_question_id='message-600';j.last_answer_id='message-601';
  j.seedance_draft={source_task_id:'e'.repeat(32),question_id:'message-500',answer_id:'message-501',draft_id:'older_draft_123'};
  j.seedance_context={task_id:'f'.repeat(32),question_id:'message-600',answer_id:'message-601'};
  f.location.href=CHAT;f.doc.querySelector('#new-chat').remove();
  f.message('message-500','user','original draft');f.message('message-501','assistant','Draft ID: older_draft_123');
  f.message('message-600','user','later draft');f.message('message-601','assistant','Draft ID: newer_draft_456');
  await prepareSeedance(f,j);
  assert.equal(data.draft,'final');assert.equal(data.draft_id,'older_draft_123');assert.equal(f.clicks(),0);
});

test('Seedance final rejects an unbound older draft or malformed conversation context before writing',async()=>{
  for(const kind of ['missing','wrong-answer','own-task','extra','bad-source']) {
    const {f,j,writes}=seedanceFixture({version:2});
    Object.assign(j.parameters,{draft:'final',resolution:'1080p'});
    j.target_url=CHAT;j.last_question_id='message-600';j.last_answer_id='message-601';
    j.seedance_draft={source_task_id:'e'.repeat(32),question_id:'message-500',answer_id:'message-501',draft_id:'older_draft_123'};
    j.seedance_context={task_id:'f'.repeat(32),question_id:'message-600',answer_id:'message-601'};
    if(kind==='missing')delete j.seedance_context;
    if(kind==='wrong-answer')j.seedance_context.answer_id='message-999';
    if(kind==='own-task')j.seedance_context.task_id=j.task_id;
    if(kind==='extra')j.seedance_context.foreign='other';
    if(kind==='bad-source')j.seedance_draft.question_id='invalid';
    assert.equal((await f.adapter.inspect(j)).code,'DAILY_VIDEO_DRAFT_SOURCE_UNVERIFIED',kind);
    assert.equal(writes(),0);assert.equal(f.clicks(),0);
  }
});

test('Seedance final waits between conditional control changes before reading the next field',async()=>{
  for(const custom of [true,false]) {
    const {f,j,data,render,flushConditional}=seedanceFixture({version:2,deferConditional:true});
    data.draft='draft';render();
    Object.assign(j.parameters,{draft:'final',resolution:'1080p',custom});
    j.target_url=CHAT;j.last_question_id='message-500';j.last_answer_id='message-501';
    j.seedance_draft={source_task_id:'e'.repeat(32),question_id:j.last_question_id,answer_id:j.last_answer_id,
      draft_id:'cgt-20261106180530-og7e2'};
    f.location.href=CHAT;f.doc.querySelector('#new-chat').remove();
    f.message(j.last_question_id,'user','original draft');f.message(j.last_answer_id,'assistant','draft result');
    assert.equal((await f.adapter.inspect(j)).ok,true);
    let prepared=false;
    for(let i=0;i<32;i++) {
      const result=await f.adapter.prepare(j);
      assert.equal(result.ok,true,result.code);
      flushConditional();
      if(result.prepared){prepared=true;break;}
    }
    assert.equal(prepared,true);assert.equal(data.draft,'final');
    assert.equal(data.draft_id,j.seedance_draft.draft_id);assert.equal(data.custom,custom);
    assert.equal(f.clicks(),0);
  }
});

test('Seedance waits for its newly revealed Draft ID animation without writing hidden controls',async()=>{
  for(const blocked of [false,true]) {
    const {f,j,data,render,writes}=seedanceFixture({version:2});
    data.draft='draft';render();
    Object.assign(j.parameters,{draft:'final',resolution:'1080p'});
    j.target_url=CHAT;j.last_question_id='message-500';j.last_answer_id='message-501';
    j.seedance_draft={source_task_id:'e'.repeat(32),question_id:j.last_question_id,answer_id:j.last_answer_id,draft_id:'old_draft_123'};
    f.location.href=CHAT;f.doc.querySelector('#new-chat').remove();
    f.message(j.last_question_id,'user','original draft');f.message(j.last_answer_id,'assistant','draft result');
    assert.equal((await f.adapter.inspect(j)).ok,true);
    for(let i=0;i<8&&data.draft!=='final';i++)assert.equal((await f.adapter.prepare(j)).ok,true);
    assert.equal(data.draft,'final');
    const input=f.panel.querySelector('[data-fixture-key="draft_id"]'),field=input.parentElement;
    field.style.opacity='0';if(blocked)input.disabled=true;
    const before=writes();
    for(let i=0;i<3;i++) {
      const result=await f.adapter.prepare(j);
      if(blocked){assert.equal(result.code,'DAILY_PAGE_PARAMETERS_UNAVAILABLE');break;}
      assert.equal(result.ok,true,result.code);assert.equal(result.prepared,false);
    }
    assert.equal(writes(),before);assert.equal(input.value,'');assert.equal(f.clicks(),0);
    if(blocked)continue;
    field.style.opacity='1';
    let done;
    for(let i=0;i<32;i++){done=await f.adapter.prepare(j);assert.equal(done.ok,true,done.code);if(done.prepared)break;}
    assert.equal(done.prepared,true);assert.equal(data.draft_id,'old_draft_123');assert.equal(f.clicks(),0);
  }
});

test('Seedance applies both tabs and clears prior draft/format/seed settings before submission',async()=>{
  for(const drawer of [false,true])for(const duration of ['4','30']) {
    const {f,j,data}=seedanceFixture({drawer});j.parameters.duration=duration;j.parameters.generate_audio=duration==='30';j.parameters.aspect_ratio='21:9';
    await prepareSeedance(f,j);
    assert.deepEqual(data,{task:'auto',draft:'off',resolution:'480p',aspect_ratio:'21:9',custom:true,duration,
      generate_audio:duration==='30',format:'mp4',seed:'',negative:''});
    assert.equal((await f.adapter.fill(j)).ok,true);assert.equal((await f.adapter.ready(j)).ready,true);
    assert.equal((await f.adapter.submit(j)).clicked,true);assert.equal(f.clicks(),1);
    f.location.href=CHAT;f.doc.querySelector('#new-chat').remove();
    f.message('message-501','user',j.question);
    const result=await f.adapter.observe(j);
    assert.equal(result.ok,true,result.code);assert.equal(result.question_id,'message-501');
  }
});

test('Seedance only ignores its exact initial welcome and still rejects unexpected history',async()=>{
  for(const mode of ['changed','duplicate','other-author','user','ordinary-model']) {
    const {f,j,welcome}=seedanceFixture();
    if(mode==='changed')welcome.querySelector('[class^="Message_selectableText__"]').textContent+=' additional text';
    if(mode==='duplicate')f.message('message-99','assistant',seedanceWelcome);
    if(mode==='other-author')welcome.querySelector('[class^="BotHeader_name__"]').textContent='Other';
    if(mode==='user')f.message('message-99','user','old question');
    if(mode==='ordinary-model') {j.model=structuredClone(catalog.find(m=>m.id==='GPT-5.4-Nano'));j.parameters={web_search:false,verbosity:'low',reasoning_effort:'low'};j.target_url=j.model.url;f.location.href=j.model.url;f.doc.querySelector('h2').textContent=j.model.id;}
    const result=await f.adapter.inspect(j);assert.equal(result.ok,false,mode);assert.equal(f.clicks(),0);
  }
});

test('Seedance keeps the same question when its welcome becomes Chinese after submission',async()=>{
  const {f,j,welcome}=seedanceFixture({locale:'zh-CN'});
  await prepareSeedance(f,j);await f.adapter.fill(j);await f.adapter.ready(j);await f.adapter.submit(j);
  f.location.href=CHAT;f.doc.querySelector('#new-chat').remove();
  welcome.querySelector('[class^="Message_selectableText__"]').textContent=
    '真实人脸通常会被模型屏蔽。若要绕过此限制，请使用Seedream-5.0-Pro生成一张初始图片并上传至此。只有全新生成的图片才能通过，经过编辑的图片（即使用Seedream编辑）也可能被屏蔽。';
  const question=f.message('message-501','user',j.question);
  const answer=f.message('message-502','assistant','Generating ... (114s elapsed)',{complete:false});
  answer.querySelector('[class^="BotHeader_name__"]').textContent='Seedance-2.5-EL';
  const result=await f.adapter.observe(j);
  assert.equal(result.ok,true,result.code);assert.equal(result.submitted,true);
  assert.equal(result.question_id,question.id);assert.equal(result.pending_answer_id,answer.id);
  assert.equal(f.clicks(),1);assert.equal((await f.adapter.submit(j)).clicked,undefined);
  welcome.querySelector('[class^="Message_selectableText__"]').textContent+=' extra';
  assert.equal((await f.adapter.observe(j)).code,'DAILY_PAGE_ANSWER_ASSOCIATION_INVALID');
});

test('Seedance rejects reverted basic or advanced values and changed slider bounds before filling',async()=>{
  for(const field of ['resolution','duration','generate_audio','format','seed','negative','bounds']) {
    const {f,j,data,render}=seedanceFixture();assert.equal((await f.adapter.inspect(j)).ok,true);
    for(let i=0;i<32;i++) {
      const result=await f.adapter.prepare(j);assert.equal(result.ok,true,result.code);
      const key=field==='bounds'?'duration':field;
      if(data[key]===(j.parameters[key]??(key==='format'?'mp4':'')))break;
    }
    if(field==='bounds')f.panel.querySelector('[role="slider"]').setAttribute('aria-valuemax','60');
    else {data[field]=field==='generate_audio'?true:field==='resolution'?'1080p':field==='duration'?'9':'changed';render();}
    const result=await f.adapter.prepare(j);assert.equal(result.ok,false,field);
    assert.equal((await f.adapter.fill(j)).ok,false);assert.equal(f.clicks(),0);
  }
});

test('Seedance file confirmation rereads both tabs without repairing changed configuration',async()=>{
  for(const changed of [false,true]) {
    const files=Array.from({length:5},(_,i)=>new File(['x'],'ref'+i+'.bin',{type:'application/custom'}));
    const state=seedanceFixture({drawer:true,files}),{f,j,data,render}=state;
    j.parameters.task='Multimodal Reference';await prepareSeedance(f,j);
    assert.equal(data.task,'reference');assert.equal((await f.adapter.setFiles(j,files)).ok,true);
    assert.equal((await f.adapter.fill(j)).ok,true);assert.equal((await f.adapter.ready(j)).ready,true);
    if(changed){data.format='mov';render();}
    const before=state.writes();let result;
    for(let i=0;i<10;i++){result=await f.adapter.verifyParameters(j);if(!result.ok||result.verified)break;}
    assert.equal(state.writes(),before);
    assert.equal(result.verified===true,!changed,result.code);
    assert.equal((await f.adapter.submit(j)).clicked===true,!changed);
  }
});
async function fillReady(f, j, files = []) {
  await prepare(f, j);
  if (files.length) assert.equal((await f.adapter.setFiles(j, files)).ok, true);
  assert.equal((await f.adapter.fill(j)).ok, true);
  const ready = await f.adapter.ready(j);
  assert.equal(ready.ok, true, ready.code); assert.equal(ready.ready, true);
}
async function clean(f, j) {
  for (let index = 0; index < 7; index++) {
    const result = await f.adapter.cleanup(j);
    assert.equal(result.ok, true, result.code);
    if (result.cleaned) return;
  }
  assert.fail('cleanup did not settle');
}

test('observed Chinese controls preserve parameters, submit once, read an answer and clean text or files',async()=>{
  for(const files of [[],[new File(['first'],'one.bin'),new File(['second'],'two.txt')]]){
    const f=fixture({locale:'zh-CN'}),j=job({files});
    await fillReady(f,j,files);
    assert.equal(f.checkbox.checked,false);
    assert.equal((await f.adapter.submit(j)).ok,true);assert.equal(f.clicks(),1);
    f.location.href=CHAT;
    const posted=f.message('message-101','user',j.question);
    const attachments=f.doc.createElement('div');attachments.className='Attachments_attachments__fixture';
    if(files.length)posted.append(attachments);
    for(const file of files){
      const card=f.doc.createElement('a');card.className='FileInfo_fileInfo__fixture Attachments_attachment__fixture';
      card.innerHTML='<div class="FileInfo_title__fixture"></div>';card.firstChild.textContent=file.name;attachments.append(card);
    }
    f.message('message-102','assistant','中文回答');
    const result=await f.adapter.observe(j);assert.equal(result.ok,true,result.code);
    assert.equal(result.complete,true,result.code);assert.equal(result.answer,'中文回答');
    assert.equal((await f.adapter.submit(j)).ok,false);assert.equal(f.clicks(),1);
    await clean(f,j);assert.equal(f.input.value,'');
  }
});
test('mixed or changed UI language cannot alter the configured task or click a control',async()=>{
  const mixed=fixture({locale:'zh-CN'}),j=job();mixed.send.setAttribute('aria-label','Send message');
  assert.equal((await mixed.adapter.inspect(j)).ok,false);assert.equal(mixed.clicks(),0);
  const changed=fixture();assert.equal((await changed.adapter.inspect(j)).ok,true);
  changed.input.setAttribute('placeholder','信息');changed.send.setAttribute('aria-label','发送信息');
  assert.equal((await changed.adapter.prepare(j)).code,'DAILY_PAGE_UI_LANGUAGE_CHANGED');assert.equal(changed.openClicks(),0);
});

// Independently transcribed real controls, including the two grouped layouts.
// The catalog supplies the task, not the DOM: a mismatched mapping must fail.
const observedControls = {
  // The signed-in Neon panel shows these four labels. The last option has
  // an opaque fixture value to exercise lookup by its visible label.
  'Gemini-4-Neon': [['Web Search', 'Enable Web Search', null],
    ['Thinking Level', 'Thinking Level', [['low','Low'], ['medium','Medium'], ['high','High'], ['vendor-4','Extra High']]]],
  // Exact logged-in Carbon controls, 2026-11-11.
  'Gemini-4-Carbon': [['Web Search', 'Enable Web Search', null],
    ['Thinking Level', 'Thinking Level', ['low','medium','high']]],
  // Exact logged-in Fable 5.2 controls, 2026-11-10.
  'Claude-Fable-5.2': [['Generation', 'Web Search', null],
    ['Generation', 'Effort', ['low','medium','high','xhigh','max']], ['Generation', 'Show reasoning', null]],
  'Claude-Fable-5.1': [['Generation', 'Web Search', null],
    ['Generation', 'Effort', ['low','medium','high','xhigh','max']], ['Generation', 'Show reasoning', null]],
  'Gemini-3.8-Flash': [['Web Search', 'Enable Web Search', null],
    ['Thinking Level', 'Thinking Level', ['low','medium','high']]],
  'Grok-4.6': [['Model controls', 'Web Search', null],
    ['Model controls', 'Reasoning Effort', ['low','medium','high','xhigh']]],
  'muse-spark-1-1': [['Generation', 'Web Search', null],
    ['Generation', 'Reasoning Effort', ['low','medium','high']]],
  'Grok-4.7': [['Model controls', 'Web Search', null],
    ['Model controls', 'Reasoning Effort', ['low','medium','high','xhigh']]],
  'GPT-6-Astra': [['Generation', 'Web Search', null],
    ['Generation', 'Reasoning effort', ['low','medium','high','xhigh','max']]],
  'Claude-Opus-5.5': [['Generation', 'Web Search', null],
    ['Generation', 'Effort', ['low','medium','high','xhigh','max']], ['Generation', 'Show reasoning', null]],
  // Independently observed in the dedicated logged-in Chrome, 2026-10-14.
  'Gemini-4-Argon': [['Web Search', 'Enable Web Search', null],
    ['Thinking Level', 'Thinking Level', ['low','medium','high']]],
  'Muse-Wonder-1.0': [['Reasoning', 'Reasoning effort', ['minimal','low','medium','high','xhigh']]],
  'Claude-Sonnet-5.5': [['Generation', 'Web Search', null],
    ['Generation', 'Effort', ['low','medium','high','xhigh','max']], ['Generation', 'Show reasoning', null]],
  'GPT-Image-2.6-Sunburst': [['Generation','Aspect Ratio',['auto','1024x1024','1536x1024','1024x1536']],
    ['Generation','Quality',['auto','low','medium','high','xhigh','max']],
    ['Generation','Complexity',['low','medium','high']]],
  'GPT-Image-2.5-Sunburst': [['Generation','Aspect Ratio',['auto','1024x1024','1536x1024','1024x1536']],
    ['Generation','Quality',['auto','low','medium','high','xhigh','max']]],
};
function parameterFixture(mid, options = {}) {
  const f = fixture(options), model = structuredClone(catalog.find(entry => entry.id === mid));
  f.location.href = model.url; f.doc.querySelector('h2').textContent = model.label ?? mid;
  const content = f.panel.querySelector('[class*="customUITopLevelContainer__"]');
  const headings = [...new Set(observedControls[mid].map(spec => spec[0]))];
  content.innerHTML = headings.map(heading => '<div data-pdl-collapsible-card-root>'
    + `<button data-pdl-collapsible-card-header>${heading}</button>`
    + observedControls[mid].filter(spec => spec[0] === heading).map(([,label,values]) =>
      `<div class="ChatMessageCustomUIButton_${values ? 'component' : 'toggleSwitch'}__observed">`
      + `<div class="Label_wrapper__observed"><label class="Label_label__observed"><span>${label}</span></label></div>`
      + (values ? '<div class="Dropdown_root__observed"><select>' + values.map((option,index) => {
        const [value, text] = Array.isArray(option) ? option : [option, option];
        return `<option value="${value}" ${index === values.length-1 ? 'selected' : ''}>${text}</option>`;
      }).join('') + '</select></div>'
        : '<label class="Switch_root__observed"><div><input type="checkbox"><span></span></div></label>') + '</div>').join('') + '</div>').join('');
  for (const checkbox of content.querySelectorAll('input')) {
    checkbox.checked = true; checkbox.addEventListener('click', () => { checkbox.checked = !checkbox.checked; });
  }
  const j = job({model, target_url:model.url, parameters:Object.fromEntries(Object.entries(model.parameters).map(([key,spec]) => [key,spec.default]))});
  return {f,j};
}

for (const mid of Object.keys(observedControls).filter(mid=>!mid.startsWith('GPT-Image-'))) {
  test(`${mid} applies its observed controls and reads back on a separate call`, async () => {
    for (const drawer of [false,true]) {
      const {f,j} = parameterFixture(mid, {drawer});
      if (!drawer) initialPopover(f);
      assert.equal((await f.adapter.inspect(j)).ok,true);
      assert.equal((await f.adapter.prepare(j)).pending_reason,'parameter_readback');
      assert.equal(f.input.value,''); assert.equal((await f.adapter.fill(j)).ok,false);
      const readback = await f.adapter.prepare(j);
      assert.equal(readback.prepared,true,readback.code); assert.deepEqual(readback.parameters,j.parameters);
      assert.deepEqual([...f.panel.querySelectorAll('input')].map(node=>node.checked),
        mid==='Muse-Wonder-1.0' ? [] : mid.startsWith('Claude-') ? [false,false] : [false]);
      assert.equal(f.panel.querySelector('select').value,mid==='Muse-Wonder-1.0' ? 'minimal' : 'low'); assert.equal(f.clicks(),0);
      assert.equal((await f.adapter.fill(j)).ok,true); assert.equal((await f.adapter.ready(j)).ready,true);
      assert.equal((await f.adapter.submit(j)).clicked,true); assert.equal(f.clicks(),1);
      f.location.href=CHAT; f.message('message-701','user',j.question);
      const answer=f.message('message-702','assistant','<div class="MarkdownThinkingBlock_root__observed">private reasoning</div><p>final answer</p>',{html:true});
      assert.equal((await f.adapter.observe(j)).answer,'final answer');
      answer.querySelector('[class*="BotHeader_name__"]').remove();
      assert.equal((await f.adapter.observe(j)).code,'DAILY_PAGE_MODEL_CHANGED');
      await clean(f,j);
    }
  });
}

function sunburstImages(answer,count=1) {
  const body=answer.querySelector('[class*="Message_selectableText__"]');
  body.innerHTML=Array.from({length:count},(_,i)=>`<p><span class="MarkdownImage_imageContainer__observed">
    <img class="MarkdownImage_image__observed" src="https://pfst.cf2.poecdn.net/base/image/${String(i+1).padStart(64,'0')}?w=1024&h=1024&pmaid=12345">
    <canvas width="1024" height="1024" class="MarkdownImage_placeholder__observed"></canvas>
    <button data-downloading="false" class="MarkdownImage_downloadImageButton__observed"></button></span></p>`).join('');
  for(const img of body.querySelectorAll('img'))Object.defineProperties(img,{
    complete:{value:true,configurable:true},naturalWidth:{value:1024,configurable:true},naturalHeight:{value:1024,configurable:true},
    currentSrc:{get(){return this.getAttribute('src');}}});
  return body;
}

for(const imageModel of ['GPT-Image-2.5-Sunburst','GPT-Image-2.6-Sunburst']) {
test(`${imageModel} applies its exact controls and persists image sources, excluding avatars and text`,async()=>{
  const {f,j}=parameterFixture(imageModel);
  await fillReady(f,j);await f.adapter.submit(j);f.location.href=CHAT;
  f.message('message-901','user',j.question);
  const answer=f.message('message-902','assistant','');sunburstImages(answer,2);
  answer.insertAdjacentHTML('afterbegin','<img src="https://qph.cf2.poecdn.net/avatar?q=200">');
  const result=await f.adapter.observe(j);
  assert.equal(result.complete,true,result.code);assert.equal(result.result_type,'images');assert.equal(result.answer,undefined);
  assert.equal(result.images.length,2);assert.equal(f.clicks(),1);
  await clean(f,j);
});

test('Sunburst image loading waits, while foreign sources, thumbnails and duplicate images stop without resend',async()=>{
  for(const kind of ['loading','foreign','duplicate','thumbnail','missing-download','extra-image']){
    const {f,j}=parameterFixture(imageModel);
    await fillReady(f,j);await f.adapter.submit(j);f.location.href=CHAT;f.message('message-901','user',j.question);
    const answer=f.message('message-902','assistant',''),body=sunburstImages(answer);
    const img=body.querySelector('img');
    if(kind==='loading')Object.defineProperty(img,'complete',{value:false});
    if(kind==='foreign')img.setAttribute('src','https://example.com/foreign.png');
    if(kind==='duplicate')body.append(body.firstElementChild.cloneNode(true));
    if(kind==='thumbnail')Object.defineProperty(img,'naturalWidth',{value:200});
    if(kind==='missing-download')body.querySelector('button').remove();
    if(kind==='extra-image')body.insertAdjacentHTML('beforeend','<img src="https://example.com/extra">');
    const result=await f.adapter.observe(j);
    assert.equal(kind==='loading'?result.pending_reason:result.code,kind==='loading'?'images_loading':'DAILY_IMAGE_RESULT_UNVERIFIED',kind);
    assert.equal(f.clicks(),1);
  }
});

test('separate image reader verifies exact original question, model and every image without submission actions',async()=>{
  const {f,j}=parameterFixture(imageModel);
  f.location.href=CHAT;f.message('message-901','user',j.question);
  const answer=f.message('message-902','assistant','');sunburstImages(answer,2);
  const binding={url:CHAT,question_id:'message-901',answer_id:'message-902'};
  const result=await f.adapter.recheckVideo(j,binding,Date.now()+60000,true);
  assert.equal(result.ok,true,result.code);assert.equal(result.complete,true);assert.equal(result.images.length,2);
  assert.equal(f.clicks(),0);assert.equal(f.openClicks(),0);
  answer.id='message-903';
  assert.equal((await f.adapter.recheckVideo(j,binding,Date.now()+60000,true)).ok,false);
});

test('original image result reader accepts later conversation rows but binds every read to the original pair and source',async()=>{
  const {f,j}=parameterFixture(imageModel);
  f.location.href=CHAT;f.message('message-901','user',j.question);
  const answer=f.message('message-902','assistant','');sunburstImages(answer);
  f.message('message-903','user','later question');f.message('message-904','assistant','later answer');
  const binding={url:CHAT,question_id:'message-901',answer_id:'message-902'};
  Object.assign(j,{target_url:CHAT,last_question_id:'message-901',last_answer_id:'message-902'});
  const seen=[];Object.assign(f.win,{AbortController,setTimeout,clearTimeout,btoa,fetch:async(url,options)=>{
    seen.push(options.method);return {status:200,url,type:'cors',redirected:false,
      headers:{get:key=>key==='content-type'?'image/webp':null},body:{getReader:()=>({
        read:async()=>({done:true,value:new Uint8Array([4,5,6])}),cancel(){},releaseLock(){}})}};}});
  let result=await f.adapter.recheckVideo(j,binding,Date.now()+10000,true,true);
  assert.equal(result.complete,true,result.code);
  const raw=result.images[0],args={position:0,image:{height:raw.height,source_url:raw.source_url,width:raw.width}};
  assert.equal((await f.adapter.resultImage(j,'link',args)).proof.available,true);
  assert.equal((await f.adapter.resultImage(j,'open',args)).mime,'image/webp');
  assert.equal((await f.adapter.resultImage(j,'read',{offset:0})).data,'BAUG');
  assert.equal((await f.adapter.resultImage(j,'read',{offset:3})).done,true);
  assert.equal((await f.adapter.recheckClose(j,binding)).close_safe,true);
  assert.equal((await f.adapter.resultImage(j,'open',args)).code,'DAILY_IMAGE_DOWNLOAD_ALREADY_ATTEMPTED');
  answer.querySelector('img').setAttribute('src','https://example.com/wrong');
  assert.equal((await f.adapter.resultImage(j,'read',{offset:3})).ok,false);
  assert.deepEqual(seen,['HEAD','GET']);assert.equal(f.clicks(),0);assert.equal(f.selections(),0);
});

test('image input stays generic and upload must preserve frozen aspect ratio and quality',async()=>{
  for(const changed of [null,'quality',...(imageModel.includes('2.6')?['complexity']:[])]){
    const {f,j}=parameterFixture(imageModel);
    const files=[new File(['opaque attachment bytes'],'source.unlisted',{type:'application/x-unlisted'})];
    j.files=job({files}).files;
    await fillReady(f,j,files);
    assert.equal((await f.adapter.submit(j)).code,'DAILY_PAGE_REFERENCE_PARAMETERS_UNVERIFIED');
    if(changed)f.panel.querySelectorAll('select')[changed==='complexity'?2:1].value='high';
    const verified=await f.adapter.verifyParameters(j);
    if(changed){assert.equal(verified.code,'DAILY_PAGE_PARAMETERS_MISMATCH');assert.equal(f.clicks(),0);}
    else{
      assert.equal(verified.verified,true,verified.code);
      assert.deepEqual(verified.parameters,j.parameters);
      assert.equal((await f.adapter.submit(j)).clicked,true);assert.equal(f.clicks(),1);
    }
  }
});

}

test('Neon maps Extra High to its own native option and rejects an ambiguous menu or changed readback', async () => {
  for (const mode of ['success', 'duplicate-label', 'duplicate-value', 'reverted']) {
    const {f,j} = parameterFixture('Gemini-4-Neon');
    const select = f.panel.querySelector('select');
    const last = select.lastElementChild;
    select.value = 'medium';
    j.parameters.thinking_level = 'xhigh';
    if (mode === 'duplicate-label') last.textContent = 'High';
    if (mode === 'duplicate-value') last.setAttribute('value', 'high');
    assert.equal((await f.adapter.inspect(j)).ok, true);
    const applied = await f.adapter.prepare(j);
    if (mode.startsWith('duplicate')) {
      assert.equal(applied.code, 'DAILY_PAGE_PARAMETERS_UNAVAILABLE');
    } else {
      assert.equal(applied.pending_reason, 'parameter_readback');
      assert.equal(select.value, 'vendor-4');
      if (mode === 'reverted') select.value = 'high';
      const result = await f.adapter.prepare(j);
      if (mode === 'success') assert.deepEqual(result.parameters, {web_search:false, thinking_level:'xhigh'});
      else assert.equal(result.code, 'DAILY_PAGE_PARAMETERS_MISMATCH');
    }
    assert.equal(f.clicks(), 0);
  }
});

function neonResponsivePanel(mode) {
  const {f, j} = parameterFixture('Gemini-4-Neon', {locale:'zh-CN'});
  const {doc, opener, panel} = f;
  const root = doc.createElement('div');
  root.id = '__next'; doc.body.append(root); root.append(doc.querySelector('main'));
  const fields = panel.firstElementChild;
  panel.removeAttribute('data-pdl-popover-overlay');
  panel.className = 'Dialog_dialog_content__observed';
  panel.id = 'neon-parameters';
  for (const [key, value] of Object.entries({'data-pdl-dialog-content':'','data-size':'md',
    'data-presentation':'responsive','aria-labelledby':'neon-title'})) panel.setAttribute(key, value);
  panel.innerHTML = '<div><header data-pdl-dialog-header><h2 data-pdl-dialog-title id="neon-title">参数</h2></header>'
    + '<div data-pdl-dialog-body></div></div>'
    + '<button type="button" data-pdl-dialog-close-float class="Dialog_dialog_close_button__fixture">Close</button>';
  panel.querySelector('[data-pdl-dialog-body]').append(fields);
  opener.className = 'ChatMessageCustomUIButton_button__fixture';
  opener.setAttribute('data-button-custom-ui','true'); opener.setAttribute('aria-haspopup','dialog');
  opener.setAttribute('data-state','closed');
  opener.addEventListener('click', () => {
    opener.setAttribute('data-state','open');
    opener.setAttribute('aria-controls', mode === 'foreign' ? 'another-dialog' : panel.id);
    panel.removeAttribute('data-status'); panel.setAttribute('data-state','open');
    root.setAttribute('aria-hidden','true'); root.setAttribute('data-aria-hidden','true');
    if (mode === 'title') panel.querySelector('h2').textContent = 'Sign in';
    if (mode === 'challenge') doc.body.insertAdjacentHTML('beforeend','<iframe title="challenge"></iframe>');
    if (mode === 'inert') root.setAttribute('inert','');
    if (mode === 'duplicate') doc.body.insertAdjacentHTML('beforeend','<div role="dialog">Other</div>');
  });
  panel.querySelector('[data-pdl-dialog-close-float]').addEventListener('click', () => {
    panel.remove(); opener.setAttribute('aria-expanded','false'); opener.setAttribute('data-state','closed');
    if (mode !== 'lingering') {root.removeAttribute('aria-hidden'); root.removeAttribute('data-aria-hidden');}
  });
  return {f, j, root};
}

test('Neon responsive modal reads its frozen controls and waits for the actual app mask to clear', async () => {
  for (const mode of ['normal','lingering']) {
    const {f,j,root} = neonResponsivePanel(mode);
    assert.equal((await f.adapter.inspect(j)).ok, true);
    assert.equal((await f.adapter.prepare(j)).pending_reason, 'parameter_readback');
    let result = await f.adapter.prepare(j);
    if (mode === 'lingering') {
      assert.equal(result.pending_reason, 'panel_closing');
      assert.equal(f.input.value,'');
      root.removeAttribute('aria-hidden'); root.removeAttribute('data-aria-hidden');
      result = await f.adapter.prepare(j);
    }
    assert.deepEqual(result.parameters, j.parameters);
    assert.equal(result.prepared,true); assert.equal(f.clicks(),0);
  }
});

test('unowned responsive panels, challenges, a second modal and actual inert content still block preparation', async () => {
  for (const mode of ['foreign','title','challenge','duplicate','inert']) {
    const {f,j} = neonResponsivePanel(mode);
    assert.equal((await f.adapter.inspect(j)).ok, true);
    assert.equal((await f.adapter.prepare(j)).ok, false, mode);
    assert.equal(f.input.value,''); assert.equal(f.clicks(),0);
  }
});

test('all advertised options, including Claude max and display toggle, match observed native controls', async () => {
  for (const mid of Object.keys(observedControls)) {
    const model = catalog.find(entry => entry.id === mid);
    for (const [key,spec] of Object.entries(model.parameters)) for (const value of spec.options) {
      const {f,j} = parameterFixture(mid); j.parameters[key]=value;
      await prepare(f,j);
      assert.equal((await f.adapter.ready(j)).ok,false); // No question has been filled.
      assert.equal(f.clicks(),0);
      await clean(f,j);
    }
  }
});

test('grouped control ambiguity, unknown options, disabled or hidden fields stop before fill', async () => {
  for (const mode of ['label','duplicate','extra','options','disabled','hidden']) {
    const {f,j} = parameterFixture('Claude-Fable-5.1');
    const field=f.panel.querySelector('[class*="component__"]');
    if(mode==='label') field.querySelector('label').textContent='Reasoning Effort';
    if(mode==='duplicate') field.parentElement.append(field.cloneNode(true));
    if(mode==='extra') f.panel.querySelector('[data-pdl-collapsible-card-root]').insertAdjacentHTML('beforeend','<input hidden>');
    if(mode==='options') field.querySelector('select').lastElementChild.remove();
    if(mode==='disabled') field.querySelector('select').disabled=true;
    if(mode==='hidden') field.style.display='none';
    assert.equal((await f.adapter.inspect(j)).ok,true);
    assert.equal((await f.adapter.prepare(j)).code,'DAILY_PAGE_PARAMETERS_UNAVAILABLE',mode);
    assert.equal((await f.adapter.fill(j)).ok,false); assert.equal(f.clicks(),0);
  }
});

test('new checkbox readback and model/profile mismatch cannot silently degrade', async () => {
  const {f,j} = parameterFixture('Claude-Fable-5.1');
  await f.adapter.inspect(j); await f.adapter.prepare(j);
  f.panel.querySelectorAll('input')[1].checked=true;
  assert.equal((await f.adapter.prepare(j)).code,'DAILY_PAGE_PARAMETERS_MISMATCH');
  assert.equal((await f.adapter.fill(j)).ok,false); assert.equal(f.clicks(),0);
  for(const mode of ['id','extra','max','declared-option','bool-type']) {
    const {f:g,j:k}=parameterFixture('Grok-4.6');
    if(mode==='id') {k.model.id='Other';k.model.url=k.target_url='https://poe.com/Other';}
    if(mode==='extra') k.parameters.verbosity='low';
    if(mode==='max') k.parameters.reasoning_effort='max';
    if(mode==='declared-option') k.model.parameters.reasoning_effort.options.push('max');
    if(mode==='bool-type') k.parameters.web_search=0;
    assert.equal((await g.adapter.inspect(k)).code,'DAILY_PAGE_PARAMETERS_UNVERIFIED',mode);
    assert.equal(g.openClicks(),0);
  }
});

test('a toggle rerender replaces sibling controls and the new nodes receive the frozen values', async () => {
  const {f,j}=parameterFixture('Claude-Fable-5.1');
  f.panel.querySelector('input').addEventListener('click',()=>{
    const old=f.panel.querySelector('[class*="component__"]'); old.replaceWith(old.cloneNode(true));
  });
  await prepare(f,j);
  assert.equal(f.panel.querySelector('select').value,'low');
  assert.equal(f.panel.querySelectorAll('input')[1].checked,false);assert.equal(f.clicks(),0);
});

function omniFixture(options = {}) {
  const f=fixture(options), id=options.omni12?'Gemini-Omni-1.2-Flash':'Gemini-Omni-1.1-Flash';
  const model={id,url:'https://poe.com/'+id,profile:options.omni12?'omni-12-video-v1':'omni-video-v1',parameters:{
    task:{options:['Auto'],default:'Auto'},
    resolution:{options:['360p','720p','1080p','4K'],default:'360p'},
    aspect_ratio:{options:['16:9','9:16'],default:'16:9'}}};
  f.location.href=model.url;f.doc.querySelector('h2').textContent=id;
  const content=f.panel.querySelector('[class*="customUITopLevelContainer__"]');
  // Independently observed native values and button states, 2026-09-20.
  const field=(label,body)=>'<div class="ChatMessageCustomUIButton_component__observed">'
    + `<div><label class="Label_label__observed"><span>${label}</span></label></div>${body}</div>`;
  content.innerHTML='<div data-pdl-collapsible-card-root><button data-pdl-collapsible-card-header>Generation</button>'
    + field('Task','<select><option value="auto">Auto</option><option value="reference_to_video">Use references</option>'
      + '<option value="image_to_video">First and last frame (2 images)</option><option value="extend" selected>Extend scene</option></select>')
    + field('Resolution','<select><option value="360p">360p</option><option value="720p">720p</option>'
      + '<option value="1080p" selected>1080p</option><option value="4k">4K</option></select>')
    + field('Aspect ratio','<div role="group" data-pdl-toggle-group>'
      + '<button role="button" data-pdl-toggle-group-item data-value="16:9" aria-checked="true" data-state="on"><span></span>16:9</button>'
      + '<button role="button" data-pdl-toggle-group-item data-value="9:16" aria-checked="false" data-state="off"><span></span>9:16</button></div>')
    + '</div>';
  const wireRatio=()=>{
    const buttons=[...content.querySelectorAll('[data-pdl-toggle-group-item]')];
    for(const button of buttons) button.addEventListener('click',()=>{
      for(const item of buttons) {item.setAttribute('aria-checked',String(item===button));item.setAttribute('data-state',item===button?'on':'off');}
    });
  };
  wireRatio();
  const j=job({model,target_url:model.url,parameters:{task:'Auto',resolution:'360p',aspect_ratio:'16:9'}});
  return {f,j,wireRatio};
}

test('Omni 1.1 and 1.2 map all offered resolutions and ratios and read back before a latched submission',async()=>{
  for(const omni12 of [false,true]) for(const drawer of [false,true]) for(const resolution of ['360p','720p','1080p','4K']) for(const aspect_ratio of ['16:9','9:16']) {
    const {f,j}=omniFixture({drawer,omni12});j.parameters={task:'Auto',resolution,aspect_ratio};
    if(!drawer) initialPopover(f);
    assert.equal((await f.adapter.inspect(j)).ok,true);
    assert.equal((await f.adapter.prepare(j)).pending_reason,'parameter_readback');
    assert.equal((await f.adapter.fill(j)).code,'DAILY_PAGE_NOT_PREPARED');
    const result=await f.adapter.prepare(j);assert.equal(result.prepared,true,result.code);
    assert.deepEqual(result.parameters,j.parameters);
    assert.equal(f.panel.querySelectorAll('select')[0].value,'auto');
    assert.equal(f.panel.querySelectorAll('select')[1].value,resolution==='4K'?'4k':resolution);
    assert.equal(f.panel.querySelector('[aria-checked="true"]').getAttribute('data-value'),aspect_ratio);
    assert.equal((await f.adapter.fill(j)).ok,true);
    assert.equal((await f.adapter.submit(j)).code,'DAILY_PAGE_SUBMIT_ALREADY_ATTEMPTED');
    assert.equal((await f.adapter.ready(j)).ready,true);
    assert.equal((await f.adapter.submit(j)).clicked,true);
    assert.equal((await f.adapter.submit(j)).code,'DAILY_PAGE_SUBMIT_ALREADY_ATTEMPTED');
    assert.equal(f.input.value,'');assert.equal(f.clicks(),1);assert.equal(f.selections(),0);
    await clean(f,j);
  }
});

test('Omni rejects candidate bypass, changed model and unsupported task before touching UI',async()=>{
  for(const mode of ['candidate','model','task','alias','profile']) {
    const {f,j}=omniFixture();
    if(mode==='candidate'){j.model.profile='candidate';j.model.parameters={};j.parameters={};}
    if(mode==='model'){j.model.id='Another-Bot';j.model.url='https://poe.com/Another-Bot';j.target_url=j.model.url;}
    if(mode==='task')j.parameters.task='Use references';
    if(mode==='alias')j.parameters.resolution='4k';
    if(mode==='profile')j.model.parameters.task.options.push('Extend scene');
    assert.equal((await f.adapter.inspect(j)).code,'DAILY_PAGE_PARAMETERS_UNVERIFIED',mode);
    assert.equal(f.openClicks(),0);assert.equal(f.selections(),0);assert.equal(f.clicks(),0);
  }
});

test('Omni 1.1 and 1.2 references use one upload and read frozen controls after upload before submit',async()=>{
  for(const omni12 of [false,true]) for(const task of ['Auto','Use references']) for(const drawer of [false,true]) {
    const {f,j}=omniFixture({drawer,omni12,clearFileList:true});if(!drawer)initialPopover(f);
    const files=[new File(['opaque webp bytes'],'reference.webp',{type:'image/webp'})];
    j.files=job({files}).files;
    if(task==='Use references') {
      j.model.profile=omni12?'omni-12-video-v1':'omni-video-v2';j.model.parameters.task.options.push(task);j.parameters.task=task;
    }
    await fillReady(f,j,files);
    assert.equal((await f.adapter.submit(j)).code,'DAILY_PAGE_REFERENCE_PARAMETERS_UNVERIFIED');
    const readback=await f.adapter.verifyParameters(j);
    assert.equal(readback.verified,true,readback.code);assert.deepEqual(readback.parameters,j.parameters);
    assert.equal(f.panel.querySelector('select').value,task==='Auto'?'auto':'reference_to_video');
    assert.equal((await f.adapter.submit(j)).clicked,true);assert.equal(f.clicks(),1);assert.equal(f.selections(),1);
    await clean(f,j);
  }
});

test('Omni 1.2 v2 applies both formerly omitted modes and rereads after upload',async()=>{
  for(const [task,native] of [['First and last frame (2 images)','image_to_video'],['Extend scene','extend']]) {
    for(const count of task.startsWith('First')?[1,2]:[1]) {
      const {f,j}=omniFixture({omni12:true,clearFileList:true});
      j.model=structuredClone(catalog.find(x=>x.id==='Gemini-Omni-1.2-Flash'));
      j.parameters.task=task;const files=Array.from({length:count},(_,i)=>new File(['opaque'],'ref'+i+'.bin'));
      j.files=job({files}).files;await fillReady(f,j,files);
      const verified=await f.adapter.verifyParameters(j);assert.equal(verified.verified,true,verified.code);
      assert.equal(f.panel.querySelector('select').value,native);
      assert.equal((await f.adapter.submit(j)).clicked,true);assert.equal(f.clicks(),1);
    }
  }
});

test('Omni 1.2 v2 rejects missing references and excess frame inputs before opening controls',async()=>{
  for(const [task,count] of [['Extend scene',0],['First and last frame (2 images)',0],['First and last frame (2 images)',3]]) {
    const {f,j}=omniFixture({omni12:true});j.model=structuredClone(catalog.find(x=>x.id==='Gemini-Omni-1.2-Flash'));
    j.parameters.task=task;j.files=job({files:Array.from({length:count},(_,i)=>new File(['a'],'ref'+i))}).files;
    assert.equal((await f.adapter.inspect(j)).ok,false);assert.equal(f.openClicks(),0);assert.equal(f.clicks(),0);
  }
});

test('upload-triggered task or resolution changes stop before intent and keep the selected file for cleanup',async()=>{
  for(const index of [0,1]) {
    const {f,j}=omniFixture(),files=[new File(['opaque'],'ref.weird')];j.files=job({files}).files;
    await fillReady(f,j,files);
    f.panel.querySelectorAll('select')[index].value=index===0?'image_to_video':'4k';
    assert.equal((await f.adapter.verifyParameters(j)).code,'DAILY_PAGE_PARAMETERS_MISMATCH');
    assert.equal((await f.adapter.submit(j)).clicked,undefined);assert.equal(f.clicks(),0);
    await clean(f,j);assert.equal(f.strip.children.length,0);
  }
});

test('explicit reference mode without a file is rejected without touching the page',async()=>{
  const {f,j}=omniFixture();j.model.profile='omni-video-v2';j.model.parameters.task.options.push('Use references');
  j.parameters.task='Use references';
  assert.equal((await f.adapter.inspect(j)).code,'DAILY_VIDEO_REFERENCE_REQUIRED');
  assert.equal(f.openClicks(),0);assert.equal(f.clicks(),0);
});

test('Omni ambiguous, hidden, disabled, unrecognized or contradictory controls stop preparation',async()=>{
  for(const mode of ['duplicate','no-selection','double-selection','state','hidden','disabled','group-hidden','group-disabled',
    'label','option','extra-field','button-value','button-text']) {
    const {f,j}=omniFixture(),group=f.panel.querySelector('[data-pdl-toggle-group]'),buttons=[...group.querySelectorAll('button')];
    if(mode==='duplicate')group.parentElement.append(group.cloneNode(true));
    if(mode==='no-selection'){buttons[0].setAttribute('aria-checked','false');buttons[0].setAttribute('data-state','off');}
    if(mode==='double-selection'){buttons[1].setAttribute('aria-checked','true');buttons[1].setAttribute('data-state','on');}
    if(mode==='state')buttons[0].setAttribute('data-state','off');
    if(mode==='hidden')buttons[1].hidden=true;
    if(mode==='disabled')buttons[1].setAttribute('aria-disabled','true');
    if(mode==='group-hidden')group.style.display='none';
    if(mode==='group-disabled')group.setAttribute('aria-disabled','true');
    if(mode==='label')group.parentElement.querySelector('label').textContent='Unverified ratio';
    if(mode==='option')f.panel.querySelector('select').lastElementChild.remove();
    if(mode==='extra-field')group.insertAdjacentHTML('beforeend','<input hidden>');
    if(mode==='button-value')buttons[1].setAttribute('data-value','1:1');
    if(mode==='button-text')buttons[1].textContent='square';
    assert.equal((await f.adapter.inspect(j)).ok,true);
    assert.equal((await f.adapter.prepare(j)).code,'DAILY_PAGE_PARAMETERS_UNAVAILABLE',mode);
    assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
  }
});

test('Omni independent readback rejects a reverted resolution, task or aspect ratio',async()=>{
  for(const field of ['task','resolution','aspect_ratio']) {
    const {f,j}=omniFixture();j.parameters.aspect_ratio='9:16';
    assert.equal((await f.adapter.inspect(j)).ok,true);
    assert.equal((await f.adapter.prepare(j)).pending_reason,'parameter_readback');
    if(field==='task')f.panel.querySelector('select').value='extend';
    if(field==='resolution')f.panel.querySelectorAll('select')[1].value='1080p';
    if(field==='aspect_ratio')f.panel.querySelector('[data-value="16:9"]').click();
    assert.equal((await f.adapter.prepare(j)).code,'DAILY_PAGE_PARAMETERS_MISMATCH',field);
    assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
  }
});

test('Omni refinds controls replaced after a native Task change and never changes a frozen job',async()=>{
  const {f,j,wireRatio}=omniFixture();j.parameters.aspect_ratio='9:16';j.parameters.resolution='4K';
  f.panel.querySelector('select').addEventListener('change',()=>{
    const fields=[...f.panel.querySelectorAll('[class*="component__"]')];
    fields[1].replaceWith(fields[1].cloneNode(true));fields[2].replaceWith(fields[2].cloneNode(true));wireRatio();
  });
  await prepare(f,j);
  assert.equal(f.panel.querySelectorAll('select')[1].value,'4k');
  assert.equal(f.panel.querySelector('[aria-checked="true"]').getAttribute('data-value'),'9:16');
  const changed=structuredClone(j);changed.parameters.resolution='360p';
  assert.equal((await f.adapter.prepare(changed)).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal(f.clicks(),0);
});

test('bundled daily content preserves Omni preparation and same-task video action ownership',async()=>{
  const {f,j}=omniFixture();j.parameters.resolution='4K';j.parameters.aspect_ratio='9:16';
  const context={document:f.doc,window:f.win,location:f.location,structuredClone,File,Blob,TextEncoder,TextDecoder};
  runInNewContext(readFileSync(bundleFile,'utf8'),context);
  const api=context.__feishuPoeDailyPageV1, args={task_id:j.task_id};
  assert.equal((await api.call('init',{job:j})).ok,true);
  assert.equal((await api.call('prepare',args)).pending_reason,'parameter_readback');
  assert.equal((await api.call('prepare',args)).prepared,true);
  assert.equal((await api.call('video_open',args)).code,'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
  assert.equal((await api.call('video_read',args)).code,'DAILY_VIDEO_DOWNLOAD_NOT_READY');
  assert.equal((await api.call('video_abort',{task_id:'another-task'})).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal((await api.call('video_abort',args)).ok,true);
  assert.equal((await api.call('fill',args)).ok,true);
  assert.equal((await api.call('submit',args)).code,'DAILY_PAGE_SUBMIT_ALREADY_ATTEMPTED');
  assert.equal((await api.call('set_files',args)).code,'DAILY_RECEIVER_NOT_READY');
  assert.equal((await api.call('cleanup',args)).cleaned,true);
  assert.equal(f.input.value,'');assert.equal(f.clicks(),0);assert.equal(f.selections(),0);
});

async function videoPageFixture({loading=false,reference=false}={}) {
  const {f,j}=omniFixture(),files=reference?[new File(['opaque'],'ref.webp',{type:'image/webp'})]:[];
  j.files=job({files}).files;
  await fillReady(f,j,files);
  if(reference)assert.equal((await f.adapter.verifyParameters(j)).verified,true);
  await f.adapter.submit(j);f.location.href=CHAT;
  const user=f.message('message-101','user',j.question);
  if(reference)user.insertAdjacentHTML('beforeend','<div class="Attachments_attachments__fixture">'
    +'<img class="Attachments_attachment__fixture FileInfo_interactiveImage__fixture" alt="ref.webp"></div>');
  const answer=f.message('message-102','assistant','');
  const wrap=f.doc.createElement('div');wrap.className='Attachments_videoAttachment__observed';
  const source='https://pfst.cf2.poecdn.net/base/video/synthetic-result';
  wrap.innerHTML='<div data-media-player role="region" aria-label="Video Player" aria-busy="false" data-can-play>'
    +`<video><source type="video/mp4" src="${source}"></video></div>`
    +'<button class="VideoPlayer_downloadVideoButton__observed" data-downloading="false"></button>';
  answer.querySelector('[class*="Message_leftSideMessageBubble__"]').append(wrap);
  const player=wrap.querySelector('[data-media-player]'),video=wrap.querySelector('video');
  const props={currentSrc:source,readyState:loading?0:4,error:null,videoWidth:640,videoHeight:360,duration:3.008};
  for(const key of Object.keys(props))Object.defineProperty(video,key,{get:()=>props[key]});
  let revealed=0,fetches=0,cancelled=0;
  player.scrollIntoView=()=>{revealed++;};
  Object.assign(f.win,{AbortController,setTimeout,clearTimeout,btoa,
    fetch:async()=>{fetches++;return {status:200,type:'cors',redirected:false,url:source,
      headers:{get:key=>key==='content-type'?'video/mp4':null},body:{getReader:()=>({
        read:async()=>({done:true,value:new Uint8Array([4,5,6])}),
        cancel:()=>{cancelled++;},releaseLock(){}})}};}});
  return {f,j,answer,player,props,revealed:()=>revealed,fetches:()=>fetches,cancelled:()=>cancelled};
}

function trustedInput(f,target,type,fields={}) {
  const event=new f.win.Event(type,{bubbles:true});
  for(const [key,value] of Object.entries({isTrusted:true,button:0,...fields}))
    Object.defineProperty(event,key,{value});
  target.dispatchEvent(event);
}
function emptyVideoComposer(f) {
  f.input.value='';f.input.parentElement.removeAttribute('data-replicated-value');
  f.doc.querySelector('.ChatMessageInputAttachments_container__fixture').innerHTML='';
  selected.set(f.fileInput,[]);f.send.disabled=true;
}

test('only completed bound video playback and seek controls are exempt from intervention',async()=>{
  for(const mode of ['play','center','seek','video','volume','keyboard']) {
    const v=await videoPageFixture(),{f,j}=v;
    await f.adapter.observe(j);await f.adapter.videoOpen(j);
    v.player.insertAdjacentHTML('beforeend','<button class="vds-button" role="button" aria-label="Play"><svg></svg></button>'
      +'<div class="vds-slider" role="slider" aria-label="Seek"><span></span></div>'
      +'<div class="vds-slider" role="slider" aria-label="Volume"></div>');
    v.player.parentElement.insertAdjacentHTML('beforeend','<button class="VideoPlayer_centerPlayButton__observed"><svg></svg></button>');
    const target=mode==='center'?v.player.parentElement.querySelector('.VideoPlayer_centerPlayButton__observed svg')
      :mode==='video'?v.player.querySelector('video'):mode==='play'?v.player.querySelector('svg')
      :v.player.querySelector('[aria-label="'+(mode==='volume'?'Volume':'Seek')+'"]');
    trustedInput(f,target,mode==='keyboard'?'keydown':'pointerdown',{key:'ArrowRight'});
    if(mode==='seek')trustedInput(f,target,'input');
    assert.equal((await f.adapter.videoRead(j,0)).data,'BAUG',mode);
    assert.equal((await f.adapter.videoRead(j,3)).done,true,mode);
    assert.equal(v.fetches(),1);assert.equal(f.clicks(),1);
  }
});

test('pre-completion, editing, unknown controls and changed sources still stop video reads',async()=>{
  for(const mode of ['before','composer','retry','foreign-player','source','keyboard-shortcut','input']) {
    const v=await videoPageFixture(),{f,j}=v;
    v.player.insertAdjacentHTML('beforeend','<button class="vds-button" role="button" aria-label="Play"></button>');
    let target=v.player.querySelector('button');
    if(mode!=='before')await f.adapter.observe(j);
    if(mode==='composer')target=f.input;
    if(mode==='retry')target.setAttribute('aria-label','Retry');
    if(mode==='foreign-player'){target=target.cloneNode();f.doc.body.append(target);}
    if(mode==='source')v.props.currentSrc='https://pfst.cf2.poecdn.net/base/video/changed';
    trustedInput(f,target,mode==='keyboard-shortcut'?'keydown':mode==='input'?'input':'pointerdown',
      {ctrlKey:mode==='keyboard-shortcut',key:'Enter'});
    assert.equal((await f.adapter.videoOpen(j)).code,'DAILY_PAGE_USER_INTERVENTION',mode);
    assert.equal(v.fetches(),0);
  }
});

test('generic result wait refreshes an expired HEAD proof using the same actual media',async t=>{
  let now=100000;t.mock.method(Date,'now',()=>now);
  const v=await videoPageFixture({reference:true}),{f,j}=v;emptyVideoComposer(f);
  const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
  const binding={url:CHAT,question_id:'message-101',answer_id:'message-102'};
  const first=await reader.recheckVideo(j,binding,now+10000,true);
  assert.equal(first.available,true);assert.equal(v.fetches(),1);
  now+=500;await reader.recheckVideo(j,binding,now+10000,true);assert.equal(v.fetches(),1);
  now+=40000;f.win.navigator={onLine:false};
  assert.equal((await reader.recheckVideo(j,binding,now+10000,true)).code,'DAILY_RESULT_NETWORK_UNAVAILABLE');
  f.win.navigator.onLine=true;
  const next=await reader.recheckVideo(j,binding,now+10000,true);
  assert.equal(next.checked_at_ms,now);assert.equal(v.fetches(),2);
  assert.equal(next.url,first.url);assert.equal(f.clicks(),1);
});

test('a completed reader video with unsupported HEAD falls back to its original bytes once',async()=>{
  const v=await videoPageFixture(),{f,j}=v;emptyVideoComposer(f);
  const fetch=f.win.fetch,methods=[];f.win.fetch=async(...args)=>{
    methods.push(args[1].method);const reply=await fetch(...args);
    return args[1].method==='HEAD'?{...reply,status:405}:reply;
  };
  const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
  const binding={url:CHAT,question_id:'message-101',answer_id:'message-102'};
  const result=await reader.recheckVideo(j,binding,Date.now()+10000,true);
  assert.equal(result.complete,true);assert.equal(result.available,false);
  await reader.recheckVideo(j,binding,Date.now()+10000,true);assert.equal(v.fetches(),1);
  assert.equal((await reader.resultVideo(j,'open')).ok,true);
  assert.equal((await reader.resultVideo(j,'open')).code,'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
  assert.equal((await reader.resultVideo(j,'read',0)).data,'BAUG');
  assert.equal((await reader.resultVideo(j,'read',3)).done,true);
  assert.equal((await reader.recheckClose(j,binding)).close_safe,true);
  assert.deepEqual(methods,['HEAD','GET']);assert.equal(f.clicks(),1);
});

test('generic reader waits for main hydration and the exact answer across active and historical text models',async()=>{
  const models=catalog.filter(m=>!m.profile.startsWith('omni')&&!m.profile.startsWith('sunburst')&&!m.profile.startsWith('seedance'));
  assert.equal(models.length,14);
  for(const model of models){
    const f=fixture(),j=job({model,target_url:model.url,
      parameters:Object.fromEntries(Object.entries(model.parameters).map(([key,value])=>[key,value.default]))});
    f.doc.querySelector('h2').textContent=model.label??model.id;f.location.href=CHAT;
    f.message('message-101','user',j.question);
    const a=f.message('message-102','assistant','still generating',{complete:false});
    const main=f.doc.querySelector('main');main.remove();
    const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
    let binding={url:CHAT,question_id:'message-101',answer_id:null};
    assert.equal((await reader.recheckVideo(j,binding,Date.now()+10000,true)).code,'DAILY_PAGE_LOADING',model.id);
    f.doc.body.prepend(main);
    const candidate=await reader.recheckVideo(j,binding,Date.now()+10000,true);
    assert.equal(candidate.complete,false,JSON.stringify(candidate));binding=candidate.binding;
    a.setAttribute('data-complete','true');a.querySelector('[class*="selectableText"]').textContent='the original answer';
    const done=await reader.recheckVideo(j,binding,Date.now()+10000,true);
    assert.equal(done.answer,'the original answer',model.id);assert.equal(done.complete,true);
    assert.equal(f.clicks(),0);assert.equal(f.selections(),0);
  }
});

test('an explicit upstream retry control terminates observation without clicking it',async()=>{
  const f=fixture(),j=job();await fillReady(f,j);await f.adapter.submit(j);f.location.href=CHAT;
  f.message('message-101','user',j.question);const a=f.message('message-102','assistant','',{complete:false});
  a.insertAdjacentHTML('beforeend','<button aria-label="Retry"></button>');
  let retries=0;a.lastElementChild.onclick=()=>{retries++;};
  assert.equal((await f.adapter.observe(j)).code,'DAILY_PAGE_UPSTREAM_FAILED');
  emptyVideoComposer(f);const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
  assert.equal((await reader.recheckVideo(j,{url:CHAT,question_id:'message-101',answer_id:'message-102'},Date.now()+10000,true)).code,
    'DAILY_PAGE_UPSTREAM_FAILED');
  assert.equal(retries,0);assert.equal(f.clicks(),1);
});

test('new result document checks original video and references with one HEAD and no generation actions',async()=>{
  const v=await videoPageFixture({reference:true}),{f,j}=v;emptyVideoComposer(f);
  const context={document:f.doc,window:f.win,location:f.location,structuredClone,File,Blob,TextEncoder,TextDecoder};
  runInNewContext(readFileSync(bundleFile,'utf8'),context);const api=context.__feishuPoeDailyPageV3;
  const binding={url:CHAT,question_id:'message-101',answer_id:'message-102'},deadline_ms=Date.now()+60000;
  const result=await api.call('video_recheck',{job:j,binding,deadline_ms});
  assert.equal(result.complete,true,result.code);assert.equal(result.read_only,true);assert.equal(result.available,true);
  for(const action of ['init','submit','prepare','fill','receiver','frame','set_files','video_open','cleanup','recovery_init'])
    assert.equal((await api.call(action,{task_id:j.task_id,job:j})).code,'DAILY_VIDEO_RECHECK_READ_ONLY',action);
  assert.equal((await api.call('video_recheck',{job:j,binding,deadline_ms})).code,'DAILY_VIDEO_LINK_ALREADY_ATTEMPTED');
  assert.equal((await api.call('video_recheck_close',{task_id:j.task_id,binding})).close_safe,true);
  assert.equal(f.clicks(),1);assert.equal(v.fetches(),1);
});

test('generating video exports only a candidate pair and independent pending check does not HEAD',async()=>{
  const v=await videoPageFixture({reference:true}),{f,j}=v;emptyVideoComposer(f);
  v.answer.setAttribute('data-complete','false');
  f.doc.querySelector('main').insertAdjacentHTML('beforeend','<button aria-label="Stop message"></button>');
  const original=await f.adapter.observe(j);
  assert.equal(original.complete,false);assert.equal(original.pending_reason,'video_generating');
  assert.equal(original.pending_answer_id,'message-102');assert.equal(original.answer_id,undefined);
  const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
  const binding={url:CHAT,question_id:'message-101',answer_id:'message-102'};
  assert.equal((await reader.recheckVideo(j,binding,Date.now()+60000)).complete,false);
  assert.equal((await reader.recheckClose(j,binding)).close_safe,true);
  assert.equal((await f.adapter.verifyVideoClose(j,binding)).page_cleanup_verified,false);
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
});

test('result recheck refuses changed question, answer, URL, model, references, draft and user intervention',async()=>{
  for(const mode of ['question','answer','url','model','reference','draft','intervention','expired']) {
    const v=await videoPageFixture({reference:true}),{f,j}=v;emptyVideoComposer(f);
    const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
    const binding={url:CHAT,question_id:'message-101',answer_id:'message-102'};
    const deadline=Date.now()+(mode==='expired'?-1:60000);
    if(mode==='question')binding.question_id='message-999';
    if(mode==='answer')binding.answer_id='message-999';
    if(mode==='url')binding.url='https://poe.com/chat/foreign1234';
    if(mode==='model')f.doc.querySelector('h2').textContent='another model';
    if(mode==='reference')f.doc.querySelector('img[alt="ref.webp"]').setAttribute('alt','other.webp');
    if(mode==='draft')f.input.value='keep this draft';
    if(mode==='intervention') {
      v.answer.setAttribute('data-complete','false');
      assert.equal((await reader.recheckVideo(j,binding,deadline)).complete,false);
      trustedInput(f,f.input,'input');v.answer.setAttribute('data-complete','true');
    }
    assert.equal((await reader.recheckVideo(j,binding,deadline)).ok,false,mode);
    assert.equal(v.fetches(),0,mode);assert.equal(f.clicks(),1,mode);
  }
});

test('explicit recovery binds original Q/A and references, never edits or submits',async()=>{
  const v=await videoPageFixture({reference:true}),{f,j}=v;
  emptyVideoComposer(f);
  const recovery=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
  const binding={url:CHAT,question_id:'message-101',answer_id:'message-102'};
  assert.equal((await recovery.recoverVideo(j,binding)).read_only,true);
  assert.equal((await recovery.videoOpen(j)).ok,true);
  assert.equal((await recovery.videoRead(j,0)).data,'BAUG');
  assert.equal((await recovery.videoRead(j,3)).done,true);
  assert.equal((await recovery.recoveryCleanup(j)).cleaned,true);
  assert.equal(f.clicks(),1);assert.equal(v.fetches(),1);assert.equal(f.input.value,'');
});

test('recovery refuses foreign drafts, identities, references and post-binding user edits',async()=>{
  for(const mode of ['draft','question','answer','url','image','later-draft']) {
    const v=await videoPageFixture({reference:true}),{f,j}=v;emptyVideoComposer(f);
    const recovery=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
    const binding={url:CHAT,question_id:'message-101',answer_id:'message-102'};
    if(mode==='draft')f.input.value='keep my new draft';
    if(mode==='question')binding.question_id='message-999';
    if(mode==='answer')binding.answer_id='message-999';
    if(mode==='url')binding.url='https://poe.com/chat/foreign1234';
    if(mode==='image')f.doc.querySelector('img[alt="ref.webp"]').setAttribute('alt','other.webp');
    const result=await recovery.recoverVideo(j,binding);
    if(mode==='later-draft') {
      assert.equal(result.ok,true);f.input.value='keep my new draft';
      trustedInput(f,f.input,'input');
      assert.equal((await recovery.videoOpen(j)).code,'DAILY_PAGE_USER_INTERVENTION');
      assert.equal((await recovery.recoveryCleanup(j)).ok,false);
    } else assert.equal(result.ok,false,mode);
    if(['draft','later-draft'].includes(mode))assert.equal(f.input.value,'keep my new draft');
    assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
  }
});

test('recovery bundle preserves immutable prior owners and denies every generation action',async()=>{
  const v=await videoPageFixture(),{f,j}=v;emptyVideoComposer(f);
  const old=Object.freeze({ownership:()=>({task_id:j.task_id})});
  const context={document:f.doc,window:f.win,location:f.location,structuredClone,File,Blob,TextEncoder,TextDecoder};
  Object.defineProperty(context,'__feishuPoeDailyPageV1',{value:old,configurable:false});
  Object.defineProperty(context,'__feishuPoeDailyPageV2',{value:old,configurable:false});
  runInNewContext(readFileSync(bundleFile,'utf8'),context);
  const api=context.__feishuPoeDailyPageV3;
  assert.equal(context.__feishuPoeDailyPageV1,old);
  assert.equal(context.__feishuPoeDailyPageV2,old);
  assert.equal((await api.call('recovery_init',{job:j,binding:{url:CHAT,question_id:'message-101',answer_id:'message-102'}})).read_only,true);
  for(const action of ['prepare','fill','ready','submit','observe','receiver','frame','set_files','verify_parameters'])
    assert.equal((await api.call(action,{task_id:j.task_id})).code,'DAILY_VIDEO_RECOVERY_READ_ONLY',action);
  assert.equal((await api.call('cleanup',{task_id:j.task_id})).cleaned,true);
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
});

test('completed video HEAD pins original references and cannot subsequently download or generate',async()=>{
  const v=await videoPageFixture({reference:true}),{f,j}=v;emptyVideoComposer(f);
  j.target_url=CHAT;j.last_question_id='message-101';j.last_answer_id='message-102';
  const context={document:f.doc,window:f.win,location:f.location,structuredClone,File,Blob,TextEncoder,TextDecoder};
  runInNewContext(readFileSync(bundleFile,'utf8'),context);const api=context.__feishuPoeDailyPageV3;
  assert.equal((await api.call('link_review_init',{job:j,binding:{url:CHAT,question_id:'message-101',answer_id:'message-102'}})).read_only,true);
  const result=await api.call('video_link',{task_id:j.task_id});assert.equal(result.available,true);
  assert.equal(v.fetches(),1);
  for(const action of ['video_open','video_read','video_abort','submit','prepare','fill','receiver'])
    assert.equal((await api.call(action,{task_id:j.task_id})).code,'DAILY_VIDEO_RECOVERY_READ_ONLY',action);
  assert.equal((await api.call('video_link',{task_id:j.task_id})).code,'DAILY_VIDEO_LINK_ALREADY_ATTEMPTED');
  assert.equal((await api.call('cleanup',{task_id:j.task_id})).cleaned,true);
  assert.equal(f.clicks(),1);assert.equal(f.input.value,'');
});

test('Host link metadata survives the observed scripting null-key omission without weakening V3',async()=>{
  const python=process.env.PYTHON??fileURLToPath(new URL(process.platform==='win32'? '../.venv/Scripts/python.exe':'../.venv/bin/python',import.meta.url));
  const serialized=execFileSync(python,['-c',`import json
from bridge.daily_video_links import link_job
from bridge.attachment_transfer import canonical
snap={'model':{},'question':'synthetic','parameters':{},'files':[{'local_ref':'f'*32,'name':'ref.webp','mime':'image/webp','size':6}]}
saved={'binding':{'job':{'id':'a'*32,'snapshot':json.dumps(snap),'question_id':'message-101','answer_id':'message-102'},'topic':{'id':'b'*32,'poe_url':'https://poe.com/chat/synthetic1234'}}}
print(canonical(link_job(saved)).decode())`],{cwd:fileURLToPath(new URL('..',import.meta.url)),encoding:'utf8'});
  const wire=JSON.parse(serialized);
  for(const missing of [true,false]) {
    const v=await videoPageFixture({reference:true}),{f,j}=v;emptyVideoComposer(f);
    j.files=structuredClone(wire.files);j.target_url=CHAT;j.last_question_id='message-101';j.last_answer_id='message-102';
    if(missing)delete j.files[0].declared_size; // Actual Chrome-generated call shape observed on 2026-09-21.
    const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
    const result=await reader.recoverVideo(j,{url:CHAT,question_id:'message-101',answer_id:'message-102'},true);
    assert.equal(result.ok,!missing);
    if(missing)assert.equal(result.code,'DAILY_PAGE_FILES_INVALID');
    else {
      assert.equal(j.files[0].declared_size,j.files[0].actual_size);
      assert.equal((await reader.recoveryCleanup(j,true)).cleaned,true);
    }
    assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
  }
});

test('reference video download remains bound to the posted input image',async()=>{
  const v=await videoPageFixture({reference:true}),{f,j}=v;
  assert.equal((await f.adapter.observe(j)).complete,true);
  f.doc.querySelector('img[alt="ref.webp"]').setAttribute('alt','foreign.webp');
  assert.equal((await f.adapter.videoOpen(j)).code,'DAILY_PAGE_POSTED_FILES_MISMATCH');
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
});

test('Omni loading reveals only its bound player once and returns video identity without a URL',async()=>{
  const v=await videoPageFixture({loading:true}),{f,j}=v;
  assert.equal((await f.adapter.observe(j)).pending_reason,'video_loading');
  assert.equal((await f.adapter.observe(j)).complete,false);assert.equal(v.revealed(),1);
  v.props.readyState=4;
  const result=await f.adapter.observe(j);
  assert.equal(result.complete,true);assert.equal(result.result_type,'video');
  assert.equal(result.question_id,'message-101');assert.equal(result.answer_id,'message-102');
  assert.deepEqual(result.video,{mime:'video/mp4',width:640,height:360,duration:3.008});
  assert.equal(JSON.stringify(result).includes('poecdn'),false);assert.equal(v.fetches(),0);
  assert.equal((await f.adapter.videoOpen(j)).ok,true);
  assert.equal((await f.adapter.cleanup(j)).code,'DAILY_VIDEO_DOWNLOAD_ACTIVE');
  assert.equal((await f.adapter.videoRead(j,0)).data,'BAUG');
  assert.equal((await f.adapter.videoRead(j,3)).done,true);
  assert.equal((await f.adapter.videoOpen(j)).code,'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
  await clean(f,j);assert.equal(v.fetches(),1);assert.equal(f.clicks(),1);
});

async function unmountedVideoFixture() {
  const v=await videoPageFixture(),attachment=v.player.parentElement;
  const children=[...attachment.childNodes];attachment.replaceChildren();
  let reveals=0;attachment.scrollIntoView=()=>{reveals++;};
  return {...v,attachment,children,shellReveals:()=>reveals};
}

test('unresolved Omni shell is revealed once but needs the full bound ready layout before completion',async()=>{
  const v=await unmountedVideoFixture(),{f,j}=v;
  for(let n=0;n<3;n++) {
    const pending=await f.adapter.observe(j);
    assert.equal(pending.ok,true);assert.equal(pending.complete,false);
    assert.equal(pending.pending_reason,'video_loading');
    assert.equal(pending.answer_id,undefined);assert.equal(pending.video,undefined);
  }
  assert.equal(v.shellReveals(),1);assert.equal(v.fetches(),0);
  assert.equal((await f.adapter.videoOpen(j)).ok,false);
  v.attachment.append(...v.children);
  const done=await f.adapter.observe(j);
  assert.equal(done.complete,true);assert.equal(done.answer_id,'message-102');
  assert.equal(done.question_id,'message-101');assert.equal(done.result_type,'video');
  assert.equal(v.shellReveals(),1);assert.equal(v.revealed(),0);
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
});

test('an unchanged lazy Omni shell keeps waiting without a poll-count generation deadline',async()=>{
  const v=await unmountedVideoFixture(),{f,j}=v;
  for(let n=0;n<100;n++)assert.equal((await f.adapter.observe(j)).complete,false);
  v.attachment.append(...v.children);assert.equal((await f.adapter.observe(j)).complete,true);
  assert.equal((await f.adapter.submit(j)).code,'DAILY_PAGE_SUBMIT_ALREADY_ATTEMPTED');
  assert.equal(v.shellReveals(),1);assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
});

test('shell waiting pins the observed question and answer and cannot accept a foreign source',async()=>{
  for(const mode of ['question-id','answer-id','question','url','source']) {
    const v=await unmountedVideoFixture(),{f,j}=v;
    assert.equal((await f.adapter.observe(j)).ok,true);
    v.attachment.append(...v.children);
    if(mode==='question-id')f.doc.querySelector('#message-101').id='message-201';
    if(mode==='answer-id')v.answer.id='message-202';
    if(mode==='question')f.doc.querySelector('[class*="Message_selectableText__"]').textContent='other question';
    if(mode==='url')f.location.href='https://poe.com/chat/otherchat1234';
    if(mode==='source')v.player.querySelector('source').setAttribute('src','https://example.invalid/video');
    assert.equal((await f.adapter.observe(j)).ok,false,mode);
    assert.equal(v.shellReveals(),1);assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
  }
});

test('unknown media and multiple or hidden shells do not gain a reveal or a loading exception',async()=>{
  for(const mode of ['audio','source','iframe','object','embed','duplicate','hidden','wrong-model']) {
    const v=await unmountedVideoFixture(),{f,j}=v;
    if(['audio','source','iframe','object','embed'].includes(mode))v.attachment.append(f.doc.createElement(mode));
    if(mode==='duplicate')v.attachment.after(v.attachment.cloneNode(true));
    if(mode==='hidden')v.attachment.hidden=true;
    if(mode==='wrong-model')v.answer.querySelector('[class*="BotHeader_name__"]').textContent='Other-Bot';
    assert.equal((await f.adapter.observe(j)).ok,false,mode);
    assert.equal(v.shellReveals(),0);assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
  }
});

test('a recognized video cannot return to shell waiting and reset the bounded attempt',async()=>{
  for(const initiallyUnmounted of [true,false]) {
    const v=await unmountedVideoFixture(),{f,j}=v;
    if(initiallyUnmounted)await f.adapter.observe(j);
    v.attachment.append(...v.children);
    assert.equal((await f.adapter.observe(j)).complete,true);
    v.attachment.replaceChildren();
    assert.equal((await f.adapter.observe(j)).code,'DAILY_VIDEO_LAYOUT_PLAYER_A1_P0_V0_C0_S1_R0');
    assert.equal(v.shellReveals(),Number(initiallyUnmounted));assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
  }
});

test('native video mounting waits through placeholder to ready with one send, one reveal and no early fetch',async()=>{
  for(const existing of [false,true]) {
    const v=await videoPageFixture({loading:true}),{f,j}=v;
    const attachment=v.player.parentElement,video=v.player.querySelector('video'),source=video.querySelector('source');
    const container=f.doc.createElement('div');container.className='VideoPlayer_videoContainer__observed';
    attachment.prepend(container);container.append(v.player);
    v.player.className='VideoPlayer_mediaPlayerWithPlaceHolder__observed Attachments_attachment___observed';
    v.player.style.opacity='0';v.player.setAttribute('aria-busy','true');
    v.player.setAttribute('data-load','visible');v.player.removeAttribute('data-can-play');
    video.remove();source.remove();
    v.player.innerHTML='<div class="VideoPlayer_video__observed Attachments_attachment___observed" data-media-provider></div>';
    const provider=v.player.querySelector('[data-media-provider]');
    container.insertAdjacentHTML('beforeend','<canvas class="VideoPlayer_placeHolder__observed"></canvas>');
    const reader=existing?createDailyPageAdapter({document:f.doc,window:f.win,location:f.location}):f.adapter;
    const binding={url:CHAT,question_id:'message-101',answer_id:'message-102',question:j.question};
    const step=()=>existing?reader.inspectExistingVideo(binding,Date.now()+60000):reader.observe(j);
    for(let n=0;n<2;n++) {
      const pending=await step();assert.equal(pending.ok,true,pending.code);
      assert.equal(existing?pending.loading_stage:pending.pending_reason,existing?'player_mounting':'video_loading');
      assert.equal(v.revealed(),1);assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
    }
    provider.append(video);
    assert.equal((await step()).ok,true);assert.equal(v.fetches(),0);assert.equal(v.revealed(),1);
    video.append(source);v.props.readyState=4;
    v.player.setAttribute('aria-busy','false');v.player.setAttribute('data-can-play','');
    assert.equal((await step()).ok,true);assert.equal(v.fetches(),0);
    v.player.style.opacity='1';v.player.className='VideoPlayer_mediaPlayer__observed';
    const result=await step();assert.equal(result.ok,true,result.code);assert.equal(result.complete,true);
    if(!existing) {
      assert.equal((await reader.videoOpen(j)).ok,true);
      assert.equal((await reader.videoRead(j,0)).data,'BAUG');
      assert.equal((await reader.videoRead(j,3)).done,true);
    }
    assert.equal(v.fetches(),1);assert.equal(v.revealed(),1);assert.equal(f.clicks(),1);
  }
});

test('observed transparent Omni placeholder reaches one reveal then requires a visible complete player',async()=>{
  const v=await videoPageFixture({loading:true}),{f,j}=v,source=v.player.querySelector('source');
  v.player.className='VideoPlayer_mediaPlayerWithPlaceHolder__observed';
  v.player.style.opacity='0';v.player.setAttribute('aria-busy','true');
  v.player.removeAttribute('data-can-play');source.remove();
  assert.equal((await f.adapter.observe(j)).pending_reason,'video_loading');
  assert.equal((await f.adapter.observe(j)).complete,false);assert.equal(v.revealed(),1);
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
  v.player.setAttribute('aria-busy','false');
  v.player.setAttribute('data-can-play','');v.player.querySelector('video').append(source);v.props.readyState=4;
  assert.equal((await f.adapter.observe(j)).pending_reason,'video_loading');assert.equal(v.revealed(),1);
  v.player.style.opacity='1';v.player.className='VideoPlayer_mediaPlayer__observed';
  assert.equal((await f.adapter.observe(j)).complete,true);assert.equal(v.revealed(),1);
  v.player.style.opacity='0';
  assert.equal((await f.adapter.videoOpen(j)).code,'DAILY_VIDEO_LAYOUT_PLACEHOLDER_T0_L0_C1_V1');
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
});

test('completed Omni file preview can mount its lazy player before any result is downloaded',async()=>{
  const v=await videoPageFixture({loading:true}),{f,j}=v,wrap=v.player.parentElement,bubble=wrap.parentElement;
  wrap.remove();
  bubble.insertAdjacentHTML('beforeend','<div class="Attachments_attachments__observed">'
    +'<a class="FileInfo_fileInfo__observed Attachments_attachment___observed" href="https://pfst.cf2.poecdn.net/base/video/synthetic-result?pmaid=123">2.mp4</a></div>');
  assert.equal((await f.adapter.observe(j)).pending_reason,'video_loading');
  assert.equal((await f.adapter.observe(j)).complete,false);assert.equal(v.revealed(),0);
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
  bubble.querySelector('[class*="Attachments_attachments__"]').remove();bubble.append(wrap);
  const source=v.player.querySelector('source');source.remove();
  v.player.className='VideoPlayer_mediaPlayerWithPlaceHolder__observed';v.player.style.opacity='0';
  v.player.setAttribute('aria-busy','true');v.player.removeAttribute('data-can-play');
  assert.equal((await f.adapter.observe(j)).pending_reason,'video_loading');assert.equal(v.revealed(),1);
  v.player.querySelector('video').append(source);v.props.readyState=4;
  v.player.setAttribute('aria-busy','false');v.player.setAttribute('data-can-play','');
  assert.equal((await f.adapter.observe(j)).pending_reason,'video_loading');
  v.player.className='VideoPlayer_mediaPlayer__observed';v.player.style.opacity='1';
  assert.equal((await f.adapter.observe(j)).complete,true);assert.equal(v.revealed(),1);
  assert.equal(v.fetches(),0);assert.equal(f.clicks(),1);
});

test('existing-result inspection uses production stream without adopting a job or mutating the page',async()=>{
  const v=await videoPageFixture(),{f,j}=v;
  const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
  const binding={url:CHAT,question_id:'message-101',answer_id:'message-102',question:j.question};
  const before=f.doc.toString(),clicks=f.clicks();
  const result=await reader.inspectExistingVideo(binding,Date.now()+60000);
  assert.equal(result.ok,true,result.code);assert.equal(result.bytes,3);assert.equal(result.byob,true);
  assert.equal(result.complete,true);assert.equal(JSON.stringify(result).includes('poecdn'),false);
  assert.equal(f.doc.toString(),before);assert.equal(f.clicks(),clicks);assert.equal(v.fetches(),1);
  assert.equal((await reader.videoOpen(j)).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal((await reader.submit(j)).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal((await reader.inspectExistingVideo(binding,Date.now()+60000)).code,'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
  assert.equal(v.fetches(),1);
});

test('existing-result worker steps observe preview then reveal the same player once before one read',async()=>{
  const v=await videoPageFixture({loading:true}),{f,j}=v;
  const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
  const binding={url:CHAT,question_id:'message-101',answer_id:'message-102',question:j.question};
  const wrap=v.player.parentElement,bubble=wrap.parentElement;wrap.remove();
  bubble.insertAdjacentHTML('beforeend','<div class="Attachments_attachments__observed">'
    +'<a class="FileInfo_fileInfo__observed Attachments_attachment___observed" href="https://pfst.cf2.poecdn.net/base/video/synthetic-result?pmaid=123">2.mp4</a></div>');
  const step=()=>reader.inspectExistingVideo(binding,Date.now()+60000);
  assert.deepEqual(await step(),{ok:true,code:'DAILY_VIDEO_EXISTING_RESULT_PENDING',loading_stage:'file_preview',reveal_count:0});
  bubble.querySelector('[class*="Attachments_attachments__"]').remove();bubble.append(wrap);
  const source=v.player.querySelector('source');source.remove();
  v.player.className='VideoPlayer_mediaPlayerWithPlaceHolder__observed';v.player.style.opacity='0';
  v.player.setAttribute('aria-busy','true');v.player.removeAttribute('data-can-play');
  assert.equal((await step()).loading_stage,'placeholder');assert.equal(v.revealed(),1);
  assert.equal((await step()).reveal_count,1);assert.equal(v.revealed(),1);assert.equal(v.fetches(),0);
  v.player.querySelector('video').append(source);v.props.readyState=4;
  v.player.setAttribute('aria-busy','false');v.player.setAttribute('data-can-play','');
  assert.equal((await step()).loading_stage,'media_loading');
  v.player.style.opacity='1';v.player.className='VideoPlayer_mediaPlayer__observed';
  const complete=await step();assert.equal(complete.ok,true);assert.equal(complete.bytes,3);
  assert.equal(complete.reveal_count,1);assert.equal(v.fetches(),1);assert.equal(f.clicks(),1);
  assert.equal((await step()).code,'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');assert.equal(v.fetches(),1);
});

test('existing-result inspection rejects wrong bindings and occupied drafts before fetch',async()=>{
  for(const mode of ['question','answer','url','extra','draft','busy','captcha']){
    const v=await videoPageFixture(),{f,j}=v;
    const reader=createDailyPageAdapter({document:f.doc,window:f.win,location:f.location});
    const binding={url:CHAT,question_id:'message-101',answer_id:'message-102',question:j.question};
    if(mode==='question')binding.question='not this question';
    if(mode==='answer')binding.answer_id='message-103';
    if(mode==='url')binding.url='https://example.invalid/';
    if(mode==='extra')binding.fetch_url='https://example.invalid/';
    if(mode==='draft')f.input.value='do not erase';
    if(mode==='busy')f.doc.querySelector('main').insertAdjacentHTML('beforeend','<button aria-label="Stop generating"></button>');
    if(mode==='captcha')f.doc.body.insertAdjacentHTML('beforeend','<iframe title="captcha"></iframe>');
    const before=f.doc.toString();
    assert.equal((await reader.inspectExistingVideo(binding,Date.now()+60000)).ok,false,mode);
    assert.equal(v.fetches(),0);assert.equal(f.doc.toString(),before);
  }
});

test('Omni result binding is checked again before downloading and during each read',async()=>{
  for(const mode of ['question','answer-id','model','source','navigate']) {
    const v=await videoPageFixture(),{f,j}=v;assert.equal((await f.adapter.observe(j)).complete,true);
    if(mode==='question')f.doc.querySelector('#message-101 .Message_selectableText__fixture').textContent='changed';
    if(mode==='answer-id')v.answer.id='message-103';
    if(mode==='model')v.answer.querySelector('[class*="BotHeader_name__"]').textContent='Another-Bot';
    if(mode==='source')v.props.duration=4;
    if(mode==='navigate')f.location.href='https://poe.com/chat/otherchat1234';
    assert.equal((await f.adapter.videoOpen(j)).ok,false,mode);assert.equal(v.fetches(),0);
  }
  const v=await videoPageFixture(),{f,j}=v;await f.adapter.observe(j);await f.adapter.videoOpen(j);
  v.props.duration=4;
  assert.equal((await f.adapter.videoRead(j,0)).code,'DAILY_VIDEO_SOURCE_CHANGED');
  assert.equal(v.cancelled(),1);assert.equal(v.fetches(),1);
});

test('async download errors preserve their fixed code and an intervened task can only cancel its own reader',async()=>{
  const v=await videoPageFixture(),{f,j}=v;await f.adapter.observe(j);await f.adapter.videoOpen(j);
  const event=new f.win.Event('keydown',{bubbles:true});Object.defineProperty(event,'isTrusted',{value:true});
  f.input.dispatchEvent(event);
  assert.equal((await f.adapter.videoRead(j,0)).code,'DAILY_PAGE_USER_INTERVENTION');
  assert.equal((await f.adapter.videoAbort({...j,task_id:'other-task'})).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal(v.cancelled(),0);
  assert.equal((await f.adapter.videoAbort(j)).ok,true);assert.equal(v.cancelled(),1);
  assert.equal((await f.adapter.videoOpen(j)).code,'DAILY_PAGE_USER_INTERVENTION');
  const w=await videoPageFixture();await w.f.adapter.observe(w.j);
  w.f.win.fetch=async()=>{throw new TypeError('private failed request');};
  assert.equal((await w.f.adapter.videoOpen(w.j)).code,'DAILY_VIDEO_DOWNLOAD_FAILED');
  assert.equal((await w.f.adapter.videoOpen(w.j)).code,'DAILY_VIDEO_DOWNLOAD_ALREADY_ATTEMPTED');
});

test('old Nano option subset and old candidate snapshots keep their frozen semantics', async () => {
  const f=fixture(),j=job();
  j.model.parameters={web_search:{options:[false],default:false},verbosity:{options:['high'],default:'high'},
    reasoning_effort:{options:['low'],default:'low'}};
  await prepare(f,j); assert.equal((await f.adapter.prepare(j)).prepared,true);
  const {f:g,j:k}=parameterFixture('Grok-4.6'); k.model.profile='candidate';k.model.parameters={};k.parameters={};
  await prepare(g,k); assert.equal(g.openClicks(),0); assert.equal(g.panel.querySelector('input').checked,true);
});

function initialPopover(f, {delayClose = false, trigger = 'popover'} = {}) {
  // Observed on the original Nano page: real controls exist while the root
  // stays in its opacity-zero initial animation. Never simulate a rendered frame.
  const {panel, opener} = f, content = panel.firstElementChild;
  panel.id = ':observed-popover:'; panel.className = 'Popover_popover_overlay__fixture';
  for (const [key, value] of Object.entries({'data-placement':'top', 'data-size':'reference', 'data-theme':'base'})) panel.setAttribute(key,value);
  panel.innerHTML = '<div data-pdl-popover-scroll-container><div data-pdl-popover-content><div data-pdl-popover-body></div></div></div>';
  panel.querySelector('[data-pdl-popover-body]').append(content);
  opener.className = 'ChatMessageCustomUIButton_button__fixture';
  for (const [key,value] of Object.entries({'data-pdl-popover-trigger':'','data-button-custom-ui':'true',
    'aria-haspopup':'dialog','data-action':'open','data-state':'closed'})) opener.setAttribute(key,value);
  if(trigger==='drawer') {opener.removeAttribute('data-pdl-popover-trigger');opener.setAttribute('data-pdl-drawer-trigger','');}
  opener.addEventListener('click', () => {
    const opening = opener.getAttribute('aria-expanded') === 'true';
    opener.setAttribute('data-state',opening ? 'open' : 'closed');
    if (opening) {
      opener.setAttribute('aria-controls',panel.id);
      panel.setAttribute('data-status','initial'); panel.style.opacity = '0';
    } else {
      opener.removeAttribute('aria-controls');
      if (delayClose) panel.style.display = 'block';
    }
  });
}

test('observed initial transparent popover prepares and reads back without a rendered frame', async () => {
  const f=fixture(),j=job(); initialPopover(f); f.doc.visibilityState='hidden';
  for(const name of ['focus','requestAnimationFrame','setTimeout','setInterval']) f.win[name]=()=>assert.fail(name);
  await f.adapter.inspect(j);
  assert.equal((await f.adapter.prepare(j)).pending_reason,'parameter_readback');
  assert.equal(f.panel.getAttribute('data-status'),'initial'); assert.equal(f.panel.style.opacity,'0');
  assert.equal(f.input.value,''); assert.equal(f.checkbox.checked,false);
  assert.deepEqual([...f.panel.querySelectorAll('select')].map(x=>x.value),['high','low']);
  assert.equal((await f.adapter.prepare(j)).prepared,true);
  assert.equal(f.openClicks(),2); assert.equal(f.panel.style.display,'none');
  assert.equal((await f.adapter.fill(j)).ok,true); assert.equal((await f.adapter.ready(j)).ready,true);
  assert.equal((await f.adapter.submit(j)).clicked,true); assert.equal(f.clicks(),1);
  f.location.href=CHAT;f.message('message-601','user',j.question);f.message('message-602','assistant','known');
  assert.equal((await f.adapter.observe(j)).complete,true);
  await clean(f,j);
  const next=job({task_id:'task-2',target_url:CHAT,last_question_id:'message-601',last_answer_id:'message-602',question:'A new followup'});
  await fillReady(f,next);assert.equal(f.location.href,CHAT);
  assert.equal((await f.adapter.submit(next)).clicked,true);assert.equal(f.clicks(),2);assert.equal(f.openClicks(),4);
  await clean(f,next);
});

test('initial popover changes must survive a separate readback before submission',async()=>{
  const f=fixture(),j=job();initialPopover(f);await f.adapter.inspect(j);await f.adapter.prepare(j);
  f.panel.querySelector('select').value='low';
  assert.equal((await f.adapter.prepare(j)).code,'DAILY_PAGE_PARAMETERS_MISMATCH');
  assert.equal((await f.adapter.fill(j)).ok,false);assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
  assert.equal((await f.adapter.cleanup(j)).cleaned,true);assert.equal(f.openClicks(),2);
});

test('observed drawer-marked trigger can own its exact transparent popover',async()=>{
  const f=fixture(),j=job();initialPopover(f,{trigger:'drawer'});f.doc.visibilityState='hidden';
  await f.adapter.inspect(j);
  const initial=await f.adapter.prepare(j);
  assert.equal(initial.pending_reason,'parameter_readback',initial.code);
  assert.equal(f.panel.getAttribute('data-status'),'initial');assert.equal(f.panel.style.opacity,'0');
  assert.equal((await f.adapter.prepare(j)).prepared,true);
  assert.deepEqual([...f.panel.querySelectorAll('select')].map(x=>x.value),['high','low']);
  assert.equal(f.checkbox.checked,false);assert.equal(f.openClicks(),2);
  assert.equal((await f.adapter.fill(j)).ok,true);assert.equal((await f.adapter.ready(j)).ready,true);
  assert.equal((await f.adapter.submit(j)).clicked,true);await clean(f,j);assert.equal(f.clicks(),1);
});

test('opacity-zero closing panel cannot enable fill or be mistaken for successful cleanup',async()=>{
  for(const cleanup of [false,true]) {
    const f=fixture(),j=job();initialPopover(f,{delayClose:true});
    await f.adapter.inspect(j);await f.adapter.prepare(j);
    const poll=()=>cleanup?f.adapter.cleanup(j):f.adapter.prepare(j);
    for(let i=0;i<3;i++) {
      assert.equal((await poll()).pending_reason,'panel_closing');
      assert.equal((await f.adapter.fill(j)).ok,false);assert.equal((await f.adapter.submit(j)).ok,false);
    }
    assert.equal(f.openClicks(),2);assert.equal(f.input.value,'');assert.equal(f.clicks(),0);
    f.finishClose();const result=await poll();assert.equal(cleanup?result.cleaned:result.prepared,true);
  }
});

test('pre-existing transparent popover is not adopted or toggled by a new task',async()=>{
  const f=fixture(),j=job();initialPopover(f);f.opener.click();
  assert.equal((await f.adapter.inspect(j)).code,'DAILY_PAGE_BLOCKED');
  assert.equal((await f.adapter.prepare(j)).ok,false);assert.equal(f.openClicks(),1);
  assert.equal(f.checkbox.checked,true);assert.equal(f.clicks(),0);
});

test('transparent panel needs the observed unique trigger target and structure',async()=>{
  for(const mode of ['wrong-target','duplicate-id','unknown-class','missing-body','wrong-placement','opener-changed','trigger-switched','two-triggers','extra-dialog','captcha']) {
    const f=fixture(),j=job();initialPopover(f);await f.adapter.inspect(j);
    f.opener.addEventListener('click',()=>{
      if(mode==='wrong-target')f.opener.setAttribute('aria-controls','other');
      if(mode==='duplicate-id')f.doc.body.append(f.panel.cloneNode(true));
      if(mode==='unknown-class')f.panel.className='unknown';
      if(mode==='missing-body')f.panel.querySelector('[data-pdl-popover-body]').removeAttribute('data-pdl-popover-body');
      if(mode==='wrong-placement')f.panel.setAttribute('data-placement','left');
      if(mode==='opener-changed')f.opener.removeAttribute('data-pdl-popover-trigger');
      if(mode==='trigger-switched') {f.opener.removeAttribute('data-pdl-popover-trigger');f.opener.setAttribute('data-pdl-drawer-trigger','');}
      if(mode==='two-triggers')f.opener.setAttribute('data-pdl-drawer-trigger','');
      if(mode==='extra-dialog')f.doc.body.insertAdjacentHTML('beforeend','<div role="alertdialog">Unexpected</div>');
      if(mode==='captcha')f.doc.body.insertAdjacentHTML('beforeend','<iframe title="captcha"></iframe>');
    });
    assert.equal((await f.adapter.prepare(j)).ok,false,mode);
    assert.equal((await f.adapter.fill(j)).ok,false);assert.equal(f.clicks(),0);assert.equal(f.openClicks(),1);
  }
});

test('initial opacity exception cannot bypass real hidden inert disabled or readonly controls',async()=>{
  for(const mode of ['hidden','inert','aria-hidden','display','visibility','opacity','disabled','readonly']) {
    const f=fixture(),j=job();initialPopover(f);await f.adapter.inspect(j);
    f.opener.addEventListener('click',()=>{
      const control=f.checkbox;
      if(mode==='hidden')control.hidden=true;
      if(mode==='inert')control.setAttribute('inert','');
      if(mode==='aria-hidden')control.setAttribute('aria-hidden','true');
      if(mode==='display')control.style.display='none';
      if(mode==='visibility')control.style.visibility='hidden';
      if(mode==='opacity')control.style.opacity='0';
      if(mode==='disabled')control.disabled=true;
      if(mode==='readonly')control.readOnly=true;
    });
    assert.equal((await f.adapter.prepare(j)).code,'DAILY_PAGE_PARAMETERS_UNAVAILABLE',mode);
    assert.equal((await f.adapter.fill(j)).ok,false);assert.equal(f.checkbox.checked,true);assert.equal(f.clicks(),0);
  }
});

test('root hiding is not treated as opacity animation or as verified cleanup',async()=>{
  for(const mode of ['hidden','inert','aria-hidden','display','visibility','ancestor-opacity']) {
    const f=fixture(),j=job();initialPopover(f);await f.adapter.inspect(j);
    f.opener.addEventListener('click',()=>{
      if(mode==='hidden')f.panel.hidden=true;
      if(mode==='inert')f.panel.setAttribute('inert','');
      if(mode==='aria-hidden')f.panel.setAttribute('aria-hidden','true');
      if(mode==='display')f.panel.style.display='none';
      if(mode==='visibility')f.panel.style.visibility='hidden';
      if(mode==='ancestor-opacity') {
        const wrapper=f.doc.createElement('div');wrapper.style.opacity='0';f.doc.body.append(wrapper);wrapper.append(f.panel);
      }
    });
    const result=await f.adapter.prepare(j);assert.notEqual(result.prepared,true,mode);
    assert.notEqual((await f.adapter.cleanup(j)).cleaned,true,mode);
    assert.equal(f.openClicks(),1);assert.equal(f.checkbox.checked,true);assert.equal(f.clicks(),0);
  }
});

test('initial popover binding cannot change between apply and readback',async()=>{
  const f=fixture(),j=job();initialPopover(f);await f.adapter.inspect(j);await f.adapter.prepare(j);
  f.opener.setAttribute('aria-controls','other');
  assert.equal((await f.adapter.prepare(j)).ok,false);assert.equal((await f.adapter.cleanup(j)).ok,false);
  assert.equal(f.openClicks(),1);assert.equal(f.clicks(),0);
});

test('prebind empty proof handles a rejected question without rewriting or sending it',async()=>{
  const f=fixture(),j=job({question:'Windows line\r\nsecond line'});
  assert.equal((await f.adapter.inspect(j)).code,'DAILY_PAGE_JOB_INVALID');
  const before=f.doc.toString();
  for(let sample=0;sample<2;sample++)assert.deepEqual(await f.adapter.verifyUnbound(j),
    {ok:true,code:'DAILY_PREBIND_EMPTY_VERIFIED',empty:true,read_only:true});
  assert.equal(f.doc.toString(),before);assert.equal(j.question,'Windows line\r\nsecond line');
  assert.equal(f.clicks(),0);assert.equal(f.openClicks(),0);
  assert.equal((await f.adapter.inspect(job())).ok,true);
});

test('prebind verification refuses draft files changed history or a prepared adapter without clearing content',async()=>{
  for(const mode of ['text','file','mirror','prepared','other-task','intervention']){
    const f=fixture(),j=job();
    if(mode==='text')f.input.value='keep this draft';
    if(mode==='file')f.fileInput.files=[new File(['preserve'],'other.bin')];
    if(mode==='mirror')f.input.closest('[class]').setAttribute('data-replicated-value','keep mirror');
    if(mode==='prepared')await prepare(f,j);
    if(mode==='other-task')await f.adapter.inspect(job({task_id:'other'}));
    if(mode==='intervention'){
      await f.adapter.inspect(j);
      const event=new f.win.Event('input',{bubbles:true});Object.defineProperty(event,'isTrusted',{value:true});
      f.input.dispatchEvent(event);
    }
    const before=f.doc.toString(),files=f.fileInput.files;
    assert.equal((await f.adapter.verifyUnbound(j)).ok,false,mode);
    assert.equal(f.doc.toString(),before,mode);assert.deepEqual(f.fileInput.files,files,mode);
    assert.equal(f.clicks(),0,mode);
  }
});

test('installed prebind verification releases only a still-inspected exact owner and never arms a rejected job',async()=>{
  const f=fixture(),j=job(),context={document:f.doc,window:f.win,location:f.location,structuredClone,File,Blob,TextEncoder,TextDecoder};
  runInNewContext(readFileSync(bundleFile,'utf8'),context);
  const api=context.__feishuPoeDailyPageV3;
  assert.equal((await api.call('init',{job:j})).ok,true);
  assert.equal((await api.call('prebind_empty',{job:job({task_id:'different'})})).ok,false);
  for(let sample=0;sample<2;sample++)assert.equal((await api.call('prebind_empty',{job:j})).empty,true);
  assert.equal((await api.call('fill',{task_id:j.task_id})).code,'DAILY_PAGE_TASK_CHANGED');
  const rejected=job({question:'rejected\r\nquestion'});
  assert.equal((await api.call('init',{job:rejected})).code,'DAILY_PAGE_JOB_INVALID');
  assert.equal((await api.call('prebind_empty',{job:rejected})).read_only,true);
  assert.equal((await api.call('submit',{task_id:j.task_id})).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal(f.clicks(),0);assert.equal(f.input.value,'');
});

test('installed content never claims a rejected draft or treats a past task ID as cleanup proof', async () => {
  const f=fixture(), j=job();
  const context={document:f.doc,window:f.win,location:f.location,structuredClone,File,Blob,TextEncoder,TextDecoder};
  runInNewContext(readFileSync(bundleFile,'utf8'),context);
  const api=context.__feishuPoeDailyPageV1;
  f.input.value='a foreign draft';
  assert.equal((await api.call('init',{job:j})).code,'DAILY_PAGE_DRAFT_NOT_EMPTY');
  assert.equal(api.ownership().task_id,null);
  assert.equal((await api.call('cleanup',{task_id:j.task_id})).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal(f.input.value,'a foreign draft');
  f.input.value='';
  assert.equal((await api.call('init',{job:j})).ok,true);
  assert.equal(api.ownership().task_id,j.task_id);
  assert.equal((await api.call('cleanup',{task_id:j.task_id})).cleaned,true);
  f.input.value='new user text after cleanup';
  assert.equal((await api.call('cleanup',{task_id:j.task_id})).code,'DAILY_PAGE_TASK_CHANGED');
  assert.equal(f.input.value,'new user text after cleanup');
});

function navigationBadge(f, locale = 'en') {
  const header = f.doc.createElement('header');
  header.className = 'HeaderBar_header__fixture BaseNavbar_chatTitleNavbar__fixture';
  header.innerHTML = '<button aria-label="Toggle sidebar" class="ToggleSidebarButton_button__fixture">'
    + '<div class="ToggleSidebarButton_iconContainer__fixture">'
    + '<span role="status" aria-atomic="true" aria-hidden="false" aria-label="1 unseen chats" '
    + 'data-pdl-badge-notification class="BadgeNotification_badge_notification__fixture">1</span></div></button>';
  f.doc.querySelector('main').prepend(header);
  if (locale === 'zh-CN') {
    header.querySelector('button').setAttribute('aria-label', '切换侧边栏');
    header.querySelector('span').setAttribute('aria-label', '1个未读聊天');
  }
  return header.querySelector('span');
}

test('Chinese navigation unread badge permits completed-answer cleanup without focusing the page', async () => {
  const f = fixture({locale: 'zh-CN'}), j = job();
  f.doc.visibilityState = 'hidden';
  await fillReady(f, j);
  assert.equal((await f.adapter.submit(j)).clicked, true);
  f.location.href = CHAT;
  f.message('message-101', 'user', j.question); f.message('message-102', 'assistant', '43');
  const badge = navigationBadge(f, 'zh-CN');
  assert.equal((await f.adapter.observe(j)).answer, '43');
  await clean(f, j);
  assert.equal(badge.textContent, '1');
  assert.equal(f.doc.visibilityState, 'hidden');
  assert.equal(f.clicks(), 1);
});

test('Chinese unread badge still rejects count, locale, upload and busy mismatches', async () => {
  for (const change of [
    (f, b) => b.setAttribute('aria-label', '2个未读聊天'),
    (f, b) => b.setAttribute('aria-label', '1 unseen chats'),
    (f, b) => b.setAttribute('aria-label', '正在上传1个文件'),
    (f, b) => b.setAttribute('aria-busy', 'true'),
    (f, b) => b.setAttribute('aria-live', 'polite'),
    (f, b) => f.doc.querySelector('.GrowingTextArea_growWrap__fixture').append(b),
    (f, b) => b.closest('button').setAttribute('aria-label', 'Toggle sidebar'),
  ]) {
    const f = fixture({locale: 'zh-CN'}), j = job();
    const badge = navigationBadge(f, 'zh-CN'); change(f, badge);
    await prepare(f, j); await f.adapter.fill(j);
    assert.equal((await f.adapter.ready(j)).pending_reason, 'notice');
    assert.equal((await f.adapter.cleanup(j)).pending_reason, 'notice');
    assert.equal(f.clicks(), 0);
  }
});

test('observed navigation unread badge does not block readiness or completed-answer cleanup', async () => {
  const f = fixture(), j = job();
  f.doc.visibilityState = 'hidden';
  navigationBadge(f);
  await fillReady(f, j);
  assert.equal((await f.adapter.submit(j)).clicked, true);
  f.location.href = CHAT;
  f.message('message-101', 'user', j.question); f.message('message-102', 'assistant', '蓝鲸');
  assert.equal((await f.adapter.observe(j)).answer, '蓝鲸');
  await clean(f, j);
  assert.equal(f.clicks(), 1);
});

test('unread-badge exception keeps unknown notices, explicit busy flags and upload status blocking', async () => {
  for (const change of [
    (f, b) => f.doc.querySelector('.GrowingTextArea_growWrap__fixture').append(b),
    (f, b) => b.setAttribute('aria-label', 'Uploading 1 file'),
    (f, b) => b.setAttribute('aria-busy', 'true'),
    (f, b) => b.removeAttribute('data-pdl-badge-notification'),
    (f, b) => b.closest('button').setAttribute('aria-label', 'Select attachment'),
    (f, b) => b.closest('header').className = 'unknown-header',
    (f, b) => { const status = f.doc.createElement('span'); status.setAttribute('role', 'status');
      status.textContent = 'Uploading'; f.doc.querySelector('main').append(status); },
  ]) {
    const f = fixture(), j = job(); const badge = navigationBadge(f); change(f, badge);
    await prepare(f, j); await f.adapter.fill(j);
    const result = await f.adapter.ready(j);
    assert.equal(result.ready, false); assert.equal(f.clicks(), 0);
  }
  const f = fixture(), j = job(); navigationBadge(f); await fillReady(f, j);
  const alert = f.doc.createElement('span'); alert.setAttribute('role', 'alert'); alert.textContent = 'Upload rejected';
  f.doc.querySelector('main').append(alert);
  assert.equal((await f.adapter.ready(j)).code, 'DAILY_PAGE_UPSTREAM_ERROR');
  assert.equal(f.clicks(), 0);
});

test('parameter pending reasons separate absent, initial, readback and closing states without extra clicks', async () => {
  for (const reason of ['panel_absent', 'panel_initial']) {
    const f = fixture(), j = job();
    f.opener.addEventListener('click', () => {
      if (reason === 'panel_absent') f.panel.style.display = 'none';
      else f.panel.setAttribute('data-status', 'initial');
    });
    await f.adapter.inspect(j);
    const pending = await f.adapter.prepare(j);
    assert.equal(pending.prepared, false); assert.equal(pending.pending_reason, reason);
    assert.equal(f.clicks(), 0); assert.equal(f.openClicks(), 1);
  }
  const f = fixture(), j = job();
  f.opener.addEventListener('click', () => {
    if (f.opener.getAttribute('aria-expanded') === 'false') f.panel.style.display = 'block';
  });
  await f.adapter.inspect(j);
  assert.equal((await f.adapter.prepare(j)).pending_reason, 'parameter_readback');
  assert.equal((await f.adapter.prepare(j)).pending_reason, 'panel_closing');
  assert.equal((await f.adapter.prepare(j)).pending_reason, 'panel_closing');
  assert.equal(f.openClicks(), 2);
  f.panel.style.display = 'none';
  assert.equal((await f.adapter.prepare(j)).prepared, true);
});

test('readiness and cleanup expose bounded pending reasons while preserving the actual blockers', async () => {
  const f = fixture(), j = job(); await fillReady(f, j);
  f.send.disabled = true;
  assert.equal((await f.adapter.ready(j)).pending_reason, 'send_disabled');
  const status = f.doc.createElement('div'); status.setAttribute('role', 'status'); status.textContent = 'Working';
  f.doc.querySelector('main').append(status);
  assert.equal((await f.adapter.ready(j)).pending_reason, 'notice');
  assert.equal((await f.adapter.cleanup(j)).pending_reason, 'notice');
  status.remove();
  const wrapper = f.doc.querySelector('[class^="GrowingTextArea_growWrap__"]');
  wrapper.setAttribute('data-replicated-value', 'stale');
  assert.equal((await f.adapter.cleanup(j)).pending_reason, 'composer_mirror');
  wrapper.removeAttribute('data-replicated-value');
  assert.equal((await f.adapter.cleanup(j)).cleaned, true);
  const g = fixture({upload: false}), files = [new File(['synthetic'], 'x.bin', {type: 'application/octet-stream'})];
  const k = job({files}); await prepare(g, k); await g.adapter.setFiles(k, files); await g.adapter.fill(k);
  assert.equal((await g.adapter.ready(k)).pending_reason, 'files');
  assert.equal(g.clicks(), 0);
});

test('Nano applies and reads back frozen parameters before one ordinary submission', async () => {
  const f = fixture(), j = job();
  await fillReady(f, j);
  assert.equal(f.checkbox.checked, false);
  assert.deepEqual([...f.panel.querySelectorAll('select')].map(node => node.value), ['high', 'low']);
  assert.equal(f.openClicks(), 2);
  assert.equal((await f.adapter.submit(j)).clicked, true);
  assert.equal((await f.adapter.submit(j)).ok, false);
  assert.equal(f.clicks(), 1);
  f.location.href = CHAT;
  f.message('message-101', 'user', j.question);
  f.message('message-102', 'assistant', '蓝鲸');
  assert.deepEqual(await f.adapter.observe(j), {ok: true, code: 'DAILY_PAGE_COMPLETE', submitted: true,
    complete: true, chat_url: CHAT, question_id: 'message-101', answer_id: 'message-102', answer: '蓝鲸'});
  await clean(f, j);
});

test('observed modal parameter drawer reads back controls and closes before touching the composer',async()=>{
  const f=fixture({drawer:true}),j=job();f.doc.visibilityState='hidden';
  await fillReady(f,j);
  assert.equal(f.checkbox.checked,false);
  assert.deepEqual([...f.panel.querySelectorAll('select')].map(x=>x.value),['high','low']);
  assert.equal(f.openClicks(),1);assert.equal(f.closeClicks(),1);
  assert.equal(f.background.hasAttribute('aria-hidden'),false);
  assert.equal((await f.adapter.submit(j)).clicked,true);assert.equal(f.clicks(),1);
  await clean(f,j);
});

test('drawer closing and lingering background mask never allow fill ready or submit',async()=>{
  const f=fixture({drawer:true,delayClose:true}),j=job();
  await f.adapter.inspect(j);
  assert.equal((await f.adapter.prepare(j)).pending_reason,'parameter_readback');
  assert.equal((await f.adapter.prepare(j)).pending_reason,'panel_closing');
  for(let i=0;i<2;i++) {
    assert.equal((await f.adapter.prepare(j)).pending_reason,'panel_closing');
    assert.equal((await f.adapter.fill(j)).ok,false);assert.equal((await f.adapter.ready(j)).ok,false);
    assert.equal((await f.adapter.submit(j)).ok,false);assert.equal(f.input.value,'');
  }
  assert.equal(f.closeClicks(),1);assert.equal(f.openClicks(),1);
  f.finishClose({restore:false});
  assert.equal((await f.adapter.prepare(j)).pending_reason,'panel_closing');
  assert.equal((await f.adapter.fill(j)).ok,false);
  f.restoreBackground();assert.equal((await f.adapter.prepare(j)).prepared,true);
  assert.equal((await f.adapter.fill(j)).ok,true);assert.equal(f.clicks(),0);
});

test('failed drawer preparation cleans its own panel without bypassing foreign drafts',async()=>{
  const f=fixture({drawer:true}),j=job();await f.adapter.inspect(j);await f.adapter.prepare(j);
  f.panel.querySelector('select').value='low';
  assert.equal((await f.adapter.prepare(j)).code,'DAILY_PAGE_PARAMETERS_MISMATCH');
  f.input.value='foreign';
  assert.equal((await f.adapter.cleanup(j)).code,'DAILY_PAGE_FOREIGN_DRAFT');
  assert.equal(f.closeClicks(),0);f.input.value='';
  assert.equal((await f.adapter.cleanup(j)).cleaned,true);
  assert.equal(f.closeClicks(),1);assert.equal(f.clicks(),0);
});

test('independent title mask must clear and cannot hide a changed or CSS-hidden New chat marker',async()=>{
  const f=fixture({drawer:true,delayClose:true}),j=job();
  await f.adapter.inspect(j);await f.adapter.prepare(j);await f.adapter.prepare(j);
  f.finishClose({restore:false});
  f.background.removeAttribute('aria-hidden');f.background.removeAttribute('data-floating-ui-inert');
  assert.equal((await f.adapter.prepare(j)).pending_reason,'panel_closing');
  assert.equal((await f.adapter.fill(j)).ok,false);assert.equal(f.clicks(),0);
  f.restoreBackground();assert.equal((await f.adapter.prepare(j)).prepared,true);
  for(const mode of ['changed','css-hidden','unmarked','other-node']) {
    const g=fixture({drawer:true});await g.adapter.inspect(j);await g.adapter.prepare(j);
    if(mode==='changed')g.doc.querySelector('#new-chat').textContent='Another chat';
    if(mode==='css-hidden')g.titleBackground.style.display='none';
    if(mode==='unmarked')g.titleBackground.removeAttribute('data-floating-ui-inert');
    if(mode==='other-node')g.doc.querySelector('#new-chat').setAttribute('aria-hidden','true');
    assert.equal((await g.adapter.prepare(j)).ok,false,mode);
    assert.equal((await g.adapter.fill(j)).ok,false);assert.equal(g.clicks(),0);
  }
});

test('unknown duplicate or altered drawer and unrelated hidden controls remain blocked',async()=>{
  for(const mode of ['unknown','duplicate','nonmodal','missing-close','input-hidden','true-inert','challenge']) {
    const f=fixture({drawer:true}),j=job();await f.adapter.inspect(j);
    f.opener.addEventListener('click',()=>{
      if(mode==='unknown')f.panel.className='unknown';
      if(mode==='duplicate')f.doc.body.append(f.panel.cloneNode(true));
      if(mode==='nonmodal')f.panel.setAttribute('data-modal','false');
      if(mode==='missing-close')f.closer.remove();
      if(mode==='input-hidden')f.input.setAttribute('aria-hidden','true');
      if(mode==='true-inert')f.background.setAttribute('inert','');
      if(mode==='challenge')f.doc.body.insertAdjacentHTML('beforeend','<iframe title="captcha"></iframe>');
    });
    assert.equal((await f.adapter.prepare(j)).ok,false,mode);
    assert.equal((await f.adapter.fill(j)).ok,false,mode);
    assert.equal((await f.adapter.submit(j)).ok,false,mode);assert.equal(f.clicks(),0);
  }
});

test('hidden document applies parameters, sends once, cleans and follows the exact conversation without page timers', async () => {
  const f = fixture(), first = job();
  f.doc.visibilityState = 'hidden';
  for (const name of ['focus', 'requestAnimationFrame', 'setTimeout', 'setInterval']) {
    f.win[name] = () => assert.fail(`background task must not call window.${name}`);
  }
  await fillReady(f, first);
  assert.equal(f.checkbox.checked, false);
  assert.deepEqual([...f.panel.querySelectorAll('select')].map(node => node.value), ['high', 'low']);
  assert.equal((await f.adapter.submit(first)).clicked, true);
  f.location.href = CHAT;
  f.message('message-101', 'user', first.question); f.message('message-102', 'assistant', '蓝鲸');
  assert.equal((await f.adapter.observe(first)).answer, '蓝鲸');
  await clean(f, first);
  const second = job({task_id: 'task-2', target_url: CHAT, last_question_id: 'message-101',
    last_answer_id: 'message-102', question: '刚才的代号？'});
  await fillReady(f, second);
  assert.equal((await f.adapter.submit(second)).clicked, true);
  f.message('message-103', 'user', second.question); f.message('message-104', 'assistant', '蓝鲸');
  assert.equal((await f.adapter.observe(second)).question_id, 'message-103');
  assert.equal((await f.adapter.submit(second)).code, 'DAILY_PAGE_SUBMIT_ALREADY_ATTEMPTED');
  await clean(f, second);
  assert.equal(f.clicks(), 2); assert.equal(f.input.value, '');
});

test('visibility changes during preparation and submission do not reset task or readback', async () => {
  const f = fixture(), j = job(); f.doc.visibilityState = 'visible';
  assert.equal((await f.adapter.inspect(j)).ok, true);
  assert.equal((await f.adapter.prepare(j)).prepared, false);
  f.doc.visibilityState = 'hidden';
  assert.equal((await f.adapter.prepare(j)).prepared, true);
  assert.equal((await f.adapter.fill(j)).ok, true);
  f.doc.visibilityState = 'visible';
  assert.equal((await f.adapter.ready(j)).ready, true);
  f.doc.visibilityState = 'hidden';
  assert.equal((await f.adapter.submit(j)).clicked, true);
  assert.equal(f.clicks(), 1);
});

test('hidden document still rejects reverted parameters and unavailable DOM controls', async () => {
  const f = fixture(), j = job(); f.doc.visibilityState = 'hidden';
  assert.equal((await f.adapter.inspect(j)).ok, true);
  assert.equal((await f.adapter.prepare(j)).prepared, false);
  f.panel.querySelector('select').value = 'low';
  assert.equal((await f.adapter.prepare(j)).code, 'DAILY_PAGE_PARAMETERS_MISMATCH');
  assert.equal((await f.adapter.fill(j)).ok, false); assert.equal(f.clicks(), 0);
  for (const mode of ['display', 'visibility', 'hidden', 'inert', 'aria-hidden', 'disabled', 'readonly']) {
    const g = fixture(); g.doc.visibilityState = 'hidden';
    if (mode === 'display') g.input.style.display = 'none';
    else if (mode === 'visibility') g.input.style.visibility = 'hidden';
    else if (mode === 'disabled') g.input.disabled = true;
    else if (mode === 'readonly') g.input.readOnly = true;
    else g.input.setAttribute(mode, mode === 'aria-hidden' ? 'true' : '');
    assert.equal((await g.adapter.inspect(j)).code, 'DAILY_PAGE_COMPOSER_UNAVAILABLE', mode);
    assert.equal(g.openClicks(), 0); assert.equal(g.clicks(), 0);
  }
});

test('hidden document preserves challenge, login, model and exact history checks', async () => {
  for (const [markup, code] of [['<input type="password">', 'DAILY_PAGE_LOGIN_REQUIRED'],
    ['<iframe title="captcha"></iframe>', 'DAILY_PAGE_BLOCKED'], ['<div role="dialog">unknown</div>', 'DAILY_PAGE_BLOCKED']]) {
    const f = fixture(); f.doc.visibilityState = 'hidden'; f.doc.body.insertAdjacentHTML('beforeend', markup);
    assert.equal((await f.adapter.inspect(job())).code, code); assert.equal(f.openClicks(), 0);
  }
  const f = fixture(); f.doc.visibilityState = 'hidden'; f.doc.querySelector('h2').textContent = 'Other';
  assert.equal((await f.adapter.inspect(job())).code, 'DAILY_PAGE_MODEL_CHANGED');
  f.doc.querySelector('h2').textContent = 'GPT-5.4-Nano'; f.location.href = CHAT;
  assert.equal((await f.adapter.inspect(job({target_url: CHAT, last_question_id: 'message-101',
    last_answer_id: 'message-102'}))).code, 'DAILY_PAGE_HISTORY_ANCHOR_MISSING');
  const g = fixture(), j = job(); g.doc.visibilityState = 'hidden'; await fillReady(g, j);
  g.location.href = 'https://poe.com/chat/foreign12345';
  assert.equal((await g.adapter.submit(j)).code, 'DAILY_PAGE_URL_CHANGED'); assert.equal(g.clicks(), 0);
});

test('hidden file batches keep one selection, upload readiness and cleanup before reuse', async () => {
  const files = [new File(['test'], 'background.csv')], j = job({files}), f = fixture({upload: false});
  f.doc.visibilityState = 'hidden'; await prepare(f, j);
  await f.adapter.setFiles(j, files); await f.adapter.fill(j);
  assert.equal((await f.adapter.ready(j)).ready, false);
  assert.equal((await f.adapter.submit(j)).clicked, undefined); assert.equal(f.clicks(), 0);
  f.card(files[0].name); assert.equal((await f.adapter.ready(j)).ready, true);
  assert.equal((await f.adapter.setFiles(j, files)).ok, false); assert.equal(f.selections(), 1);
  await clean(f, j); assert.equal(f.fileInput.files.length, 0); assert.equal(f.strip.children.length, 0);
});

test('bot-route syntax is rejected before page mutations while ordinary emails remain intact', async () => {
  for (const question of ['@GPT-5.4-Nano answer', '请@Another-Bot', '`@Video-Bot`', 'x @@Bot',
    '@a@example.com', 'a@example.com@Bot', 'mail@example.com @Bot', '@_user_1']) {
    const f=fixture(),j=job({question});
    assert.equal((await f.adapter.inspect(j)).code, 'DAILY_PAGE_BOT_MENTION_UNSUPPORTED', question);
    assert.equal(f.input.value ?? '', ''); assert.equal(f.selections(),0); assert.equal(f.clicks(),0);
  }
  for (const question of ['mail@example.com','联系 a+b.c@example.co.uk。','mail@example.com.',
    '解释 @ 符号','全角＠Bot','[提及：Test Bot] question']) {
    const f=fixture(),j=job({question});await fillReady(f,j);
    assert.equal(f.input.value,question);
    assert.equal(f.clicks(),0);
  }
});

test('visible optimistic rejection without a retry button stops without another click', async () => {
  for (const visible of [true, false]) {
    const f = fixture(), j = job(); await fillReady(f, j); await f.adapter.submit(j); f.location.href = CHAT;
    const row = f.message('message-101', 'user', j.question);
    const footer = f.doc.createElement('div');
    footer.className = 'Message_rightSideOptimisticFooter__fixture';
    footer.setAttribute('data-error', 'true'); footer.setAttribute('data-visible', String(visible));
    footer.textContent = 'Referenced bot does not exist.'; row.append(footer);
    const result = await f.adapter.observe(j);
    assert.equal(result.code, visible ? 'DAILY_PAGE_SUBMISSION_FAILED' : 'DAILY_PAGE_SUBMITTED');
    assert.equal(result.ok, !visible);
    assert.equal(f.clicks(), 1);
  }
});

test('clipped Next route announcement after completion does not block cleanup', async () => {
  const f = fixture(), j = job();
  await fillReady(f, j); await f.adapter.submit(j); f.location.href = CHAT;
  f.message('message-101', 'user', j.question); f.message('message-102', 'assistant', '蓝鲸');
  assert.equal((await f.adapter.observe(j)).complete, true);
  const announcer = f.doc.createElement('next-route-announcer');
  announcer.innerHTML = '<p id="__next-route-announcer__" role="alert" aria-live="assertive" '
    + 'style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0px, 0px, 0px, 0px)">/chat/synthetic1234</p>';
  f.doc.body.append(announcer);
  await clean(f, j);
  assert.equal(f.clicks(), 1);
});

test('visible or misplaced route-named alerts and real upstream errors still stop', async () => {
  for (const mode of ['visible', 'wrong-parent', 'other-alert']) {
    const f = fixture(), j = job(); await fillReady(f, j);
    const announcer = f.doc.createElement(mode === 'wrong-parent' ? 'div' : 'next-route-announcer');
    announcer.innerHTML = '<p id="__next-route-announcer__" role="alert" aria-live="assertive" '
      + 'style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0px, 0px, 0px, 0px)">Navigation</p>';
    f.doc.body.append(announcer);
    if (mode === 'visible') announcer.firstElementChild.style.clip = 'auto';
    if (mode === 'other-alert') {
      const error = f.doc.createElement('div'); error.setAttribute('role', 'alert');
      error.textContent = 'File rejected'; f.doc.body.append(error);
    }
    assert.equal((await f.adapter.ready(j)).code, 'DAILY_PAGE_UPSTREAM_ERROR', mode);
    assert.equal(f.clicks(), 0);
  }
});

test('candidate uses an empty supported parameter set and a maintainable model label', async () => {
  const f = fixture({candidate: true}), j = job({candidate: true});
  await fillReady(f, j);
  assert.equal(f.openClicks(), 0);
  await f.adapter.submit(j); f.location.href = CHAT;
  f.message('message-101', 'user', j.question); f.message('message-102', 'assistant', 'candidate answer');
  assert.equal((await f.adapter.observe(j)).answer, 'candidate answer');
  await clean(f, j);
  const invalid = job({candidate: true, parameters: {web_search: false}});
  assert.equal((await f.adapter.inspect(invalid)).code, 'DAILY_PAGE_PARAMETERS_UNVERIFIED');
});

test('two same-model topics and changed task/configuration cannot share active page state', async () => {
  const f = fixture(), j = job(); await prepare(f, j);
  for (const changed of [{...j, task_id: 'task-2'}, {...j, session_id: 'topic-2'}, {...j, question: 'new question'},
    {...j, parameters: {...j.parameters, verbosity: 'low'}}]) {
    assert.equal((await f.adapter.inspect(changed)).code, 'DAILY_PAGE_TASK_BUSY');
    assert.equal((await f.adapter.fill(changed)).code, 'DAILY_PAGE_TASK_CHANGED');
  }
  await clean(f, j);
  assert.equal((await f.adapter.inspect({...j, task_id: 'task-2', session_id: 'topic-2'})).ok, true);
});

test('parameter opening and closing may be polled without duplicate opening clicks', async () => {
  const f = fixture(), j = job();
  f.opener.addEventListener('click', () => {
    if (f.openClicks() === 1) f.panel.setAttribute('data-status', 'initial');
  });
  assert.equal((await f.adapter.inspect(j)).ok, true);
  assert.equal((await f.adapter.prepare(j)).prepared, false);
  assert.equal((await f.adapter.prepare(j)).prepared, false);
  assert.equal(f.openClicks(), 1);
  f.panel.setAttribute('data-status', 'open');
  assert.equal((await f.adapter.prepare(j)).prepared, false);
  assert.equal((await f.adapter.prepare(j)).prepared, true);
  assert.equal(f.openClicks(), 2);
});

test('failed parameter readback never permits filling or submission', async () => {
  const f = fixture(), j = job();
  const verbosity = f.panel.querySelector('select');
  verbosity.addEventListener('change', () => { verbosity.value = 'low'; });
  assert.equal((await f.adapter.inspect(j)).ok, true);
  assert.equal((await f.adapter.prepare(j)).prepared, false);
  assert.equal((await f.adapter.prepare(j)).code, 'DAILY_PAGE_PARAMETERS_MISMATCH');
  assert.equal((await f.adapter.fill(j)).ok, false);
  assert.equal((await f.adapter.submit(j)).ok, false);
  assert.equal(f.clicks(), 0);
});

test('parameter values reverted after event handling are rejected on the next polling call', async () => {
  const f = fixture(), j = job();
  assert.equal((await f.adapter.inspect(j)).ok, true);
  assert.equal((await f.adapter.prepare(j)).prepared, false);
  assert.equal(f.panel.querySelector('select').value, 'high');
  f.panel.querySelector('select').value = 'low'; // A later application rerender.
  assert.equal((await f.adapter.prepare(j)).code, 'DAILY_PAGE_PARAMETERS_MISMATCH');
  assert.equal((await f.adapter.fill(j)).ok, false);
  assert.equal(f.clicks(), 0);
});

test('five files including duplicates, empty and former non-whitelist formats use one FileList assignment', async () => {
  const files = [new File([], 'same.zip'), new File(['x'], 'same.zip'), new File(['y'], 'scan.pdf'),
    new File(['z'], 'clip.mp4'), new File(['w'], 'photo.jpeg', {type: 'image/jpeg'})];
  const f = fixture({clearFileList: true}), j = job({files});
  await fillReady(f, j, files);
  assert.equal(f.selections(), 1);
  assert.equal(f.strip.children.length, 5);
  assert.equal(f.fileInput.files.length, 0); // Poe may reset its picker after accepting selection.
  assert.equal((await f.adapter.setFiles(j, files)).ok, false);
  await clean(f, j);
  assert.equal(f.strip.children.length, 0); assert.equal(f.input.value, '');
});

test('sixth file, 30MB plus one and changed received sizes are rejected before file selection', async () => {
  const f = fixture(), files = [new File(['x'], 'file.bin')], j = job({files});
  const sixth = job({files: Array.from({length: 6}, () => new File([], 'same'))});
  assert.equal((await f.adapter.inspect(sixth)).code, 'DAILY_PAGE_FILES_INVALID');
  const oversized = structuredClone(j); oversized.files[0].actual_size = oversized.files[0].declared_size = 30_000_001;
  assert.equal((await f.adapter.inspect(oversized)).code, 'DAILY_PAGE_FILES_INVALID');
  await prepare(f, j);
  assert.equal((await f.adapter.setFiles(j, [new File(['xx'], 'file.bin')])).code, 'DAILY_PAGE_FILES_CHANGED');
  assert.equal(f.selections(), 0);
});

test('five actual 30,000,000-byte File objects pass the page metadata boundary together', async () => {
  // Blob parts avoid five JS byte-array copies. This checks actual File sizes,
  // not Chrome upload memory or Poe acceptance (both require a real browser).
  const contents = new Blob([new Uint8Array(30_000_000)]);
  const files = Array.from({length: 5}, (_, index) => new File([contents], `large-${index}.bin`));
  const f = fixture({candidate: true}), j = job({candidate: true, files});
  assert.equal(files.reduce((total, file) => total + file.size, 0), 150_000_000);
  await fillReady(f, j, files);
  assert.equal(f.selections(), 1);
  assert.equal((await f.adapter.ready(j)).files, 5);
  await clean(f, j);
});

test('incomplete card count, upload progress and explicit upstream error prevent any question click', async () => {
  for (const mode of ['partial', 'progress', 'error']) {
    const f = fixture({upload: false}), files = [new File(['a'], 'a.bin'), new File(['b'], 'b.bin')], j = job({files});
    await prepare(f, j); await f.adapter.setFiles(j, files); await f.adapter.fill(j);
    f.card('a.bin'); if (mode !== 'partial') f.card('b.bin');
    const notice = f.doc.createElement(mode === 'progress' ? 'progress' : 'div');
    if (mode === 'error') { notice.setAttribute('role', 'alert'); notice.textContent = 'File rejected by Poe'; }
    if (mode !== 'partial') f.strip.append(notice);
    // Notices belong to the composer, not attachment cards themselves.
    if (mode !== 'partial') f.strip.parentElement.append(notice);
    const ready = await f.adapter.ready(j);
    assert.equal(mode === 'error' ? ready.code : ready.ready,
      mode === 'error' ? 'DAILY_PAGE_UPSTREAM_ERROR' : false);
    assert.equal((await f.adapter.submit(j)).clicked, undefined);
    assert.equal(f.clicks(), 0);
    if (mode !== 'partial') {
      await f.adapter.cleanup(j); await f.adapter.cleanup(j);
      const unsettled = await f.adapter.cleanup(j);
      assert.equal(mode === 'error' ? unsettled.ok : unsettled.cleaned, false);
      assert.equal((await f.adapter.inspect({...j, task_id: 'other-user'})).code, 'DAILY_PAGE_TASK_BUSY');
      notice.remove(); // Simulate the upstream cancellation/error UI settling.
    }
    await clean(f, j);
  }
});

test('historical attachment cards do not count as composer residue or block a new batch', async () => {
  const f = fixture(), first = f.message('message-101', 'user', 'old question');
  first.insertAdjacentHTML('beforeend', '<div class="Attachments_attachments__old"><div>old.zip</div></div>');
  f.message('message-102', 'assistant', 'old answer'); f.location.href = CHAT;
  const files = [new File(['new'], 'new.zip')];
  const j = job({files, target_url: CHAT, last_question_id: 'message-101', last_answer_id: 'message-102'});
  await fillReady(f, j, files);
  assert.equal((await f.adapter.ready(j)).files, 1);
  await clean(f, j);
  assert.equal(first.querySelector('.Attachments_attachments__old').textContent, 'old.zip');
});

test('long topics use the last message pair without a ten-turn or full-history requirement', async () => {
  const f = fixture();
  for (let index = 0; index < 60; index++) f.message(`message-${100 + index}`, index % 2 ? 'assistant' : 'user', `old ${index}`);
  f.location.href = CHAT;
  const j = job({target_url: CHAT, last_question_id: 'message-158', last_answer_id: 'message-159', question: 'continue'});
  await fillReady(f, j); await f.adapter.submit(j);
  f.message('message-160', 'user', j.question); f.message('message-161', 'assistant', 'continued');
  assert.equal((await f.adapter.observe(j)).answer_id, 'message-161');
});

test('missing old mapping, extra new rows and wrong question never fall back to the latest conversation', async () => {
  const f = fixture(); f.location.href = CHAT;
  const j = job({target_url: CHAT, last_question_id: 'message-101', last_answer_id: 'message-102'});
  assert.equal((await f.adapter.inspect(j)).code, 'DAILY_PAGE_HISTORY_ANCHOR_MISSING');
  const g = fixture(), fresh = job(); await fillReady(g, fresh); await g.adapter.submit(fresh); g.location.href = CHAT;
  g.message('message-101', 'user', 'foreign question');
  assert.equal((await g.adapter.observe(fresh)).code, 'DAILY_PAGE_QUESTION_CHANGED');
  g.doc.querySelector('.Message_selectableText__fixture').textContent = fresh.question;
  g.message('message-102', 'assistant', 'answer'); g.message('message-103', 'user', 'foreign follow-up');
  assert.equal((await g.adapter.observe(fresh)).code, 'DAILY_PAGE_ANSWER_ASSOCIATION_INVALID');
});

test('pending submission still rejects changed question text or Poe URL', async () => {
  const f = fixture(), j = job(); await fillReady(f, j); await f.adapter.submit(j);
  assert.equal((await f.adapter.observe(j)).submitted, false);
  f.location.href = CHAT; const user = f.message('message-101', 'user', j.question);
  const proof = await f.adapter.observe(j);
  assert.equal(proof.submitted, true); assert.equal(proof.complete, false); assert.equal(proof.question_id, 'message-101');
  user.querySelector('.Message_selectableText__fixture').textContent='foreign question';
  assert.equal((await f.adapter.observe(j)).code, 'DAILY_PAGE_QUESTION_CHANGED');
  user.querySelector('.Message_selectableText__fixture').textContent=j.question; f.location.href = 'https://poe.com/chat/foreign12345';
  assert.equal((await f.adapter.observe(j)).code, 'DAILY_PAGE_URL_CHANGED');
});

test('a pending user row without body is not mistaken for completed submission evidence', async () => {
  const f = fixture(), j = job(); await fillReady(f, j); await f.adapter.submit(j); f.location.href = CHAT;
  const user = f.message('message-101', 'user', '', {complete: false});
  const body = user.querySelector('.Message_selectableText__fixture'); body.remove();
  assert.deepEqual(await f.adapter.observe(j), {ok: true, code: 'DAILY_PAGE_PENDING', submitted: false, complete: false});
  user.firstElementChild.append(body); body.textContent = j.question; user.setAttribute('data-complete', 'true');
  assert.equal((await f.adapter.observe(j)).submitted, true);
});

test('a completed answer cannot hide missing or replaced posted attachments', async () => {
  const files = [new File(['a'], 'same.zip'), new File(['b'], 'same.zip')];
  const f = fixture(), j = job({files}); await fillReady(f, j, files); await f.adapter.submit(j); f.location.href = CHAT;
  const user = f.message('message-101', 'user', j.question);
  let proof = await f.adapter.observe(j);
  assert.equal(proof.submitted, true); assert.equal(proof.complete, false);
  assert.equal(proof.pending_reason, 'posted_files_unconfirmed');
  f.message('message-102', 'assistant', 'An answer does not prove attachments were included.');
  proof = await f.adapter.observe(j);
  assert.equal(proof.code, 'DAILY_PAGE_POSTED_FILES_MISSING');
  assert.equal(proof.submitted, true); assert.equal(proof.question_id, 'message-101');
  assert.equal(proof.ok, false); assert.equal(proof.complete, false);
  user.insertAdjacentHTML('beforeend', '<div class="Attachments_attachments__fixture">'
    + '<a class="Attachments_attachment__fixture FileInfo_fileInfo__fixture"><div class="FileInfo_title__fixture">same.zip</div></a>'
    + '<a class="Attachments_attachment__fixture FileInfo_fileInfo__fixture"><div class="FileInfo_title__fixture">foreign.zip</div></a></div>');
  assert.equal((await f.adapter.observe(j)).code, 'DAILY_PAGE_POSTED_FILES_MISMATCH');
  user.querySelectorAll('.FileInfo_title__fixture')[1].textContent = 'same.zip';
  assert.equal((await f.adapter.observe(j)).complete, true);
});

test('posted image names are checked without image decoding, dimensions or a MIME whitelist', async () => {
  const files = [new File(['opaque synthetic bytes'], 'picture.heic', {type: 'image/heic'})];
  const f = fixture(), j = job({files}); await fillReady(f, j, files); await f.adapter.submit(j); f.location.href = CHAT;
  const user = f.message('message-101', 'user', j.question);
  user.insertAdjacentHTML('beforeend', '<div class="Attachments_attachments__fixture">'
    + '<img class="Attachments_attachment__fixture FileInfo_interactiveImage__fixture" alt="picture.heic"></div>');
  f.message('message-102', 'assistant', 'synthetic answer');
  assert.equal((await f.adapter.observe(j)).complete, true);
});

test('markdown answer text retains body content while excluding Thinking and controls', async () => {
  const f = fixture(), j = job(); await fillReady(f, j); await f.adapter.submit(j); f.location.href = CHAT;
  f.message('message-101', 'user', j.question);
  f.message('message-102', 'assistant', '<div class="MarkdownThinkingBlock_root__fixture"><button>Thinking</button><p>private thinking</p></div>'
    + '<h2>结果</h2><p><strong>蓝鲸</strong>，<a href="https://example.invalid">链接正文</a></p>'
    + '<ul><li>第一项</li><li>第二项</li></ul><pre><code>const x = 1;</code><button>Copy code</button></pre>'
    + '<table><tbody><tr><td>A</td><td>B</td></tr></tbody></table>', {html: true});
  const answer = (await f.adapter.observe(j)).answer;
  for (const text of ['结果', '蓝鲸', '链接正文', '第一项', '第二项', 'const x = 1;', 'A\tB']) assert.ok(answer.includes(text));
  for (const text of ['private thinking', 'Thinking', 'Copy code']) assert.ok(!answer.includes(text));
});

test('streaming answer or visible Stop control does not produce a completed response', async () => {
  const f = fixture(), j = job(); await fillReady(f, j); await f.adapter.submit(j); f.location.href = CHAT;
  f.message('message-101', 'user', j.question); const answer = f.message('message-102', 'assistant', 'partial', {complete: false});
  assert.equal((await f.adapter.observe(j)).complete, false);
  answer.setAttribute('data-complete', 'true');
  const stop = f.doc.createElement('button'); stop.setAttribute('aria-label', 'Stop generating'); f.doc.querySelector('main').append(stop);
  assert.equal((await f.adapter.observe(j)).complete, false);
  assert.equal((await f.adapter.cleanup(j)).code, 'DAILY_PAGE_STILL_GENERATING');
});

test('optimistic question ID is replaceable before the completed associated answer',async()=>{
  const f=fixture(),j=job();await fillReady(f,j);await f.adapter.submit(j);f.location.href=CHAT;
  const question=f.message('message-315133743','user',j.question);
  const pending=await f.adapter.observe(j);assert.equal(pending.submitted,true);assert.equal(pending.complete,false);
  question.id='message-495876787916';f.message('message-495876789964','assistant','蓝鲸');
  const final=await f.adapter.observe(j);assert.equal(final.ok,true,final.code);
  assert.equal(final.complete,true);assert.equal(final.question_id,'message-495876787916');
  question.id='message-999';assert.equal((await f.adapter.observe(j)).code,'DAILY_PAGE_QUESTION_CHANGED');
});

test('a throw after the click latch never allows a second submission', async () => {
  const f = fixture(), j = job(); await fillReady(f, j);
  f.send.click = () => { throw new Error('synthetic click uncertainty'); };
  const failed = await f.adapter.submit(j);
  assert.equal(failed.ok, false); assert.equal(failed.may_have_submitted, true);
  assert.equal((await f.adapter.submit(j)).code, 'DAILY_PAGE_SUBMIT_ALREADY_ATTEMPTED');
});

test('login, CAPTCHA and unknown dialogs stop mutations', async () => {
  for (const markup of ['<input type="password">', '<iframe title="captcha"></iframe>', '<div role="dialog">unknown</div>']) {
    const f = fixture(), j = job(); f.doc.body.insertAdjacentHTML('beforeend', markup);
    assert.equal((await f.adapter.inspect(j)).ok, false);
    assert.equal((await f.adapter.prepare(j)).ok, false); assert.equal(f.openClicks(), 0);
  }
});

test('cleanup refuses foreign text, files or unrecognized cards and cannot admit another user', async () => {
  for (const mode of ['text', 'file', 'card']) {
    const f = fixture(), j = job(); await prepare(f, j);
    if (mode === 'text') f.input.value = 'foreign draft';
    else if (mode === 'file') selected.set(f.fileInput, [new File(['foreign'], 'foreign.txt')]);
    else f.card('foreign.zip');
    const cleaned = await f.adapter.cleanup(j);
    assert.equal(cleaned.ok, false); assert.equal(cleaned.cleaned, undefined);
    assert.equal((await f.adapter.inspect({...j, task_id: 'other-user'})).code, 'DAILY_PAGE_TASK_BUSY');
  }
});

test('cleanup clears only this task draft and confirms all three composer surfaces empty', async () => {
  const f = fixture(), files = [new File(['a'], 'same.zip'), new File(['b'], 'same.zip')], j = job({files});
  await fillReady(f, j, files);
  assert.equal((await f.adapter.cleanup(j)).cleaned, false);
  assert.equal(f.strip.children.length, 1);
  assert.equal((await f.adapter.cleanup(j)).cleaned, false);
  assert.equal(f.strip.children.length, 0);
  assert.equal((await f.adapter.cleanup(j)).cleaned, true);
  assert.equal(f.input.value, ''); assert.equal(f.fileInput.files.length, 0);
  assert.equal((await f.adapter.inspect({...j, task_id: 'other-user'})).ok, true);
});

test('20,000-character question is accepted without restoring the legacy 2,000 limit', async () => {
  const f = fixture({candidate: true}), j = job({candidate: true, question: '合'.repeat(20000)});
  await fillReady(f, j);
  assert.equal(f.input.value.length, 20000);
  await clean(f, j);
  assert.equal((await f.adapter.inspect({...j, question: '合'.repeat(20001)})).code, 'DAILY_PAGE_JOB_INVALID');
});
