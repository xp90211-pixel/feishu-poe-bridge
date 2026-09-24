// One tracked, read-only result window. Individual operations are bounded;
// generation and slow navigation have no total wall-clock deadline.
const fail=code=>Object.assign(new Error(code),{code});
const id=value=>Number.isSafeInteger(value)&&value>0&&value<2147483648;
const KEY='dailyResultReader';
export const IMAGE_READER_CAPABILITY='daily-image-browser-v3';

export class ResultCheck {
  constructor({chromeAPI,job,binding,originalTab,clock=()=>Date.now(),pause,ping,live=()=>true,
    reader=null,refreshing=false,imageOutput=false,onCreated=async()=>{}}){
    Object.assign(this,{api:chromeAPI,job,binding,originalTab,clock,pause,ping,live,reader,refreshing,imageOutput,onCreated});
    this.creationAttempted=Boolean(reader);this.closed=false;
  }
  async assertOwned({loading=false}={}){
    if(!this.live())throw fail('DAILY_CLIENT_STOPPING');
    const r=this.reader,tab=await this.api.tabs.get(r.tab_id);
    const window=await this.api.windows.get(r.window_id,{populate:true});
    // Chrome may report an empty last-committed URL during initial navigation.
    // It is only a loading state when the pending target is the exact binding.
    const uncommitted=loading&&tab?.url===''&&tab.status==='loading'&&tab.pendingUrl===this.binding.url;
    if(!tab||tab.id!==r.tab_id||tab.windowId!==r.window_id||tab.incognito
      ||!window||window.id!==r.window_id||window.type!=='normal'||window.incognito
      ||window.tabs?.length!==1||window.tabs[0].id!==r.tab_id
      ||!uncommitted&&!([this.binding.url,...(loading?['about:blank']:[])].includes(tab.url))
      ||tab.pendingUrl&&tab.pendingUrl!==this.binding.url)
      throw fail('DAILY_WAIT_READER_CHANGED');
    if(!loading&&(tab.pendingUrl||tab.discarded||tab.frozen||tab.status!=='complete'))
      throw fail('DAILY_RESULT_NETWORK_UNAVAILABLE');
    return tab;
  }
  async operation(work){
    let timer;
    try{return await Promise.race([work,new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(fail('DAILY_PAGE_OPERATION_TIMEOUT')),10000);
    })]);}finally{clearTimeout(timer);}
  }
  async script(options){
    await this.assertOwned();
    const results=await this.operation(this.api.scripting.executeScript({target:{tabId:this.reader.tab_id,
      documentIds:[this.reader.document_id]},world:'ISOLATED',...options}));
    if(results.length!==1||results[0].frameId!==0||results[0].documentId!==this.reader.document_id)
      throw fail('DAILY_WAIT_READER_CHANGED');
    await this.assertOwned();return results[0].result;
  }
  async call(action,args){
    const result=await this.script({func:async(action,args,expires)=>{
      if(Date.now()>expires)return {ok:false,code:'DAILY_PAGE_DISPATCH_EXPIRED'};
      return globalThis.__feishuPoeDailyPageV3?.call(action,args)??{ok:false,code:'DAILY_PAGE_NOT_INSTALLED'};
    },args:[action,args,this.clock()+5000]});
    if(!result?.ok)throw fail(result?.code??'DAILY_WAIT_READER_FAILED');
    return result;
  }
  async open(){
    if(this.creationAttempted||!this.live())throw fail('DAILY_WAIT_READER_ALREADY_CREATED');
    this.creationAttempted=true;
    const existing=new Set((await this.api.windows.getAll({populate:false})).map(w=>w.id));
    await this.api.storage.session.set({[KEY]:{task_id:this.job.task_id,phase:'CREATE_REQUESTED'}});
    const made=await this.operation(this.api.windows.create({url:this.binding.url,type:'normal',incognito:false,focused:false,state:'minimized'}));
    if(!id(made?.id)||existing.has(made.id)||made.tabs?.length!==1||!id(made.tabs[0].id)
      ||made.tabs[0].id===this.originalTab||made.focused!==false)
      throw fail('DAILY_WAIT_READER_CREATION_UNCONFIRMED');
    this.reader={window_id:made.id,tab_id:made.tabs[0].id,document_id:null};
    // Retain the actual creation receipt even if navigation or identity fails.
    // This records ownership for review, not permission to read or close it.
    await this.api.storage.session.set({[KEY]:{task_id:this.job.task_id,phase:'LOADING',...this.reader}});
    await this.onCreated({...this.reader});
    await this.assertOwned({loading:true});
    return this.loaded(false);
  }
  async loaded(refresh){
    const until=this.clock()+30000;
    while(this.clock()<until&&this.live()){
      const tab=await this.assertOwned({loading:true});
      if(tab.url===this.binding.url&&tab.status==='complete'&&!tab.pendingUrl&&!tab.discarded&&!tab.frozen){
        const proof=await this.operation(this.api.scripting.executeScript({target:{tabId:this.reader.tab_id,frameIds:[0]},world:'ISOLATED',
          func:()=>location.href}));
        if(proof.length!==1||proof[0].frameId!==0||typeof proof[0].documentId!=='string'
          ||refresh&&proof[0].documentId===this.reader.document_id||proof[0].result!==this.binding.url)
          throw fail('DAILY_WAIT_READER_CHANGED');
        this.reader={...this.reader,document_id:proof[0].documentId};this.refreshing=false;
        await this.api.storage.session.set({[KEY]:{task_id:this.job.task_id,phase:'BOUND',...this.reader}});
        return {...this.reader};
      }
      await this.ping();await this.pause(1000);
    }
    return null;
  }
  async inspect(){
    await this.script({files:['daily-page-bundle.js']});
    return this.call(this.imageOutput?'image_result_check':'result_check',{job:this.job,binding:this.binding,deadline_ms:this.clock()+10000});
  }
  async prepareRefresh(){
    const proof=await this.call('result_check_close',{task_id:this.job.task_id,binding:this.binding});
    if(proof.close_safe!==true)throw fail('DAILY_WAIT_READER_UNSAFE');
    await this.assertOwned();
  }
  async refresh(start=true){
    if(start){
      this.refreshing=true;
      await this.api.storage.session.set({[KEY]:{task_id:this.job.task_id,phase:'REFRESHING',...this.reader}});
      await this.operation(this.api.tabs.reload(this.reader.tab_id));
    }
    // An incomplete reload is read again; the reload itself is never repeated.
    return this.loaded(true);
  }
  async closeIntent(){
    const saved=(await this.api.storage.session.get(KEY))[KEY],r=this.reader;
    if(!r||!saved||saved.task_id!==this.job.task_id||!['CLOSE_PREPARED','CLOSE_REQUESTED','CLOSED'].includes(saved.phase)
      ||['window_id','tab_id','document_id'].some(k=>saved[k]!==r[k]))
      throw fail('DAILY_WAIT_CLOSE_INTENT_UNVERIFIED');
    return saved.phase;
  }
  async confirmClosed(){
    if(await this.closeIntent()==='CLOSE_PREPARED')throw fail('DAILY_WAIT_CLOSE_NOT_REQUESTED');
    const r=this.reader;
    this.closed=true;
    const until=this.clock()+10000;let interval=250;
    for(;;){
      if(!this.live())throw fail('DAILY_CLIENT_STOPPING');
      const [windows,tabs]=await this.operation(Promise.all([
        this.api.windows.getAll({populate:false}),this.api.tabs.query({})]));
      if(!Array.isArray(windows)||!Array.isArray(tabs))throw fail('DAILY_WAIT_CLOSE_UNVERIFIED');
      if(!windows.some(w=>w.id===r.window_id)&&!tabs.some(t=>t.id===r.tab_id)){
        await this.api.storage.session.set({[KEY]:{task_id:this.job.task_id,phase:'CLOSED',...r}});return;
      }
      if(this.clock()>=until)throw fail('DAILY_WAIT_CLOSE_UNVERIFIED');
      await this.ping();await this.pause(Math.min(interval,until-this.clock()));interval=Math.min(1000,interval*2);
    }
  }
  async removePrepared(){
    if(await this.closeIntent()!=='CLOSE_PREPARED')throw fail('DAILY_WAIT_CLOSE_ALREADY_ATTEMPTED');
    await this.prepareRefresh();
    await this.api.storage.session.set({[KEY]:{task_id:this.job.task_id,phase:'CLOSE_REQUESTED',...this.reader}});
    await this.operation(this.api.windows.remove(this.reader.window_id));
  }
  async resumeClose(){
    const phase=await this.closeIntent();this.closed=true;
    // PREPARED is written before the Native acknowledgement, while REQUESTED
    // is durable before remove. Only the former proves remove was not tried.
    if(phase==='CLOSE_PREPARED')await this.removePrepared();
    await this.confirmClosed();
  }
  async close({beforeRemove=async()=>{}}={}){
    if(this.closed)throw fail('DAILY_WAIT_CLOSE_ALREADY_ATTEMPTED');
    await this.prepareRefresh();this.closed=true;
    await this.api.storage.session.set({[KEY]:{task_id:this.job.task_id,phase:'CLOSE_PREPARED',...this.reader}});
    await beforeRemove();
    await this.removePrepared();
    await this.confirmClosed();
  }
}
