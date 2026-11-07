import test from 'node:test';
import assert from 'node:assert/strict';
import {DailyImageDownload,inspectDailyImageLink} from '../extension/daily-image.mjs';
import {receiveOriginalImage} from '../extension/daily-image-client.mjs';

const source='https://pfst.cf2.poecdn.net/base/image/'+'1'.repeat(64)+'?w=1024&h=1024&pmaid=123';
const image={source_url:source,width:1024,height:1024};
function fixture({status=200,mime='image/webp',size=20003,redirect=false}={}){
  let changed=false,offset=0,cancelled=0;const calls=[];
  const inspect=()=>({ready:true,...image,...(changed?{source_url:source+'x'}:{})});
  const win={AbortController,setTimeout,clearTimeout,btoa,fetch:async(url,options)=>{
    calls.push({url,options});return {status,url,redirected:redirect,type:'cors',headers:{get:key=>
      key==='content-type'?mime:key==='content-length'?String(size):null},body:{getReader(options){
        assert.equal(options.mode,'byob');return {read:async bytes=>{
          const count=Math.min(bytes.byteLength,size-offset);bytes.fill(123);offset+=count;
          return {done:offset===size,value:bytes.subarray(0,count)};
        },releaseLock(){},cancel(){cancelled++;}};
      }}};}};
  return {win,inspect,calls,change:()=>{changed=true;},cancelled:()=>cancelled};
}

test('public link check is anonymous and does not read bytes; unavailable is separate from file reading',async()=>{
  for(const status of [200,403]){
    const f=fixture({status}),result=await inspectDailyImageLink({window:f.win,inspect:f.inspect});
    assert.equal(result.available,status===200);assert.equal(f.calls.length,1);
    assert.equal(f.calls[0].options.method,'HEAD');assert.equal(f.calls[0].options.credentials,'omit');
    assert.equal(f.calls[0].options.redirect,'error');assert.equal(f.calls[0].url,source);
    assert.equal(f.calls[0].options.referrerPolicy,'no-referrer');
  }
});

test('temporary public HEAD failure retains link preference instead of declaring file fallback',async()=>{
  for(const status of [429,503]){
    const f=fixture({status});await assert.rejects(inspectDailyImageLink({window:f.win,inspect:f.inspect}),
      {dailyCode:'DAILY_IMAGE_PUBLIC_LINK_NETWORK_WAIT'});assert.equal(f.calls.length,1);
  }
});

test('original image uses bounded BYOB bytes and exact length, with no credential export or conversion',async()=>{
  const f=fixture(),download=new DailyImageDownload({window:f.win,inspect:f.inspect});
  assert.deepEqual(await download.open(),{mime:'image/webp',declared_size:20003});
  assert.equal(f.calls[0].options.method,'GET');assert.equal(f.calls[0].options.headers,undefined);
  let size=0;
  for(;;){const frame=await download.next(size);if(frame.done){assert.equal(frame.size,20003);break;}
    const bytes=Buffer.from(frame.data,'base64');assert.ok(bytes.length<=16384);assert.ok(bytes.every(x=>x===123));size=frame.size;}
  assert.equal(size,20003);await assert.rejects(download.open(),{dailyCode:'DAILY_IMAGE_DOWNLOAD_ALREADY_ATTEMPTED'});
});

test('changed source, denied GET, redirect, and wrong content type stop before any new read attempt',async()=>{
  for(const mode of ['changed','denied','redirect','html']){
    const f=fixture({status:mode==='denied'?403:200,mime:mode==='html'?'text/html':'image/webp',redirect:mode==='redirect'});
    const download=new DailyImageDownload({window:f.win,inspect:f.inspect});
    if(mode==='changed'){await download.open();f.change();await assert.rejects(download.next(0),{dailyCode:'DAILY_IMAGE_SOURCE_CHANGED'});}
    else await assert.rejects(download.open());
    await assert.rejects(download.open());assert.equal(f.calls.length,1);assert.equal(download.state,'FAILED');
  }
});

