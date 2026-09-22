import {questionFixture} from './attachment_question_fixture.mjs';

export async function preparationFixture({slowClose=false,delayMount=false,files,nativeCheckboxEvents=true}={}) {
  const f=await questionFixture(files),doc=f.document,win=doc.defaultView;
  globalThis.HTMLTextAreaElement=win.HTMLTextAreaElement;globalThis.HTMLSelectElement=win.HTMLSelectElement;
  globalThis.Event=win.Event;delete globalThis.__feishuPoeOwnerTextV1;
  const descriptor=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value');
  Object.defineProperty(HTMLSelectElement.prototype,'value',{...descriptor,set(value){
    for(const option of this.querySelectorAll('option')) {
      if(option.value===value)option.setAttribute('selected','');else option.removeAttribute('selected');
    }
  }});
  f.input.value='';f.wrapper.setAttribute('data-replicated-value','');
  const opener=doc.createElement('button');opener.setAttribute('aria-label','Additional input');opener.setAttribute('aria-expanded','false');f.root.append(opener);
  const panel=doc.createElement('div');panel.setAttribute('role','dialog');panel.setAttribute('data-pdl-popover-overlay','');
  panel.setAttribute('data-status','unmounted');panel.style.display='none';
  const section=(title,label,control)=>`<div data-pdl-collapsible-card-root><button data-pdl-collapsible-card-header>${title}</button><label>${label}</label>${control}</div>`;
  const select=(values,chosen)=>`<select>${values.map(v=>`<option value="${v}" ${v===chosen?'selected':''}>${v}</option>`).join('')}</select>`;
  panel.innerHTML='<div class="ChatMessageCustomUIButton_customUITopLevelContainer__BFywP">'+
    section('Web Search','Enable Web Search','<input type="checkbox">')+
    section('Verbosity','Verbosity',select(['low','medium','high'],'medium'))+
    section('Reasoning','Reasoning Effort',select(['none','low','medium','high','xhigh'],'none'))+'</div>';
  const checkbox=panel.querySelector('input');checkbox.checked=true;
  const counts={open:0,close:0,checkbox:0,select:0,fill:0,send:0,files:0};
  checkbox.addEventListener('click',()=>{
    counts.checkbox++;checkbox.checked=!checkbox.checked;
    if(nativeCheckboxEvents)for(const type of ['input','change']){
      // WPT checkbox.html: click() is untrusted; its activation input/change are trusted.
      const event=new win.Event(type,{bubbles:true});Object.defineProperty(event,'isTrusted',{value:true});
      checkbox.dispatchEvent(event);
    }
  });
  for(const s of panel.querySelectorAll('select'))s.addEventListener('change',()=>counts.select++);
  f.input.addEventListener('input',()=>{counts.fill++;f.wrapper.setAttribute('data-replicated-value',f.input.value);});
  f.send.addEventListener('click',()=>counts.send++);
  f.upload.addEventListener('change',()=>counts.files++);
  opener.addEventListener('click',()=>{
    if(opener.getAttribute('aria-expanded')==='true') {
      counts.close++;opener.setAttribute('aria-expanded','false');panel.setAttribute('data-status','close');
      if(!slowClose){panel.style.display='none';panel.remove();}
    }else {
      counts.open++;opener.setAttribute('aria-expanded','true');panel.setAttribute('data-status','open');panel.style.display='block';
      if(!delayMount)doc.body.append(panel);
    }
  });
  const job={task_id:'c'.repeat(32),question:f.questionText,parameters:{web_search:false,verbosity:'low',reasoning_effort:'low'},parameter_version:4};
  return {...f,opener,panel,checkbox,counts,job};
}
export function preparationOptions(f,extra={}) {
  return {context:f.context,manifest:f.manifest,selectionReceipt:f.selectionReceipt,job:f.job,
    readContext:()=>structuredClone(f.context),doc:f.document,...extra};
}
