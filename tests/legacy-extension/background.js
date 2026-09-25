import {isAllowedPoeUrl, inspectPoePage, isValidHostResponse} from "../../extension/diagnostics.mjs";
import {BrowserMockClient} from '../../extension/browser-mock.mjs';
import {PoeTextClient} from '../../extension/poe-client.mjs';
import {poeDom} from '../../extension/poe-dom.mjs';
import {OwnerTextClient} from '../../extension/poe-text-client.mjs';
import {poeTextDom} from '../../extension/poe-text-dom.mjs';
import {poeCandidateTextDom} from '../../extension/poe-candidate-dom.mjs';
import {DEFAULT_TEXT_BOT} from '../../extension/poe-text-channels.mjs';
import {prepareTextPage} from '../../extension/poe-text-navigation.mjs';
import {invokeAttachmentFollowup} from '../../extension/attachment-followup-browser.mjs';
import {AttachmentRefreshClient} from '../../extension/attachment-refresh-client.mjs';
import {checkAttachmentPageFiles} from '../../extension/attachment-page-diagnostics.mjs';
import {FileSelectionObservationClient} from '../../extension/file-selection-observation-client.mjs';
import {AttachmentAcceptanceClient} from '../../extension/attachment-acceptance-client.mjs';
import {ExtensionDevControl,createDevOperations,POE_ORIGIN} from '../../extension/extension-dev-control.mjs';
import {VideoPageWorkflow} from '../../extension/poe-video-workflow.mjs';
import {createVideoPageAdapter} from '../../extension/poe-video-document.mjs';
import {DailyController} from '../../extension/daily-controller.mjs';
const HOST = "com.feishu_poe.bridge";
const BACKGROUND_VERSION = '1.0.24';
const selectionObservation=new FileSelectionObservationClient({chromeAPI:chrome});
const selectionRetest=new FileSelectionObservationClient({chromeAPI:chrome,reviewedRetest:true});
let pageSelfTestRunning=false;
let selectionObservationRunning=false;
let popupStartsPending=0;
const popupStartActions=new Set(['connect-browser-mock','connect-poe-test','resume-poe-test','connect-poe-text',
  'resume-poe-text','start-attachment-acceptance','start-pdf-acceptance','start-png-acceptance','start-selection-observation','start-selection-retest','attachment-page-selftest']);
const browserMock = new BrowserMockClient({connect: () => {
  const port = chrome.runtime.connectNative(HOST);
  // Consume only the presence of lastError; never log its potentially sensitive text.
  port.onDisconnect.addListener(() => { void chrome.runtime.lastError; });
  return port;
}});
const poeTest = new PoeTextClient({
  connect: () => {
    const port=chrome.runtime.connectNative(HOST);
    port.onDisconnect.addListener(()=>{void chrome.runtime.lastError;});
    return port;
  },
  invoke: async (tabId,documentId,action,args) => {
    const target=documentId===null?{tabId,frameIds:[0]}:{tabId,documentIds:[documentId]};
    const values=await chrome.scripting.executeScript({target,world:'ISOLATED',func:poeDom,args:[action,args]});
    if(values.length!==1||values[0].frameId!==0||typeof values[0].documentId!=='string') {
      throw Object.assign(new Error('POE_DOCUMENT_CHANGED'),{code:'POE_DOCUMENT_CHANGED'});
    }
    return {documentId:values[0].documentId,result:values[0].result};
  }
});
const poeText = new OwnerTextClient({
  parametersEnabled:true,
  multiModelEnabled:true,
  attachmentRefreshEnabled:true,
  connect:()=>{
    const port=chrome.runtime.connectNative(HOST);
    port.onDisconnect.addListener(()=>{void chrome.runtime.lastError;});return port;
  },
  invoke:async(tabId,documentId,action,args)=>{
    if(args.attachment_followup)return invokeAttachmentFollowup(chrome,tabId,documentId,action,args);
    const target=documentId===null?{tabId,frameIds:[0]}:{tabId,documentIds:[documentId]};
    const candidate=args.bot_id!==undefined&&args.bot_id!==DEFAULT_TEXT_BOT;
    const multiGuard=action==='guard'&&args.allowed_bot_ids?.length>1;
    const values=await chrome.scripting.executeScript({target,world:'ISOLATED',
      func:candidate||multiGuard?poeCandidateTextDom:poeTextDom,args:[action,args]});
    if(values.length!==1||values[0].frameId!==0||typeof values[0].documentId!=='string') {
      throw Object.assign(new Error('POE_DOCUMENT_CHANGED'),{code:'POE_DOCUMENT_CHANGED'});
    }
    return {documentId:values[0].documentId,result:values[0].result};
  },
  preparePage:(tabId,target,guard,current,botIds)=>prepareTextPage({tabId,target,guard,current,botIds,
    getTab:id=>chrome.tabs.get(id),updateTab:(id,values)=>chrome.tabs.update(id,values),pause:ms=>new Promise(r=>setTimeout(r,ms))})
});

