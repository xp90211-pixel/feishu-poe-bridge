import test from 'node:test';
import assert from 'node:assert/strict';
import {fixture} from './video_dom_fixture.mjs';
import {poeVideoDom} from '../extension/poe-video-dom.mjs';

const ENTRY='https://poe.com/Gemini-Omni-1.1-Flash';

test('the observed empty composer is inspected without clicks, draft writes or authority',()=>{
  const f=fixture(),before=document.body.innerHTML;let clicks=0;
  for(const button of document.querySelectorAll('button'))button.addEventListener('click',()=>clicks++);
  const result=poeVideoDom('guard',{});assert.equal(result.ok,true);assert.equal(result.empty_draft,true);
  assert.equal(result.native_file_count_verified,true);assert.equal(result.video_submission_allowed,false);
  assert.equal(result.video_completion_verified,false);assert.equal(clicks,0);assert.equal(f.input.value,'');
  assert.equal(document.body.innerHTML,before);
});

test('other URLs and mutation actions are rejected before page access',()=>{
  for(const url of [ENTRY+'?draft=1','https://poe.com/GPT-5.4-Nano','https://poe.com/chat/SyntheticOmni01','http://poe.com/Gemini-Omni-1.1-Flash']){
    globalThis.location={href:url};globalThis.document={get visibilityState(){throw Error('MUST_NOT_READ');}};
    assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_URL_REJECTED');
  }
  location.href=ENTRY;
  for(const [action,args] of [['submit',{}],['set-parameters',{}],['guard',{script:'SYNTHETIC'}]])
    assert.equal(poeVideoDom(action,args).code,'POE_VIDEO_DOM_ACTION_REJECTED');
});

test('wrong or duplicated model headings cannot become an Omni blank-page result',()=>{
  const f=fixture();document.querySelector('h2').textContent='GPT-5.4-Nano';assert.equal(poeVideoDom('guard',{}).ok,false);
  document.querySelector('h2').textContent='Gemini-Omni-1.1-Flash';f.add(document.querySelector('h2').outerHTML);
  assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_MODEL_UNVERIFIED');
});

test('hidden pages and iframe or modal barriers are stopped without inspecting further controls',()=>{
  fixture();Object.defineProperty(document,'visibilityState',{value:'hidden'});
  assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_PAGE_NOT_VISIBLE');
  for(const html of ['<iframe title="challenge" style="display:none"></iframe>','<div role="dialog"></div>','<div role="alertdialog"></div>']){
    const f=fixture();f.add(html);assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_PAGE_BLOCKED');
  }
});

test('known hidden privacy headings or dialogs do not impersonate visible blockers',()=>{
  const f=fixture();f.add('<div style="display:none"><h2>Privacy Preference Center</h2><div role="dialog">Closed synthetic panel</div></div>');
  assert.equal(poeVideoDom('guard',{}).ok,true);
});

test('any history row, nonempty draft or unsettled composer is rejected',()=>{
  const f=fixture();f.add('<div id="message-11">SYNTHETIC</div>');assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_BLANK_PAGE_REQUIRED');
  document.getElementById('message-11').remove();f.input.value='SYNTHETIC';assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_DRAFT_NOT_EMPTY');
  f.input.value='';f.input.parentElement.parentElement.setAttribute('data-input-is-empty','false');
  assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_DRAFT_UNSETTLED');
});

test('unknown composer children, mirrors and attachment cards do not get counted as zero',()=>{
  for(const edit of [f=>f.input.parentElement.insertAdjacentHTML('beforeend','<div>Unknown</div>'),
    f=>f.input.parentElement.lastElementChild.textContent='unknown',
    f=>f.add('<div class="ChatMessageInputAttachments_container__synthetic"></div>')]){
    const f=fixture();edit(f);assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_ATTACHMENT_STATE_UNVERIFIED');
  }
});

test('a missing, hidden-by-interface or populated FileList is unverified, never empty by default',()=>{
  for(const files of [undefined,null,{length:1,item:()=>({})},{length:0},[]]){
    const f=fixture();Object.defineProperty(f.file,'files',{value:files});
    assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_NATIVE_FILES_UNVERIFIED');
  }
});

test('extra file input, enabled send, disabled editor or duplicate composer is rejected',()=>{
  for(const edit of [f=>f.add('<input type="file" multiple>'),f=>{f.send.disabled=false;},f=>{f.input.disabled=true;},
    f=>f.add('<textarea placeholder="Message"></textarea>')]){const f=fixture();edit(f);assert.equal(poeVideoDom('guard',{}).ok,false);}
});

test('opened observed parameters report current 1080p rather than claiming the desired 360p was applied',()=>{
  fixture({panel:true});const before=document.body.innerHTML,result=poeVideoDom('parameters-read',{});
  assert.equal(result.ok,true);assert.deepEqual(result.generation,{task:'Auto',resolution:'1080p',aspect_ratio:'16:9'});
  assert.equal(result.matches_supported_generation,false);assert.equal(result.parameters_applied,false);
  assert.equal(result.cost_bound_verified,false);assert.equal(document.body.innerHTML,before);
});

test('a supported selected value can be read but does not prove an enforced spending cap',()=>{
  fixture({panel:true});const select=document.querySelectorAll('select')[1];
  select.options[0].selected=true;
  assert.equal(select.value,'360p');
  const result=poeVideoDom('parameters-read',{});assert.equal(result.ok,true,result.code);assert.equal(result.matches_supported_generation,true);
  assert.equal(result.parameters_applied,false);assert.equal(result.cost_bound_verified,false);
});

test('a panel must be uniquely linked to the exact composer opener and fully open',()=>{
  for(const edit of [f=>f.opener.setAttribute('aria-controls','different'),
    ()=>document.getElementById('synthetic-panel').setAttribute('data-status','initial'),
    f=>f.add('<div role="dialog"></div>')]){const f=fixture({panel:true});edit(f);assert.equal(poeVideoDom('parameters-read',{}).ok,false);}
});

test('parameter options, selected native value and field labels must agree with the observed schema',()=>{
  for(const edit of [()=>document.querySelector('select').insertAdjacentHTML('beforeend','<option value="unknown">Unknown</option>'),
    ()=>document.querySelector('label').textContent='Other task',
    ()=>Object.defineProperty(document.querySelector('select'),'selectedIndex',{value:2}),
    ()=>document.querySelector('select').disabled=true]){fixture({panel:true});edit();assert.equal(poeVideoDom('parameters-read',{}).ok,false);}
});

test('extra parameter inputs or contradictory aspect-ratio states are rejected',()=>{
  for(const edit of [()=>document.getElementById('synthetic-panel').insertAdjacentHTML('beforeend','<input type="text">'),
    ()=>document.querySelector('[data-value="9:16"]').setAttribute('aria-checked','true'),
    ()=>document.querySelector('[data-value="16:9"]').setAttribute('data-state','off')]){
    fixture({panel:true});edit();assert.equal(poeVideoDom('parameters-read',{}).ok,false);
  }
});

test('a manually opened parameter panel is not accepted as a closed blank-page guard',()=>{
  fixture({panel:true});assert.equal(poeVideoDom('guard',{}).code,'POE_VIDEO_PAGE_BLOCKED');
  const f=fixture();assert.equal(poeVideoDom('parameters-read',{}).code,'POE_VIDEO_PARAMETERS_PANEL_UNVERIFIED');
  assert.equal(f.input.value,'');
});
