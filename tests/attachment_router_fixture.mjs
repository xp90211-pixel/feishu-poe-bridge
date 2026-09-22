import {runInContext} from 'node:vm';
import {AttachmentPageRouter} from '../extension/attachment-page-router.mjs';
import {pageFixture,pageBundle} from './attachment_page_fixture.mjs';

export async function routerFixture(options={},pageOptions={}) {
  const f=await pageFixture({...pageOptions,autoInstall:false}),calls=[];
  let closes=0,current=true,hook=null,tabHook=null;
  const chromeAPI={tabs:{get:async id=>tabHook?tabHook(id):({id,url:f.location.href,status:'complete'})},
    scripting:{executeScript:async details=>{
      calls.push(details);
      const execute=async()=>{
        let result;
        if(details.files)result=runInContext(pageBundle,f.context);
        else {
          f.context.routeJson=JSON.stringify(details.args||[]);
          result=await runInContext('('+details.func.toString()+')(...JSON.parse(routeJson))',f.context);
        }
        return [{frameId:0,documentId:f.job.document_id,result:JSON.parse(JSON.stringify(result))}];
      };
      return hook?hook(details,execute):execute();
    }}};
  const router=new AttachmentPageRouter({chromeAPI,job:f.job,offer:f.offer,channel:'9'.repeat(32),current:()=>current,
    onClose:()=>{closes++;},clock:()=>f.time.wall,monotonic:()=>f.time.mono,schedule:f.time.schedule,unschedule:f.time.unschedule,...options});
  const ready=async()=>{
    await router.start();for(const frame of f.frames)await router.accept(frame);
    const deadline=Date.now()+3000;
    while(Date.now()<deadline){const request=await router.pullIntent();if(request)return request;await new Promise(r=>setImmediate(r));}
    throw new Error('ROUTER_INTENT_TIMEOUT');
  };
  return {...f,router,calls,chromeAPI,ready,get closes(){return closes;},setCurrent:value=>{current=value;},
    setHook:value=>{hook=value;},setTabHook:value=>{tabHook=value;}};
}
