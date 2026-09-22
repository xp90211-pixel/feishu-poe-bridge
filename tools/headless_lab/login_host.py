"""One read-only signed-in UI observation, without a daily queue connection."""
import json
import os
from pathlib import Path
import re
import struct
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.headless_lab.native_host import read_message,origin_valid,verify_browser
from tools.headless_lab.control import LAB,LOGIN_REVISION,require,save


class LoginCheck:
    def __init__(self,plan,lab=LAB):
        self.plan=plan;self.lab=Path(lab);self.started=False;self.finished=False;self.context=None

    def handle(self,value):
        require(type(value.get('id')) is int and 0<value['id']<10
                and value.get('run_id')==self.plan['run_id'],'HEADLESS_LOGIN_REQUEST_INVALID')
        require(time.time()<self.plan['expires_at'],'HEADLESS_LOGIN_CHECK_EXPIRED')
        if value.get('op')=='hello':
            require(set(value)=={'id','run_id','op','worker_revision'} and not self.started,'HEADLESS_LOGIN_ALREADY_STARTED')
            require(value['worker_revision']==LOGIN_REVISION and value['worker_revision']==self.plan['worker_revision'],
                    'HEADLESS_LOGIN_WORKER_CHANGED')
            with (self.lab/'login-intent.json').open('x',encoding='utf-8') as stream:
                json.dump({'run_id':self.plan['run_id'],'at':time.time(),'state':'STARTED'},stream)
            self.started=True
            return {'accepted':True}
        require(self.started and not self.finished and value.get('op')=='finish'
                and set(value)=={'id','run_id','op','report'},'HEADLESS_LOGIN_OPERATION_REJECTED')
        report=value['report']
        fields={'ok','code','read_only','poe_send_enabled','file_selection_enabled','poe_visited',
                'window_closed','document_id','observations','signed_in_ui_verified','visibility','initial_visibility','ui_locale','cleanup_code'}
        required={'ok','code','read_only','poe_send_enabled','file_selection_enabled','poe_visited','window_closed','document_id','observations'}
        require(type(report) is dict and required<=set(report)<=fields
                and re.fullmatch(r'HEADLESS_[A-Z_]{1,64}',str(report.get('code')))
                and report['read_only'] is True and report['poe_send_enabled'] is False
                and report['file_selection_enabled'] is False,'HEADLESS_LOGIN_REPORT_INVALID')
        for key in ('ok','poe_visited','window_closed'):
            require(type(report[key]) is bool,'HEADLESS_LOGIN_REPORT_INVALID')
        require(type(report['observations']) is int and 0<=report['observations']<=128
                and (report['document_id'] is None or isinstance(report['document_id'],str)
                     and re.fullmatch(r'[A-Za-z0-9-]{1,80}',report['document_id'])),'HEADLESS_LOGIN_REPORT_INVALID')
        if 'signed_in_ui_verified' in report:require(type(report['signed_in_ui_verified']) is bool,'HEADLESS_LOGIN_REPORT_INVALID')
        if 'visibility' in report:require(report['visibility'] in ('visible','hidden'),'HEADLESS_LOGIN_REPORT_INVALID')
        if 'initial_visibility' in report:require(report['initial_visibility'] in (None,'visible','hidden'),'HEADLESS_LOGIN_REPORT_INVALID')
        if 'ui_locale' in report:require(report['ui_locale'] in ('en','zh-CN'),'HEADLESS_LOGIN_REPORT_INVALID')
        if 'cleanup_code' in report:require(report['cleanup_code']=='HEADLESS_LOGIN_CLEANUP_UNCONFIRMED','HEADLESS_LOGIN_REPORT_INVALID')
        if report['ok']:
            require(report['code']=='HEADLESS_LOGIN_UI_READY' and report['window_closed']
                    and report.get('signed_in_ui_verified') is True and report['poe_visited']
                    and report['document_id'] is not None and report['observations']>=2
                    and report.get('visibility') in ('visible','hidden')
                    and report.get('initial_visibility') in (None,'visible','hidden')
                    and report.get('ui_locale') in ('en','zh-CN')
                    and 'cleanup_code' not in report,'HEADLESS_LOGIN_REPORT_INVALID')
        save(self.lab/'login-result.json',{'run_id':self.plan['run_id'],'at':time.time(),
             'worker_revision':self.plan['worker_revision'],'browser_context':self.context,
             'report':report,'business_queue_connected':False})
        self.finished=True
        return {'recorded':True}


def main():
    config=json.loads((LAB/'config.json').read_text(encoding='utf-8'))
    plan=json.loads((LAB/'login-plan.json').read_text(encoding='utf-8'))
    require(origin_valid(sys.argv[1:],config['extension_id']),'HEADLESS_LOGIN_ORIGIN_REJECTED')
    if os.name=='nt':
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(),os.O_BINARY);msvcrt.setmode(sys.stdout.fileno(),os.O_BINARY)
    check=LoginCheck(plan)
    check.context=verify_browser(config)
    while (value:=read_message(sys.stdin.buffer)) is not None:
        try:reply={'id':value.get('id'),'ok':True,**check.handle(value)}
        except (ValueError,OSError) as error:
            code=str(error) if re.fullmatch(r'HEADLESS_[A-Z_]{1,64}',str(error)) else 'HEADLESS_LOGIN_HOST_FAILED'
            reply={'id':value.get('id'),'ok':False,'code':code}
        data=json.dumps(reply,separators=(',',':')).encode('utf-8')
        sys.stdout.buffer.write(struct.pack('<I',len(data))+data);sys.stdout.buffer.flush()


if __name__=='__main__':main()
