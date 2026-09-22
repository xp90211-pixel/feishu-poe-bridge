import {parseHTML} from 'linkedom';
const ENTRY='https://poe.com/Gemini-Omni-1.1-Flash';
// Reduced observed composer/panel. FileList is a synthetic DOM capability here,
// not proof that the read-only browser tool or original extension exposed it.
export function fixture({panel=false}={}){
  const {window}=parseHTML(`<html><body><h2 class="BotInfoCardHeader_botName__synthetic">Gemini-Omni-1.1-Flash</h2>
    <div class="ChatMessageInputFooter_footer__synthetic"><div class="ChatMessageInputContainer_inputContainer__synthetic" data-input-is-empty="true">
    <div class="GrowingTextArea_growWrap__synthetic ChatMessageInputContainer_textArea__synthetic"><textarea class="GrowingTextArea_textArea__synthetic" placeholder="Message"></textarea><div class="GrowingTextArea_hidden__synthetic"></div></div>
    <div><input type="file" multiple><button data-button-custom-ui="true" aria-label="Additional input" aria-haspopup="dialog" aria-expanded="false"></button></div>
    <div><button data-button-send="true" aria-label="Send message" disabled></button></div></div></div></body></html>`);
  globalThis.document=window.document;globalThis.location={href:ENTRY};
  Object.defineProperty(document,'visibilityState',{value:'visible',configurable:true});
  globalThis.getComputedStyle=node=>({display:node.style.display||'block',opacity:node.style.opacity||'1',
    visibility:node.style.visibility||(node.className.startsWith('GrowingTextArea_hidden__')?'hidden':'visible')});
  const file=document.querySelector('input[type="file"]');
  Object.defineProperty(file,'files',{value:{length:0,item:()=>null},configurable:true});
  const f={window,document,input:document.querySelector('textarea'),file,opener:document.querySelector('[data-button-custom-ui]'),
    send:document.querySelector('[data-button-send]')};
  f.add=(html)=>{document.body.insertAdjacentHTML('beforeend',html);};
  f.open=()=>{
    f.opener.setAttribute('aria-expanded','true');f.opener.setAttribute('aria-controls','synthetic-panel');
    f.add(`<div id="synthetic-panel" role="dialog" data-pdl-popover-overlay data-status="open">
    <button data-pdl-collapsible-card-header aria-expanded="true" aria-controls="synthetic-section">Generation</button>
    <div id="synthetic-section"><div class="ChatMessageCustomUIButton_controlsContainer__synthetic">
    <div class="ChatMessageCustomUIButton_component__synthetic"><label>Task</label><div><select>
      <option value="auto" selected>Auto</option><option value="reference_to_video">Use references</option>
      <option value="image_to_video">First and last frame (2 images)</option><option value="extend">Extend scene</option></select></div></div>
    <div class="ChatMessageCustomUIButton_component__synthetic"><label>Resolution</label><div><select>
      <option value="360p">360p</option><option value="720p">720p</option><option value="1080p" selected>1080p</option><option value="4k">4K</option></select></div></div>
    <div class="ChatMessageCustomUIButton_component__synthetic"><label>Aspect ratio</label><div role="group" data-pdl-toggle-group>
      <button data-pdl-toggle-group-item data-value="16:9" aria-checked="true" data-state="on">16:9</button>
      <button data-pdl-toggle-group-item data-value="9:16" aria-checked="false" data-state="off">9:16</button>
    </div></div></div></div><button>Reset all</button></div>`);
    for(const select of document.querySelectorAll('select'))Object.defineProperty(select,'selectedIndex',{
      configurable:true,get(){return Array.from(select.options).findIndex(option=>option.selected);}});
  };
  if(panel)f.open();return f;
}