function clientFixture(delivery='link',{available=true,failAck=false}={}){
  const calls=[],reader={window_id:2,tab_id:3,document_id:'image-doc'},binding={url:'https://poe.com/chat/Original1234',question_id:'message-1',answer_id:'message-2'};
  const offer={transfer_id:'a'.repeat(32),job:{task_id:'b'.repeat(32),model:{profile:'sunburst-26-image-v1'}},
    image:{height:image.height,source_url:image.source_url,width:image.width},position:0,binding,delivery,borrowed:false,reader:null};
  const checker={reader,open:async()=>reader,inspect:async()=>({ok:true,complete:true,read_only:true,binding,result_type:'images',images:[image]}),
    close:async({beforeRemove}={})=>{await beforeRemove?.();calls.push('close');},
    resumeClose:async()=>calls.push('resume-close'),call:async(action,args)=>{calls.push(action);
      if(action==='result_image_link')return {ok:true,proof:{available}};
      if(action==='result_image_open')return {ok:true,mime:'image/webp',declared_size:3};
      return args.offset===0?{ok:true,done:false,offset:0,size:3,data:'YWJj'}:{ok:true,done:true,size:3};}};
  const client={running:true,stopping:false,port:{},chrome:{},clock:()=>1000,pause:async()=>{},heartbeatPause:async()=>{},
    resultCheck:()=>checker,request:async(action)=>{calls.push(action);
      if(action==='image_link'){if(failAck)throw Object.assign(new Error(),{code:'DAILY_NATIVE_TIMEOUT'});return {read_file:!available};}
      return {bound:true,started:true,received_bytes:3,complete:true,released:true,closing:true};}};
  return {client,offer,calls,checker};
}

test('client prefers a verified link, explicit files skip HEAD, fallback reads once, and every successful reader closes',async()=>{
  for(const [mode,available,expected] of [['link',true,false],['link',false,true],['file',true,true]]){
    const f=clientFixture(mode,{available});await receiveOriginalImage(f.client,f.offer);
    assert.equal(f.calls.includes('result_image_open'),expected);
    assert.equal(f.calls.includes('result_image_link'),mode==='link');
    assert.ok(f.calls.indexOf('close')<f.calls.indexOf('image_release'));
    assert.equal(f.calls.filter(x=>x==='result_image_open').length,expected?1:0);
    assert.equal(f.calls.includes('submit'),false);
  }
});

test('retired 2.5 image reader still returns its bound original without generating',async()=>{
  const f=clientFixture('link');f.offer.job.model.profile='sunburst-image-v1';
  await receiveOriginalImage(f.client,f.offer);
  assert.equal(f.calls.includes('result_image_link'),true);
  assert.equal(f.calls.includes('result_image_open'),false);
  assert.equal(f.calls.includes('submit'),false);
});

test('unknown link acknowledgement never changes to file or generates another request',async()=>{
  const f=clientFixture('link',{failAck:true});await assert.rejects(receiveOriginalImage(f.client,f.offer),{code:'DAILY_NATIVE_TIMEOUT'});
  assert.equal(f.calls.includes('image_begin'),false);assert.equal(f.calls.includes('image_release'),false);
  assert.equal(f.calls.includes('result_image_open'),false);
});

test('interrupted reader is aborted and released without another HEAD, GET, or unknown window creation',async()=>{
  for(const borrowed of [false,true]){
    const f=clientFixture('file');f.offer.reader=f.checker.reader;f.offer.borrowed=borrowed;
    await receiveOriginalImage(f.client,f.offer,borrowed?f.checker:null,{cleanupOnly:true});
    assert.ok(f.calls.indexOf('result_image_abort')<f.calls.indexOf('image_release'));
    assert.equal(f.calls.includes('result_image_open'),false);
    assert.equal(f.calls.includes('result_image_link'),false);
    assert.equal(f.calls.includes('close'),!borrowed);
  }
  const f=clientFixture();await assert.rejects(receiveOriginalImage(f.client,f.offer,null,{cleanupOnly:true}),
    {code:'DAILY_IMAGE_READER_CREATION_UNCONFIRMED'});assert.deepEqual(f.calls,[]);
});

