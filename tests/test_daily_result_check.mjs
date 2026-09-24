import test from 'node:test';
import assert from 'node:assert/strict';
import {ResultCheck} from '../extension/daily-result-check.mjs';

function fixture(){
  let now=1000,documentId='reader-one',created=false,removed=false;
  const calls=[],saved={},url='https://poe.com/chat/Abcdef1234';
  const tab={id:11,windowId:12,url,status:'complete',incognito:false};
  const win=()=>({id:12,type:'normal',incognito:false,focused:false,tabs:[tab]});
  const api={storage:{session:{set:async value=>Object.assign(saved,value),get:async()=>({...saved})}},
    windows:{getAll:async()=>created&&!removed?[win()]:[],get:async()=>win(),
      create:async args=>{calls.push(['create',args]);created=true;return win();},
      remove:async id=>{calls.push(['close',id]);removed=true;}},
    tabs:{get:async()=>tab,query:async()=>removed?[]:[tab],reload:async()=>{
      calls.push(['reload']);tab.status='loading';documentId='reader-two';
    }},
    scripting:{executeScript:async opts=>{
      calls.push(['script',opts]);
      const result=opts.files?null:opts.target.documentIds?
        {ok:true,read_only:true,complete:false,close_safe:true}:url;
      return [{frameId:0,documentId,result}];
    }}};
  const options={chromeAPI:api,job:{task_id:'task'},binding:{url,question_id:'message-1',answer_id:'message-2'},
    originalTab:7,clock:()=>now,pause:async ms=>{now+=ms;},ping:async()=>calls.push(['ping']),
    onCreated:async reader=>calls.push(['durable-created',reader])};
  const checker=new ResultCheck(options);
  return {checker,options,api,tab,calls,saved,setNow:n=>{now=n;},getNow:()=>now,setDocument:id=>{documentId=id;}};
}

test('slow navigation survives 1800 seconds and reconnects to the same single reader',async()=>{
  const f=fixture();f.tab.status='loading';assert.equal(await f.checker.open(),null);
  assert.equal(f.checker.reader.document_id,null);assert.equal(f.saved.dailyResultReader.phase,'LOADING');
  f.setNow(3601000);
  const resumed=new ResultCheck({...f.options,reader:f.checker.reader});
  assert.equal(await resumed.loaded(false),null);f.tab.status='complete';
  const reader=await resumed.loaded(false);assert.equal(reader.document_id,'reader-one');
  assert.equal((await resumed.inspect()).complete,false);
  assert.equal(f.calls.filter(x=>x[0]==='create').length,1);
  assert.equal(f.calls.filter(x=>x[0]==='durable-created').length,1);
  await assert.rejects(resumed.open(),{code:'DAILY_WAIT_READER_ALREADY_CREATED'});
});

test('reload timeout resumes that navigation without another reload or new window',async()=>{
  const f=fixture();await f.checker.open();await f.checker.inspect();await f.checker.prepareRefresh();
  assert.equal(await f.checker.refresh(),null);
  const resumed=new ResultCheck({...f.options,reader:f.checker.reader,refreshing:true});
  f.setNow(7201000);assert.equal(await resumed.refresh(false),null);
  f.tab.status='complete';assert.equal((await resumed.refresh(false)).document_id,'reader-two');
  await resumed.inspect();await resumed.close();
  assert.equal(f.calls.filter(x=>x[0]==='reload').length,1);
  assert.equal(f.calls.filter(x=>x[0]==='create').length,1);
  assert.equal(f.saved.dailyResultReader.phase,'CLOSED');
});

test('unknown creation, foreign navigation, wrong document and foreign membership never retry or close',async()=>{
  for(const mode of ['create','url','document','membership']){
    const f=fixture();
    if(mode==='create'){
      f.api.windows.create=async()=>{f.calls.push(['create']);throw new Error('ack lost');};
      await assert.rejects(f.checker.open());await assert.rejects(f.checker.open());
      assert.equal(f.calls.filter(x=>x[0]==='create').length,1);continue;
    }
    await f.checker.open();
    if(mode==='url')f.tab.url='https://poe.com/chat/Other1234';
    if(mode==='document')f.setDocument('foreign-document');
    if(mode==='membership')f.api.windows.get=async()=>({id:12,type:'normal',tabs:[f.tab,{id:33}]});
    await assert.rejects(f.checker.inspect());await assert.rejects(f.checker.close());
    assert.equal(f.calls.some(x=>x[0]==='close'),false);
  }
});

test('every read is pinned to the reader document and close uncertainty is not retried',async()=>{
  const f=fixture();await f.checker.open();await f.checker.inspect();
  f.api.windows.remove=async()=>{f.calls.push(['close']);throw new Error('unknown');};
  await assert.rejects(f.checker.close());await assert.rejects(f.checker.close());
  assert.equal(f.calls.filter(x=>x[0]==='close').length,1);
  for(const [,opts] of f.calls.filter(x=>x[0]==='script').slice(1))
    assert.deepEqual(opts.target,{tabId:11,documentIds:['reader-one']});
});

test('uncommitted creation is durably tracked and waits for its exact pending navigation',async()=>{
  const f=fixture();f.tab.url='';f.tab.pendingUrl=f.options.binding.url;f.tab.status='loading';
  const get=f.api.tabs.get;
  f.api.tabs.get=async()=>{
    assert.equal(f.saved.dailyResultReader.tab_id,11);
    assert.equal(f.calls.filter(x=>x[0]==='durable-created').length,1);
    return get();
  };
  assert.equal(await f.checker.open(),null);
  assert.equal(f.calls.some(x=>x[0]==='script'),false);
  await assert.rejects(f.checker.inspect(),{code:'DAILY_WAIT_READER_CHANGED'});
  f.tab.url=f.options.binding.url;delete f.tab.pendingUrl;f.tab.status='complete';
  assert.equal((await f.checker.loaded(false)).document_id,'reader-one');
  await f.checker.inspect();await f.checker.close();
  assert.equal(f.calls.filter(x=>x[0]==='create').length,1);
});

