import {createHash} from 'node:crypto';
import {fixture,manifest,QUESTION,CHAT,SAMPLE} from './attachment_answer_fixture.mjs';
import {poeAttachmentAnswerDom} from '../extension/poe-attachment-answer-dom.mjs';

export const hash=text=>createHash('sha256').update(text).digest('hex');
export const PARAMETERS={web_search:false,verbosity:'low',reasoning_effort:'low'};
export function followupFixture(link=null) {
  const f=fixture(link?.manifest.files??[SAMPLE]);
  // Reconstruct observed PDF labels, including the 64 KiB two-page fixture.
  // The original completion crosses the real Native pipe with this same label.
  if(link?.ui.rounded_size_files===1&&link.manifest.files.length===1&&
    link.manifest.files[0].mime==='application/pdf'&&[1805,65536].includes(link.manifest.files[0].size))
    f.cards[0].querySelector('[class^="FileInfo_metadata__"]').lastChild.textContent=
      link.manifest.files[0].size===65536?' · 66 kB':' · 2 kB';
  globalThis.Event=f.window.Event;globalThis.HTMLTextAreaElement=f.window.HTMLTextAreaElement;
  globalThis.HTMLSelectElement=f.window.HTMLSelectElement;delete globalThis.__feishuPoeOwnerTextV1;
  if(link){f.user.id=link.ui.user_message_id;f.assistant.id=link.ui.assistant_message_id;
    f.question.textContent=link.question;f.answer.textContent=link.ui.answer;location.href=link.chat_url;}
  const descriptor=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value');
  Object.defineProperty(HTMLSelectElement.prototype,'value',{...descriptor,set(value){
    for(const option of this.querySelectorAll('option')){
      if(option.value===value)option.setAttribute('selected','');else option.removeAttribute('selected');}
  }});
  const opener=document.createElement('button');opener.setAttribute('aria-label','Additional input');f.root.append(opener);
  const panel=document.createElement('div');panel.setAttribute('role','dialog');panel.setAttribute('data-pdl-popover-overlay','');
  panel.setAttribute('data-status','unmounted');panel.style.display='none';
  const section=(title,label,control)=>`<div data-pdl-collapsible-card-root><button data-pdl-collapsible-card-header>${title}</button><label>${label}</label>${control}</div>`;
  const select=(values,chosen)=>`<select>${values.map(v=>`<option value="${v}" ${v===chosen?'selected':''}>${v}</option>`).join('')}</select>`;
  panel.innerHTML='<div class="ChatMessageCustomUIButton_customUITopLevelContainer__BFywP">'+
    section('Web Search','Enable Web Search','<input type="checkbox">')+
    section('Verbosity','Verbosity',select(['low','medium','high'],'medium'))+
    section('Reasoning','Reasoning Effort',select(['none','low','medium','high','xhigh'],'none'))+'</div>';
  document.body.append(panel);const checkbox=panel.querySelector('input');checkbox.checked=true;
  checkbox.addEventListener('click',()=>{checkbox.checked=!checkbox.checked;});
  opener.addEventListener('click',()=>{
    const opening=panel.style.display==='none';panel.style.display=opening?'block':'none';panel.setAttribute('data-status',opening?'open':'close');
  });
  let clicks=0,fileEvents=0;
  f.input.addEventListener('input',()=>{f.send.disabled=!f.input.value;});
  f.upload.addEventListener('change',()=>fileEvents++);
  f.send.addEventListener('click',()=>{clicks++;f.input.value='';f.send.disabled=true;});
  const ui=link?.ui??poeAttachmentAnswerDom({chat_url:CHAT,question:QUESTION,manifest:manifest([SAMPLE]),prior:null});
  const history=link?.history??[{user_message_id:ui.user_message_id,assistant_message_id:ui.assistant_message_id,
    question_hash:hash(QUESTION),answer_hash:hash(ui.answer)}];
  const commitment=link??{format:'attachment_text_followup_v1',capability:'poe_attachment_followup_v1',
    opt_in_sha256:'a'.repeat(64),origin_task_id:'a'.repeat(32),origin_sha256:'b'.repeat(64),session_id:'c'.repeat(32),
    history,chat_url:CHAT,document_id:'synthetic-document',tab_id:10,manifest:manifest([SAMPLE]),question:QUESTION,ui};
  const args={task_id:'d'.repeat(32),question:'继续问测试代号',target_url:commitment.chat_url,history,
    parameters:PARAMETERS,parameter_version:4,attachment_followup:commitment};
  const append=(question,answer,uid='message-2001',aid='message-2002')=>{
    const user=f.user.cloneNode(true);user.id=uid;user.querySelector('[class^="Attachments_attachments__"]').remove();
    user.querySelector('p').textContent=question;
    const assistant=f.assistant.cloneNode(true);assistant.id=aid;
    assistant.querySelector('[class^="Prose_prose__"]').textContent='';
    const p=document.createElement('p');p.textContent=answer;assistant.querySelector('[class^="Prose_prose__"]').append(p);
    f.history.append(user,assistant);return {user,assistant};
  };
  return {...f,args,append,opener,panel,clicks:()=>clicks,fileEvents:()=>fileEvents};
}
