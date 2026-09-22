import assert from 'node:assert/strict';
import {createVideoPagePreparer} from '../extension/poe-video-document.mjs';
import {fixture as parameterFixture} from './video_parameter_fixture.mjs';

export function fixture(){
  const f=parameterFixture();f.draftSets=0;f.inputEvents=0;f.submitClicks=0;f.keyEvents=0;
  const setter=Object.getOwnPropertyDescriptor(f.dom.window.HTMLTextAreaElement.prototype,'value')?.set;
  assert.equal(typeof setter,'function');
  class SyntheticTextarea {}
  Object.defineProperty(SyntheticTextarea.prototype,'value',{set(value){f.draftSets++;setter.call(this,value);}});
  f.scope.HTMLTextAreaElement=SyntheticTextarea;
  f.onInput=()=>{
    f.dom.input.parentElement.parentElement.setAttribute('data-input-is-empty','false');
    f.dom.input.parentElement.lastElementChild.textContent=f.dom.input.value;f.dom.send.disabled=false;
  };
  f.dom.input.addEventListener('input',()=>{f.inputEvents++;f.onInput();});
  f.dom.input.addEventListener('keydown',()=>f.keyEvents++);f.dom.send.addEventListener('click',()=>f.submitClicks++);
  f.page=createVideoPagePreparer({chromeAPI:f.api,clock:()=>f.now,monotonic:()=>f.mono});
  f.prepare=()=>f.page.prepare(f.context,f.abort.signal);f.write=()=>f.page.writeDraft(f.context,f.abort.signal);
  return f;
}
