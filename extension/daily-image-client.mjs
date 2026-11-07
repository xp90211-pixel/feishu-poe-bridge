// The same Native consumer reads a stored result; this path has no submit API.
import {chunkSize,base64Limit} from './daily-transfer.mjs';
const fail=code=>Object.assign(new Error(code),{code});
const canonical=value=>Array.isArray(value)?value.map(canonical):value&&typeof value==='object'
  ?Object.fromEntries(Object.keys(value).sort().map(key=>[key,canonical(value[key])])):value;
const same=(a,b)=>JSON.stringify(canonical(a))===JSON.stringify(canonical(b));
const safe=error=>/^[A-Z][A-Z0-9_]{0,95}$/.test(error?.code??'')?error.code:'DAILY_IMAGE_READ_FAILED';
const transient=new Set(['DAILY_IMAGE_PUBLIC_LINK_NETWORK_WAIT','DAILY_IMAGE_NETWORK_WAIT',
  'DAILY_IMAGE_DOWNLOAD_IDLE_TIMEOUT','DAILY_IMAGE_DOWNLOAD_FAILED','DAILY_RESULT_NETWORK_UNAVAILABLE','DAILY_PAGE_LOADING']);

export async function receiveOriginalImage(client,offer,borrowed=null,{cleanupOnly=false}={}) {
  const chunkBytes=chunkSize(client.chunkBytes);
  const {transfer_id,job,binding,position,image}=offer;
  if(!/^[0-9a-f]{32}$/.test(transfer_id??'') || !['sunburst-image-v1','sunburst-26-image-v1'].includes(job?.model?.profile)
    || !Number.isSafeInteger(position) || position<0 || !same(Boolean(borrowed),offer.borrowed))
    throw fail('DAILY_IMAGE_READ_INVALID');
  if(cleanupOnly && !offer.reader)throw fail('DAILY_IMAGE_READER_CREATION_UNCONFIRMED');
  const request=(action,fields={})=>client.request(action,{transfer_id,...fields});
  const checker=borrowed??client.resultCheck({chromeAPI:client.chrome,job,binding,originalTab:client.tab,
    clock:client.clock,pause:client.pause,ping:()=>client.request('ping'),live:()=>client.running&&!client.stopping,
    reader:offer.reader,imageOutput:true,onCreated:reader=>request('image_reader',{event:'created',reader})});
  client.imageActive=true;
  let bound=Boolean(borrowed||offer.reader?.document_id),inspected=false;
  let closing=['CLOSING_LINK','CLOSING_FILE','CLOSING_FAILED','CLOSING_RETRY'].includes(offer.state);
  const close=()=>checker.close({beforeRemove:async()=>{
    // Preserve the completed result before the single window-removal attempt.
    // An uncertain acknowledgement resumes only closure, never HEAD or GET.
    closing=true;
    if((await request('image_closing',{reader:checker.reader})).closing!==true)
      throw fail('DAILY_NATIVE_RESPONSE_INVALID');
  }});
  try {
    if(closing){
      if(!cleanupOnly||borrowed||!bound)throw fail('DAILY_IMAGE_CLEANUP_UNVERIFIED');
      await checker.resumeClose();
      if((await request('image_release',{reader:checker.reader,closed:true})).released!==true)
        throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      return;
    }
    if(!borrowed&&!bound){
      let reader=offer.reader?await checker.loaded(false):await checker.open();
      while(!reader && client.running&&!client.stopping){
        await client.heartbeatPause(5000);reader=await checker.loaded(false);
      }
      if(!reader)throw fail('DAILY_CLIENT_STOPPING');
      await request('image_reader',{event:'bound',reader});bound=true;
    }
    let result,interval=2000;
    while(client.running&&!client.stopping){
      try {result=await checker.inspect();if(result?.complete)break;}
      catch(error){if(!transient.has(safe(error)))throw error;}
      await client.heartbeatPause(interval);interval=Math.min(30000,Math.ceil(interval*1.5));
    }
    if(!result?.complete || result.read_only!==true || !same(result.binding,binding)
      || result.result_type!=='images' || !same(result.images?.[position],image))throw fail('DAILY_IMAGE_SOURCE_CHANGED');
    inspected=true;
    if(cleanupOnly)await checker.call('result_image_abort',{task_id:job.task_id});
    if(borrowed && offer.retry && !cleanupOnly)
      await checker.call('result_image_retry',{task_id:job.task_id,position,image});
    let readFile=offer.delivery==='file';
    if(!cleanupOnly && offer.delivery==='link'){
      const {proof}=await checker.call('result_image_link',{task_id:job.task_id,position,image});
      const decision=await request('image_link',{reader:checker.reader,proof});
      if(typeof decision.read_file!=='boolean')throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      readFile=decision.read_file;
    }
    if(!cleanupOnly && readFile){
      const metadata=await checker.call('result_image_open',{task_id:job.task_id,position,image,chunk_bytes:chunkBytes});
      if((await request('image_begin',{reader:checker.reader,image,mime:metadata.mime,declared_size:metadata.declared_size})).started!==true)
        throw fail('DAILY_NATIVE_RESPONSE_INVALID');
      let size=0;
      while(client.running&&!client.stopping){
        await client.request('ping');
        const frame=await checker.call('result_image_read',{task_id:job.task_id,offset:size});
        if(frame.done===true){
          if(!Number.isSafeInteger(frame.size)||frame.size!==size||size<=0)throw fail('DAILY_IMAGE_DOWNLOAD_INCOMPLETE');
          if((await request('image_end',{reader:checker.reader,size})).complete!==true)throw fail('DAILY_NATIVE_RESPONSE_INVALID');
          break;
        }
        if(frame.done!==false || frame.offset!==size || typeof frame.data!=='string' || frame.data.length>base64Limit(chunkBytes)
          || !Number.isSafeInteger(frame.size) || frame.size<=size || frame.size-size>chunkBytes)throw fail('DAILY_IMAGE_CHUNK_INVALID');
        if((await request('image_chunk',{reader:checker.reader,offset:size,data:frame.data})).received_bytes!==frame.size)
          throw fail('DAILY_NATIVE_RESPONSE_INVALID');
        size=frame.size;
      }
      if(!client.running||client.stopping)throw fail('DAILY_CLIENT_STOPPING');
    }
    if(!borrowed)await close();
    if((await request('image_release',{reader:checker.reader,closed:!borrowed})).released!==true)
      throw fail('DAILY_NATIVE_RESPONSE_INVALID');
  } catch(error) {
    // Closing is a separate durable phase. Keep READ_LINK/READ and its bytes;
    // a reconnect observes the same removal intent without repeating removal.
    if(closing)throw error;
    try {if(inspected)await checker.call('result_image_abort',{task_id:job.task_id});} catch {}
    if(client.port && !['DAILY_NATIVE_TIMEOUT','DAILY_NATIVE_DISCONNECTED','DAILY_PAGE_OPERATION_TIMEOUT'].includes(safe(error))){
      try {
        const retry=transient.has(safe(error));
        await request(retry?'image_defer':'image_fail',{code:safe(error)});
        if(inspected && bound){
          if(!borrowed)await close();
          await request('image_release',{reader:checker.reader,closed:!borrowed});
          if(retry)return {deferred:true};
        }
      } catch {}
    }
    throw error;
  } finally {client.imageActive=false;}
}
