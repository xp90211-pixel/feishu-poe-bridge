// Fixed read-only Nano readiness check. It never reads cookies, returns account
// labels, edits a draft, opens a settings menu, or submits a question.
export function inspectLoginPage({document:doc=globalThis.document,window:win=globalThis,
  location:loc=globalThis.location}={}) {
  const no=code=>({ok:false,code});
  try {
    if(loc.href!=='https://poe.com/GPT-5.4-Nano')return no('HEADLESS_LOGIN_URL_CHANGED');
    const list=(root,selector)=>Array.from(root.querySelectorAll(selector));
    const visible=node=>{
      if(!node?.isConnected)return false;
      for(let p=node;p;p=p.parentElement){
        const style=win.getComputedStyle(p);
        if(p.hidden||p.inert||p.getAttribute('aria-hidden')==='true'||style.display==='none'
          ||['hidden','collapse'].includes(style.visibility)||style.contentVisibility==='hidden'||style.opacity==='0')return false;
      }
      return true;
    };
    const disabled=node=>node.disabled||node.hasAttribute('disabled')||node.getAttribute('aria-disabled')==='true';
    if(list(doc,'iframe').some(node=>/captcha|challenge/iu.test(`${node.getAttribute('src')??''} ${node.getAttribute('title')??''}`))
      ||doc.querySelector('#challenge-form')||/just a moment|security verification/iu.test(doc.title))return no('HEADLESS_LOGIN_CHALLENGE');
    if(list(doc,'input[type="password"],input[autocomplete="one-time-code"]').some(visible)
      ||list(doc,'a,button').some(node=>visible(node)&&/^(Log in|Sign in|登录)$/iu.test(node.textContent.trim())))return no('HEADLESS_LOGIN_REQUIRED');
    if(list(doc,'[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open]').some(visible))return no('HEADLESS_LOGIN_PAGE_BLOCKED');
    const mains=list(doc,'main');
    if(mains.length!==1)return no('HEADLESS_LOGIN_PAGE_LOADING');
    const main=mains[0],headings=list(main,'h2').filter(visible),inputs=list(main,'textarea');
    if(headings.length!==1||inputs.length!==1)return no('HEADLESS_LOGIN_PAGE_LOADING');
    if(headings[0].textContent.trim()!=='GPT-5.4-Nano')return no('HEADLESS_LOGIN_MODEL_CHANGED');
    // Both complete label sets were observed on the real blank Nano page.
    // html.lang remains en on the Chinese UI, so it is not a locale proof.
    const labels=[{locale:'en',input:'Message',send:'Send message',settings:'Settings'},
      {locale:'zh-CN',input:'信息',send:'发送信息',settings:'设置'}]
      .find(value=>value.input===inputs[0].getAttribute('placeholder'));
    if(!labels)return no('HEADLESS_LOGIN_LOCALE_UNSUPPORTED');
    const send=list(main,'button[aria-label]').filter(node=>node.getAttribute('aria-label')===labels.send);
    if(send.length!==1||!visible(send[0])||!disabled(send[0])||!visible(inputs[0])
      ||disabled(inputs[0])||inputs[0].readOnly||inputs[0].value!=='')return no('HEADLESS_LOGIN_COMPOSER_UNCONFIRMED');
    if(list(main,'[class*="ChatMessage_chatMessage__"],[class*="ChatMessageInputAttachments_attachment__"],button[aria-label="Stop message"]').length)
      return no('HEADLESS_LOGIN_PAGE_NOT_EMPTY');
    // Signed-in sidebar structure already observed by the original project.
    const settings=list(doc,'ul[data-pdl-sidebar-menu] a[href="/settings"][aria-label]')
      .filter(node=>visible(node)&&node.getAttribute('aria-label')===labels.settings);
    if(settings.length!==1)return no('HEADLESS_LOGIN_IDENTITY_UI_UNCONFIRMED');
    const group=settings[0].closest('ul[data-pdl-sidebar-menu]');
    const buttons=list(group,'li[data-pdl-sidebar-menu-item] button[data-pdl-sidebar-menu-button]').filter(visible);
    if(buttons.length!==1)return no('HEADLESS_LOGIN_IDENTITY_UI_UNCONFIRMED');
    const button=buttons[0],label=button.getAttribute('aria-label'),images=list(button,'[data-pdl-avatar] img'),spans=list(button,'span');
    if(!label?.trim()||label.length>160||disabled(button)||button.getAttribute('data-state')!=='closed'
      ||images.length!==1||images[0].getAttribute('alt')!==label||spans.length!==1||spans[0].textContent!==label)
      return no('HEADLESS_LOGIN_IDENTITY_UI_UNCONFIRMED');
    const fileInputs=list(doc,'input[type="file"]'),getter=Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype,'files')?.get;
    if(fileInputs.length!==1||typeof getter!=='function')return no('HEADLESS_LOGIN_FILES_UNCONFIRMED');
    const files=getter.call(fileInputs[0]);
    if(!(files instanceof win.FileList)||files.length!==0||win.FileList.prototype.item.call(files,0)!==null)
      return no('HEADLESS_LOGIN_FILES_UNCONFIRMED');
    const entries=win.performance.getEntriesByType('visibility-state');
    return {ok:true,code:'HEADLESS_LOGIN_UI_READY',signed_in_ui_verified:true,empty_composer:true,native_file_count:0,
      ui_locale:labels.locale,visibility:doc.visibilityState,initial_visibility:entries[0]?.name??null};
  } catch {return no('HEADLESS_LOGIN_LAYOUT_UNCONFIRMED');}
}
