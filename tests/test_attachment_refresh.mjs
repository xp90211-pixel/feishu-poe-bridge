import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {followupFixture} from './attachment_followup_dom_fixture.mjs';
import {poeAttachmentFollowupDom} from '../extension/attachment-followup-dom.mjs';
import {inspectAttachmentRefresh,validRefreshJob,validRefreshParams,REFRESH_ACTION,REFRESH_MODE,REFRESH_PAGE_CODE} from '../extension/attachment-refresh-browser.mjs';
import {AttachmentRefreshClient} from '../extension/attachment-refresh-client.mjs';
import {validAttachmentFollowup} from '../extension/attachment-followup-contract.mjs';
import {validDevCommand,createDevOperations} from '../extension/extension-dev-control.mjs';
import {OwnerTextClient} from '../extension/poe-text-client.mjs';
import {manifest,SAMPLE} from './attachment_answer_fixture.mjs';

function fixture(link=null){
  const f=followupFixture(link);
  const {parameters,parameter_version,...args}=f.args;
  args.question='Inspect completed attachment history only.';
  const command={id:randomUUID(),action:REFRESH_ACTION,boot_id:randomUUID(),deadline_ms:Date.now()+80000,
    params:{refresh_id:args.task_id,origin_task_id:args.attachment_followup.origin_task_id,
      review_sha256:'e'.repeat(64),tab_id:args.attachment_followup.tab_id,url:args.target_url}};
  const job={refresh_id:command.params.refresh_id,origin_task_id:command.params.origin_task_id,command_id:command.id,
    expires_ms:Date.now()+90000,review_sha256:command.params.review_sha256,tab_id:command.params.tab_id,
    old_document_id:args.attachment_followup.document_id,args};
  const calls=[];
  const api={tabs:{get:async id=>({id,url:args.target_url,status:'complete'})},scripting:{executeScript:async details=>{
    calls.push(details);
    return [{frameId:0,documentId:'new-synthetic-document',result:details.files?{ok:true}:await poeAttachmentFollowupDom('inspect',details.args[0])}];
  }}};
  return {...f,args,command,job,api,calls};
}

function pdfFixture(){
  const seed=fixture(),link=structuredClone(seed.args.attachment_followup);
  link.manifest=manifest([{...SAMPLE,name:'idle-refresh.pdf',size:1805,mime:'application/pdf'}]);
  link.ui={...link.ui,code:'POE_ATTACHMENT_ANSWER_OBSERVED_ROUNDED_SIZE',exact_metadata_match:false,rounded_size_files:1};
  return fixture(link);
}

function pngFixture(){
  const seed=fixture(),link=structuredClone(seed.args.attachment_followup);
  link.manifest=manifest([{...SAMPLE,name:'source-refresh.png',size:256,mime:'image/png',width:64,height:32}]);
  link.ui={...link.ui,code:'POE_ATTACHMENT_ANSWER_OBSERVED_PNG_THUMBNAIL',exact_metadata_match:false,
    thumbnail_files:1,png_source:{format:'poe_png_source_v1',id:'a'.repeat(64)}};
  return fixture(link);
}

test('new PNG source evidence survives new-document inspection without another file or click',async()=>{
  const f=pngFixture();assert.equal(validRefreshJob(f.job,f.command,Date.now()),true);
  // Blob URLs can change across documents; the validated CDN resource stays fixed.
  f.cards[0].setAttribute('src','blob:https://poe.com/22222222-2222-4222-8222-222222222222');
  const before=document.body.innerHTML,value=await inspectAttachmentRefresh(f.api,f.job);
  assert.deepEqual(value.attachment_evidence.ui.png_source,{format:'poe_png_source_v1',id:'a'.repeat(64)});
  assert.equal(value.document_id,'new-synthetic-document');assert.equal(document.body.innerHTML,before);
  assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});

test('legacy PNG and malformed source evidence cannot enter refresh',()=>{
  const f=pngFixture();
  for(const source of [undefined,null,{}, {format:'poe_png_source_v2',id:'a'.repeat(64)},
    {format:'poe_png_source_v1',id:'A'.repeat(64)}, {format:'poe_png_source_v1',id:'a'.repeat(64),url:'https://other.invalid'}]){
    const job=structuredClone(f.job);
    if(source===undefined)delete job.args.attachment_followup.ui.png_source;
    else job.args.attachment_followup.ui.png_source=source;
    assert.equal(validRefreshJob(job,f.command,Date.now()),false);
  }
});

for(const scenario of ['source_path','name','broken_image','pending_image','wrong_host','missing_image']){
  test('PNG refresh refuses '+scenario+' while keeping the frozen original evidence',async()=>{
    const f=pngFixture(),original=structuredClone(f.job);
    if(scenario==='source_path')f.cards[0].setAttribute('data-cdn-url','https://pfst.cf2.poecdn.net/base/image/'+'b'.repeat(64));
    if(scenario==='name')f.cards[0].setAttribute('alt','different.png');
    if(scenario==='broken_image')f.cards[0].naturalWidth=0;
    if(scenario==='pending_image')f.cards[0].complete=false;
    if(scenario==='wrong_host')f.cards[0].setAttribute('data-cdn-url','https://other.invalid/base/image/'+'a'.repeat(64));
    if(scenario==='missing_image')f.cards[0].remove();
    const before=document.body.innerHTML;
    await assert.rejects(inspectAttachmentRefresh(f.api,f.job));
    assert.equal(document.body.innerHTML,before);assert.deepEqual(f.job,original);
    assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
  });
}

