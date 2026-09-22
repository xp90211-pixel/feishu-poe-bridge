import {fixture as answerFixture,CHAT} from './attachment_answer_fixture.mjs';
import {questionFixture,options} from './attachment_question_fixture.mjs';
import {AttachmentQuestionSubmitter} from '../extension/attachment-question-submitter.mjs';
import {attachmentCanonical,attachmentDigest} from '../extension/attachment-transfer.mjs';
import {decodedImage} from './attachment_png_fixture.mjs';

// Build synthetic post-submit rows while preserving the original document/main.
export function postAnswer(f,files=f.manifest.files,question=f.questionText,answer='海星73') {
  const prior={document:globalThis.document,location:globalThis.location,getComputedStyle:globalThis.getComputedStyle};
  const posted=answerFixture(files);
  posted.question.textContent=question;posted.answer.textContent=answer;
  const user=f.document.importNode(posted.user,true),assistant=f.document.importNode(posted.assistant,true);
  for(const file of files.filter(file=>file.mime==='image/png')){
    const image=[...user.querySelectorAll('img')].find(image=>image.getAttribute('alt')===file.name);
    decodedImage(image,file);
  }
  Object.assign(globalThis,prior);location.href=CHAT;
  const history=f.document.getElementById('history');history.replaceChildren(user,assistant);
  for(const node of f.document.querySelectorAll('main p'))if(node.textContent==='New chat')node.remove();
  f.input.value='';f.wrapper.setAttribute('data-replicated-value','');f.send.disabled=true;
  for(const strip of f.wrapper.querySelectorAll('[class*="ChatMessageInputAttachments_container__"]'))strip.replaceChildren();
  f.postedUser=user;f.postedAssistant=assistant;
  f.postedAnswer=assistant.querySelector('[class^="Prose_prose__"] p');
}

export async function completeReceipt(request) {
  return {format:'attachment_answer_complete_receipt_v1',completion_id:'9'.repeat(32),submit_id:request.submit_id,
    request_sha256:await attachmentDigest(new TextEncoder().encode(attachmentCanonical(request))),
    answer_recorded:true,outbox_recorded:true,poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};
}

export async function completionFixture({post=true,...extra}={}) {
  const f=await questionFixture();f.completionRequests=[];
  f.gate=new AttachmentQuestionSubmitter(options(f,{...extra,click:()=>{f.clickCount++;if(post)postAnswer(f);}}));
  await f.gate.submit();f.ticket=f.gate.takeObservation();
  f.collectOptions={ticket:f.ticket,readContext:()=>structuredClone(f.context),
    exchange:async request=>{f.completionRequests.push(structuredClone(request));return completeReceipt(request);}};
  return f;
}