const attachmentRefresh=new AttachmentRefreshClient({chromeAPI:chrome,connect:()=>{
  const port=chrome.runtime.connectNative(HOST);
  port.onDisconnect.addListener(()=>{void chrome.runtime.lastError;});return port;
}});
let video=null;
const attachmentAcceptance=new AttachmentAcceptanceClient({chromeAPI:chrome,
  otherActive:()=>Boolean(poeTest.port||poeText.port||browserMock.port||video?.busy||attachmentRefresh.busy||pageSelfTestRunning||selectionObservationRunning),
  connect:()=>{
    const port=chrome.runtime.connectNative(HOST);
    port.onDisconnect.addListener(()=>{void chrome.runtime.lastError;});return port;
  }});

const nonVideoBusy=()=>Boolean(popupStartsPending||poeTest.port||browserMock.port||attachmentAcceptance.busy||attachmentRefresh.busy||pageSelfTestRunning||selectionObservationRunning);
const videoIdentity=()=>({instance_id:devControl.instanceId,boot_id:devControl.bootId,extension_id:chrome.runtime.id});
video=new VideoPageWorkflow({page:createVideoPageAdapter({chromeAPI:chrome}),identity:videoIdentity,
  otherBusy:()=>Boolean(nonVideoBusy()||poeText.port),nativeOptions:{connect:()=>{
    const port=chrome.runtime.connectNative(HOST);
    port.onDisconnect.addListener(()=>{void chrome.runtime.lastError;});return port;
  }}});
let daily=null;
const legacyBusy=()=>Boolean(nonVideoBusy()||video.busy||poeText.port);
const devOtherBusy=()=>Boolean(nonVideoBusy()||video.busy||daily?.busy);
const devControl=new ExtensionDevControl({chromeAPI:chrome,
  report:async()=>({manifest_version:chrome.runtime.getManifest().version,background_version:BACKGROUND_VERSION,
    control_version:7,poe_permission:await chrome.permissions.contains(POE_ORIGIN),
    business_busy:Boolean(devOtherBusy()||poeText.port),owner_state:poeText.state,owner_code:poeText.code}),
  video,execute:createDevOperations({chromeAPI:chrome,ownerText:poeText,attachment:attachmentAcceptance,attachmentRefresh,
    video,identity:videoIdentity,otherBusy:devOtherBusy,
    daily:{enable:()=>daily.enable(),disable:()=>daily.disable()}})});

