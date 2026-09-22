"""Isolated synthetic Native/loopback probe. No business imports or arbitrary paths."""
import base64
import http.server
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[2]
LAB=ROOT/'.local/headless-lab'
FILES=(('synthetic.bin',b'\x00'*65536),('synthetic.txt',b'synthetic file two\n'))
CHUNK=16384
MAX_MESSAGE=65536


def require(condition,code):
    if not condition:raise ValueError(code)


def read_message(stream):
    header=stream.read(4)
    if not header:return None
    require(len(header)==4,'PROBE_HEADER_SHORT')
    length=struct.unpack('<I',header)[0]
    require(0<length<=MAX_MESSAGE,'PROBE_MESSAGE_SIZE')
    body=stream.read(length)
    require(len(body)==length,'PROBE_BODY_SHORT')
    value=json.loads(body.decode('utf-8'))
    require(type(value) is dict,'PROBE_MESSAGE_SHAPE')
    return value


def origin_valid(argv,extension_id):
    return (len(argv) in (1,2) and argv[0]=='chrome-extension://'+extension_id+'/'
            and (len(argv)==1 or argv[1].startswith('--parent-window=') and argv[1][16:].isdigit()))


def verify_browser(config):
    # Same extension ID is not proof of a Profile. Verify the actual process
    # ancestor and its fixed dedicated user-data-dir before serving any command.
    sys.path.insert(0,str(ROOT))
    from tools.headless_lab.observation import processes
    from tools.headless_lab.control import split_commandline
    table=processes();pid=os.getpid()
    for _ in range(8):
        require(pid in table,'PROBE_BROWSER_ANCESTOR_UNKNOWN')
        if table[pid][1]=='chrome.exe':break
        pid=table[pid][0]
    else:raise ValueError('PROBE_BROWSER_ANCESTOR_UNKNOWN')
    ps=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    command='[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); Get-CimInstance Win32_Process -Filter "ProcessId = '+str(pid)+'" | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress'
    read=subprocess.run([str(ps),'-NoProfile','-NonInteractive','-Command',command],capture_output=True,encoding='utf-8',timeout=10,creationflags=subprocess.CREATE_NO_WINDOW,shell=False)
    require(read.returncode==0,'PROBE_BROWSER_ANCESTOR_UNKNOWN')
    item=json.loads(read.stdout);args=split_commandline(item['CommandLine'])
    require(item['ProcessId']==pid and Path(args[0]).resolve()==Path(config['chrome_exe']).resolve(),'PROBE_BROWSER_EXECUTABLE_MISMATCH')
    require('--headless' in args and '--profile-directory=Default' in args,'PROBE_BROWSER_MODE_MISMATCH')
    dirs=[arg.split('=',1)[1] for arg in args if arg.startswith('--user-data-dir=')]
    require(len(dirs)==1 and Path(dirs[0]).resolve()==Path(config['profile']).resolve(),'PROBE_BROWSER_PROFILE_MISMATCH')
    require(not any(arg.startswith('--type=') for arg in args),'PROBE_BROWSER_ANCESTOR_UNKNOWN')
    return {'browser_pid':pid,'profile_verified':True,'headless_command_verified':True}


