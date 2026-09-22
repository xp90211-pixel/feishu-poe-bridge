"""Fixed read-only Omni page diagnostic over opt-in Native control.

Only control commands/results are written. No video store, grant, intake,
credential, SDK, or business task is created or claimed. Existing-result
inspection may reveal its bound player once, without editing or submitting.
"""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from .domain import BridgeError
from .lock import ProcessLock
from .poe_video_records import canonical
from .poe_video_request import ENTRY_URL
from .poe_video_sample_gate import regression

ACTION = 'inspect-video-page'
VERSION = '1.0.24'
OK = 'POE_VIDEO_PAGE_PROBE_READ'
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
DOC = r'[A-Za-z0-9-]{1,80}'
FIELDS = {'inspection_id','browser_instance','boot_id','extension_id','source_sha256','source_version',
          'regression_run_id','tab_id','url','phase','document_id'}
ECHO = {'inspection_id','browser_instance','boot_id','extension_id','source_sha256','source_version','tab_id','url','phase'}
RESULT_FIELDS = {'inspection_id','browser_instance','boot_id','extension_id','source_version',
    'tab_id','url','phase','document_id','question_id','answer_id','question'}
OBSERVATION = ECHO | {'document_id','observed_at_ms','login_ui_verified','native_file_count','empty_draft',
    'attachment_count','message_count','generation','read_only','parameters_applied','cost_bound_verified',
    'video_submission_allowed','video_completion_verified'}


def require(value, code='POE_VIDEO_PAGE_PROBE_INVALID'):
    if not value: raise BridgeError(code)


def match(pattern, value):
    return type(value) is str and re.fullmatch(pattern,value) is not None


def validate_params(p):
    if type(p) is dict and p.get('phase') == 'result':
        require(set(p) == RESULT_FIELDS
            and all(match(UUID,p[k]) for k in ('inspection_id','browser_instance','boot_id'))
            and match('[a-p]{32}',p['extension_id']) and p['source_version']==VERSION
            and type(p['tab_id']) is int and 0<p['tab_id']<2147483648
            and match(r'https://poe\.com/chat/[A-Za-z0-9]{8,64}',p['url'])
            and (p['document_id'] is None or match(DOC,p['document_id']))
            and all(match(r'message-[1-9][0-9]{0,23}',p[k]) for k in ('question_id','answer_id'))
            and p['question_id'] != p['answer_id'] and type(p['question']) is str
            and p['question'].strip() and len(p['question'])<=20000
            and not re.search(r'[\x00-\x08\x0b-\x1f]',p['question']))
        return p
    require(type(p) is dict and set(p)==FIELDS)
    require(all(match(UUID,p[k]) for k in ('inspection_id','browser_instance','boot_id','regression_run_id'))
        and match('[a-p]{32}',p['extension_id']) and match('[0-9a-f]{64}',p['source_sha256'])
        and p['source_version']==VERSION and type(p['tab_id']) is int and 0<p['tab_id']<2147483648
        and p['url']==ENTRY_URL and p['phase'] in ('blank','parameters')
        and (match(DOC,p['document_id']) or p['phase']=='blank' and p['document_id'] is None))
    return p


def now_value(clock):
    value=clock()
    require(type(value) in (float,int) and math.isfinite(value) and value>=0,'POE_VIDEO_PAGE_PROBE_CLOCK_INVALID')
    return value


def inspect_context(root,p,report,*,instance,boot_id,extension_id):
    validate_params(p)
    require(instance==p['browser_instance'] and boot_id==p['boot_id'] and extension_id==p['extension_id'],
            'POE_VIDEO_PAGE_PROBE_CLIENT_CHANGED')
    require(type(report) is dict and report.get('manifest_version')==report.get('background_version')==VERSION
        and type(report.get('control_version')) is int and report['control_version']==7,
        'DEV_CONTROL_UPGRADE_REQUIRED')
    require(report.get('poe_permission') is True,'DEV_POE_PERMISSION_REQUIRED')
    require(report.get('business_busy') is False and report.get('owner_state')=='stopped','DEV_EXECUTOR_BUSY')
    # Rechecked at enqueue, dispatch and successful receipt. These locks only
    # exclude existing executors; they do not start one or initialize its data.
    try:
        with ProcessLock(root/'.local/gateway.lock'),ProcessLock(root/'.local/browser-executor.lock'):
            # The existing-result check consumes a bound completed response;
            # it cannot submit or create a business task. Legacy generation
            # preflight retains its original strict-full requirement.
            if p['phase'] != 'result':
                regression(root,p['regression_run_id'],p['source_sha256'],VERSION)
    except BridgeError: raise
    except Exception as error:
        raise BridgeError('POE_VIDEO_PAGE_PROBE_SOURCE_UNAVAILABLE') from error


