// Standalone synthetic UI observation, not a Feishu task or Native upload grant.
// Only a fresh popup-confirmed, durably consumed background request reaches run.
import {AttachmentReceiver,attachmentCanonical,attachmentDigest} from './attachment-transfer.mjs';
import {PreparedAttachmentFiles} from './attachment-files.mjs';
import {FileInputTransfer} from './file-input-transfer.mjs';
import {PoeFileSelection} from './poe-file-selection.mjs';
import {poeAttachmentDom} from './poe-attachment-dom.mjs';
import {poeTextDom} from './poe-text-dom.mjs';
import {pageCopy,pageContext,pageExact,pageHex,pageRequire,pageDiagnostic} from './attachment-page-protocol.mjs';
import {OBSERVATION_ID,OBSERVATION_VERSION,OBSERVATION_PAGE_VERSION,OBSERVATION_ENTRY,OBSERVATION_HASH,RETEST_OBSERVATION_ID,observationPreflightCode} from './file-selection-observation-protocol.mjs';

const KEY='__feishuPoeSyntheticSelectionV1',ENTRY=OBSERVATION_ENTRY;
const TEXT='测试代号：海星73。\n这是飞书附件草稿验收用的虚构测试文件，不包含个人信息。\n';
const HASH=OBSERVATION_HASH;

