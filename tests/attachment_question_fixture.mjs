import {fixture as answerFixture,SAMPLE,manifest as makeManifest,QUESTION} from './attachment_answer_fixture.mjs';
import {attachmentCanonical,attachmentDigest} from '../extension/attachment-transfer.mjs';

export const ENTRY='https://poe.com/GPT-5.4-Nano';
export async function questionFixture(files=[SAMPLE]) {
  const f=answerFixture(files),doc=document;f.history.replaceChildren();location.href=ENTRY;
  const marker=doc.createElement('p');marker.textContent='New chat';f.root.prepend(marker);
  const strip=doc.createElement('div');strip.className='HorizontallyScrollable_container__biWGT ChatMessageInputAttachments_container__AAxGu';
  const wrapper=f.input.parentElement;wrapper.append(strip);wrapper.setAttribute('data-replicated-value',QUESTION);
  f.input.value=QUESTION;f.send.disabled=false;
  const cards=f.cards.map(posted=>{
    const card=doc.createElement('div');card.className='Dismissable_dismissableContainer__4Q5Jv ChatMessageInputAttachments_attachment__ZTrHT';
    const info=doc.createElement('div');info.className='FileInfo_fileInfo__5ZvMO';info.append(...Array.from(posted.children));
    const remove=doc.createElement('button');remove.className='Dismissable_dismissButton__faL3Y';
    remove.innerHTML='<svg class="Dismissable_icon__nU8Xb"><path d="M0 0"></path></svg>';
    card.append(info,remove);strip.append(card);return card;
  });
  const manifest=makeManifest(files),context={tab_id:12,document_id:'synthetic-document',target_url:ENTRY,
    history_sha256:'4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'};
  const selectionReceipt={ok:true,code:'ATTACHMENT_FILE_SELECTION_RECORDED',intent_id:'1'.repeat(32),selection_id:'2'.repeat(32),
    context_id:'3'.repeat(64),manifest_sha256:await attachmentDigest(new TextEncoder().encode(attachmentCanonical(manifest))),
    deadline_ms:Date.now()+30000,file_cards_observed:true,file_selection_enabled:false,poe_send_enabled:false,upload_verified:false};
  const preparationProof={format:'attachment_question_preparation_v1',task_id:'c'.repeat(32),selection_id:selectionReceipt.selection_id,
    manifest_sha256:selectionReceipt.manifest_sha256,question_sha256:await attachmentDigest(new TextEncoder().encode(QUESTION)),
    deadline_ms:selectionReceipt.deadline_ms,parameters:{web_search:false,verbosity:'low',reasoning_effort:'low'},parameter_version:4,
    panel_closed:true,poe_send_enabled:false,file_selection_enabled:false,upload_verified:false};
  return {...f,document:doc,wrapper,strip,cards,manifest,context,selectionReceipt,questionText:QUESTION,preparationProof,
    preparation:{read:()=>structuredClone(preparationProof),release:()=>{},cancel:()=>{}},clickCount:0,requests:[],trace:[]};
}
export async function permitFor(request) {
  return {format:'attachment_question_submit_permit_v2',submit_id:'4'.repeat(32),
    ...Object.fromEntries(['intent_id','selection_id','context_id','manifest_sha256','question_sha256','deadline_ms'].map(k=>[k,request[k]])),
    request_sha256:await attachmentDigest(new TextEncoder().encode(attachmentCanonical(request))),
    preparation_sha256:await attachmentDigest(new TextEncoder().encode(attachmentCanonical(request.preparation))),
    max_clicks:1,poe_send_enabled:true,file_selection_enabled:false,upload_verified:false};
}
export function options(f,extra={}) {
  return {context:f.context,manifest:f.manifest,selectionReceipt:f.selectionReceipt,question:f.questionText,preparation:f.preparation,doc:f.document,
    readContext:()=>structuredClone(f.context),requestId:()=> '5'.repeat(32),
    exchange:async request=>{f.trace.push('intent');f.requests.push(structuredClone(request));return permitFor(request);},
    click:()=>{f.trace.push('click');f.clickCount++;},...extra};
}
