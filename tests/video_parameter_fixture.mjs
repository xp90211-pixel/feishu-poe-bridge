import assert from 'node:assert/strict';
import vm from 'node:vm';
import {poeVideoDom} from '../extension/poe-video-dom.mjs';
import {createVideoParameterPreparer} from '../extension/poe-video-document.mjs';
import {fixture as documentFixture} from './video_document_fixture.mjs';

export function fixture(){
  const f=documentFixture();f.clicks=0;f.sets=0;f.changes=0;f.onOpen=()=>{};f.onChange=()=>{};
  class SyntheticSelect {}
  Object.defineProperty(SyntheticSelect.prototype,'value',{set(value){
    f.sets++;assert.equal(value,'360p');Array.from(this.options).find(option=>option.value===value).selected=true;
  }});
  // Linkedom exposes a getter-only select value. This explicit test shim
  // models the native setter; it is not a claim of original-Chrome execution.
  Object.assign(f.scope,{Date:{now:()=>f.now},performance:{now:()=>f.mono},
    HTMLSelectElement:SyntheticSelect,Event:f.dom.window.Event});
  f.dom.opener.addEventListener('click',()=>{
    f.clicks++;
    if(f.dom.opener.getAttribute('aria-expanded')==='false'){
      f.dom.open();f.onOpen();
      f.dom.document.querySelectorAll('select')[1]?.addEventListener('change',()=>{f.changes++;f.onChange();});
    }else{
      f.dom.document.getElementById('synthetic-panel').remove();
      f.dom.opener.setAttribute('aria-expanded','false');f.dom.opener.removeAttribute('aria-controls');
    }
  });
  f.context={...f.context,question:'Synthetic local parameter preparation.',generation:{task:'Auto',resolution:'360p',aspect_ratio:'16:9'}};
  f.preparer=createVideoParameterPreparer({chromeAPI:f.api,clock:()=>f.now,monotonic:()=>f.mono});
  f.prepare=()=>f.preparer.prepare(f.context,f.abort.signal);
  f.action=(action,args={deadline_ms:f.now+5000})=>vm.runInNewContext('('+poeVideoDom.toString()+')(...args)',
    {...f.scope,args:[action,args]});
  return f;
}
