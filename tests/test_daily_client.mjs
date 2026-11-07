import test from 'node:test';
import assert from 'node:assert/strict';
import {DailyNativeClient} from '../extension/daily-client.mjs';

test('hello identifies the updated result-reader implementation',async()=>{
  const f=fixture();await f.client.open();
  assert.equal(f.requests[0].image_capability,'daily-image-browser-v3');
  f.client.disconnect();
});

function fixture({file=false,failAt=null,disconnectAt=null,reconnect=false,dirty=null,observeError=false,
  optimistic=false,failState='NEEDS_REVIEW',cleanupError=null,video=false,badVideoAck=null,link=false,linkRecovery=null,
  headless=false,recheck=null,delayMs=0,networkUntil=0,images=false,imageBrowser=false,prebind=false,originalDelayMs=0,transferCapability,transferAck=65536,omni12=false,seedance=false}={}) {
  const requests=[],actions=[],trace=[],tabUpdates=[],tabRemovals=[],windowCreates=[],storage={},
    sessionStorage={dailyOwnedTab:{id:7},dailyOwnedWindow:{id:4,tab_id:7}};
  let listener,onDisconnect,now=0,offered=false,frame=0,intents=0,observations=0;
  const observedAt=[];
  let imageReady=dirty?.result_wait?.state==='DELIVERING',imageCount=0;
  let resultReader={tab_id:8,window_id:9,document_id:'new-read-only-document'},closing=null;
  let loginResult={ok:true,code:'HEADLESS_LOGIN_UI_READY'};
  const mid=video?(seedance?'Seedance-2.5-EL':omni12?'Gemini-Omni-1.2-Flash':'Gemini-Omni-1.1-Flash'):images?'GPT-Image-2.6-Sunburst':'GPT-5.4-Nano',entry='https://poe.com/'+mid;
  const imageResults=[1,2].map(i=>({source_url:`https://pfst.cf2.poecdn.net/base/image/${String(i).padStart(64,'0')}?w=1024&h=1024&pmaid=12345`,width:1024,height:1024}));
  const job={task_id:'a'.repeat(32),session_id:'b'.repeat(32),model:{id:mid,url:entry,profile:video?(seedance?'seedance-25-el-video-v1':omni12?'omni-12-video-v1':'omni-video-v1'):images?'sunburst-26-image-v1':'nano'},
    target_url:entry,last_question_id:null,last_answer_id:null,question:'synthetic question',parameters:{verbosity:'low'},
    files:file?[{file_id:'f'.repeat(32),name:'x.bin',mime:'x/custom',actual_size:0,declared_size:0,complete:true}]:[]};
  let tabs=[{id:7,windowId:4,url:entry,status:'complete',incognito:false}];storage.dailyTabId=7;
  const port={onMessage:{addListener(fn){listener=fn;}},onDisconnect:{addListener(fn){onDisconnect=fn;}},disconnect(){},
    postMessage(message){
      requests.push(message);
      trace.push('native:'+message.action);
      if (message.action===disconnectAt) {queueMicrotask(onDisconnect);return;}
      let values={};
      if(message.action==='hello')values={session:'c'.repeat(32),run_id:'d'.repeat(32),dirty,link_recovery:linkRecovery,
        result_wait_available:true,result_close_available:true,image_browser_available:imageBrowser,prebind_recovery_available:prebind,
        ...(headless?{headless_required:true}:{}),...(transferCapability===undefined?{}:{transfer_capability:transferCapability})};
      if(message.action==='transfer_configure')values={chunk_bytes:transferAck};
      if(message.action==='peek')values={work_pending:!offered};
      if(message.action==='login_begin')values={check_id:'9'.repeat(32)};
      if(message.action==='login_report')values={login_ready:message.report.ok===true,shutdown_safe:false};
      if(message.action==='poll'){values={job:offered?null:job};offered=true;}
      if(message.action==='bind')values={bound:true,transfer_id:'e'.repeat(32),binding:{}};
      if(message.action==='frame')values={frame:{kind:['begin','file_end','end'][frame++]}};
      if(message.action==='prepared')values={prepared:true};
      if(message.action==='intent')values={permit:reconnect&&++intents===1?null:'e'.repeat(32)};
      if(message.action==='submitted')values={submitted:true};
      if(message.action==='wait_open')values={waiting:true};
      if(message.action==='wait_update')values={waiting:true,binding:message.binding};
      if(message.action==='wait_reader'){
        values={reader_phase:message.event==='create'?'CREATING':message.event==='refresh'?'REFRESHING':'BOUND'};
        if(['bind','refreshed'].includes(message.event))resultReader=message.reader;
      }
      if(message.action==='wait_complete'){values={complete:true};imageReady=true;}
      if(message.action==='wait_delivery'){
        closing??={version:1,reader:{phase:'NONE',document:resultReader},original:{phase:'NONE',document:null}};
        values={closing:structuredClone(closing),delivery_state:recheck==='delivery-unknown'?'UNKNOWN':imageBrowser&&imageCount<2?'PENDING':'SENT'};
      }
      if(message.action==='wait_close'){
        closing[message.role]={phase:message.stage,document:message.document};values={closing:structuredClone(closing)};
      }
      if(message.action==='image_poll')values={image_read:imageReady&&imageCount<2?{
        transfer_id:String(imageCount+1).repeat(32),job,binding:{url:'https://poe.com/chat/abcdef1234',question_id:'message-100',answer_id:'message-101'},
        position:imageCount,image:imageResults[imageCount],delivery:imageCount===0?'link':'file',borrowed:true,reader:message.reader}:null};
      if(message.action==='image_link')values={read_file:false};
      if(message.action==='image_begin')values={started:true};
      if(message.action==='image_chunk')values={received_bytes:message.offset+Buffer.from(message.data,'base64').length};
      if(message.action==='image_end')values={complete:true};
      if(message.action==='image_release'){imageCount++;values={released:true};}
      if(message.action==='wait_release')values={released:true,page_cleanup_verified:false};
      if(message.action==='wait_video_begin')values={transfer_id:'f'.repeat(32)};
      if(message.action==='wait_video_chunk')values={received_bytes:message.offset+Buffer.from(message.data,'base64').length};
      if(message.action==='wait_video_end')values={complete:true};
      if(message.action==='complete')values={complete:true};
      if(message.action==='images_complete')values={complete:true,result_type:'images'};
      if(message.action==='video_begin')values={transfer_id:badVideoAck==='video_begin'?'invalid':'f'.repeat(32)};
      if(message.action==='video_recover')values={transfer_id:message.transfer_id,read_only:true};
      if(message.action==='video_link_recover')values={transfer_id:message.transfer_id,read_only:true};
      if(message.action==='video_link')values={complete:true,result_type:'video_link'};
      if(message.action==='video_recheck_begin')values={check_id:'1'.repeat(32),deadline_ms:now+65000};
      if(message.action==='video_recheck_bind')values={bound:true};
      if(message.action==='video_recheck_incomplete')values={closed:true};
      if(message.action==='video_recheck_complete')values={complete:true};
      if(message.action==='video_recheck_status')values={delivery_state:recheck==='delivery-unknown'?'UNKNOWN':'SENT'};
      if(message.action==='video_recheck_release')values={released:true,page_cleanup_verified:false};
      if(message.action==='video_chunk')values={received_bytes:message.offset+Buffer.from(message.data,'base64').length
        +(badVideoAck==='video_chunk'?1:0)};
      if(message.action==='video_end')values={complete:badVideoAck!=='video_end'};
      if(message.action==='cleaned')values={cleaned:true};
      if(message.action==='fail')values={state:failState,prebind_recovery:prebind&&failState==='FAILED'};
      if(message.action==='prebind_release')values={released:true};
      queueMicrotask(()=>{trace.push('ack:'+message.action);listener({v:15,ok:true,seq:message.seq,...values});});
    }};
  const chrome={runtime:{lastError:null},permissions:{contains:async()=>true},
    storage:{local:{get:async key=>({[key]:storage[key]}),set:async values=>Object.assign(storage,values),remove:async key=>{delete storage[key];}},
      session:{get:async key=>({[key]:sessionStorage[key]}),set:async values=>Object.assign(sessionStorage,values),remove:async key=>{delete sessionStorage[key];}}},
    scripting:{executeScript:async()=>[{frameId:0,documentId:'Chrome-document-id',result:{present:true,task_id:job.task_id}}]},
    windows:{update:async()=>assert.fail('daily service must not restore or focus a browser window'),
      getAll:async()=>[...new Set(tabs.map(t=>t.windowId))].map(id=>({id,type:'normal'})),
      get:async id=>({id,type:'normal',incognito:false,state:'minimized',focused:false,tabs:tabs.filter(t=>t.windowId===id)}),
      create:async values=>{
        windowCreates.push(values);
        const tab=values.tabId?tabs.find(t=>t.id===values.tabId):{id:8,url:values.url,status:'complete',incognito:false};
        if(!values.tabId)tabs.push(tab);tab.windowId=5;
        return {id:5,tabs:[tab]};
      },remove:async id=>{trace.push('reader:close');if(recheck==='reader-close-unknown')throw new Error('close unknown');tabs=tabs.filter(t=>t.windowId!==id);}},
    tabs:{query:async()=>tabs,get:async id=>tabs.find(t=>t.id===id),update:async(id,values)=>{tabUpdates.push({id,...values});return Object.assign(tabs.find(t=>t.id===id),values);},
      create:async values=>{const tab={id:8,status:'complete',...values};tabs.push(tab);return tab;},
      remove:async id=>{tabRemovals.push(id);if(recheck==='original-close-unknown')throw new Error('lost close');tabs=tabs.filter(t=>t.id!==id);}}};
  const page=async(action,args,client)=>{
    actions.push(action);client.documentId='Chrome-document-id';
    trace.push('page:'+action);
    if(action===failAt)throw Object.assign(new Error('failed'),{code:'POE_TEST_FAILURE'});
    if(action==='cleanup'&&cleanupError)throw Object.assign(new Error('cleanup'),{code:cleanupError});
    if(action==='prepare')return {ok:true,prepared:true,parameters:job.parameters};
    if(action==='verify_parameters')return {ok:true,verified:true,parameters:job.parameters};
    if(action==='ready')return {ok:true,ready:true};
    if(action==='verify_video_close'||action==='verify_result_close')return {ok:true,close_safe:true,page_cleanup_verified:false};
    if(action==='observe'){
      observedAt.push(now);tabs.find(t=>t.id===client.tab).url='https://poe.com/chat/abcdef1234';
      if(now<originalDelayMs)return {ok:true,submitted:true,complete:false,
        chat_url:'https://poe.com/chat/abcdef1234',question_id:'message-100',pending_answer_id:'message-101'};
    }
    if(action==='observe'&&recheck==='late'&&now<585000)return {ok:true,submitted:false,complete:false};
    if(action==='observe'&&recheck&&!(recheck==='incomplete'&&now>=301000))return {ok:true,submitted:true,complete:false,
      chat_url:'https://poe.com/chat/abcdef1234',question_id:'message-100',pending_answer_id:'message-101',pending_reason:'video_generating'};
    if(action==='observe'&&optimistic&&++observations===1)return {ok:true,submitted:true,complete:false,
      chat_url:'https://poe.com/chat/abcdef1234',question_id:'message-315133743'};
    if(action==='observe')return {ok:!observeError,code:observeError?'POE_POSTED_FILES_CHANGED':undefined,
      submitted:true,complete:!observeError,chat_url:'https://poe.com/chat/abcdef1234',
      question_id:'message-100',answer_id:'message-101',...(video?{result_type:'video',
        video:{mime:'video/mp4',width:640,height:360,duration:3.008}}:images?{result_type:'images',images:imageResults}:{answer:'correct'})};
    if(action==='video_open')return {ok:true,declared_size:null};
    if(action==='video_link')return {ok:true,available:link,...(link?{
      url:'https://pfst.cf2.poecdn.net/base/video/synthetic-result',checked_at_ms:Date.now()}: {})};
    if(action==='link_review_init')return {ok:true,read_only:true};
    if(action==='recovery_init')return {ok:true,read_only:true};
    if(action==='video_read')return args.offset===0?{ok:true,done:false,offset:0,size:3,data:'YWJj'}:
      {ok:true,done:true,size:3};
    if(action==='cleanup')return {ok:true,cleaned:true};
    if(action==='prebind_empty')return {ok:true,code:'DAILY_PREBIND_EMPTY_VERIFIED',empty:true,read_only:true};
    if(action==='link_review_release')return {ok:true,cleaned:true};
    return {ok:true};
  };
  const makeClient=()=>new DailyNativeClient({chromeAPI:chrome,connect:()=>port,page,clock:()=>now,pause:async ms=>{now+=ms;},
    headless,loginCheck:async()=>{trace.push('login:checked');return loginResult;},
    ...(recheck?{resultCheck:options=>({
      reader:options.reader??{tab_id:8,window_id:9,document_id:'new-read-only-document'},
      open:async()=>{trace.push('reader:open');if(recheck==='create-unknown')throw new Error('creation unknown');
        tabs.push({id:8,windowId:9,url:'https://poe.com/chat/abcdef1234',status:'complete',incognito:false});
        return {tab_id:8,window_id:9,document_id:'new-read-only-document'};},
      prepareRefresh:async()=>{trace.push('reader:refresh-safe');if(!tabs.some(t=>t.id===8))throw new Error('missing reader');},
      async refresh(){this.reader={tab_id:8,window_id:9,document_id:'refreshed-'+now};return this.reader;},
      inspect:async()=>{trace.push('reader:inspect');observedAt.push(now);
        if(now<networkUntil)throw Object.assign(new Error('offline'),{code:'DAILY_RESULT_NETWORK_UNAVAILABLE'});
        if(now<delayMs||recheck==='incomplete'&&now<301000)return {ok:true,read_only:true,complete:false};
        return {ok:true,read_only:true,complete:true,available:recheck!=='file',binding:{url:'https://poe.com/chat/abcdef1234',question_id:'message-100',answer_id:'message-101'},answer:'correct',url:'https://pfst.cf2.poecdn.net/base/video/synthetic-result',checked_at_ms:Date.now(),
          video:{mime:'video/mp4',width:640,height:360,duration:10.02},...(images?{result_type:'images',images:imageResults}:{})};},
      close:async()=>{trace.push('reader:close');if(recheck==='reader-close-unknown')throw new Error('close unknown');},
      call:async(action,args)=>{
        trace.push('reader:'+action);
        if(action==='result_image_link')return {ok:true,proof:{available:true,source_url:imageResults[0].source_url,mime:'image/webp',checked_at_ms:now}};
        if(action==='result_image_open')return {ok:true,mime:'image/webp',declared_size:3};
        return ['result_video_read','result_image_read'].includes(action)?args.offset===0?{ok:true,done:false,offset:0,size:3,data:'YWJj'}:
          {ok:true,done:true,size:3}:{ok:true};
      },
    })}:{})});
  const client=makeClient();
  return {client,makeClient,setDirty:value=>{
    dirty=value;
    if(value?.result_wait){
      resultReader=value.result_wait.reader;closing=value.result_wait.closing??null;
      if(resultReader&&!['REQUESTED','CLOSED'].includes(closing?.reader.phase)&&!tabs.some(t=>t.id===resultReader.tab_id))
        tabs.push({id:resultReader.tab_id,windowId:resultReader.window_id,url:value.result_wait.binding.url,status:'complete',incognito:false});
    }
  },getClosing:()=>structuredClone(closing),setLinkRecovery:value=>{linkRecovery=value;},
    setLogin:value=>{loginResult=value;},requests,actions,trace,job,chrome,sessionStorage,tabUpdates,tabRemovals,windowCreates,observedAt,getNow:()=>now};
}

