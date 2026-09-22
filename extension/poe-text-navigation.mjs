// Navigation is only for the dedicated, user-selected Poe tab. No tab discovery.
import {DEFAULT_TEXT_BOT,isTextUrl} from './poe-text-channels.mjs';
const fail=code=>Object.assign(new Error(code),{code});
export async function prepareTextPage({tabId,target,getTab,updateTab,guard,pause,current,botIds=[DEFAULT_TEXT_BOT]}) {
  if(!isTextUrl(target,botIds))throw fail('POE_URL_REJECTED');
  const activateTarget=async()=>{
    const checkTab=async()=>{
      const value=await getTab(tabId);current();
      if(value?.id!==tabId||value.url!==target||value.pendingUrl||typeof value.active!=='boolean')throw fail('POE_PAGE_CHANGED');
      return value;
    };
    const checkPage=async()=>{
      const proof=await guard();current();
      if(proof?.ok!==true)throw fail(proof?.code||'POE_PAGE_BLOCKED');
      if(proof.url!==target)throw fail('POE_PAGE_CHANGED');
    };
    if((await checkTab()).active)return;
    // A background tab may not advance the site's popover animation. Activate
    // only this already selected, revalidated tab; never discover another one.
    await checkPage();await checkTab();
    await updateTab(tabId,{active:true});current();
    for(let i=0;i<60;i++) {
      if((await checkTab()).active){await checkPage();return;}
      await pause(250);current();
    }
    throw fail('POE_PAGE_NOT_VISIBLE');
  };
  current();
  const tab=await getTab(tabId);current();
  if(!tab||tab.id!==tabId||!isTextUrl(tab.url,botIds)||tab.pendingUrl)throw fail('POE_PAGE_CHANGED');
  const check=await guard();current();
  if(check?.ok!==true)throw fail(check?.code||'POE_PAGE_BLOCKED');
  if(check.url!==tab.url)throw fail('POE_PAGE_CHANGED');
  if(tab.url===target){await activateTarget();return;}
  // Recheck after the asynchronous guard, preserving any page the user switched to.
  const before=await getTab(tabId);current();
  if(before?.url!==tab.url||before.pendingUrl)throw fail('POE_PAGE_CHANGED');
  const finalCheck=await guard();current();
  if(finalCheck?.ok!==true)throw fail(finalCheck?.code||'POE_PAGE_BLOCKED');
  if(finalCheck.url!==before.url)throw fail('POE_PAGE_CHANGED');
  await updateTab(tabId,{url:target});current();
  for(let i=0;i<60;i++) {
    const now=await getTab(tabId);current();
    if(now?.id!==tabId||!isTextUrl(now.url,botIds))throw fail('POE_PAGE_CHANGED');
    if(now.pendingUrl&&now.pendingUrl!==target)throw fail('POE_PAGE_CHANGED');
    if(now.url===target&&now.status==='complete'&&!now.pendingUrl){await activateTarget();return;}
    await pause(250);current();
  }
  throw fail('POE_PAGE_LOADING_TIMED_OUT');
}
