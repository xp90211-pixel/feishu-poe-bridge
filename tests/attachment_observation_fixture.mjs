import {readFileSync} from 'node:fs';
import {createContext,runInContext} from 'node:vm';
import {selectionFixture} from './attachment_selection_fixture.mjs';
import {FileSelectionObservationClient} from '../extension/file-selection-observation-client.mjs';
import {OBSERVATION_KEY,RETEST_OBSERVATION_KEY} from '../extension/file-selection-observation-protocol.mjs';

const bundle=readFileSync(new URL('../extension/file-selection-observation-bundle.js',import.meta.url),'utf8');
const storageCopy=value=>Array.isArray(value)?value.map(storageCopy):value&&typeof value==='object'
  ?Object.fromEntries(Object.keys(value).sort().map(key=>[key,storageCopy(value[key])])):value;
export async function observationFixture({removeWorks=true,clearInput=true,autoCards=true}={}) {
  const f=await selectionFixture({autoCards:false}),calls=[],storage={},listeners=new Map();
  let hook=null,storeHook=null,tabHook=null,removeClicks=0,ids=0;
  f.input.addEventListener('change',()=>{
    if(!autoCards)return;
    f.render([...Array(f.input.files.length)].map((_,i)=>f.input.files.item(i)));
    document.querySelector('[class^="Dismissable_dismissButton__"]').addEventListener('click',()=>{
      removeClicks++;
      if(removeWorks){f.render([]);if(clearInput)f.input.files=new f.realm.DataTransfer().files;}
    });
  });
  class FixtureDate extends Date {static now(){return f.time.wall;}}
  const location={href:f.context.target_url};
  const context=createContext({...f.realm,HTMLElement:f.window.HTMLElement,document:f.document,location,File,Blob,
    TextEncoder,TextDecoder,ArrayBuffer,Uint8Array,SharedArrayBuffer,AbortController,crypto,Date:FixtureDate,
    performance:{now:()=>f.time.mono},getComputedStyle:globalThis.getComputedStyle,atob,btoa,
    setTimeout:f.time.schedule,clearTimeout:f.time.unschedule,
    addEventListener:(type,fn)=>{if(!listeners.has(type))listeners.set(type,new Set());listeners.get(type).add(fn);},
    removeEventListener:(type,fn)=>listeners.get(type)?.delete(fn)});
  const api={tabs:{query:async()=>[{id:12,url:location.href}],get:async id=>tabHook?tabHook(id):({id,url:location.href,status:'complete'})},
    storage:{local:{setAccessLevel:async value=>{calls.push({access:value});},get:async key=>Object.hasOwn(storage,key)?{[key]:storageCopy(structuredClone(storage[key]))}:{},
      set:async value=>{calls.push({store:true});if(storeHook)return storeHook(value);Object.assign(storage,storageCopy(structuredClone(value)));}}},
    runtime:{connectNative:()=>{throw Error('MUST_NOT_OPEN_NATIVE');}},
    scripting:{executeScript:async details=>{
      calls.push(details);
      const execute=async()=>{
        let result;
        if(details.files)result=runInContext(bundle,context);
        else {context.callJson=JSON.stringify(details.args||[]);result=await runInContext('('+details.func.toString()+')(...JSON.parse(callJson))',context);}
        return [{frameId:0,documentId:'synthetic-document',result:JSON.parse(JSON.stringify(result))}];
      };
      return hook?hook(details,execute):execute();
    }}};
  const client=(reviewedRetest=false)=>new FileSelectionObservationClient({chromeAPI:api,reviewedRetest,clock:()=>f.time.wall,id:()=>String(++ids).padStart(32,'0'),
    schedule:f.time.schedule,unschedule:f.time.unschedule});
  return {...f,api,client:client(),newClient:()=>client(),newRetestClient:()=>client(true),storage,calls,location,context,listeners,
    get marker(){return storage[OBSERVATION_KEY];},get removeClicks(){return removeClicks;},
    get retestMarker(){return storage[RETEST_OBSERVATION_KEY];},
    setHook:fn=>{hook=fn;},setStoreHook:fn=>{storeHook=fn;},setTabHook:fn=>{tabHook=fn;},
    event:type=>{for(const fn of [...(listeners.get(type)||[])])fn();},
    finish:()=>{f.prepared.cancel();f.selector.cancel();}};
}