test('failed init uses two empty proofs before releasing, without selecting files or submitting',async()=>{
  const f=fixture({prebind:true,failAt:'init',failState:'FAILED',file:true});
  await f.client.open();await f.client.step();
  assert.equal(f.requests[0].prebind_capability,'daily-prebind-cleanup-v1');
  assert.equal(f.actions.filter(a=>a==='prebind_empty').length,2);
  assert.equal(f.requests.filter(r=>r.action==='prebind_release').length,1);
  assert.equal(f.requests.some(r=>['bind','frame','intent','cleaned'].includes(r.action)),false);
  assert.equal(f.actions.some(a=>['set_files','fill','submit'].includes(a)),false);
  assert.equal(f.client.job,null);assert.equal(f.client.code,'POE_TEST_FAILURE');
});

test('navigation rejection on a verified empty target releases but a previous model URL is retained',async()=>{
  for(const foreign of [false,true]){
    const f=fixture({prebind:true,failState:'FAILED'}),tab=await f.chrome.tabs.get(7);
    if(foreign)tab.url='https://poe.com/Grok-4.7';
    f.chrome.tabs.update=async()=>{throw new Error('navigation failed');};
    await f.client.open();await f.client.step();
    assert.equal(f.requests.some(r=>r.action==='prebind_release'),!foreign);
    assert.equal(f.actions.includes('submit'),false);assert.equal(f.tabRemovals.length,0);
    if(foreign)assert.notEqual(f.client.job,null);
  }
});

test('bundle injection failure can recover only after document-pinned installation and empty proof',async()=>{
  const f=fixture({prebind:true,failState:'FAILED'});f.client.page=null;
  const injections=[];let rejected=false;
  f.chrome.scripting.executeScript=async value=>{
    injections.push(value);
    if(value.files&&!rejected){rejected=true;throw new Error('temporary injection failure');}
    return [{frameId:0,documentId:'same-document',result:value.files?undefined:value.args
      ?{ok:true,code:'DAILY_PREBIND_EMPTY_VERIFIED',empty:true,read_only:true}
      :{url:f.job.target_url,legacy:false}}];
  };
  await f.client.open();await f.client.step();
  assert.equal(f.requests.filter(r=>r.action==='prebind_release').length,1);
  assert.equal(f.requests.some(r=>r.action==='bind'),false);
  assert.equal(injections.filter(x=>x.args).length,2);
  for(const value of injections.filter(x=>x.args||x.files&&x.target.documentIds))
    assert.deepEqual(value.target.documentIds,['same-document']);
});

test('reconnect retires an unbound home claim only with two unchanged empty-home document proofs',async()=>{
  for(const changed of [false,true]){
    const f=fixture({prebind:true}),tab=await f.chrome.tabs.get(7);tab.url='https://poe.com/';
    f.setDirty({task_id:f.job.task_id,tab_id:7,document_id:null,task_state:'QUEUED',job:f.job,prebind_recovery:true});
    let samples=0;
    f.chrome.scripting.executeScript=async value=>{
      samples++;
      if(samples===2)assert.deepEqual(value.target.documentIds,['home-document']);
      return [{frameId:0,documentId:changed&&samples===2?'new-document':'home-document',
        result:{ok:true,code:'DAILY_IDLE_HOME_VERIFIED'}}];
    };
    if(changed)await assert.rejects(f.client.open(),{code:'DAILY_IDLE_HOME_UNVERIFIED'});
    else await f.client.open();
    assert.equal(samples,2);assert.equal(f.requests.some(r=>r.action==='prebind_release'),!changed);
    assert.equal(f.requests.some(r=>r.action==='poll'),false);assert.equal(f.actions.length,0);
    f.client.disconnect();
  }
});

test('unbound cleanup preserves occupancy on foreign draft, window ownership change or second proof failure',async()=>{
  for(const mode of ['draft','window','second']){
    const f=fixture({prebind:true,failState:'FAILED',failAt:'init'}),page=f.client.page;let samples=0;
    f.client.page=async(action,...args)=>{
      if(action==='init'&&mode==='window')f.sessionStorage.dailyOwnedWindow={id:20,tab_id:7};
      if(action==='prebind_empty'&& (mode==='draft'||mode==='second'&&++samples===2))
        return {ok:false,code:'DAILY_PAGE_DRAFT_NOT_EMPTY'};
      return page(action,...args);
    };
    await f.client.open();await f.client.step();
    assert.equal(f.requests.some(r=>r.action==='prebind_release'),false);
    assert.notEqual(f.client.job,null);assert.equal(f.tabRemovals.length,0);
  }
});

test('lost bind or release acknowledgement never retries the original task or substitutes generic cleanup',async()=>{
  for(const disconnectAt of ['bind','prebind_release']){
    const f=fixture({prebind:true,failState:'FAILED',disconnectAt,failAt:disconnectAt==='prebind_release'?'init':null});
    await f.client.open();await f.client.step();
    assert.equal(f.requests.filter(r=>r.action===disconnectAt).length,1);
    assert.equal(f.actions.includes('submit'),false);assert.equal(f.requests.some(r=>r.action==='cleaned'),false);
    assert.notEqual(f.client.job,null);
    if(disconnectAt==='bind')assert.equal(f.actions.includes('prebind_empty'),false);
  }
});