test('a failed loading reader resumes the same navigation solely to close it',async()=>{
  const f=clientFixture();f.offer.reader={...f.checker.reader,document_id:null};f.offer.state='FAILED';
  f.checker.open=async()=>assert.fail('must not create another page');
  f.checker.loaded=async()=>{f.calls.push('loaded');return f.checker.reader;};
  await receiveOriginalImage(f.client,f.offer,null,{cleanupOnly:true});
  assert.equal(f.calls.filter(x=>x==='loaded').length,1);
  assert.ok(f.calls.indexOf('image_reader')<f.calls.indexOf('result_image_abort'));
  assert.ok(f.calls.indexOf('close')<f.calls.indexOf('image_release'));
  assert.equal(f.calls.includes('result_image_open'),false);
  assert.equal(f.calls.includes('result_image_link'),false);
});

test('closing uncertainty preserves completed link and file results and reconnect only confirms closure',async()=>{
  for(const mode of ['link','file']){
    const f=clientFixture(mode);
    f.checker.close=async({beforeRemove})=>{await beforeRemove();f.calls.push('close');
      throw Object.assign(new Error(),{code:'DAILY_WAIT_CLOSE_UNVERIFIED'});};
    await assert.rejects(receiveOriginalImage(f.client,f.offer),{code:'DAILY_WAIT_CLOSE_UNVERIFIED'});
    assert.equal(f.calls.filter(x=>x==='image_closing').length,1);
    assert.ok(f.calls.indexOf('image_closing')<f.calls.indexOf('close'));
    assert.equal(f.calls.includes('image_fail'),false);assert.equal(f.calls.includes('image_defer'),false);
    assert.equal(f.calls.includes('result_image_abort'),false);
    f.offer.reader=f.checker.reader;f.offer.state=mode==='link'?'CLOSING_LINK':'CLOSING_FILE';f.calls.length=0;
    f.checker.inspect=async()=>assert.fail('must not reread the completed result');
    await receiveOriginalImage(f.client,f.offer,null,{cleanupOnly:true});
    assert.deepEqual(f.calls,['resume-close','image_release']);
  }
});

test('an unverified resumed close preserves its pending phase without a new read or failure downgrade',async()=>{
  const f=clientFixture();f.offer.reader=f.checker.reader;f.offer.state='CLOSING_LINK';
  f.checker.resumeClose=async()=>{throw Object.assign(new Error(),{code:'DAILY_WAIT_CLOSE_UNVERIFIED'});};
  await assert.rejects(receiveOriginalImage(f.client,f.offer,null,{cleanupOnly:true}),{code:'DAILY_WAIT_CLOSE_UNVERIFIED'});
  assert.deepEqual(f.calls,[]);
});

test('Native closing acknowledgement lost before remove preserves the result for closure-only resume',async()=>{
  const f=clientFixture(),request=f.client.request;
  f.client.request=async(action,...args)=>{
    if(action==='image_closing')throw Object.assign(new Error(),{code:'DAILY_NATIVE_DISCONNECTED'});
    return request(action,...args);
  };
  await assert.rejects(receiveOriginalImage(f.client,f.offer),{code:'DAILY_NATIVE_DISCONNECTED'});
  assert.equal(f.calls.includes('close'),false);assert.equal(f.calls.includes('image_fail'),false);
  f.client.request=request;f.offer.reader=f.checker.reader;f.offer.state='CLOSING_LINK';f.calls.length=0;
  await receiveOriginalImage(f.client,f.offer,null,{cleanupOnly:true});
  assert.deepEqual(f.calls,['resume-close','image_release']);
});

test('64KiB original image reads bounded chunks and rejects replay without a second GET',async()=>{
  const f=fixture({size:131073}),d=new DailyImageDownload({window:f.win,inspect:f.inspect,chunkBytes:65536});
  await d.open();const first=await d.next(0);assert.equal(first.size,65536);
  assert.equal(first.data.length,87384);
  const second=await d.next(first.size);assert.equal(second.size,131072);
  await assert.rejects(d.next(0),{dailyCode:'DAILY_IMAGE_OFFSET_CHANGED'});
  assert.equal(f.calls.length,1);assert.equal(d.state,'FAILED');
});