export function installFileSelectionObservation(root=globalThis) {
  if(Object.hasOwn(root,KEY))return {ok:false,code:'SYNTHETIC_SELECTION_ALREADY_INSTALLED'};
  let used=false;
  const inspect=async()=>{
    const history=await poeTextDom('inspect',{task_id:'6'.repeat(32),question:'附件选择机制观察',history:[],target_url:ENTRY});
    if(history.ok!==true)return {ok:false,code:observationPreflightCode(history.code)};
    const ui=poeAttachmentDom({target_url:ENTRY,manifest:null});
    if(ui.ok!==true||ui.code!=='POE_ATTACHMENT_UI_EMPTY')return {ok:false,code:observationPreflightCode(ui.code)};
    const inputs=document.querySelectorAll('input[type="file"]');
    if(inputs.length!==1)return {ok:false,code:'NATIVE_FILE_INPUT_UNAVAILABLE'};
    try{if(!new FileInputTransfer().empty(inputs[0]))return {ok:false,code:'EMPTY_NATIVE_FILE_INPUT_REQUIRED'};}
    catch{return {ok:false,code:'NATIVE_FILE_INPUT_UNAVAILABLE'};}
    return {ok:true,target_url:ENTRY,history_sha256:history.history_hash,empty_draft:true};
  };
  const run=async raw=>{
    let active=true,selector,prepared,receiver,bytes,timer,deadline,main,originalDocument,context,platform,lastWall,lastMono,monoEnd;
    let removalAttempted=false,draftRemoved=false,inputEmpty=false,selection=null,observation=OBSERVATION_ID;
    const stop=()=>{active=false;selector?.cancel();prepared?.cancel();receiver?.cancel();bytes?.fill(0);};
    const current=()=>{
      const wall=Date.now(),mono=performance.now();
      pageRequire(wall>=lastWall&&mono>=lastMono&&mono<monoEnd,'SYNTHETIC_SELECTION_CLOCK_CHANGED');
      lastWall=wall;lastMono=mono;
      pageRequire(active&&wall<deadline&&document===originalDocument&&location.href===ENTRY&&
        document.querySelectorAll('main').length===1&&document.querySelector('main')===main&&
        main.querySelectorAll('.ChatMessage_chatMessage__xkgHx').length===0,'SYNTHETIC_SELECTION_DOCUMENT_CHANGED');
      return {...context};
    };
    const report=(ok,code)=>({ok,code,mode:OBSERVATION_VERSION,observation_id:observation,
      selection_attempted:selection?.selection_attempted||selector?.status().selection_attempted||false,
      input_bytes_verified:selection?.input_bytes_verified||false,ui_cards_matched:selection?.ui_cards_matched||false,
      removal_attempted:removalAttempted,draft_removed:draftRemoved,native_input_empty_after:inputEmpty,
      prepared_files:selector?.status().prepared_files||0,buffered_bytes:selector?.status().buffered_bytes||0,
      file_count:1,file_bytes:109,file_sha256:HASH,poe_send_enabled:false,upload_verified:false,server_deletion_verified:false});
    try {
      pageRequire(!used,'SYNTHETIC_SELECTION_ALREADY_USED');used=true;
      const request=pageCopy(raw);
      pageRequire(pageExact(request,['v','observation_id','intent_id','selection_id','context','deadline_ms'])&&request.v===1&&
        [OBSERVATION_ID,RETEST_OBSERVATION_ID].includes(request.observation_id)&&pageHex(request.intent_id,32)&&pageHex(request.selection_id,32)&&
        Number.isSafeInteger(request.deadline_ms)&&request.deadline_ms>Date.now()&&request.deadline_ms<=Date.now()+30000,
        'SYNTHETIC_SELECTION_REQUEST_INVALID');
      observation=request.observation_id;
      context=pageContext(request.context);deadline=request.deadline_ms;
      lastWall=Date.now();lastMono=performance.now();monoEnd=lastMono+deadline-lastWall;
      pageRequire(context.target_url===ENTRY,'SELECT_NANO_ENTRY_TAB');
      const checked=await inspect();
      pageRequire(checked.ok===true,observationPreflightCode(checked.code));
      pageRequire(checked.history_sha256===context.history_sha256,'SYNTHETIC_SELECTION_HISTORY_CHANGED');
      originalDocument=document;main=document.querySelector('main');current();
      addEventListener('pagehide',stop);timer=setTimeout(stop,Math.max(0,deadline-Date.now()));
      platform=new FileInputTransfer();bytes=new TextEncoder().encode(TEXT);
      pageRequire(bytes.length===109&&await attachmentDigest(bytes)===HASH,'SYNTHETIC_SELECTION_SOURCE_CHANGED');current();
      const manifest={files:[{id:'7'.repeat(32),name:'attachment-test.txt',size:109,mime:'text/plain',sha256:HASH}],total_bytes:109,chunk_bytes:16384};
      const offer={format:'attachment_bytes_v1',transfer_id:request.selection_id,
        context_id:await attachmentDigest(new TextEncoder().encode(attachmentCanonical(request))),deadline_ms:deadline,
        manifest_sha256:await attachmentDigest(new TextEncoder().encode(attachmentCanonical(manifest)))};current();
      receiver=new AttachmentReceiver(offer);const base={format:offer.format,transfer_id:offer.transfer_id,context_id:offer.context_id};
      await receiver.accept({...base,seq:0,kind:'begin',deadline_ms:deadline,manifest});current();
      await receiver.accept({...base,seq:1,kind:'chunk',file_id:manifest.files[0].id,offset:0,size:109,sha256:HASH,
        data:btoa(String.fromCharCode(...bytes))});current();
      await receiver.accept({...base,seq:2,kind:'end',manifest_sha256:offer.manifest_sha256});current();
      prepared=new PreparedAttachmentFiles({offer,check:()=>{current();return true;}});await prepared.prepare(receiver.takeBatch());current();
      const permit={format:'attachment_file_selection_permit_v1',intent_id:request.intent_id,selection_id:request.selection_id,
        context_id:offer.context_id,manifest_sha256:offer.manifest_sha256,deadline_ms:deadline,
        file_selection_enabled:true,poe_send_enabled:false,upload_verified:false};
      selector=new PoeFileSelection({prepared,offer,context,permit,readContext:current,platform});
      selection=await selector.select();current();
      pageRequire(selection.ok===true&&selection.input_bytes_verified&&selection.ui_cards_matched,'SYNTHETIC_SELECTION_UI_UNVERIFIED');
      const matching=poeAttachmentDom({target_url:ENTRY,manifest});current();
      pageRequire(matching.ok===true&&matching.code==='POE_ATTACHMENT_UI_MATCH'&&matching.visible_files===1,'SYNTHETIC_SELECTION_REMOVE_UNVERIFIED');
      const has=(node,prefix)=>[...node.classList].some(s=>s.startsWith(prefix));
      const cards=[...main.querySelectorAll('div[class]')].filter(n=>has(n,'ChatMessageInputAttachments_attachment__'));
      pageRequire(cards.length===1,'SYNTHETIC_SELECTION_REMOVE_UNVERIFIED');
      const buttons=cards[0].querySelectorAll('button');
      pageRequire(buttons.length===1&&has(buttons[0],'Dismissable_dismissButton__')&&!buttons[0].disabled,'SYNTHETIC_SELECTION_REMOVE_UNVERIFIED');
      current();removalAttempted=true;HTMLElement.prototype.click.call(buttons[0]);current();
      const removeEnd=Math.min(deadline,Date.now()+5000);
      while(Date.now()<removeEnd) {
        current();const empty=poeAttachmentDom({target_url:ENTRY,manifest:null});
        if(empty.ok===true&&empty.code==='POE_ATTACHMENT_UI_EMPTY') {
          draftRemoved=true;const inputs=document.querySelectorAll('input[type="file"]');
          inputEmpty=inputs.length===1&&platform.empty(inputs[0]);
          pageRequire(inputEmpty,'SYNTHETIC_SELECTION_INPUT_REVIEW_REQUIRED');current();
          return report(true,'SYNTHETIC_FILE_SELECTION_OBSERVATION_PASSED');
        }
        pageRequire(empty.ok===false&&['POE_ATTACHMENT_COUNT_MISMATCH','POE_ATTACHMENT_STATE_UNSETTLED'].includes(empty.code),
          'SYNTHETIC_SELECTION_REMOVE_UNVERIFIED');
        await new Promise(resolve=>setTimeout(resolve,200));
      }
      pageRequire(false,'SYNTHETIC_SELECTION_REMOVE_TIMEOUT');
    }catch(e){return report(false,pageDiagnostic(e));}
    finally{stop();clearTimeout(timer);removeEventListener('pagehide',stop);platform?.release();}
  };
  Object.defineProperty(root,KEY,{value:Object.freeze({version:OBSERVATION_PAGE_VERSION,inspect,run}),
    writable:false,configurable:false,enumerable:false});
  return {ok:true,version:OBSERVATION_PAGE_VERSION,poe_send_enabled:false};
}
