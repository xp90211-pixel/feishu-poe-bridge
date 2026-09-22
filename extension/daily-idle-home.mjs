// Serialized into the already-owned idle tab. This only reads the observed
// logged-in home composer; it never accepts a task target or proves cleanup.
export function inspectDailyIdleHome({document:doc=globalThis.document,window:win=globalThis,
  location:loc=globalThis.location}={}) {
  const no=()=>({ok:false,code:'DAILY_IDLE_HOME_UNVERIFIED'});
  try{
    if(loc.href!=='https://poe.com/')return no();
    const list=(root,selector)=>Array.from(root.querySelectorAll(selector));
    const visible=node=>{
      if(!node?.isConnected)return false;
      for(let p=node;p;p=p.parentElement){
        const s=win.getComputedStyle(p);
        if(p.hidden||p.inert||p.getAttribute('aria-hidden')==='true'||s.display==='none'||
          ['hidden','collapse'].includes(s.visibility)||s.contentVisibility==='hidden'||s.opacity==='0')return false;
      }
      return true;
    };
    const disabled=node=>node.disabled||node.hasAttribute('disabled')||node.getAttribute('aria-disabled')==='true'
      ||Boolean(node.closest('fieldset[disabled]'));
    if(list(doc,'iframe').some(e=>/captcha|challenge/iu.test(`${e.getAttribute('src')??''} ${e.getAttribute('title')??''}`))
      ||list(doc,'input[type="password"],[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open]').some(visible))return no();
    const mains=list(doc,'main');
    if(mains.length!==1)return no();
    const main=mains[0],inputs=list(main,'textarea');
    if(inputs.length!==1)return no();
    const labels=[{locale:'en',input:'Start a new chat',send:'Send message',settings:'Settings'},
      {locale:'zh-CN',input:'开始新的聊天',send:'发送信息',settings:'设置'}]
      .find(value=>value.input===inputs[0].getAttribute('placeholder'));
    if(!labels)return no();
    const legacy=labels.locale==='en'?list(doc,'button[aria-label="Settings"]').filter(visible):[];
    const links=list(doc,`ul[data-pdl-sidebar-menu] a[href="/settings"][aria-label="${labels.settings}"]`).filter(visible);
    const settings=[...legacy,...links],sends=list(main,`button[aria-label="${labels.send}"]`);
    if(settings.length!==1||disabled(settings[0])||sends.length!==1)return no();
    if(links.length){
      const group=links[0].closest('ul[data-pdl-sidebar-menu]');
      const buttons=list(group,'li[data-pdl-sidebar-menu-item] button[data-pdl-sidebar-menu-button]').filter(visible);
      if(buttons.length!==1)return no();
      const button=buttons[0],label=button.getAttribute('aria-label'),images=list(button,'[data-pdl-avatar] img'),spans=list(button,'span');
      if(!label?.trim()||label.length>160||disabled(button)||button.getAttribute('data-state')!=='closed'
        ||images.length!==1||images[0].getAttribute('alt')!==label||spans.length!==1||spans[0].textContent!==label)return no();
    }
    const input=inputs[0],send=sends[0];
    if(!visible(input)||disabled(input)||input.readOnly
      ||input.value!==''||!visible(send)||!disabled(send))return no();
    const wrapper=input.closest('[class*="GrowingTextArea_growWrap__"]');
    if(!wrapper||!main.contains(wrapper))return no();
    const mirrors=list(wrapper,'[class*="GrowingTextArea_hidden__"]');
    if(mirrors.length!==1||mirrors[0].textContent.trim()!==''||
      (wrapper.getAttribute('data-replicated-value')??'').trim()!=='')return no();
    const uploads=list(doc,'input[type="file"]');
    if(uploads.length!==1||!main.contains(uploads[0])||uploads[0].value!==''||uploads[0].files?.length!==0)return no();
    if(list(main,'[class*="ChatMessage_chatMessage__"],[class*="ChatMessageInputAttachments_attachment__"],'
      +'[class*="Attachments_attachment__"],[class*="FilePreview"],[class*="FileCard"],button[aria-label="Stop message"]').length)return no();
    if(list(wrapper,'[class*="ChatMessageInputAttachments_container__"]').some(e=>e.children.length))return no();
    return {ok:true,code:'DAILY_IDLE_HOME_VERIFIED'};
  }catch{return no();}
}
