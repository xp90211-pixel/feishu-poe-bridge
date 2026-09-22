import {parseHTML} from 'linkedom';
import {pngImage} from './attachment_png_fixture.mjs';

// Sanitized structure from the one real 109-byte Nano question on 2026-09-08.
// IDs, chat path and CDN path below are synthetic. No live resource is fetched.
export const CHAT='https://poe.com/chat/synthetic1234';
export const QUESTION='附件里的测试代号是什么？只回复代号，不要联网搜索。';
export const SAMPLE={id:'a'.repeat(32),name:'attachment-test.txt',size:109,mime:'text/plain',
  sha256:'ab7a020c333c22a9d68acebd0153669af6c003ec5a31a030671824bce1e8162c'};
export const manifest=files=>({files:structuredClone(files),total_bytes:files.reduce((n,f)=>n+f.size,0),chunk_bytes:16384});
export const args=(files=[SAMPLE])=>({chat_url:CHAT,question:QUESTION,manifest:manifest(files),prior:null});
export const style=e=>({display:e.style.display||'block',visibility:e.style.visibility||'visible',
  opacity:e.style.opacity||'1',contentVisibility:e.style.contentVisibility||'visible'});

// Visible collapsed control observed on the completed two-TXT Nano answer,
// 2026-09-09. It contains no reasoning body and is never clicked by the reader.
export function prependCollapsedThinking(prose) {
  const root=prose.ownerDocument.createElement('div');
  root.className='MarkdownThinkingBlock_root__aOFc3';
  root.innerHTML='<button class="Button_root__gehqi Button_ghost__HfLjW Button_sm__pnhBl Button_center__7AYfG MarkdownThinkingBlock_header__BcVBZ" type="button" data-theme="ghost">'+
    '<span class="Button_label__LJZ_r">Thinking</span>'+
    '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" fill="none" viewBox="0 0 24 24" class="-rotate-90" style="height: 18px; width: 18px; display: block; flex: 0 0 auto;">'+
    '<path fill="currentColor" d="M17.293 8.293a1 1 0 1 1 1.414 1.414l-6 6a1 1 0 0 1-1.414 0l-6-6a1 1 0 1 1 1.414-1.414L12 13.586z"></path></svg></button>';
  prose.prepend(root);
  return {root,header:root.firstElementChild,label:root.querySelector('span'),arrow:root.querySelector('svg'),path:root.querySelector('path')};
}

const body='<div class="Message_messageTextContainer__w64Sc"><div class="Message_selectableText__SQ8WH">'+
  '<div class="Markdown_markdownContainer__Tz3HQ"><div class="Prose_prose__qKIED"><p></p></div></div></div></div>';
export function fixture(files=[SAMPLE]) {
  const {window}=parseHTML('<html><body><main><h2>GPT-5.4-Nano</h2><section id="history"></section>'+
    '<div class="GrowingTextArea_growWrap__im5W3 ChatMessageInputContainer_textArea__fNi6E">'+
    '<div class="GrowingTextArea_hidden__xLW0K" style="visibility:hidden"></div>'+
    '<textarea placeholder="Message"></textarea></div><button aria-label="Select attachment"></button>'+
    '<button aria-label="Send message" disabled></button><input type="file" multiple hidden></main></body></html>');
  globalThis.document=window.document;globalThis.location={href:CHAT};globalThis.getComputedStyle=style;
  const user=document.createElement('div');user.id='message-1001';user.className='ChatMessage_chatMessage__xkgHx';
  user.setAttribute('data-complete','true');
  user.innerHTML='<div class="ChatMessage_messageRow__DHlnq"><div class="ChatMessage_messageWrapper__4Ugd6 ChatMessage_rightSideMessageWrapper__r0roB">'+
    '<div class="Message_rowWithFooter__FShU6"><div class="Message_row__ug_UU Message_rightSideMessageRow__23wdY">'+
    '<div class="Message_messageBubbleWrapper__sEq8z"><div class="Message_rightSideMessageBubble__ioa_i">'+
    '<div class="Message_bubbleContent__CHnFU">'+body+'<div class="Attachments_attachments__x_H2Q"></div>'+
    '<div class="Message_messageMetadataContainer__nBPq7"><span>2:24 PM</span></div></div></div></div></div></div></div></div>';
  user.querySelector('p').textContent=QUESTION;
  const strip=user.querySelector('[class^="Attachments_attachments__"]');
  const cards=files.map(file=>{
    if(file.mime==='image/png'){const card=pngImage(document,file,true);strip.append(card);return card;}
    const card=document.createElement('a');card.className='FileInfo_fileInfo__5ZvMO Attachments_attachment___L7ZA';
    card.setAttribute('href','https://pfst.cf2.poecdn.net/synthetic/fixture.txt');card.setAttribute('target','_blank');
    card.setAttribute('alt',file.name);
    card.innerHTML='<img class="FileInfo_fileTypePreviewIcon__9_t4E">'+
      '<div class="FileInfo_textPane__d9VVB"><div class="FileInfo_title__sUM2l"></div>'+
      '<div class="FileInfo_metadata__Wu4uZ"><span class="FileInfo_fileType__KZDVV">TXT</span></div></div>';
    card.querySelector('img').setAttribute('alt',file.name);card.querySelector('[class^="FileInfo_title__"]').textContent=file.name;
    card.querySelector('[class^="FileInfo_fileType__"]').textContent=file.mime==='application/pdf'?'PDF':'TXT';
    card.querySelector('[class^="FileInfo_metadata__"]').append(document.createTextNode(` · ${file.size} byte`));
    strip.append(card);return card;
  });
  const assistant=document.createElement('div');assistant.id='message-1002';assistant.className=user.className;
  assistant.setAttribute('data-complete','true');
  assistant.innerHTML='<div class="LeftSideMessageHeader_leftSideMessageHeader__5CfdD">'+
    '<div class="BotMessageHeader_wrapper__gvvdw"><div role="link" class="BotHeader_title__cURS_">'+
    '<div class="BotHeader_textContainer__kVf_I"><p class="BotHeader_name__LTHLn">GPT-5.4-Nano</p></div></div></div></div>'+
    '<div class="ChatMessage_messageRow__DHlnq"><div class="ChatMessage_messageWrapper__4Ugd6">'+
    '<div class="Message_rowWithFooter__FShU6"><div class="Message_row__ug_UU"><div class="Message_messageBubbleWrapper__sEq8z">'+
    '<div class="Message_leftSideMessageBubble__VPdk6"><div class="MessageOverflowActions_overflowActionsWrapper__uC5oj MessageOverflowActions_hidden__8x_8Y" style="opacity:0">'+
    '<button aria-label="Follow up"></button><button aria-label="Copy message"></button><button aria-label="More actions"></button></div>'+
    '<div class="Message_bubbleContent__CHnFU">'+body+'<div class="Message_messageMetadataContainer__nBPq7"><span>2:24 PM</span></div>'+
    '</div></div></div></div></div></div></div>';
  assistant.querySelector('[class^="Prose_prose__"] p').textContent='海星73';
  const history=document.getElementById('history');history.append(user,assistant);
  return {window,root:document.querySelector('main'),history,user,assistant,strip,cards,
    question:user.querySelector('p'),answer:assistant.querySelector('[class^="Prose_prose__"] p'),
    toolbar:assistant.querySelector('[class^="MessageOverflowActions_"]'),
    input:document.querySelector('textarea'),send:document.querySelector('[aria-label="Send message"]'),
    upload:document.querySelector('input[type="file"]')};
}