def enqueue(root,instance,p,*,ttl=60,clock=time.time):
    p=json.loads(canonical(validate_params(p)))
    require(type(ttl) is int and 1<=ttl<=60,'POE_VIDEO_PAGE_PROBE_TTL_INVALID')
    root=Path(root).absolute();path=root/'.local/extension-dev/control.sqlite3'
    # mode=rw prevents an unconfigured machine from silently creating control.
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=3)) as c:
        c.row_factory=sqlite3.Row;c.execute('BEGIN IMMEDIATE')
        client=c.execute('SELECT * FROM clients WHERE id=?',(instance,)).fetchone()
        session=c.execute('SELECT * FROM sessions WHERE client_id=?',(instance,)).fetchone()
        now=now_value(clock)
        require(client is not None and 0<=now-client['seen']<=90,'DEV_INSTANCE_NOT_RECENT')
        require(session is not None and session['expires']>now,'DEV_SESSION_REQUIRED')
        inspect_context(root,p,json.loads(client['report']),instance=instance,
                        boot_id=client['boot_id'],extension_id=client['extension_id'])
        now=now_value(clock)
        require(0<=now-client['seen']<=90 and session['expires']>now,'DEV_SESSION_REQUIRED')
        require(c.execute("SELECT 1 FROM commands WHERE client_id=? AND state<>'DONE' AND deadline>?",
                          (instance,now)).fetchone() is None,'DEV_COMMAND_PENDING')
        require(c.execute('SELECT 1 FROM commands WHERE id=?',(p['inspection_id'],)).fetchone() is None,
                'DEV_COMMAND_ALREADY_CONSUMED')
        c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,NULL)',(p['inspection_id'],instance,p['boot_id'],
                  ACTION,canonical(p),min(now+ttl,session['expires']),'QUEUED'))
        c.commit()
    return p['inspection_id']


def inspect_queued(root,row,*,instance,boot_id,extension_id,report,clock):
    p=validate_params(json.loads(row['params']))
    require(row['id']==p['inspection_id'] and row['client_id']==instance and row['boot_id']==boot_id
        and row['action']==ACTION,'POE_VIDEO_PAGE_PROBE_COMMAND_CHANGED')
    inspect_context(Path(root),p,report,instance=instance,boot_id=boot_id,extension_id=extension_id)
    now=now_value(clock)
    require(now<row['deadline']<=now+60,'DEV_COMMAND_EXPIRED')
    return p