test('a stalled prebind page read times out without releasing or retrying the task',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const f=fixture({prebind:true,failState:'FAILED'});f.client.page=null;
  let rejected=false,started=false;
  f.chrome.scripting.executeScript=async options=>{
    if(options.files&&!rejected){rejected=true;throw new Error('injection failed');}
    started=true;return new Promise(()=>{});
  };
  await f.client.open();const work=f.client.step();
  while(!started)await new Promise(resolve=>setImmediate(resolve));
  t.mock.timers.tick(10001);await work;
  assert.equal(f.requests.some(r=>r.action==='prebind_release'),false);
  assert.notEqual(f.client.job,null);assert.equal(f.client.running,false);
  assert.equal(f.requests.filter(r=>r.action==='poll').length,1);
});

test('image completion sends all bound sources through the image protocol once, never the text or video result protocol',async()=>{
  const f=fixture({images:true,file:true});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1,f.client.code);
  const messages=f.requests.filter(r=>r.action==='images_complete');
  assert.equal(messages.length,1);assert.equal(messages[0].images.length,2);
  assert.equal(f.requests.some(r=>['complete','video_begin','video_link'].includes(r.action)),false);
  assert.equal(f.actions.filter(x=>x==='submit').length,1);
  f.client.disconnect();
});

test('image reader persists image proofs and waits for unique delivery before closing both pages',async()=>{
  const f=fixture({images:true,recheck:'success'});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1,f.client.code);
  const proof=f.requests.find(r=>r.action==='wait_complete').proof;
  assert.deepEqual(Object.keys(proof).sort(),['binding','images']);assert.equal(proof.images.length,2);
  assert.ok(f.trace.indexOf('ack:wait_delivery')<f.trace.indexOf('reader:close'));
  assert.equal(f.actions.filter(x=>x==='submit').length,1);f.client.disconnect();
});

test('image browser transport uses the existing wait reader for serial link and file delivery',async()=>{
  const f=fixture({images:true,recheck:'success',imageBrowser:true});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1,f.client.code);
  assert.equal(f.requests.filter(x=>x.action==='wait_complete').length,1);
  assert.equal(f.requests.filter(x=>x.action==='image_release').length,2);
  assert.ok(f.requests.filter(x=>x.action==='image_release').every(x=>x.closed===false));
  assert.equal(f.trace.filter(x=>x==='reader:result_image_link').length,1);
  assert.equal(f.trace.filter(x=>x==='reader:result_image_open').length,1);
  assert.equal(f.trace.filter(x=>x==='reader:open').length,1);
  assert.equal(f.trace.filter(x=>x==='reader:close').length,1);
  assert.ok(f.trace.lastIndexOf('ack:image_release')<f.trace.indexOf('reader:close'));
  assert.equal(f.actions.filter(x=>x==='submit').length,1);f.client.disconnect();
});

test('committed image delivery reconnects with the same pair and does not repeat completion or submission',async()=>{
  const f=fixture({images:true,recheck:'success',imageBrowser:true});
  const binding={url:'https://poe.com/chat/abcdef1234',question_id:'message-100',answer_id:'message-101'};
  const images=[1,2].map(i=>({source_url:`https://pfst.cf2.poecdn.net/base/image/${String(i).padStart(64,'0')}?w=1024&h=1024&pmaid=12345`,width:1024,height:1024}));
  (await f.chrome.tabs.get(7)).url=binding.url;
  // A fresh client receives the durable DELIVERING record from hello.
  f.setDirty({task_id:f.job.task_id,task_state:'SUCCEEDED',tab_id:7,document_id:'Chrome-document-id',
    result_wait:{state:'DELIVERING',job:f.job,binding,proof:{binding,images},
      reader:{window_id:9,tab_id:8,document_id:'new-read-only-document'},original:{tab_id:7,document_id:'Chrome-document-id'}}});
  const request=f.client.request.bind(f.client);
  f.client.request=async(action,fields)=>{
    const result=await request(action,fields);
    // The live backend resumes these two output records after hello.
    if(action==='image_poll'&&!result.image_read){
      const i=f.requests.filter(x=>x.action==='image_release').length;
      if(i<2)result.image_read={transfer_id:String(i+1).repeat(32),job:f.job,binding,position:i,image:images[i],
        delivery:i===0?'link':'file',borrowed:true,reader:fields.reader};
    }
    return result;
  };
  await f.client.open();assert.equal(f.client.completed,1,f.client.code);
  assert.equal(f.requests.some(x=>['wait_complete','intent','complete','images_complete'].includes(x.action)),false);
  assert.equal(f.actions.includes('submit'),false);assert.equal(f.requests.filter(x=>x.action==='image_release').length,2);
  assert.equal(f.trace.includes('reader:open'),false);f.client.disconnect();
});

async function committedDelivery(options={},readerPhase='NONE',originalPhase='NONE'){
  const f=fixture({recheck:'success',...options});
  const binding={url:'https://poe.com/chat/abcdef1234',question_id:'message-100',answer_id:'message-101'};
  const reader={window_id:9,tab_id:8,document_id:'new-read-only-document'};
  const original={window_id:4,tab_id:7,document_id:'Chrome-document-id'};
  const closing={version:1,reader:{phase:readerPhase,document:reader},
    original:{phase:originalPhase,document:originalPhase==='NONE'?null:original}};
  (await f.chrome.tabs.get(7)).url=binding.url;
  const dirty={task_id:f.job.task_id,task_state:'SUCCEEDED',tab_id:7,document_id:original.document_id,
    result_wait:{state:'DELIVERING',job:f.job,binding,reader,original,closing}};
  f.setDirty(dirty);
  return {...f,dirty,reader,original,binding};
}

test('committed text and video delivery resumes without re-reading answers or downloading',async()=>{
  for(const video of [false,true]){
    const f=await committedDelivery({video});await f.client.open();
    assert.equal(f.client.completed,1,f.client.code);
    assert.equal(f.trace.includes('reader:inspect'),false);
    assert.equal(f.requests.some(r=>['wait_complete','wait_video_begin','intent','complete','video_begin'].includes(r.action)),false);
    assert.equal(f.actions.some(a=>['fill','submit','video_open'].includes(a)),false);
    assert.deepEqual(f.requests.filter(r=>r.action==='wait_close').map(r=>[r.role,r.stage]),[
      ['reader','PREPARED'],['reader','REQUESTED'],['reader','CLOSED'],
      ['original','PREPARED'],['original','REQUESTED'],['original','CLOSED']]);
    f.client.disconnect();
  }
});

test('Host close requests with already absent pages resume only confirmation and release',async()=>{
  for(const [readerPhase,originalPhase] of [['REQUESTED','NONE'],['CLOSED','REQUESTED'],['CLOSED','CLOSED']]){
    const f=await committedDelivery({},readerPhase,originalPhase);
    if(originalPhase!=='NONE'){await f.chrome.tabs.remove(7);f.tabRemovals.length=0;}
    await f.client.open();assert.equal(f.client.completed,1);
    assert.equal(f.trace.includes('reader:close'),false);
    assert.equal(f.tabRemovals.length,originalPhase==='NONE'?1:0);
    assert.equal(f.requests.filter(r=>r.action==='wait_release').length,1);
    f.client.disconnect();
  }
});

test('REQUESTED persisted before remove still closes a freshly verified owned page on recovery',async()=>{
  for(const role of ['reader','original']){
    const f=await committedDelivery({},role==='reader'?'REQUESTED':'CLOSED',role==='original'?'REQUESTED':'NONE');
    if(role==='reader')await f.chrome.tabs.create({id:8,windowId:9,url:f.binding.url,incognito:false});
    await f.client.open();assert.equal(f.client.completed,1,f.client.code);
    assert.equal(f.trace.filter(x=>x==='reader:close').length,role==='reader'?1:0);
    assert.equal(f.tabRemovals.filter(id=>id===7).length,1);
    assert.equal(f.requests.filter(r=>r.action==='wait_close'&&r.role===role&&r.stage==='REQUESTED').length,1);
    assert.equal(f.requests.some(r=>r.action==='wait_complete'),false);f.client.disconnect();
  }
});

test('missing reader without requested close and an altered original document never release',async()=>{
  for(const scenario of ['reader-missing','original-foreign']){
    const f=await committedDelivery({},scenario==='reader-missing'?'PREPARED':'CLOSED',scenario==='original-foreign'?'REQUESTED':'NONE');
    if(scenario==='reader-missing'){await f.chrome.windows.remove(9);f.trace.length=0;}
    else f.client.page=async()=>{throw Object.assign(new Error('changed'),{code:'DAILY_DOCUMENT_CHANGED'});};
    await assert.rejects(f.client.open());
    assert.equal(f.requests.some(r=>r.action==='wait_release'),false);
    assert.equal(f.trace.includes('reader:close'),false);assert.equal(f.tabRemovals.length,0);f.client.disconnect();
  }
});

test('lost close intent acknowledgement keeps the page and resumes its one safe close',async()=>{
  const f=await committedDelivery(),request=f.client.request.bind(f.client);let dropped=false;
  f.client.request=async(action,fields)=>{
    const reply=await request(action,fields);
    if(!dropped&&action==='wait_close'&&fields.stage==='REQUESTED'){
      dropped=true;f.client.disconnect();throw Object.assign(new Error('lost ack'),{code:'DAILY_NATIVE_DISCONNECTED'});
    }
    return reply;
  };
  await assert.rejects(f.client.open());assert.equal(f.trace.includes('reader:close'),false);
  f.dirty.result_wait.closing=f.getClosing();f.setDirty(f.dirty);
  const next=f.makeClient();await next.open();assert.equal(next.completed,1);
  assert.equal(f.trace.filter(x=>x==='reader:close').length,1);
  assert.equal(f.requests.some(r=>r.action==='wait_complete'),false);next.disconnect();
});

test('a foreign tab added while Native close acknowledgement is pending blocks window removal',async()=>{
  const f=await committedDelivery(),request=f.client.request.bind(f.client);
  const factory=f.client.resultCheck;
  f.client.resultCheck=options=>{
    const reader=factory(options),prepare=reader.prepareRefresh;
    reader.prepareRefresh=async()=>{
      await prepare();
      if((await f.chrome.tabs.query({})).filter(t=>t.windowId===9).length!==1)
        throw Object.assign(new Error('mixed window'),{code:'DAILY_WAIT_READER_CHANGED'});
    };return reader;
  };
  f.client.request=async(action,fields)=>{
    const reply=await request(action,fields);
    if(action==='wait_close'&&fields.role==='reader'&&fields.stage==='REQUESTED')
      await f.chrome.tabs.create({id:99,windowId:9,url:'https://example.com'});
    return reply;
  };
  await assert.rejects(f.client.open(),{code:'DAILY_WAIT_READER_CHANGED'});
  assert.equal(f.trace.includes('reader:close'),false);assert.equal(f.requests.some(r=>r.action==='wait_release'),false);
  f.client.disconnect();
});

