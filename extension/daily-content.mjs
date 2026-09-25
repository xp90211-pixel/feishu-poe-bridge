import {DailyFileReceiver} from './daily-files.mjs';
import {createDailyPageAdapter} from './daily-page.mjs';

// Installed only by our background in this document's ISOLATED world. No DOM
// message listener exposes it to Poe, and no File crosses Chrome JSON messaging.
export function installDailyContent() {
  const key='__feishuPoeDailyPageV3';
  if (globalThis[key]) return;
  let current=null, receiver=null, selected=false, lastTask=null, recovery=false;
  let resultCheckJob=null;
  const page=createDailyPageAdapter({document,window,location});
  const sameJob=value=>current && value?.task_id===current.task_id;
  const error=code=>({ok:false,code});
  const call=async(action,args)=>{
    try {
      if (action==='video_recheck' || action==='result_check' || action==='image_result_check') {
        if (current) return error('DAILY_PAGE_ALREADY_IN_USE');
        resultCheckJob ??= structuredClone(args.job);
        if (JSON.stringify(resultCheckJob)!==JSON.stringify(args.job)) return error('DAILY_PAGE_TASK_CHANGED');
        return page.recheckVideo(resultCheckJob,args.binding,args.deadline_ms,action!=='video_recheck',action==='image_result_check');
      }
      if (resultCheckJob) {
        if (['result_image_link','result_image_open','result_image_read','result_image_abort','result_image_retry'].includes(action)
          && args.task_id===resultCheckJob.task_id)
          return page.resultImage(resultCheckJob,action.slice('result_image_'.length),args);
        if (['result_video_open','result_video_read','result_video_abort'].includes(action)
          && args.task_id===resultCheckJob.task_id)
          return page.resultVideo(resultCheckJob,action.slice('result_video_'.length),args.offset,args.chunk_bytes);
        if (!['video_recheck_close','result_check_close'].includes(action) || args.task_id!==resultCheckJob.task_id)
          return error('DAILY_VIDEO_RECHECK_READ_ONLY');
        return page.recheckClose(resultCheckJob,args.binding);
      }
      if (action==='inspect_existing_video') {
        if (current) return error('DAILY_PAGE_ALREADY_IN_USE');
        return page.inspectExistingVideo(args.binding,args.deadline_ms);
      }
      if (action==='prebind_empty') {
        if (receiver || selected || recovery || current && JSON.stringify(current)!==JSON.stringify(args.job))
          return error('DAILY_PREBIND_PAGE_CHANGED');
        const result=await page.verifyUnbound(args.job);
        if (result.ok) current=null;
        return result;
      }
      if (action==='recovery_init' || action==='link_review_init') {
        if (current) return error('DAILY_PAGE_ALREADY_IN_USE');
        const candidate=structuredClone(args.job);
        const result=await page.recoverVideo(candidate,args.binding,action==='link_review_init');
        if (!result.ok) return result;
        current=candidate;lastTask=current.task_id;recovery=action==='link_review_init'?'link':'file';
        return result;
      }
      if (action==='init') {
        if (current) return error('DAILY_PAGE_ALREADY_IN_USE');
        const candidate=structuredClone(args.job);
        const result=await page.inspect(candidate);
        // A task number alone is not ownership of an existing draft. Publish
        // ownership only after the adapter accepted this exact empty document.
        if (!result.ok) return result;
        current=candidate;
        lastTask=current.task_id;
        selected=false;recovery=false;
        return result;
      }
      if (!sameJob(args)) return error('DAILY_PAGE_TASK_CHANGED');
      if (recovery && !(recovery==='link'?['video_link','cleanup','link_review_release']:['video_open','video_read','video_abort','cleanup']).includes(action))
        return error('DAILY_VIDEO_RECOVERY_READ_ONLY');
      if (action==='receiver') {
        if (receiver || selected || !current.files.length) return error('DAILY_RECEIVER_ALREADY_STARTED');
        const task=current.task_id, url=location.href;
        receiver=new DailyFileReceiver({transferId:args.transfer_id,binding:args.binding,files:current.files,
          check:()=>current?.task_id===task && location.href===url && document.defaultView===window});
        return {ok:true};
      }
      if (action==='frame') {
        if (!receiver || selected) return error('DAILY_RECEIVER_NOT_READY');
        await receiver.accept(args.frame);
        return {ok:true};
      }
      if (action==='set_files') {
        if (!receiver || selected) return error('DAILY_RECEIVER_NOT_READY');
        selected=true;
        return page.setFiles(current,await receiver.takeFiles());
      }
      if (['prepare','fill','ready','submit','observe'].includes(action)) return page[action](current);
      if (action==='verify_parameters') return page.verifyParameters(current);
      if (action==='verify_video_close' || action==='verify_result_close') return page.verifyVideoClose(current,args.binding);
      if (action==='video_link') return page.videoLink(current);
      if (action==='video_open') return page.videoOpen(current,args.chunk_bytes);
      if (action==='video_read') return page.videoRead(current,args.offset);
      if (action==='video_abort') return page.videoAbort(current);
      if (action==='cleanup' || action==='link_review_release' && recovery==='link') {
        const result=await (recovery?page.recoveryCleanup(current,action==='link_review_release'):page.cleanup(current));
        if (result.ok && result.cleaned) {
          if (receiver) await receiver.dispose();
          receiver=null;current=null;selected=false;recovery=false;
        }
        return result;
      }
      return error('DAILY_PAGE_ACTION_INVALID');
    } catch (failure) {
      return error(typeof failure?.code==='string'&&/^[A-Z][A-Z0-9_]{0,95}$/.test(failure.code)
        ? failure.code : 'DAILY_PAGE_FAILED');
    }
  };
  Object.defineProperty(globalThis,key,{value:Object.freeze({call,ownership:()=>({task_id:lastTask})}),configurable:false});
  // Existing documents retain their immutable V1 owner. New documents expose
  // the compatibility name too; an explicit recovery never replaces V1.
  if (!globalThis.__feishuPoeDailyPageV1)
    Object.defineProperty(globalThis,'__feishuPoeDailyPageV1',{value:globalThis[key],configurable:false});
}