test('initial ownership failures retain creation IDs without reading or closing a foreign page',async()=>{
  for(const mode of ['missing-pending','foreign-pending','complete-empty','missing-url','foreign-url',
    'tab-id','window-id','membership','incognito']){
    const f=fixture();f.tab.url='';f.tab.status='loading';f.tab.pendingUrl=f.options.binding.url;
    if(mode==='missing-pending')delete f.tab.pendingUrl;
    if(mode==='foreign-pending')f.tab.pendingUrl='https://poe.com/chat/Other1234';
    if(mode==='complete-empty')f.tab.status='complete';
    if(mode==='missing-url')delete f.tab.url;
    if(mode==='foreign-url')f.tab.url='https://poe.com/chat/Other1234';
    if(mode==='tab-id')f.api.tabs.get=async()=>({...f.tab,id:99});
    if(mode==='window-id')f.api.windows.get=async()=>({id:99,type:'normal',tabs:[f.tab]});
    if(mode==='membership')f.api.windows.get=async()=>({id:12,type:'normal',tabs:[f.tab,{id:33}]});
    if(mode==='incognito')f.tab.incognito=true;
    await assert.rejects(f.checker.open(),{code:'DAILY_WAIT_READER_CHANGED'},mode);
    assert.equal(f.saved.dailyResultReader.tab_id,11,mode);
    assert.equal(f.calls.filter(x=>x[0]==='durable-created').length,1,mode);
    assert.equal(f.calls.some(x=>x[0]==='script'||x[0]==='close'),false,mode);
    await assert.rejects(f.checker.open(),{code:'DAILY_WAIT_READER_ALREADY_CREATED'},mode);
  }
});

test('delayed window and tab removal is observed with intervals after only one remove',async()=>{
  const f=fixture();await f.checker.open();await f.checker.inspect();
  f.api.windows.getAll=async()=>f.getNow()<2000?[{id:12}]:[];
  f.api.tabs.query=async()=>f.getNow()<3500?[f.tab]:[];
  let prepared=0;
  await f.checker.close({beforeRemove:async()=>{
    prepared++;assert.equal(f.saved.dailyResultReader.phase,'CLOSE_PREPARED');
  }});
  assert.equal(prepared,1);assert.equal(f.calls.filter(x=>x[0]==='close').length,1);
  assert.ok(f.getNow()>=3500);assert.ok(f.calls.some(x=>x[0]==='ping'));
  assert.equal(f.saved.dailyResultReader.phase,'CLOSED');
});

test('lost remove acknowledgement resumes only exact closure observation without any script or remove',async()=>{
  const f=fixture();await f.checker.open();await f.checker.inspect();
  f.api.windows.remove=async()=>{f.calls.push(['close']);throw new Error('lost acknowledgement');};
  await assert.rejects(f.checker.close());
  f.api.windows.getAll=async()=>[];f.api.tabs.query=async()=>[];
  const count=f.calls.length,resumed=new ResultCheck({...f.options,reader:f.checker.reader});
  await resumed.resumeClose();assert.equal(f.calls.length,count);
  assert.equal(f.saved.dailyResultReader.phase,'CLOSED');
  await assert.rejects(resumed.close(),{code:'DAILY_WAIT_CLOSE_ALREADY_ATTEMPTED'});
});

test('closure confirmation remains pending while present and rejects a different saved intent',async()=>{
  const f=fixture();await f.checker.open();await f.checker.inspect();
  f.api.windows.remove=async()=>f.calls.push(['close']);
  await assert.rejects(f.checker.close(),{code:'DAILY_WAIT_CLOSE_UNVERIFIED'});
  assert.ok(f.getNow()>=11000);assert.equal(f.calls.filter(x=>x[0]==='close').length,1);
  const saved={...f.saved.dailyResultReader};
  f.api.windows.getAll=async()=>[];f.api.tabs.query=async()=>[];
  for(const change of [{task_id:'foreign'},{tab_id:99},{window_id:99},{document_id:'other'},{phase:'BOUND'}]){
    f.saved.dailyResultReader={...saved,...change};
    await assert.rejects(f.checker.confirmClosed(),{code:'DAILY_WAIT_CLOSE_INTENT_UNVERIFIED'});
  }
  f.saved.dailyResultReader=saved;await f.checker.confirmClosed();
  assert.equal(f.calls.filter(x=>x[0]==='close').length,1);
});

test('lost Native closing acknowledgement finishes only the not-yet-attempted original close',async()=>{
  for(const changed of [false,true]){
    const f=fixture();await f.checker.open();await f.checker.inspect();
    await assert.rejects(f.checker.close({beforeRemove:async()=>{throw new Error('Native ack lost');}}));
    assert.equal(f.saved.dailyResultReader.phase,'CLOSE_PREPARED');
    assert.equal(f.calls.some(x=>x[0]==='close'),false);
    const resumed=new ResultCheck({...f.options,reader:f.checker.reader});
    if(changed){
      f.tab.url='https://poe.com/chat/Foreign1234';
      await assert.rejects(resumed.resumeClose(),{code:'DAILY_WAIT_READER_CHANGED'});
      assert.equal(f.calls.some(x=>x[0]==='close'),false);
    }else{
      await resumed.resumeClose();await resumed.resumeClose();
      assert.equal(f.calls.filter(x=>x[0]==='close').length,1);
      assert.equal(f.saved.dailyResultReader.phase,'CLOSED');
    }
  }
});