test('lost release acknowledgement leaves no new result request or duplicate close on next hello',async()=>{
  const f=await committedDelivery({},'CLOSED','CLOSED');await f.chrome.tabs.remove(7);f.tabRemovals.length=0;
  const request=f.client.request.bind(f.client);
  f.client.request=async(action,fields)=>{
    const reply=await request(action,fields);
    if(action==='wait_release'){
      f.setDirty(null);f.client.disconnect();throw Object.assign(new Error('lost ack'),{code:'DAILY_NATIVE_DISCONNECTED'});
    }
    return reply;
  };
  await assert.rejects(f.client.open());const next=f.makeClient();await next.open();
  assert.equal(f.requests.filter(r=>r.action==='wait_release').length,1);
  assert.equal(f.requests.some(r=>r.action==='wait_complete'),false);
  assert.equal(f.tabRemovals.length,0);assert.equal(f.trace.includes('reader:close'),false);next.disconnect();
});

test('headless checks login before claim and never creates new login pages during idle polling',async()=>{
  const f=fixture({headless:true,file:true});
  await f.client.open();
  assert.equal(f.requests.some(r=>r.action==='poll'),false);
  await f.client.step();
  assert.equal(f.client.completed,1);
  assert.ok(f.trace.lastIndexOf('ack:login_report')<f.trace.indexOf('native:poll'));
  assert.equal(f.trace.filter(x=>x==='login:checked').length,2);
  await f.client.step();await f.client.step();
  assert.equal(f.trace.filter(x=>x==='login:checked').length,2);
  assert.equal(f.actions.filter(x=>x==='submit').length,1);
  f.client.disconnect();
});

test('stale original result is read once in a distinct document and closed only after original reply SENT',async()=>{
  const f=fixture({video:true,recheck:'success'});await f.client.open();await f.client.step();
  assert.equal(f.client.code,'DAILY_READY');assert.equal(f.client.completed,1);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.equal(f.requests.filter(r=>r.action==='wait_reader'&&r.event==='create').length,1);
  assert.equal(f.requests.some(r=>['submitted','video_begin','video_link','cleaned'].includes(r.action)),false);
  assert.ok(f.trace.indexOf('ack:wait_complete')<f.trace.indexOf('reader:close'));
  assert.deepEqual(f.tabRemovals,[7]);assert.equal(f.sessionStorage.dailyOwnedTab,undefined);f.client.disconnect();
});

test('every model and attachments continue beyond 600 and 1800 seconds with backoff and one reader',async()=>{
  for(const profile of ['nano','claude-fable-v1','gemini-flash-v1','grok-v1','muse-v1','omni-video-v1','omni-video-v2','omni-12-video-v1','seedance-25-el-video-v1',
    'grok-47-v1','astra-v1','claude-opus-v1','sunburst-image-v1','sunburst-26-image-v1']){
    const f=fixture({video:profile.startsWith('omni')||profile.startsWith('seedance'),seedance:profile.startsWith('seedance'),omni12:profile==='omni-12-video-v1',images:profile.startsWith('sunburst'),file:true,recheck:'long',delayMs:3700000});
    f.job.model.profile=profile;
    await f.client.open();await f.client.step();
    assert.equal(f.client.completed,1,profile);assert.ok(f.getNow()>3700000);
    assert.equal(f.actions.filter(a=>a==='submit').length,1);
    assert.equal(f.requests.filter(r=>r.action==='wait_complete').length,1);
    assert.equal(f.requests.filter(r=>r.action==='wait_reader'&&r.event==='create').length,1);
    const reads=f.trace.filter(a=>a==='reader:inspect').length;
    assert.ok(reads>=700&&reads<760); // healthy polling is bounded at five seconds
    assert.ok(f.requests.filter(r=>r.action==='ping').length>1000);
    f.client.disconnect();
  }
});

test('healthy text image and video completion at 65s is confirmed within six seconds',async()=>{
  for(const kind of ['text','images','video']){
    const f=fixture({originalDelayMs:65000,images:kind==='images',video:kind==='video',link:true});
    await f.client.open();await f.client.step();
    assert.equal(f.client.completed,1,kind);
    assert.equal(f.actions.filter(a=>a==='submit').length,1);
    const complete=f.observedAt.filter(t=>t>=65000);
    assert.equal(complete.length,3);assert.equal(complete[2]-complete[0],1000);
    // Video delivery also rechecks its link; measure completion detection,
    // not subsequent upload/link validation or page cleanup time.
    assert.ok(complete[2]>=66000&&complete[2]<=71000,`${kind}: ${complete[2]}`);
    f.client.disconnect();
  }
});

test('network backoff reaches 30s then successful reads return to at most 5s',async()=>{
  const f=fixture({recheck:'network',networkUntil:240000,delayMs:300000});
  await f.client.open();await f.client.step();
  const gaps=f.observedAt.slice(1).map((t,i)=>[t,t-f.observedAt[i]]);
  assert.ok(gaps.some(([t,gap])=>t<240000&&gap>20000));
  assert.ok(gaps.filter(([t])=>t>275000).every(([,gap])=>gap<=5000));
  assert.equal(f.client.completed,1);assert.equal(f.actions.filter(a=>a==='submit').length,1);
  f.client.disconnect();
});

test('a stale-page video without a usable link streams the original reader result once',async()=>{
  const f=fixture({video:true,recheck:'file'});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1);assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.equal(f.requests.filter(r=>r.action==='wait_video_begin').length,1);
  assert.equal(f.requests.filter(r=>r.action==='wait_video_chunk').length,1);
  assert.equal(f.requests.filter(r=>r.action==='wait_video_end').length,1);
  assert.equal(f.requests.some(r=>r.action==='wait_complete'),false);
  assert.ok(f.trace.indexOf('ack:wait_video_end')<f.trace.indexOf('reader:close'));f.client.disconnect();
});

test('a reader loading its app waits, while explicit upstream failure ends only the current task',async()=>{
  for(const code of ['DAILY_PAGE_LOADING','DAILY_PAGE_UPSTREAM_FAILED']){
    const f=fixture({recheck:'success'}),factory=f.client.resultCheck;let reads=0;
    f.client.resultCheck=options=>{const checker=factory(options),inspect=checker.inspect;
      checker.inspect=async()=>{if(reads++<2)throw Object.assign(new Error(code),{code});return inspect();};return checker;};
    await f.client.open();await f.client.step();
    assert.equal(f.actions.filter(a=>a==='submit').length,1);
    assert.equal(f.client.completed,code==='DAILY_PAGE_LOADING'?1:0);
    assert.equal(f.requests.filter(r=>r.action==='fail').length,code==='DAILY_PAGE_LOADING'?0:1);f.client.disconnect();
  }
});

test('temporary page network failures wait and resume original result only',async()=>{
  const f=fixture({recheck:'network',networkUntil:900000});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1);assert.ok(f.getNow()>=900000);
  assert.ok(f.requests.some(r=>r.action==='wait_update'&&r.state==='NETWORK'));
  assert.equal(f.actions.filter(a=>a==='submit').length,1);f.client.disconnect();
});

test('unknown creation, receipt or close never releases or repeats a question',async()=>{
  for(const recheck of ['create-unknown','delivery-unknown','reader-close-unknown','original-close-unknown']){
    const f=fixture({video:true,recheck,failState:recheck==='create-unknown'?'NEEDS_REVIEW':'SUCCEEDED'});
    await f.client.open();await f.client.step();
    assert.equal(f.client.running,false,recheck);assert.equal(f.client.completed,0,recheck);
    assert.equal(f.actions.filter(a=>a==='submit').length,1);
    assert.equal(f.requests.some(r=>['wait_release','cleaned'].includes(r.action)),false);
  }
});

test('lost result completion acknowledgement cannot repeat an answer or close resources',async()=>{
  const f=fixture({video:true,recheck:'success',disconnectAt:'wait_complete'});
  await f.client.open();await f.client.step();assert.equal(f.client.running,false);
  assert.deepEqual(f.tabRemovals,[]);assert.equal(f.requests.filter(r=>r.action==='wait_complete').length,1);
  assert.equal(f.trace.includes('reader:close'),false);
});

test('late verified submission does not acquire a new total answer deadline',async()=>{
  const f=fixture({video:true,recheck:'late',delayMs:1900000});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1);assert.ok(f.getNow()>1900000);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);f.client.disconnect();
});

test('failed headless login preserves unclaimed work without touching task pages or submitting',async()=>{
  const f=fixture({headless:true});await f.client.open();
  f.setLogin({ok:false,code:'HEADLESS_LOGIN_REQUIRED'});
  await assert.rejects(f.client.step(),{code:'DAILY_POE_LOGIN_NOT_READY'});
  assert.equal(f.client.loginPaused,true);
  assert.equal(f.requests.some(r=>['poll','fail','intent'].includes(r.action)),false);
  assert.deepEqual(f.actions,[]);assert.deepEqual(f.tabUpdates,[]);
  assert.deepEqual(f.windowCreates,[]);assert.equal(f.client.running,false);
});

test('a headless-only hello cannot be accepted by an ordinary client',async()=>{
  const f=fixture({headless:true});f.client.headless=false;
  await assert.rejects(f.client.open(),{code:'DAILY_BROWSER_MODE_CHANGED'});
  assert.equal(f.requests.length,1);f.client.disconnect();
});

test('a lost failure-report acknowledgement cannot reset the persisted headless stop',async()=>{
  const f=fixture({headless:true,disconnectAt:'login_report'});
  f.setLogin({ok:false,code:'HEADLESS_LOGIN_CHALLENGE'});
  await assert.rejects(f.client.open());
  assert.equal(f.sessionStorage.dailyHeadlessPaused,true);
  assert.equal(f.requests.some(r=>r.action==='poll'),false);
  assert.deepEqual(f.actions,[]);f.client.disconnect();
});

test('available original link completes without GET, chunks, uploads or an ordinary text answer',async()=>{
  const f=fixture({video:true,link:true});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1);
  assert.ok(f.trace.indexOf('ack:video_begin')<f.trace.indexOf('page:video_link'));
  assert.ok(f.trace.indexOf('ack:video_link')<f.trace.indexOf('page:cleanup'));
  assert.equal(f.requests.filter(r=>r.action==='video_link').length,1);
  assert.equal(f.actions.some(a=>['video_open','video_read'].includes(a)),false);
  assert.equal(f.requests.some(r=>['video_chunk','video_end','complete'].includes(r.action)),false);
  f.client.disconnect();
});