daily=new DailyController({chromeAPI:chrome,otherBusy:legacyBusy,connect:()=>chrome.runtime.connectNative(HOST)});
daily.install();
devControl.install();

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL("popup.html")) {
    sendResponse({ok: false, code: "SENDER_REJECTED"});
    return false;
  }
  const reservesStart=popupStartActions.has(request?.action);
  if(reservesStart&&daily.busy){sendResponse({ok:false,code:'STOP_OTHER_EXECUTOR_FIRST'});return false;}
  if(reservesStart&&devControl.busy){sendResponse({ok:false,code:'DEV_COMMAND_BUSY'});return false;}
  if(reservesStart&&video.busy){sendResponse({ok:false,code:'STOP_OTHER_EXECUTOR_FIRST'});return false;}
  if(reservesStart)++popupStartsPending;
  (async () => {
    if (!request || typeof request !== 'object') return {ok: false, code: 'INVALID_REQUEST'};
    if(['daily-enable','daily-disable','daily-status'].includes(request.action)){
      if(Object.keys(request).length!==1)return {ok:false,code:'INVALID_REQUEST'};
      if(request.action==='daily-enable'&&devControl.busy)return {ok:false,code:'DEV_COMMAND_BUSY'};
      if(request.action==='daily-enable')return daily.enable();
      if(request.action==='daily-disable')return daily.disable();
      return daily.status();
    }
    if(['dev-enable','dev-disable','dev-status'].includes(request.action)){
      if(Object.keys(request).length!==1)return {ok:false,code:'INVALID_REQUEST'};
      if(request.action==='dev-enable')return devControl.enable();
      if(request.action==='dev-disable')return devControl.disable();
      return devControl.status();
    }
    if(devControl.busy&&!['attachment-runtime-info','attachment-acceptance-status','poe-text-status',
      'poe-test-status','browser-mock-status','selection-observation-status','selection-retest-status','ping'].includes(request.action))
      return {ok:false,code:'DEV_COMMAND_BUSY'};
    if(request.action==='attachment-runtime-info'){
      if(Object.keys(request).length!==1)return {ok:false,code:'INVALID_REQUEST'};
      return {...await attachmentAcceptance.runtimeInfo(),background_version:BACKGROUND_VERSION,
        manifest_version:chrome.runtime.getManifest().version,extension_id:chrome.runtime.id};
    }
    if(['start-attachment-acceptance','start-pdf-acceptance','start-png-acceptance','attachment-acceptance-status','stop-attachment-acceptance'].includes(request.action)){
      if(Object.keys(request).length!==1)return {ok:false,code:'INVALID_REQUEST'};
      if(request.action==='start-attachment-acceptance')return attachmentAcceptance.start();
      if(request.action==='start-pdf-acceptance')return attachmentAcceptance.start({fileProfile:'pdf_single_v1'});
      if(request.action==='start-png-acceptance')return attachmentAcceptance.start({fileProfile:'png_single_v1'});
      if(request.action==='stop-attachment-acceptance')return attachmentAcceptance.stop();
      return attachmentAcceptance.statusForPopup();
    }
    if((attachmentAcceptance.busy||selectionObservationRunning)&&['start-selection-observation','start-selection-retest','attachment-page-selftest',
      'connect-browser-mock','connect-poe-test','resume-poe-test','connect-poe-text','resume-poe-text'].includes(request.action))
      return {ok:false,code:'STOP_OTHER_EXECUTOR_FIRST'};
    if(request.action==='start-selection-observation') {
      if(Object.keys(request).length!==2||typeof request.confirmed!=='boolean')return {ok:false,code:'INVALID_REQUEST'};
      selectionObservationRunning=true;
      try{return await selectionObservation.start({confirmed:request.confirmed});}
      finally{selectionObservationRunning=false;}
    }
    if(request.action==='selection-observation-status')return selectionObservation.status();
    if(request.action==='start-selection-retest') {
      if(Object.keys(request).length!==3||typeof request.confirmed!=='boolean'||typeof request.reviewConfirmed!=='boolean')return {ok:false,code:'INVALID_REQUEST'};
      selectionObservationRunning=true;
      try{return await selectionRetest.start({confirmed:request.confirmed,reviewConfirmed:request.reviewConfirmed});}
      finally{selectionObservationRunning=false;}
    }
    if(request.action==='selection-retest-status')return selectionRetest.status();
    if(request.action==='attachment-page-selftest') {
      if(pageSelfTestRunning)return {ok:false,code:'ATTACHMENT_PAGE_SELFTEST_RUNNING'};
      pageSelfTestRunning=true;
      try{return await checkAttachmentPageFiles(chrome);}
      finally{pageSelfTestRunning=false;}
    }
    if (request.action === 'connect-browser-mock') {
      if(poeText.port)return {ok:false,code:'STOP_OWNER_TEXT_FIRST'};
      if(poeTest.port)return {ok:false,code:'STOP_POE_TEST_FIRST'};
      return browserMock.start();
    }
    if (request.action === 'stop-browser-mock') return browserMock.stop();
    if (request.action === 'browser-mock-status') return browserMock.status();
    if (request.action === 'connect-poe-test' || request.action === 'resume-poe-test') {
      if(poeText.port)return {ok:false,code:'STOP_OWNER_TEXT_FIRST'};
      if(browserMock.port)return {ok:false,code:'STOP_BROWSER_MOCK_FIRST'};
      const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
      if(!tab||!Number.isInteger(tab.id)||tab.url!=='https://poe.com/GPT-5.4-Nano') {
        return {ok:false,code:'OPEN_BLANK_POE_TEST_TAB'};
      }
      return poeTest.start(tab.id,{resumeUnsubmitted:request.action==='resume-poe-test'});
    }
    if (request.action === 'poe-test-status') return poeTest.status();
    if (request.action === 'stop-poe-test') return poeTest.stop();
    if(request.action==='connect-poe-text'||request.action==='resume-poe-text') {
      if(poeTest.port||browserMock.port)return {ok:false,code:'STOP_OTHER_EXECUTOR_FIRST'};
      const [tab]=await chrome.tabs.query({active:true,lastFocusedWindow:true});
      if(!tab||!Number.isInteger(tab.id)||(tab.url!=='https://poe.com/GPT-5.4-Nano'&&!/^https:\/\/poe\.com\/chat\/[a-zA-Z0-9]{8,64}$/.test(tab.url))) {
        return {ok:false,code:'OPEN_POE_TAB_FIRST'};
      }
      return poeText.start(tab.id,{resumeUnsubmitted:request.action==='resume-poe-text'});
    }
    if(request.action==='poe-text-status')return poeText.status();
    if(request.action==='stop-poe-text')return poeText.stop();
    if (request.action === "ping") {
      const nonce = crypto.randomUUID();
      const result = await chrome.runtime.sendNativeMessage(HOST, {v: 1, action: "ping", nonce});
      if (!isValidHostResponse(result, nonce)) {
        return {ok: false, code: "INVALID_HOST_RESPONSE"};
      }
      return result;
    }
    if (request.action === "inspect") {
      const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
      if (!tab || !Number.isInteger(tab.id) || !isAllowedPoeUrl(tab.url)) {
        return {ok: false, code: "OPEN_POE_TAB_FIRST"};
      }
      const results = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: inspectPoePage});
      return results[0]?.result ?? {ok: false, code: "NO_DIAGNOSTIC_RESULT"};
    }
    return {ok: false, code: "ACTION_NOT_IMPLEMENTED"};
  })().then(sendResponse).catch(() => sendResponse({ok: false, code: "DIAGNOSTIC_FAILED_CHECK_LOCAL_SETUP"}))
    .finally(()=>{if(reservesStart)--popupStartsPending;});
  return true;
});
