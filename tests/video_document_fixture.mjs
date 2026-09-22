import assert from 'node:assert/strict';
import vm from 'node:vm';
import {randomUUID} from 'node:crypto';
import {createVideoDocumentReader} from '../extension/poe-video-document.mjs';
import {VIDEO_ENTRY} from '../extension/poe-video-start-target.mjs';
import {fixture as domFixture} from './video_dom_fixture.mjs';

export function fixture({panel=false}={}){
  const dom=domFixture({panel});
  const f={now:150000,mono:100,calls:[],before:{},permission:true,tabs:0,dom,abort:new AbortController()};
  f.target={task_id:'1'.repeat(32),request_sha256:'2'.repeat(64),grant_id:'3'.repeat(32),case_id:'4'.repeat(32),
    run_id:'5'.repeat(32),command_id:randomUUID(),browser_instance:randomUUID(),extension_id:'a'.repeat(32),
    source_sha256:'6'.repeat(64),tab_id:17,document_id:'synthetic-document'};
  f.context={target:f.target,deadline_ms:180000};
  f.tab={id:17,url:VIDEO_ENTRY,status:'complete',incognito:false};
  const scope=f.scope={document:dom.document,location:{href:VIDEO_ENTRY},getComputedStyle:globalThis.getComputedStyle};
  const before=async key=>{f.calls.push(key);if(f.before[key])await f.before[key]();};
  f.api={runtime:{id:f.target.extension_id},permissions:{contains:async value=>{
    assert.deepEqual(value,{origins:['https://poe.com/*']});await before('permission');return f.permission;
  }},tabs:{get:async id=>{assert.equal(id,17);await before('tab'+(++f.tabs));return f.tab;}},
  scripting:{executeScript:async spec=>{
    f.spec=spec;(f.actions??=[]).push(spec.args[0]);await before('inject');
    if(Object.hasOwn(f,'results'))return f.results;
    // Chrome serializes func without its module closure. Execute the actual
    // inspector in a separate synthetic context with only browser DOM globals.
    const result=vm.runInNewContext('('+spec.func.toString()+')(...args)',{...scope,args:spec.args});
    return [{frameId:0,documentId:'synthetic-document',result}];
  }}};
  f.reader=createVideoDocumentReader({chromeAPI:f.api,clock:()=>f.now,monotonic:()=>f.mono});
  f.run=()=>f.reader.guard(f.context,f.abort.signal);
  f.parameters=()=>f.reader.readParameters(f.context,f.abort.signal);
  return f;
}