test('unknown link ACK or invalid link result cannot fall back to another transfer',async()=>{
  for(const disconnectAt of ['video_link',null]) {
    const f=fixture({video:true,link:true,disconnectAt});
    if(!disconnectAt){const page=f.client.page;f.client.page=async(...args)=>args[0]==='video_link'?{ok:true,available:null}:page(...args);}
    await f.client.open();await f.client.step();
    assert.equal(f.client.completed,0);assert.equal(f.actions.includes('video_open'),false);
    assert.equal(f.actions.filter(a=>a==='submit').length,1);f.client.disconnect();
  }
});

test('explicit existing-link review has no generation or file fallback, even if HEAD unavailable',async()=>{
  for(const link of [true,false]) {
    const f=await recoveryFixture({link});f.dirty.task_state='SUCCEEDED';
    f.setDirty(null);f.setLinkRecovery(f.dirty);
    if(link)await f.client.open();else await assert.rejects(f.client.open(),{code:'DAILY_VIDEO_LINK_UNAVAILABLE'});
    assert.equal(f.actions.some(a=>['submit','video_open','video_read','video_abort','set_files'].includes(a)),false);
    assert.equal(f.requests.some(r=>['poll','intent','submitted','video_begin','video_chunk','video_end'].includes(r.action)),false);
    assert.equal(f.actions.filter(a=>a==='video_link').length,1);f.client.disconnect();
    assert.ok(f.trace.indexOf('page:link_review_init')<f.trace.indexOf('native:video_link_recover'));
  }
});

test('link input preflight failures consume no HEAD claim and run no fallback',async()=>{
  const f=await recoveryFixture({link:true,failAt:'link_review_init'});f.dirty.task_state='SUCCEEDED';
  f.setDirty(null);f.setLinkRecovery(f.dirty);await assert.rejects(f.client.open());
  assert.equal(f.requests.some(r=>['video_link_recover','video_link','fail'].includes(r.action)),false);
  assert.equal(f.actions.some(a=>['video_link','video_open','video_read','submit'].includes(a)),false);
  f.client.disconnect();
});

test('lost link claim ACK releases only the already-bound empty read-only page, without HEAD',async()=>{
  const f=await recoveryFixture({link:true,disconnectAt:'video_link_recover'});f.dirty.task_state='SUCCEEDED';
  f.setDirty(null);f.setLinkRecovery(f.dirty);await assert.rejects(f.client.open());
  assert.equal(f.actions.includes('link_review_release'),true);
  assert.equal(f.actions.some(a=>['video_link','video_open','submit'].includes(a)),false);
  assert.equal(f.client.job,null);f.client.disconnect();
});

test('explicit link review restores a moved idle cursor only after original document and page proof',async()=>{
  for(const mode of ['fresh','unowned','foreign-owner','owned-other','new-document','draft','file-recovery']){
    const f=await recoveryFixture({link:true,failAt:mode==='draft'?'link_review_init':null});
    if(mode!=='file-recovery'){f.dirty.task_state='SUCCEEDED';f.setDirty(null);f.setLinkRecovery(f.dirty);}
    delete f.sessionStorage.dailyOwnedTab;
    if(mode==='owned-other')f.sessionStorage.dailyOwnedTab={id:8};
    await f.chrome.storage.local.set({dailyTabId:8});
    f.chrome.scripting.executeScript=async()=>[{frameId:0,
      documentId:mode==='new-document'?'replacement-document':'Chrome-document-id',
      result:mode==='foreign-owner'?{present:true,task_id:'other-task'}:{present:mode==='unowned',task_id:null}}];
    const originalPage=f.client.page;
    f.client.page=async(...args)=>{
      if(args[0]==='link_review_init')assert.equal((await f.chrome.storage.local.get('dailyTabId')).dailyTabId,8);
      return originalPage(...args);
    };
    if(['fresh','unowned'].includes(mode)){
      await f.client.open();assert.equal((await f.chrome.storage.local.get('dailyTabId')).dailyTabId,7);
      assert.deepEqual(f.sessionStorage.dailyOwnedTab,{id:7});assert.equal(f.client.completed,1);
      assert.equal(f.actions.filter(a=>a==='video_link').length,1);
    } else {
      await assert.rejects(f.client.open());assert.equal((await f.chrome.storage.local.get('dailyTabId')).dailyTabId,8);
      assert.equal(f.requests.some(r=>['video_link_recover','video_recover','video_link'].includes(r.action)),false);
    }
    assert.equal(f.tabUpdates.length,0);assert.equal(f.tabRemovals.length,0);
    assert.equal(f.windowCreates.length,0);
    assert.equal(f.actions.some(a=>['video_open','video_read','submit','set_files'].includes(a)),false);
    f.client.disconnect();
  }
});

test('video generation is durable before one download and every chunk is acknowledged before another read',async()=>{
  const f=fixture({video:true});await f.client.open();await f.client.step();
  assert.equal(f.client.completed,1);assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.ok(f.trace.indexOf('ack:video_begin')<f.trace.indexOf('page:video_open'));
  assert.ok(f.trace.indexOf('ack:video_chunk')<f.trace.lastIndexOf('page:video_read'));
  assert.ok(f.trace.indexOf('ack:video_end')<f.trace.indexOf('page:cleanup'));
  assert.equal(f.requests.some(r=>r.action==='complete'),false);
  assert.equal(f.requests.filter(r=>r.action==='video_begin').length,1);
  assert.equal(f.requests.find(r=>r.action==='video_begin').declared_size,null);
  assert.equal(f.requests.find(r=>r.action==='video_chunk').document_id,'Chrome-document-id');
  f.client.disconnect();
});

async function recoveryFixture(options={}) {
  const f=fixture({video:true,...options}),url='https://poe.com/chat/abcdef1234';
  await f.chrome.tabs.update(7,{url});f.tabUpdates.length=0;
  const dirty={task_id:f.job.task_id,tab_id:7,document_id:'Chrome-document-id',task_state:'NEEDS_REVIEW',job:f.job,
    recovery:{transfer_id:'8'.repeat(32),binding:{url,question_id:'message-100',answer_id:'message-101'}}};
  f.setDirty(dirty);return {...f,dirty};
}

test('explicit video recovery only reads same original document and never polls or submits',async()=>{
  const f=await recoveryFixture();await f.client.open();
  assert.equal(f.client.completed,1);assert.equal(f.requests[0].recovery_capability,'omni-result-recovery-v1');
  assert.ok(f.trace.indexOf('ack:video_recover')<f.trace.indexOf('page:recovery_init'));
  assert.ok(f.trace.indexOf('page:recovery_init')<f.trace.indexOf('page:video_open'));
  assert.equal(f.actions.filter(a=>a==='video_open').length,1);
  assert.equal(f.requests.some(r=>['poll','bind','frame','prepared','intent','submitted','video_begin'].includes(r.action)),false);
  assert.equal(f.actions.some(a=>['init','fill','prepare','set_files','submit'].includes(a)),false);
  assert.equal(f.tabUpdates.length,0);assert.equal(f.tabRemovals.length,0);f.client.disconnect();
});

test('recovery failures consume no second read and preserve dirty unverified drafts',async()=>{
  for(const failAt of ['recovery_init','video_open','video_read']) {
    const f=await recoveryFixture({failAt,cleanupError:'DAILY_PAGE_FOREIGN_DRAFT'});
    await assert.rejects(f.client.open());
    assert.equal(f.requests.filter(r=>r.action==='video_recover').length,1);
    assert.equal(f.actions.filter(a=>a==='video_open').length,failAt==='recovery_init'?0:1);
    assert.equal(f.requests.some(r=>['intent','video_begin','video_end','cleaned'].includes(r.action)),false);
    assert.equal(f.tabRemovals.length,0);
    delete f.dirty.recovery;
    const reconnect=f.makeClient();await assert.rejects(reconnect.open(),/DAILY_EXECUTOR_CLEANUP_REQUIRED/);
    reconnect.disconnect();
    assert.equal(f.requests.filter(r=>r.action==='video_recover').length,1);
  }
});

test('recovery rejects wrong tab, document or existing page owner before consuming the read',async()=>{
  for(const mode of ['tab','document','owner']) {
    const f=await recoveryFixture();
    if(mode==='tab')await f.chrome.tabs.update(7,{url:'https://poe.com/chat/otherChat123'});
    if(mode==='document')f.dirty.document_id='other-document';
    if(mode==='owner')f.chrome.scripting.executeScript=async()=>[{frameId:0,documentId:'Chrome-document-id',result:{task_id:'other'}}];
    await assert.rejects(f.client.open());f.client.disconnect();
    assert.equal(f.requests.some(r=>r.action==='video_recover'),false);
    assert.equal(f.actions.includes('video_open'),false);
  }
});

test('explicit recovery after extension reload requires original document and full page proof before restoring ownership',async()=>{
  for(const mode of ['restored','new-document','different-owner','draft']) {
    const f=await recoveryFixture({failAt:mode==='draft'?'recovery_init':null});
    delete f.sessionStorage.dailyOwnedTab;
    f.chrome.scripting.executeScript=async()=>[{frameId:0,
      documentId:mode==='new-document'?'replacement-document':'Chrome-document-id',
      result:mode==='different-owner'?{present:true,task_id:'other-task'}:{present:false,task_id:null}}];
    if(mode==='restored') {
      await f.client.open();assert.deepEqual(f.sessionStorage.dailyOwnedTab,{id:7});
      assert.equal(f.client.completed,1);assert.equal(f.actions.filter(a=>a==='video_open').length,1);
    } else {
      await assert.rejects(f.client.open());assert.equal(f.sessionStorage.dailyOwnedTab,undefined);
      assert.equal(f.actions.includes('video_open'),false);
    }
    assert.equal(f.tabUpdates.length,0);f.client.disconnect();
  }
});

test('reference job negotiates support and verifies upload parameters before Native intent',async()=>{
  for(const profile of ['omni-video-v1','omni-video-v2','omni-12-video-v1','seedance-25-el-video-v1']) {
    const f=fixture({video:true,file:true,omni12:profile==='omni-12-video-v1',seedance:profile.startsWith('seedance')});f.job.model.profile=profile;
    await f.client.open();await f.client.step();
    assert.equal(f.requests[0].reference_capability,'omni-reference-v1');
    assert.ok(f.trace.indexOf('page:set_files')<f.trace.indexOf('page:verify_parameters'));
    assert.ok(f.trace.indexOf('page:verify_parameters')<f.trace.indexOf('native:prepared'));
    assert.ok(f.trace.indexOf('ack:intent')<f.trace.indexOf('page:submit'));
    assert.equal(f.requests.filter(r=>r.action==='video_begin').length,1);assert.equal(f.client.completed,1);
    f.client.disconnect();
  }
});