test('single PDF refresh keeps its 2 kB card and immutable history with no upload or send',async()=>{
  const f=pdfFixture();assert.equal(validRefreshJob(f.job,f.command,Date.now()),true);
  const before=document.body.innerHTML,value=await inspectAttachmentRefresh(f.api,f.job);
  assert.equal(value.attachment_evidence.ui.rounded_size_files,1);
  assert.equal(value.document_id,'new-synthetic-document');
  assert.equal(document.body.innerHTML,before);assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
});

test('refresh scope rejects PNG without source evidence, another MIME and multiple files',()=>{
  const f=pdfFixture();
  for(const mime of ['image/png','application/octet-stream',null]){
    const job=structuredClone(f.job);job.args.attachment_followup.manifest.files[0].mime=mime;
    assert.equal(validRefreshJob(job,f.command,Date.now()),false);
  }
  const job=structuredClone(f.job);job.args.attachment_followup.manifest.files.push({...SAMPLE,id:'e'.repeat(32)});
  assert.equal(validRefreshJob(job,f.command,Date.now()),false);
});

for(const scenario of ['file_name','size_label','type_label','answer','missing_card']){
  test('PDF refresh refuses changed '+scenario+' before any page mutation',async()=>{
    const f=pdfFixture();
    if(scenario==='file_name')f.cards[0].querySelector('[class^="FileInfo_title__"]').textContent='different.pdf';
    if(scenario==='size_label')f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=' · 3 kB';
    if(scenario==='type_label')f.cards[0].querySelector('[class^="FileInfo_fileType__"]').textContent='TXT';
    if(scenario==='answer')f.answer.textContent='another answer';
    if(scenario==='missing_card')f.strip.replaceChildren();
    const before=document.body.innerHTML;
    await assert.rejects(inspectAttachmentRefresh(f.api,f.job));
    assert.equal(document.body.innerHTML,before);assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
  });
}

test('refresh command is fixed to one completed-origin inspection and refuses arbitrary keys or URLs',()=>{
  const f=fixture();assert.equal(validDevCommand(f.command,f.command.boot_id,Date.now()),true);
  assert.equal(validRefreshJob(f.job,f.command,Date.now()),true);
  for(const change of [{script:'anything'},{url:'https://other.invalid/'},{tab_id:true},{refresh_id:f.command.params.origin_task_id}])
    assert.equal(validRefreshParams({...f.command.params,...change}),false);
  for(const change of [{command_id:randomUUID()},{tab_id:999},{old_document_id:''},{review_sha256:'f'.repeat(64)}])
    assert.equal(validRefreshJob({...f.job,...change},f.command,Date.now()),false);
});

test('read-only refresh uses main frame once, then exact new document twice, with no clicks or file events',async()=>{
  const f=fixture();const value=await inspectAttachmentRefresh(f.api,f.job);
  assert.equal(value.document_id,'new-synthetic-document');assert.equal(value.empty_draft,true);
  assert.deepEqual(f.calls.map(c=>c.target),[{tabId:f.job.tab_id,frameIds:[0]},
    {tabId:f.job.tab_id,documentIds:['new-synthetic-document']},{tabId:f.job.tab_id,documentIds:['new-synthetic-document']}]);
  assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);assert.equal(f.input.value,'');
  assert.equal(globalThis.__feishuPoeOwnerTextV1?.[f.job.refresh_id],undefined);
});

for(const scenario of ['same_document','changed_document','subframe','multiple','missing_card','draft','changed_history','changed_url','late_page_change']){
  test('refresh refuses '+scenario+' without any write, click or selection',async()=>{
    const f=fixture(),original=f.api.scripting.executeScript;let calls=0;
    if(scenario==='missing_card')f.strip.replaceChildren();
    if(scenario==='draft')f.input.value='unsubmitted synthetic draft';
    if(scenario==='changed_history')f.answer.textContent='different answer';
    if(scenario==='changed_url')f.api.tabs.get=async id=>({id,url:'https://poe.com/chat/different123',status:'complete'});
    f.api.scripting.executeScript=async details=>{
      const values=await original(details);++calls;
      if(scenario==='same_document')values[0].documentId=f.job.old_document_id;
      if(scenario==='changed_document'&&calls===2)values[0].documentId='other-document';
      if(scenario==='subframe')values[0].frameId=1;
      if(scenario==='multiple')values.push({...values[0]});
      if(scenario==='late_page_change'&&calls===2)f.answer.textContent='changed after first inspection';
      return values;
    };
    await assert.rejects(inspectAttachmentRefresh(f.api,f.job));
    assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
  });
}

