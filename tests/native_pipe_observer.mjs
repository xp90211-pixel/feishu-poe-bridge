// Test-only observations. No retry, timeout extension, protocol repair or host access.
export class NativePipeObserver {
  constructor(child, {eventLimit=192, stderrLimit=8192}={}) {
    this.started=performance.now();this.events=[];this.count=0;this.eventLimit=eventLimit;
    this.stderrLimit=stderrLimit;this.stderrTail=Buffer.alloc(0);this.stderrBytes=0;
    this.stdoutBytes=0;this.exit=null;this.close=null;this.errors=[];
    this.ends={stdin_finish:false,stdout_end:false,stderr_end:false};
    this.closed=new Promise(resolve=>child.once('close',(code,signal)=>{
      this.close={code,signal};this.note('process_close',this.close);resolve(this.close);
    }));
    child.once('exit',(code,signal)=>{this.exit={code,signal};this.note('process_exit',this.exit);});
    const error=(source,err)=>{
      const detail={source,code:err.code??err.name};this.errors.push(detail);this.note('io_error',detail);
    };
    child.on('error',err=>error('process',err));
    for(const name of ['stdin','stdout','stderr']) {
      child[name].on('error',err=>error(name,err));
      child[name].once('close',()=>this.note(name+'_close'));
    }
    for(const [name,event] of [['stdin','finish'],['stdout','end'],['stderr','end']]) {
      child[name].once(event,()=>{const key=name+'_'+event;this.ends[key]=true;this.note(key);});
    }
    child.stdout.on('data',data=>{this.stdoutBytes+=data.length;this.note('stdout_chunk',{bytes:data.length});});
    child.stderr.on('data',data=>{
      this.stderrBytes+=data.length;
      this.stderrTail=Buffer.concat([this.stderrTail,data]).subarray(-this.stderrLimit);
      this.note('stderr_chunk',{bytes:data.length});
    });
  }
  note(event,detail={}) {
    this.events.push({index:++this.count,ms:Math.round((performance.now()-this.started)*1000)/1000,event,...detail});
    if(this.events.length>this.eventLimit)this.events.shift();
  }
  request(request,bytes) {
    this.note('request',{action:request.action,version:request.v,seq:request.seq,bytes});
  }
  reply(request,reply) {
    // Deliberately exclude nonce, session/lease IDs, questions, answers and attachments.
    this.note('reply',{action:request?.action??null,request_seq:request?.seq??null,
      version:reply.v,seq:reply.seq??null,ok:reply.ok,code:reply.code??null,orphan:!request});
  }
  snapshot() {
    return structuredClone({schema:1,exit:this.exit,close:this.close,ends:this.ends,errors:this.errors,
      stdout_bytes:this.stdoutBytes,stderr_bytes:this.stderrBytes,stderr_tail:this.stderrTail.toString('utf8'),
      event_count:this.count,dropped_events:this.count-this.events.length,events:this.events});
  }
}