test('reference parameter or upload failure never falls back to text or calls video generation',async()=>{
  for(const failAt of ['set_files','ready','verify_parameters']) {
    const f=fixture({video:true,file:true,failAt,failState:'FAILED'});
    await f.client.open();await f.client.step();
    assert.equal(f.client.code,'POE_TEST_FAILURE');assert.equal(f.client.completed,0);
    assert.equal(f.requests.some(r=>['intent','video_begin','complete'].includes(r.action)),false);
    assert.equal(f.actions.includes('submit'),false);assert.equal(f.actions.filter(a=>a==='set_files').length,1);
  }
});

test('known generated download failure releases a verified empty page while preserving review',async()=>{
  for(const failAt of ['video_open','video_read']){
    const f=fixture({video:true,failAt});await f.client.open();await f.client.step();
    assert.equal(f.client.code,'POE_TEST_FAILURE');assert.equal(f.client.completed,0);
    assert.equal(f.actions.filter(a=>a==='video_abort').length,1);
    assert.ok(f.trace.indexOf('page:video_abort')<f.trace.indexOf('native:fail'));
    assert.ok(f.trace.indexOf('ack:fail')<f.trace.indexOf('page:cleanup'));
    assert.equal(f.requests.filter(r=>r.action==='cleaned').length,1);
    assert.equal(f.requests.some(r=>r.action==='video_end'),false);
    assert.equal(f.requests.filter(r=>r.action==='video_begin').length,1);
    assert.equal(f.actions.filter(a=>a==='submit').length,1);
  }
});

test('lost video begin, chunk or end acknowledgement aborts but never re-fetches or repeats generation',async()=>{
  for(const disconnectAt of ['video_begin','video_chunk','video_end']){
    const f=fixture({video:true,disconnectAt});await f.client.open();await f.client.step();
    assert.equal(f.client.completed,0);assert.equal(f.client.running,false);
    assert.equal(f.actions.filter(a=>a==='submit').length,1);
    assert.equal(f.actions.filter(a=>a==='video_open').length,disconnectAt==='video_begin'?0:1);
    assert.equal(f.actions.filter(a=>a==='video_abort').length,1);
    assert.equal(f.requests.filter(r=>r.action===disconnectAt).length,1);
    assert.equal(f.requests.some(r=>r.action==='cleaned'),false);
  }
});

test('failed abort or unverified cleanup keeps the dirty video binding and initial failure',async()=>{
  for(const mode of ['abort','cleanup']){
    const f=fixture({video:true,failAt:'video_read',cleanupError:mode==='cleanup'?'DAILY_PAGE_FOREIGN_DRAFT':null});
    if(mode==='abort'){
      const page=f.client.page;f.client.page=async(action,...args)=>action==='video_abort'
        ?{ok:false,code:'DAILY_DOCUMENT_CHANGED'}:page(action,...args);
    }
    await f.client.open();await f.client.step();
    assert.equal(f.client.code,'POE_TEST_FAILURE');assert.notEqual(f.client.job,null);
    assert.equal(f.requests.some(r=>r.action==='cleaned'),false);
  }
});

test('incorrect video acknowledgements cannot trigger a replay or pretend file completion',async()=>{
  for(const badVideoAck of ['video_begin','video_chunk','video_end']){
    const f=fixture({video:true,badVideoAck});await f.client.open();await f.client.step();
    assert.equal(f.client.code,'DAILY_NATIVE_RESPONSE_INVALID');assert.equal(f.client.completed,0);
    assert.equal(f.requests.filter(r=>r.action===badVideoAck).length,1);
    assert.equal(f.actions.filter(a=>a==='submit').length,1);
    if(badVideoAck==='video_begin')assert.equal(f.requests.some(r=>r.action==='cleaned'),false);
  }
});

test('worker keeps Native alive while a page fetch or read waits without overlapping Native requests',async()=>{
  for(const action of ['video_open','video_read']){
    const f=fixture({video:true}),page=f.client.page;let resolve,waiting=false,pings=0;
    f.client.page=async(name,...args)=>{
      const result=await page(name,...args);
      if(name===action&&!waiting){waiting=true;await new Promise(r=>{resolve=r;});}
      return result;
    };
    const request=f.client.request.bind(f.client);
    f.client.request=async(name,fields)=>{
      if(name==='ping'&&resolve&&++pings===3){const done=resolve;resolve=null;done();}
      return request(name,fields);
    };
    await f.client.open();await f.client.step();
    assert.equal(pings,3);assert.equal(f.client.completed,1);
    assert.equal(f.actions.filter(a=>a==='video_open').length,1);f.client.disconnect();
  }
});

test('worker timeout cancels a stalled page operation even when page timers do not run',async()=>{
  const f=fixture({video:true}),page=f.client.page;let started=false;
  f.client.page=async(name,...args)=>{
    if(name==='video_open'){started=true;return new Promise(()=>{});}
    return page(name,...args);
  };
  await f.client.open();await f.client.step();
  assert.equal(started,true);assert.equal(f.client.code,'DAILY_VIDEO_DOWNLOAD_IDLE_TIMEOUT');
  assert.ok(f.requests.filter(r=>r.action==='ping').length>=5);
  assert.equal(f.actions.filter(a=>a==='video_abort').length,1);
  assert.equal(f.requests.filter(r=>r.action==='cleaned').length,1);
  assert.equal(f.requests.filter(r=>r.action==='video_begin').length,1);
});

test('plain answers cannot be treated as video files and video cannot be delivered as text',async()=>{
  for(const video of [true,false]){
    const f=fixture({video}),page=f.client.page;
    f.client.page=async(action,...args)=>{
      const result=await page(action,...args);
      if(action==='observe')return {...result,result_type:video?'text':'video',video:video?undefined:{mime:'video/mp4'}};
      return result;
    };
    await f.client.open();await f.client.step();
    assert.equal(f.client.code,video?'DAILY_VIDEO_RESULT_UNVERIFIED':'DAILY_VIDEO_TASK_REQUIRED');
    assert.equal(f.requests.some(r=>['video_begin','complete'].includes(r.action)),false);
    assert.equal(f.requests.some(r=>r.action==='cleaned'),false);
  }
});

test('daily text commits intent before one click, answer before cleanup, then next poll',async()=>{
  const f=fixture();await f.client.open();await f.client.step();
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.deepEqual(f.requests.map(x=>x.action),['hello','poll','bind','prepared','intent','wait_open','wait_update','ping','wait_update','ping','wait_update','complete','cleaned']);
  assert.equal(f.client.completed,1);assert.equal(f.client.job,null);
  await f.client.step();assert.equal(f.requests.at(-1).action,'poll');f.client.disconnect();
});
test('file frames acknowledged individually and complete before file selection',async()=>{
  const f=fixture({file:true});await f.client.open();await f.client.step();
  assert.deepEqual(f.actions.slice(0,8),['init','receiver','frame','frame','frame','prepare','set_files','fill']);
  assert.equal(f.requests.filter(x=>x.action==='frame').length,3);
  assert.equal(f.client.completed,1);f.client.disconnect();
});
test('Native binds only the stable completed answer IDs, never an optimistic question ID',async()=>{
  const f=fixture({optimistic:true});await f.client.open();await f.client.step();
  const submissions=f.requests.filter(x=>x.action==='wait_update'&&x.binding);assert.equal(submissions.length,1);
  assert.equal(submissions[0].binding.question_id,'message-100');assert.equal(f.client.completed,1);f.client.disconnect();
});
test('lost intent acknowledgement never clicks or replays the request',async()=>{
  const f=fixture({disconnectAt:'intent'});await f.client.open();await f.client.step();
  assert.equal(f.actions.includes('submit'),false);
  assert.equal(f.requests.filter(x=>x.action==='intent').length,1);
  assert.equal(f.client.running,false);
});
test('lost completion acknowledgement never invokes Poe twice',async()=>{
  const f=fixture({disconnectAt:'complete'});await f.client.open();await f.client.step();
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.equal(f.requests.filter(x=>x.action==='complete').length,1);
  assert.equal(f.client.completed,0);
});

test('pending timeouts persist the final allowlisted reason without sending or replaying questions',async()=>{
  for (const [action,reason,code] of [
    ['prepare','panel_initial','DAILY_PREPARE_PANEL_INITIAL_TIMEOUT'],
    ['ready','send_disabled','DAILY_READY_SEND_DISABLED_TIMEOUT'],
    ['cleanup','notice','DAILY_CLEANUP_NOTICE_TIMEOUT'],
  ]) {
    const f=fixture(), originalPage=f.client.page;
    f.client.page=async (...args)=>{
      const result=await originalPage(...args);
      return args[0]===action?{ok:true,pending_reason:reason}:result;
    };
    await f.client.open();await f.client.step();
    assert.equal(f.client.code,code);assert.equal(f.requests.at(-1).code,code);
    assert.equal(f.actions.filter(x=>x==='submit').length,action==='cleanup'?1:0);
    assert.equal(f.requests.filter(x=>x.action==='complete').length,action==='cleanup'?1:0);
  }
});

test('unknown pending text never enters diagnostics and does not retain a stale earlier reason',async()=>{
  const f=fixture(), originalPage=f.client.page;let polls=0;
  f.client.page=async (...args)=>{
    const result=await originalPage(...args);
    return args[0]==='ready'?{ok:true,pending_reason:++polls===1?'notice':'private page text'}:result;
  };
  await f.client.open();await f.client.step();
  assert.equal(f.client.code,'DAILY_READY_TIMEOUT');
  assert.equal(JSON.stringify(f.requests).includes('private page text'),false);
  assert.equal(f.actions.includes('submit'),false);
});
test('partial upload failure cannot send pure text or allow another task',async()=>{
  const f=fixture({file:true,failAt:'set_files'});await f.client.open();await f.client.step();
  assert.equal(f.actions.includes('fill'),false);assert.equal(f.actions.includes('submit'),false);
  assert.equal(f.requests.at(-1).action,'fail');assert.equal(f.client.running,false);
});
test('short SDK reconnect rechecks ready and issues exactly one click',async()=>{
  const f=fixture({reconnect:true});await f.client.open();await f.client.step();
  assert.equal(f.requests.filter(x=>x.action==='intent').length,2);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.equal(f.client.completed,1);f.client.disconnect();
});
test('user navigation of an owned tab is not overwritten',async()=>{
  const f=fixture();f.chrome.tabs.query=async()=>[{id:7,url:'https://example.com/',status:'complete'}];
  await f.client.open();await assert.rejects(f.client.step(),/DAILY_EXECUTOR_TAB_CHANGED/);
  assert.equal(f.requests.filter(x=>x.action==='poll').length,0);f.client.disconnect();
});