function clientFixture(scenario='success'){
  const f=fixture(),timers=new Map(),requests=[];let id=0,inspections=0,disconnected=0;
  const event=()=>{const handlers=[];return {addListener:fn=>handlers.push(fn),fire:value=>handlers.forEach(fn=>fn(value))};};
  const port={onMessage:event(),onDisconnect:event(),disconnect(){++disconnected;},postMessage(req){
    requests.push(req);
    const value={v:13,ok:true,mode:REFRESH_MODE,nonce:req.nonce,seq:req.seq,poe_send_enabled:false,file_selection_enabled:false,
      ...(req.action==='hello'?{session:'f'.repeat(32),job:f.job}:{code:REFRESH_PAGE_CODE})};
    if(scenario==='wrong_nonce')value.nonce=randomUUID();
    if(scenario==='send_enabled')value.poe_send_enabled=true;
    if(scenario==='wrong_job'&&req.action==='hello')value.job={...f.job,command_id:randomUUID()};
    if(scenario==='lost_ack'&&req.action==='observe'){queueMicrotask(()=>port.onDisconnect.fire());return;}
    queueMicrotask(()=>{port.onMessage.fire(value);if(scenario==='exit_after_reply'&&req.action==='observe')port.onDisconnect.fire();});
  }};
  const client=new AttachmentRefreshClient({chromeAPI:f.api,connect:()=>port,
    inspect:async(...args)=>{++inspections;if(scenario==='hung_page')return new Promise(()=>{});return inspectAttachmentRefresh(...args);},
    schedule:(fn,ms)=>{timers.set(++id,{fn,ms});return id;},cancel:id=>timers.delete(id)});
  return {...f,client,timers,requests,inspections:()=>inspections,disconnected:()=>disconnected};
}

for(const scenario of ['success','exit_after_reply','wrong_nonce','send_enabled','wrong_job','lost_ack']){
  test('Native refresh client handles '+scenario+' once and releases its short port',async()=>{
    const f=clientFixture(scenario),result=await f.client.inspectBound(f.command);
    assert.equal(result.ok,['success','exit_after_reply'].includes(scenario));
    assert.equal(f.client.busy,false);assert.equal(f.client.port,null);assert.equal(f.timers.size,0);
    assert.ok(f.disconnected()>=1);assert.ok(f.requests.length<=2);assert.ok(f.inspections()<=1);
    assert.equal(f.clicks(),0);assert.equal(f.fileEvents(),0);
    if(['wrong_nonce','send_enabled','wrong_job'].includes(scenario))assert.equal(f.inspections(),0);
  });
}

test('hung readonly page is bounded and can never send a late observation',async()=>{
  const f=clientFixture('hung_page'),running=f.client.inspectBound(f.command);
  for(let i=0;i<10&&!f.inspections();i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(f.inspections(),1);
  const timer=[...f.timers.values()].find(v=>v.ms===18000);assert.ok(timer);timer.fn();
  assert.equal((await running).code,'ATTACHMENT_REFRESH_INSPECTION_TIMED_OUT');
  assert.equal(f.requests.length,1);assert.equal(f.client.busy,false);
});

test('existing executor or absent permission blocks the fixed refresh operation before connection',async()=>{
  const f=fixture();let runs=0;
  f.api.permissions={contains:async()=>true};
  const ownerText={port:{}};
  const execute=createDevOperations({chromeAPI:f.api,ownerText,otherBusy:()=>false,
    attachmentRefresh:{inspectBound:async()=>{runs++;return {ok:true,code:REFRESH_PAGE_CODE};}}});
  assert.equal((await execute(f.command)).code,'DEV_EXECUTOR_BUSY');ownerText.port=null;
  f.api.permissions.contains=async()=>false;
  assert.equal((await execute(f.command)).code,'DEV_POE_PERMISSION_REQUIRED');assert.equal(runs,0);
  f.api.permissions.contains=async()=>true;assert.equal((await execute(f.command)).ok,true);assert.equal(runs,1);
});

test('new followup schema requires explicit binding fields and produces distinct page evidence',async()=>{
  const f=fixture(),link=f.args.attachment_followup;
  const next={...link,format:'attachment_text_followup_v2',capability:'poe_attachment_followup_v2',document_id:'new-synthetic-document',
    binding_id:'e'.repeat(32),binding_sha256:'f'.repeat(64),binding_generation:1};
  assert.equal(validAttachmentFollowup(next,f.args),true);
  for(const change of [{binding_id:''},{binding_generation:2},{binding_generation:true},{binding_sha256:''},{capability:'poe_attachment_followup_v1'}])
    assert.equal(validAttachmentFollowup({...next,...change},f.args),false);
  const result=await poeAttachmentFollowupDom('inspect',{...f.args,attachment_followup:next});
  assert.equal(result.ok,true);assert.equal(result.attachment_evidence.binding_id,next.binding_id);
  assert.equal(result.attachment_evidence.format,'poe_attachment_followup_v2');assert.equal(f.fileEvents(),0);
  assert.throws(()=>new OwnerTextClient({attachmentRefreshEnabled:true}),/POE_PARAMETERS_MODE_INVALID/);
});
