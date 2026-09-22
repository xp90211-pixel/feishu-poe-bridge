import {fixture as byteFixture} from './attachment_preview_fixture.mjs';
import {preparationFixture} from './attachment_preparation_fixture.mjs';
import {nativeSelectionFixture} from './attachment_selection_fixture.mjs';
import {postAnswer,completeReceipt} from './attachment_completion_fixture.mjs';
import {permitFor} from './attachment_question_fixture.mjs';
import {AttachmentReceiver} from '../extension/attachment-transfer.mjs';
import {AttachmentCompletionFlow} from '../extension/attachment-completion-flow.mjs';
import {FileInputTransfer} from '../extension/file-input-transfer.mjs';

export async function flowFixture({contents,delayAnswer=0,hook=()=>{},extra={},nativeCheckboxEvents=true}={}) {
  const bytes=await byteFixture(contents),f=await preparationFixture({files:[],nativeCheckboxEvents});
  f.strip.remove();f.input.value='';f.wrapper.setAttribute('data-replicated-value','');f.send.disabled=true;
  f.manifest=structuredClone(bytes.frames[0].manifest);bytes.offer.deadline_ms=Date.now()+30000;
  bytes.frames[0].deadline_ms=bytes.offer.deadline_ms;
  const receiver=new AttachmentReceiver(bytes.offer);for(const frame of bytes.frames)await receiver.accept(frame);
  const native=nativeSelectionFixture(f.document),requests=[];
  const binding={intent_id:'8'.repeat(32),selection_id:'7'.repeat(32),context_id:bytes.offer.context_id,
    manifest_sha256:bytes.offer.manifest_sha256,deadline_ms:bytes.offer.deadline_ms};
  const selectionReceipt={ok:true,code:'ATTACHMENT_FILE_SELECTION_RECORDED',...binding,file_cards_observed:true,
    file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};
  let timer=null;
  const options={offer:bytes.offer,context:f.context,manifest:f.manifest,job:f.job,doc:f.document,
    platform:new FileInputTransfer(native.realm),readContext:()=>structuredClone(f.context),
    exchange:async(action,request,signal)=>{
      requests.push({action,request:structuredClone(request)});
      let result;
      if(action==='intent') {
        const {selection_id,...intent}=binding;
        result={ok:true,code:'ATTACHMENT_UPLOAD_INTENT_RECORDED',...intent,
          file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};
      }else if(action==='selection_permit')result={format:'attachment_file_selection_permit_v1',...binding,
        file_selection_enabled:true,poe_send_enabled:false,upload_verified:false};
      else if(action==='selection_result')result=structuredClone(selectionReceipt);
      else if(action==='question_submit')result=await permitFor(request);
      else if(action==='answer_complete')result=await completeReceipt(request);
      else throw Error('unexpected action');
      await hook(action,result,f,signal);return result;
    },click:button=>{
      f.clickCount++;button.click();
      if(delayAnswer)timer=setTimeout(()=>{timer=null;postAnswer(f,f.manifest.files,f.job.question);},delayAnswer);
      else postAnswer(f,f.manifest.files,f.job.question);
    },...extra};
  const flow=new AttachmentCompletionFlow(options);
  return {...f,flow,options,requests,native,receiver,offer:bytes.offer,frames:bytes.frames,
    dispose:()=>{if(timer!==null)clearTimeout(timer);flow.cancel();receiver.cancel();}};
}