test('verified idle owned Poe home navigates only to the frozen existing conversation',async()=>{
  const f=fixture(),tab=(await f.chrome.tabs.query({}))[0],checks=[];
  tab.url='https://poe.com/';
  f.job.target_url='https://poe.com/chat/abcdef1234';
  f.job.last_question_id='message-88';f.job.last_answer_id='message-89';
  f.chrome.scripting.executeScript=async options=>{checks.push(options.target);return [{frameId:0,
    documentId:'home-document',result:{ok:true,code:'DAILY_IDLE_HOME_VERIFIED'}}];};
  await f.client.open();await f.client.step();
  assert.equal(checks.length,2);
  assert.deepEqual(checks[1],{tabId:7,documentIds:['home-document']});
  assert.deepEqual(f.tabUpdates,[{id:7,active:true},{id:7,url:f.job.target_url,active:true}]);
  assert.equal(f.requests.find(x=>x.action==='bind').url,f.job.target_url);
  assert.equal(f.client.completed,1);f.client.disconnect();
});

test('foreign or ambiguous home navigation stays blocked before claiming',async()=>{
  for(const change of [{url:'https://poe.com/',incognito:true},
    {url:'https://poe.com/',pendingUrl:'https://example.com/'},{url:'https://poe.com/?bot=other'},
    {url:'https://poe.com/#x'},{url:'https://example.com/'}]){
    const f=fixture();Object.assign((await f.chrome.tabs.query({}))[0],change);
    f.chrome.scripting.executeScript=async()=>[{frameId:0,documentId:'home-document',
      result:{ok:false,code:'DAILY_IDLE_HOME_UNVERIFIED'}}];
    await f.client.open();await assert.rejects(f.client.step(),/DAILY_(?:IDLE_HOME_UNVERIFIED|EXECUTOR_TAB_CHANGED)/);
    assert.equal(f.requests.some(x=>x.action==='poll'),false);
    assert.deepEqual(f.tabUpdates,[]);assert.deepEqual(f.actions,[]);f.client.disconnect();
  }
});

test('home draft or document changing between the two pre-navigation proofs cannot be overwritten',async()=>{
  const f=fixture();(await f.chrome.tabs.query({}))[0].url='https://poe.com/';let checks=0;
  f.chrome.scripting.executeScript=async()=>[{frameId:0,documentId:++checks===1?'original':'changed',
    result:{ok:true,code:'DAILY_IDLE_HOME_VERIFIED'}}];
  await f.client.open();await f.client.step();
  assert.equal(f.client.code,'DAILY_IDLE_HOME_UNVERIFIED');assert.deepEqual(f.tabUpdates,[{id:7,active:true}]);
  assert.deepEqual(f.actions,[]);assert.equal(f.requests.some(x=>x.action==='intent'),false);
});

test('an inaccessible original conversation never falls back to home or new chat',async()=>{
  const f=fixture();(await f.chrome.tabs.query({}))[0].url='https://poe.com/';
  f.job.target_url='https://poe.com/chat/abcdef1234';f.job.last_answer_id='message-89';
  f.chrome.scripting.executeScript=async()=>[{frameId:0,documentId:'home-document',result:{ok:true,code:'DAILY_IDLE_HOME_VERIFIED'}}];
  const update=f.chrome.tabs.update;
  f.chrome.tabs.update=async(id,values)=>{const tab=await update(id,values);tab.url='https://poe.com/';return tab;};
  await f.client.open();await f.client.step();
  assert.equal(f.client.code,'DAILY_TARGET_NOT_READY');assert.deepEqual(f.tabUpdates,[{id:7,active:true},{id:7,url:f.job.target_url,active:true}]);
  assert.deepEqual(f.actions,[]);assert.equal(f.requests.some(x=>x.action==='intent'),false);
});
test('wrong permission never opens a Native port',async()=>{
  const f=fixture();f.chrome.permissions.contains=async()=>false;
  await assert.rejects(f.client.open(),/DAILY_POE_PERMISSION_REQUIRED/);
  assert.equal(f.requests.length,0);
});

test('posted attachment error preserves unknown intent without pinning an unconfirmed question ID',async()=>{
  const f=fixture({file:true,observeError:true});await f.client.open();await f.client.step();
  assert.equal(f.requests.some(x=>x.action==='submitted'),false);
  assert.equal(f.requests.at(-1).action,'fail');
  assert.equal(f.requests.at(-1).code,'POE_POSTED_FILES_CHANGED');
  assert.equal(f.requests.some(x=>x.action==='complete'),false);
  assert.equal(f.actions.filter(a=>a==='submit').length,1);
});

const dirtyJob={task_id:'a'.repeat(32),tab_id:7,document_id:'Chrome-document-id',
  task_state:'FAILED',job:{task_id:'a'.repeat(32)}};
test('home is never accepted as proof of dirty-page cleanup',async()=>{
  const f=fixture({dirty:dirtyJob});(await f.chrome.tabs.query({}))[0].url='https://poe.com/';
  await assert.rejects(f.client.open(),/DAILY_EXECUTOR_TAB_CHANGED/);
  assert.deepEqual(f.actions,[]);assert.equal(f.requests.some(x=>x.action==='cleaned'),false);f.client.disconnect();
});
test('reused tab number after browser restart cannot close another Poe tab',async()=>{
  const f=fixture({dirty:dirtyJob});delete f.sessionStorage.dailyOwnedTab;
  await assert.rejects(f.client.open(),/DAILY_EXECUTOR_CLEANUP_REQUIRED/);
  assert.equal((await f.chrome.tabs.query({})).length,1);
  assert.equal(f.requests.some(x=>x.action==='cleaned'),false);f.client.disconnect();
});
test('changed document cannot be closed merely because the tab number matches',async()=>{
  const f=fixture({dirty:dirtyJob});
  f.chrome.scripting.executeScript=async()=>[{frameId:0,documentId:'another-document',result:{task_id:f.job.task_id}}];
  await assert.rejects(f.client.open(),/DAILY_EXECUTOR_CLEANUP_REQUIRED/);
  assert.equal((await f.chrome.tabs.query({})).length,1);f.client.disconnect();
});
test('same browser session and task document permit exact owned-page cleanup',async()=>{
  const f=fixture({dirty:dirtyJob});await f.client.open();
  assert.equal((await f.chrome.tabs.query({})).length,1);
  assert.deepEqual(f.actions,['cleanup']);assert.deepEqual(f.tabRemovals,[]);
  assert.deepEqual(f.windowCreates,[]);
  assert.equal(f.requests.at(-1).action,'cleaned');
  assert.equal(f.requests.at(-1).tab_closed,false);f.client.disconnect();
});

test('known pre-intent failure cleans the bound draft after durable failure without resubmission',async()=>{
  const f=fixture({failAt:'ready',failState:'FAILED'});await f.client.open();await f.client.step();
  assert.deepEqual(f.actions.slice(-2),['ready','cleanup']);
  assert.deepEqual(f.requests.slice(-2).map(x=>x.action),['fail','cleaned']);
  assert.equal(f.requests.at(-1).tab_closed,false);assert.equal(f.client.job,null);
  assert.equal(f.client.code,'POE_TEST_FAILURE');assert.equal(f.client.completed,0);
  assert.equal(f.actions.includes('submit'),false);assert.equal(f.client.running,false);
});

test('failed inspection, unknown intent and lost failure ACK cannot clear a draft',async()=>{
  for(const options of [
    {failAt:'init',failState:'FAILED'},
    {failAt:'observe'},
    {disconnectAt:'intent'},
    {failAt:'ready',failState:'FAILED',disconnectAt:'fail'},
  ]) {
    const f=fixture(options);await f.client.open();await f.client.step();
    assert.equal(f.actions.includes('cleanup'),false,JSON.stringify(options));
    assert.equal(f.requests.some(x=>x.action==='cleaned'),false);
    assert.deepEqual(f.tabRemovals,[]);
  }
});

test('failed cleanup remains dirty across reconnect without closing a page or acknowledging cleanup',async()=>{
  const f=fixture({failAt:'ready',failState:'FAILED',cleanupError:'DAILY_PAGE_USER_INTERVENTION'});
  await f.client.open();await f.client.step();
  assert.equal(f.client.code,'POE_TEST_FAILURE');assert.notEqual(f.client.job,null);
  f.setDirty({...dirtyJob,job:f.job});const next=f.makeClient();
  await assert.rejects(next.open(),/DAILY_EXECUTOR_CLEANUP_REQUIRED/);
  assert.equal(f.requests.filter(x=>x.action==='fail').length,1);
  assert.equal(f.requests.some(x=>x.action==='cleaned'),false);
  assert.equal(f.actions.includes('submit'),false);assert.deepEqual(f.tabRemovals,[]);
  assert.equal((await f.chrome.tabs.query({})).length,1);next.disconnect();
});

test('dirty reconnect refuses unknown or unbound tasks, missing pages and legacy ownership-only records',async()=>{
  for(const dirty of [
    {...dirtyJob,task_state:'NEEDS_REVIEW'}, {...dirtyJob,task_state:'RUNNING'},
    {...dirtyJob,task_state:'QUEUED'}, {...dirtyJob,task_state:undefined},
    {...dirtyJob,document_id:null}, {...dirtyJob,job:{task_id:'z'.repeat(32)}},
  ]) {
    const f=fixture({dirty});await assert.rejects(f.client.open(),/DAILY_EXECUTOR_CLEANUP_REQUIRED/);
    assert.deepEqual(f.actions,[]);assert.deepEqual(f.tabRemovals,[]);
    assert.equal(f.requests.some(x=>x.action==='cleaned'),false);f.client.disconnect();
  }
  const f=fixture({dirty:dirtyJob});f.chrome.tabs.query=async()=>[];
  await assert.rejects(f.client.open(),/DAILY_EXECUTOR_CLEANUP_REQUIRED/);
  assert.equal(f.requests.some(x=>x.action==='cleaned'),false);f.client.disconnect();
});

test('completed answer recovery performs cleanup only and never changes its terminal result',async()=>{
  const f=fixture({dirty:{...dirtyJob,task_state:'SUCCEEDED'}});await f.client.open();
  assert.deepEqual(f.actions,['cleanup']);assert.deepEqual(f.requests.map(x=>x.action),['hello','cleaned']);
  assert.deepEqual(f.tabRemovals,[]);f.client.disconnect();
});

