"""Read-only current liveness, never inferred from an idle lock or old success."""
import json
import time

from .daily_store import encoded, require


def stop_requested(connection, run_id):
    row=connection.execute("SELECT value FROM runtime_health WHERE key='daily_stop'").fetchone()
    value=json.loads(row[0]) if row else {}
    return type(value) is dict and value.get('run_id')==run_id and value.get('requested') is True


def request_stop(store, *, review_task_id=None, lost_document_task_id=None, expected_run_id=None):
    """Stop only the current idle daily run; never kill a process or a question."""
    require(review_task_id is None or lost_document_task_id is None, 'DAILY_STOP_REVIEW_CONFLICT')
    with store.transaction() as c:
        row=c.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()
        value=json.loads(row[0]) if row else {}
        require(expected_run_id is None or value.get('run_id')==expected_run_id, 'DAILY_SERVICE_RUN_CHANGED')
        if value.get('state') in (None,'CLOSED','FAILED'):
            return {'ok':True,'code':'DAILY_SERVICE_NOT_RUNNING'}
        require(value.get('mode')=='daily' and value.get('state')=='RUNNING'
                and type(value.get('heartbeat')) in (int,float)
                and 0<=time.time()-value['heartbeat']<8,'DAILY_GATEWAY_NOT_READY')
        dirty = c.execute("SELECT task_id FROM daily_executor WHERE clean=0").fetchone()
        from .daily_answer_wait import resumable
        waiting = dirty is not None and resumable(c,dirty['task_id'])
        if lost_document_task_id is not None:
            from pathlib import Path
            from .lock import ProcessLock
            from .daily_headless_recovery import context
            with ProcessLock(Path(store.path).resolve().parent/'daily-headless-lifecycle.lock'):
                context(store,c,lost_document_task_id)
        if review_task_id is not None:
            from .daily_video_recovery import context
            require(dirty and dirty['task_id']==review_task_id, 'DAILY_VIDEO_RECOVERY_EXECUTOR_CHANGED')
            context(store,c,review_task_id)
            result=c.execute('SELECT state,local_ref,file_key,outbox_id FROM daily_video_results WHERE task_id=?',
                             (review_task_id,)).fetchone()
            require(result and result['state']=='CLEANED' and result['local_ref'] is None
                    and result['file_key'] is None and result['outbox_id'] is None, 'DAILY_SERVICE_BUSY')
        require((c.execute("SELECT 1 FROM tasks WHERE state='RUNNING'").fetchone() is None or waiting
                 and c.execute("SELECT 1 FROM tasks WHERE state='RUNNING' AND id!=?",(dirty['task_id'],)).fetchone() is None)
                and (dirty is None or waiting or review_task_id is not None or lost_document_task_id is not None)
                and c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone() is None
                and c.execute("SELECT 1 FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state='SENDING'").fetchone() is None,
                'DAILY_SERVICE_BUSY')
        if c.execute("SELECT 1 FROM meta WHERE key='daily_video_results_schema' AND value='1'").fetchone():
            require(c.execute("SELECT 1 FROM daily_video_results WHERE state IN ('RECEIVING','UPLOADING','CLEANING','RECOVERY_RECEIVING')").fetchone() is None,
                    'DAILY_SERVICE_BUSY')
        if c.execute("SELECT 1 FROM meta WHERE key='daily_image_results_schema' AND value='1'").fetchone():
            require(not c.execute("SELECT 1 FROM daily_image_deliveries WHERE state='UPLOADING'").fetchone(), 'DAILY_SERVICE_BUSY')
        c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_stop',?)",
                  (encoded({'run_id':value['run_id'],'requested':True}),))
        return {'ok':True,'code':'DAILY_SERVICE_STOP_REQUESTED','run_id':value['run_id']}


def availability(connection, *, now=None):
    now=time.time() if now is None else now
    def read(key):
        row=connection.execute('SELECT value FROM runtime_health WHERE key=?',(key,)).fetchone()
        try:
            data=json.loads(row[0]) if row else {}
            return data if type(data) is dict else {}
        except (TypeError,ValueError):return {}
    def fresh(value):
        stamp=value.get('heartbeat')
        return type(stamp) in (int,float) and 0<=now-stamp<8
    gateway,native=read('daily_gateway'),read('daily_native')
    state=gateway.get('state','NOT_STARTED')
    if state=='RUNNING' and stop_requested(connection,gateway.get('run_id')):state='STOPPING'
    if state in ('STARTING','PREPARED','RUNNING','STOPPING') and not fresh(gateway):state='STALE'
    native_connected=(state=='RUNNING' and fresh(gateway) and fresh(native)
                      and native.get('state')=='CONNECTED' and native.get('gateway_run_id')==gateway.get('run_id'))
    binding,headless=read('daily_browser_binding'),read('daily_headless')
    page_state='CHECKED_PER_TASK_ONLY'
    if binding.get('binding_id') not in (None,'original'):
        page_state=(headless.get('state','UNKNOWN') if headless.get('binding_id')==binding['binding_id'] else 'UNKNOWN')
    return {'gateway_state':state,'gateway_heartbeat_fresh':fresh(gateway),
            'feishu_connected':state=='RUNNING' and fresh(gateway) and gateway.get('connected') is True,
            'extension_state':'CONNECTED' if native_connected else 'OFFLINE_OR_UNKNOWN',
            'poe_page_state':page_state,
            'file_cleanup_codes':gateway.get('file_cleanup_codes',[])}


def execution_notice(connection):
    state=availability(connection)
    if not state['feishu_connected']:return '飞书服务尚未就绪，已接收的问题会保存在队列中。'
    from .daily_extension_maintenance import blocked
    from .domain import BridgeError
    try:maintenance=blocked(connection)
    except (BridgeError, ValueError, TypeError):maintenance=True
    if maintenance:return '网页执行端正在维护；新问题和附件继续保存，维护核验完成后按原话题排队执行。'
    if state['poe_page_state'] in ('LOGIN_REQUIRED','REVIEW_REQUIRED','EXIT_REQUESTED','MANUAL_LOGIN','STOPPING','STOP_REQUESTED'):
        return '专用 Poe 登录尚未就绪，相关接单和执行已暂停，原排队任务保留。'
    if state['extension_state']!='CONNECTED':return '网页执行端尚未连接，问题会保存在队列中。'
    if state['poe_page_state'] not in ('CHECKED_PER_TASK_ONLY','READY'):
        return '正在核对专用 Poe 登录；新问题和附件正常保存，核对通过后按队列执行。'
    return '网页执行端已连接；执行每题时会检查 Poe 登录、页面及附件状态。'