class Probe:
    def __init__(self,config,lab=LAB):
        self.config=config;self.lab=Path(lab);self.offsets=[0,0]
        self.uploads={};self.server=None;self.started=False;self.completed=False;self.browser_context=None

    def save(self,value):
        self.lab.mkdir(parents=True,exist_ok=True)
        path=self.lab/'native-result.json';temp=path.with_suffix('.tmp')
        temp.write_text(json.dumps({'at':time.time(),'run_id':self.config['run_id'],'browser_context':self.browser_context,**value},ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(temp,path)

    def start_server(self):
        probe=self;prefix='/'+self.config['run_id']+'/'
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                if self.path!=prefix+'page.html':self.send_error(404);return
                body=(Path(__file__).parent/'page.html').read_bytes()
                self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8')
                self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            def do_POST(self):
                try:
                    require(self.path in (prefix+'upload/0',prefix+'upload/1'),'PROBE_UPLOAD_PATH')
                    slot=int(self.path[-1]);length=int(self.headers.get('Content-Length','-1'))
                    require(slot not in probe.uploads and length==len(FILES[slot][1]),'PROBE_UPLOAD_LENGTH')
                    self.connection.settimeout(5)
                    content=self.rfile.read(length)
                    require(len(content)==length,'PROBE_UPLOAD_SHORT')
                    probe.uploads[slot]=length
                    body=json.dumps({'ok':True,'slot':slot,'bytes':length}).encode()
                    self.send_response(200);self.send_header('Content-Type','application/json')
                    self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
                except (ValueError,OSError):self.send_error(400)
        self.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        return 'http://127.0.0.1:'+str(self.server.server_port)+prefix+'page.html'

    def handle(self,value):
        require(type(value.get('id')) is int and 0<value['id']<100 and value.get('run_id')==self.config['run_id'],'PROBE_REQUEST_ID')
        require(time.time()<self.config['expires_at'],'PROBE_EXPIRED')
        op=value.get('op')
        if op=='hello':
            require(set(value)=={'id','run_id','op'} and not self.started,'PROBE_HELLO_REPEATED')
            intent=self.lab/'native-intent.json'
            with intent.open('x',encoding='utf-8') as stream:
                json.dump({'at':time.time(),'run_id':self.config['run_id'],'state':'STARTED'},stream)
            self.started=True
            return {'url':self.start_server(),'files':[{'index':i,'name':name,'size':len(body)} for i,(name,body) in enumerate(FILES)]}
        require(self.started and not self.completed,'PROBE_NOT_ACTIVE')
        if op=='chunk':
            require(set(value)=={'id','run_id','op','file','offset'},'PROBE_CHUNK_SHAPE')
            slot=value['file'];offset=value['offset']
            require(type(slot) is int and slot in (0,1) and type(offset) is int,'PROBE_CHUNK_INDEX')
            require(offset==self.offsets[slot] and offset<len(FILES[slot][1]),'PROBE_CHUNK_ORDER')
            body=FILES[slot][1][offset:offset+CHUNK];self.offsets[slot]+=len(body)
            return {'file':slot,'offset':offset,'bytes':len(body),'data':base64.b64encode(body).decode('ascii')}
        if op=='finish':
            require(set(value)=={'id','run_id','op','report'} and type(value['report']) is dict,'PROBE_REPORT_SHAPE')
            require(len(json.dumps(value['report']))<32768,'PROBE_REPORT_SIZE')
            complete=self.offsets==[len(x[1]) for x in FILES] and self.uploads=={i:len(x[1]) for i,x in enumerate(FILES)}
            self.completed=True
            self.save({'code':'HEADLESS_NATIVE_PROBE_COMPLETE' if complete and value['report'].get('ok') is True else 'HEADLESS_NATIVE_PROBE_FAILED',
                       'ok':complete and value['report'].get('ok') is True,'uploads':self.uploads,'chunks_delivered':self.offsets,'report':value['report'],
                       'poe_visited':False,'business_queue_connected':False})
            return {'recorded':True,'ok':complete}
        raise ValueError('PROBE_OPERATION_UNSUPPORTED')

    def close(self):
        if self.server:self.server.shutdown();self.server.server_close()


def main():
    config=json.loads((LAB/'config.json').read_text(encoding='utf-8'))
    require(origin_valid(sys.argv[1:],config['extension_id']),'PROBE_ORIGIN_REJECTED')
    if os.name=='nt':
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(),os.O_BINARY);msvcrt.setmode(sys.stdout.fileno(),os.O_BINARY)
    probe=Probe(config)
    probe.browser_context=verify_browser(config)
    try:
        while (value:=read_message(sys.stdin.buffer)) is not None:
            try:reply={'id':value.get('id'),'ok':True,**probe.handle(value)}
            except (ValueError,OSError) as error:
                code=str(error) if str(error).startswith('PROBE_') else 'PROBE_HOST_FAILED'
                if not probe.completed:probe.save({'ok':False,'code':code})
                reply={'id':value.get('id'),'ok':False,'code':code}
            data=json.dumps(reply,separators=(',',':')).encode('utf-8')
            sys.stdout.buffer.write(struct.pack('<I',len(data))+data);sys.stdout.buffer.flush()
    finally:probe.close()


if __name__=='__main__':main()