test('Host-verified pre-intent requeue cleans the original binding before the normal poll',async()=>{
  const f=fixture({dirty:{...dirtyJob,task_state:'QUEUED',requeued_before_intent:true}});
  await f.client.open();
  assert.deepEqual(f.actions,['cleanup']);assert.deepEqual(f.requests.map(x=>x.action),['hello','cleaned']);
  await f.client.step();
  assert.equal(f.requests[2].action,'poll');
  assert.equal(f.requests.filter(x=>x.action==='intent').length,1);
  assert.equal(f.actions.filter(x=>x==='submit').length,1);assert.deepEqual(f.tabRemovals,[]);
  f.client.disconnect();
});

test('lost cleanup ACK preserves the original failure and never pretends the tab was closed',async()=>{
  const f=fixture({failAt:'ready',failState:'FAILED',disconnectAt:'cleaned'});
  await f.client.open();await f.client.step();
  assert.equal(f.client.code,'POE_TEST_FAILURE');assert.notEqual(f.client.job,null);
  assert.equal(f.requests.filter(x=>x.action==='cleaned').length,1);
  assert.equal(f.requests.at(-1).tab_closed,false);assert.deepEqual(f.tabRemovals,[]);
});
test('clean restart creates its own tab instead of reusing a persistent tab number',async()=>{
  const f=fixture();delete f.sessionStorage.dailyOwnedTab;await f.client.open();
  const tab=await f.client.ensureTab();assert.equal(tab.id,8);
  assert.equal((await f.chrome.tabs.query({})).length,2);f.client.disconnect();
  assert.deepEqual(f.windowCreates,[{url:'https://poe.com/GPT-5.4-Nano',type:'normal',incognito:false,focused:false,state:'minimized'}]);
});

test('claimed job cannot activate or prepare a tab moved back into another window',async()=>{
  const f=fixture();await f.client.open();
  const request=f.client.request.bind(f.client);
  f.client.request=async(...args)=>{
    const reply=await request(...args);
    if(args[0]==='poll')(await f.chrome.tabs.get(7)).windowId=9;
    return reply;
  };
  await f.client.step();
  assert.equal(f.client.code,'DAILY_EXECUTOR_WINDOW_CHANGED');
  assert.deepEqual(f.tabUpdates,[]);assert.deepEqual(f.windowCreates,[]);assert.deepEqual(f.actions,[]);
  assert.equal(f.requests.some(r=>r.action==='intent'),false);f.client.disconnect();
});

test('unknown window creation never polls or prepares a business job',async()=>{
  const f=fixture();delete f.sessionStorage.dailyOwnedTab;
  f.chrome.windows.create=async()=>undefined;
  await f.client.open();
  await assert.rejects(f.client.step(),{code:'DAILY_EXECUTOR_WINDOW_UNCONFIRMED'});
  assert.equal(f.requests.some(r=>r.action==='poll'),false);assert.deepEqual(f.actions,[]);
  f.client.disconnect();
});

test('activating a frozen owned tab waits for resume without restoring its window',async()=>{
  const f=fixture(), originalGet=f.chrome.tabs.get; let reads=0;
  f.chrome.tabs.get=async id=>({...await originalGet(id),frozen:++reads<3});
  await f.client.open();await f.client.step();
  assert.ok(reads>=3);assert.deepEqual(f.tabUpdates,[{id:7,active:true}]);
  assert.equal(f.client.completed,1);assert.equal(f.actions.filter(a=>a==='submit').length,1);
  f.client.disconnect();
});

test('discarded exact conversation reloads before binding and never falls back to new chat',async()=>{
  const f=fixture(), originalGet=f.chrome.tabs.get;let reads=0;
  f.job.target_url='https://poe.com/chat/abcdef1234';
  f.job.last_question_id='message-88';f.job.last_answer_id='message-89';
  f.chrome.tabs.get=async id=>({...await originalGet(id),discarded:++reads<3});
  await f.client.open();await f.client.step();
  assert.deepEqual(f.tabUpdates,[{id:7,url:f.job.target_url,active:true}]);
  assert.equal(f.requests.find(x=>x.action==='bind').url,f.job.target_url);
  assert.equal(f.client.completed,1);f.client.disconnect();
});

test('frozen idle home is not activated or inspected until a job is claimed',async()=>{
  const f=fixture(),tab=await f.chrome.tabs.get(7),request=f.client.request.bind(f.client);
  Object.assign(tab,{url:'https://poe.com/',frozen:true});
  f.client.request=async(...args)=>args[0]==='poll'?{job:null}:request(...args);
  f.chrome.scripting.executeScript=async()=>assert.fail('idle home must not be inspected');
  await f.client.open();await f.client.step();
  assert.equal(tab.frozen,true);assert.deepEqual(f.tabUpdates,[]);assert.deepEqual(f.actions,[]);f.client.disconnect();
});

test('claimed frozen home wakes only inside its exclusive window before two empty proofs',async()=>{
  const f=fixture(),tab=await f.chrome.tabs.get(7),update=f.chrome.tabs.update;let checks=0;
  Object.assign(tab,{url:'https://poe.com/',frozen:true});
  f.chrome.tabs.update=async(id,values)=>{const t=await update(id,values);if(values.active)t.frozen=false;return t;};
  f.chrome.scripting.executeScript=async()=>{
    assert.equal(tab.frozen,false);assert.equal(tab.windowId,4);checks++;
    return [{frameId:0,documentId:'home-document',result:{ok:true,code:'DAILY_IDLE_HOME_VERIFIED'}}];
  };
  await f.client.open();await f.client.step();
  assert.equal(checks,2);assert.equal(f.client.completed,1);assert.equal(f.actions.filter(a=>a==='submit').length,1);
  assert.deepEqual(f.windowCreates,[]);f.client.disconnect();
});

test('a home with an unverified draft is never navigated or submitted after activation',async()=>{
  const f=fixture();(await f.chrome.tabs.get(7)).url='https://poe.com/';
  f.chrome.scripting.executeScript=async()=>[{frameId:0,documentId:'home-document',result:{ok:false,code:'DAILY_IDLE_HOME_UNVERIFIED'}}];
  await f.client.open();await f.client.step();
  assert.equal(f.client.code,'DAILY_IDLE_HOME_UNVERIFIED');assert.deepEqual(f.tabUpdates,[{id:7,active:true}]);
  assert.deepEqual(f.actions,[]);assert.equal(f.requests.some(x=>x.action==='intent'),false);f.client.disconnect();
});

test('a frozen page or mixed execution window after intent cannot dispatch submission',async()=>{
  for(const mode of ['freeze','mixed']){
    const f=fixture(),request=f.client.request.bind(f.client),get=f.chrome.windows.get;
    f.client.request=async(...args)=>{const r=await request(...args);if(args[0]==='intent'){
      if(mode==='freeze')(await f.chrome.tabs.get(7)).frozen=true;
      else f.chrome.windows.get=async id=>{const w=await get(id);return {...w,tabs:[...w.tabs,{id:99,windowId:4}]};};
    }return r;};
    await f.client.open();await f.client.step();
    assert.equal(f.actions.includes('submit'),false);assert.equal(f.requests.filter(r=>r.action==='intent').length,1);
    assert.equal(f.client.code,mode==='freeze'?'DAILY_EXECUTOR_PAGE_PAUSED':'DAILY_EXECUTOR_WINDOW_CHANGED');
    assert.notEqual(f.client.job,null);f.client.disconnect();
  }
});

test('a queued page injection cannot submit after its dispatch deadline',async()=>{
  const f=fixture();let calls=0;
  await f.client.open();f.client.page=null;f.client.job=f.job;
  globalThis.__feishuPoeDailyPageV3={call:async()=>{calls++;return {ok:true};}};
  f.chrome.scripting.executeScript=async({func,args})=>[{frameId:0,documentId:'Chrome-document-id',
    result:await func(args[0],args[1],Date.now()-1)}];
  try{await assert.rejects(f.client.invoke('submit'),{code:'DAILY_PAGE_DISPATCH_EXPIRED'});assert.equal(calls,0);}
  finally{delete globalThis.__feishuPoeDailyPageV3;f.client.disconnect();}
});

test('persistent frozen, discarded or pending navigation times out without page mutation',async()=>{
  for(const blocked of [{frozen:true},{discarded:true},{pendingUrl:'https://poe.com/chat/pending1234'}]) {
    const f=fixture(),originalGet=f.chrome.tabs.get;
    f.chrome.tabs.get=async id=>({...await originalGet(id),...blocked});
    await f.client.open();await f.client.step();
    assert.equal(f.client.code,'DAILY_TARGET_NOT_READY');assert.deepEqual(f.actions,[]);
    assert.equal(f.requests.some(x=>['bind','intent','submitted'].includes(x.action)),false);
    assert.equal(f.requests.filter(x=>x.action==='fail').length,1);assert.equal(f.client.running,false);
  }
});

test('delayed background preparation remains bounded and preserves intent before exactly one click',async()=>{
  const f=fixture(),originalPage=f.client.page;let prepares=0;
  f.client.page=async(action,args,client)=>{
    const result=await originalPage(action,args,client);
    if(action==='prepare'&&++prepares<4)return {ok:true,prepared:false};
    return result;
  };
  await f.client.open();await f.client.step();
  assert.equal(prepares,4);assert.equal(f.requests.filter(x=>x.action==='intent').length,1);
  assert.equal(f.actions.filter(x=>x==='submit').length,1);assert.equal(f.client.completed,1);
  f.client.disconnect();
  const g=fixture(),original=g.client.page;
  g.client.page=async(action,args,client)=>action==='prepare'?{ok:true,prepared:false}:original(action,args,client);
  await g.client.open();await g.client.step();
  assert.equal(g.client.code,'DAILY_PREPARE_TIMEOUT');assert.equal(g.actions.includes('submit'),false);
  assert.equal(g.requests.filter(x=>x.action==='intent').length,0);assert.equal(g.client.running,false);
});

for(const transferCapability of [undefined,'daily-transfer-64k-v1'])test(`negotiation supports host ${transferCapability??'legacy'} without extra submissions`,async()=>{
  const f=fixture({transferCapability});await f.client.open();
  assert.equal(f.client.chunkBytes,transferCapability?65536:16384);
  assert.equal(f.requests.filter(r=>r.action==='transfer_configure').length,transferCapability?1:0);
  await f.client.step();assert.equal(f.requests.filter(r=>r.action==='intent').length,1);
  f.client.disconnect();
});
for(const options of [{transferCapability:'future'},{transferCapability:'daily-transfer-64k-v1',transferAck:16384},
  {transferCapability:'daily-transfer-64k-v1',disconnectAt:'transfer_configure'}])test(`uncertain or incompatible transfer negotiation stops before claim ${JSON.stringify(options)}`,async()=>{
  const f=fixture(options);await assert.rejects(f.client.open());
  assert.equal(f.requests.filter(r=>r.action==='poll'||r.action==='intent').length,0);
  f.client.disconnect();
});