def validate_result(result,p,*,deadline,now):
    validate_params(p)
    require(type(result) is dict and type(result.get('ok')) is bool
            and match('[A-Z][A-Z0-9_]{0,63}',result.get('code')),'DEV_RECEIPT_MISMATCH')
    if result['ok'] is False:
        require(set(result)=={'ok','code'} and result['code']!=OK,'DEV_RECEIPT_MISMATCH');return
    require(set(result)=={'ok','code','observation'} and result['code']==OK,'DEV_RECEIPT_MISMATCH')
    o=result['observation']
    if p['phase']=='result':
        required={'inspection_id','document_id','question_id','answer_id',
            'observed_at_ms','read_only','video_submission_allowed','bytes','chunks','declared_size',
            'width','height','duration','mime','byob','complete'}
        require(type(o) is dict and set(o) in (required,required|{'loading_stages','reveal_count'})
            and all(o[k]==p[k] for k in ('inspection_id','question_id','answer_id'))
            and match(DOC,o['document_id']) and p['document_id'] in (None,o['document_id'])
            and type(o['observed_at_ms']) is int and 0<=o['observed_at_ms']<=now*1000
            and now*1000-o['observed_at_ms']<=5000 and now<deadline
            and o['read_only'] is True and o['video_submission_allowed'] is False
            and o['byob'] is True and o['complete'] is True and o['mime']=='video/mp4'
            and all(type(o[k]) is int and 0<o[k]<2**53 for k in ('bytes','chunks','width','height'))
            and o['chunks']<=o['bytes'] and o['bytes']/o['chunks']<=16384
            and (o['declared_size'] is None or type(o['declared_size']) is int and o['declared_size']==o['bytes'])
            and type(o['duration']) in (int,float) and math.isfinite(o['duration']) and o['duration']>0,
            'POE_VIDEO_PAGE_PROBE_RESULT_INVALID')
        if 'loading_stages' in o:
            stages=o['loading_stages']
            require(type(stages) is list and 1<=len(stages)<=5
                and all(type(stage) is str for stage in stages)
                and len(set(stages))==len(stages) and stages[-1]=='ready'
                and all(stage in ('file_preview','player_mounting','placeholder','media_loading') for stage in stages[:-1])
                and type(o['reveal_count']) is int and o['reveal_count'] in (0,1),
                'POE_VIDEO_PAGE_PROBE_RESULT_INVALID')
        return
    require(type(o) is dict and set(o)==OBSERVATION and all(o[k]==p[k] for k in ECHO)
        and type(o['tab_id']) is int and match(DOC,o['document_id'])
        and (p['document_id'] is None or o['document_id']==p['document_id'])
        and type(o['observed_at_ms']) is int and 0<=o['observed_at_ms']<=now*1000
        and now*1000-o['observed_at_ms']<=5000 and now<deadline
        and o['login_ui_verified'] is True and o['empty_draft'] is True and o['read_only'] is True
        and all(type(o[k]) is int and o[k]==0 for k in ('native_file_count','attachment_count','message_count'))
        and all(o[k] is False for k in ('parameters_applied','cost_bound_verified','video_submission_allowed','video_completion_verified')),
        'POE_VIDEO_PAGE_PROBE_RESULT_INVALID')
    g=o['generation']
    if p['phase']=='blank':require(g is None,'POE_VIDEO_PAGE_PROBE_RESULT_INVALID')
    else:
        require(type(g) is dict and set(g)=={'task','resolution','aspect_ratio'}
            and g['task'] in ('Auto','Use references','First and last frame (2 images)','Extend scene')
            and g['resolution'] in ('360p','720p','1080p','4K') and g['aspect_ratio'] in ('16:9','9:16'),
            'POE_VIDEO_PAGE_PROBE_RESULT_INVALID')


def main(argv=None):
    parser=argparse.ArgumentParser(description='Read-only original Omni page via opted-in Native control; no business execution')
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parent.parent)
    for arg in ('inspection-id','instance','boot-id','extension-id'):
        parser.add_argument('--'+arg,required=True)
    for arg in ('source-sha256','regression-run-id','url','question-id','answer-id','question'):
        parser.add_argument('--'+arg)
    parser.add_argument('--tab-id',type=int,required=True)
    parser.add_argument('--phase',choices=('blank','parameters','result'),default='blank')
    parser.add_argument('--document-id')
    args=parser.parse_args(argv)
    p=dict(inspection_id=args.inspection_id,browser_instance=args.instance,boot_id=args.boot_id,
        extension_id=args.extension_id,source_sha256=args.source_sha256,source_version=VERSION,
        regression_run_id=args.regression_run_id,tab_id=args.tab_id,url=ENTRY_URL,phase=args.phase,document_id=args.document_id)
    if args.phase=='result':
        p.pop('source_sha256');p.pop('regression_run_id')
        p.update(url=args.url,question_id=args.question_id,answer_id=args.answer_id,question=args.question)
    try:
        command_id=enqueue(args.root,args.instance,p)
        result=dict(ok=True,code='POE_VIDEO_PAGE_PROBE_QUEUED',command_id=command_id,automatic_retry=False,
                    read_only=True,video_submission_allowed=False)
    except Exception as error:
        code=str(error) if match('[A-Z][A-Z0-9_]{0,63}',str(error)) else 'POE_VIDEO_PAGE_PROBE_UNAVAILABLE'
        result=dict(ok=False,code=code,automatic_retry=False,read_only=True,video_submission_allowed=False)
    print(json.dumps(result,ensure_ascii=False));return 0 if result['ok'] else 1


if __name__=='__main__':raise SystemExit(main())
