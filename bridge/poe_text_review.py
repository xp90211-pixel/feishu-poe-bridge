"""Explicit recovery of an observed completed followup after a known pause.

No browser actions, credentials or network. The operator supplies two recent,
identical read-only DOM observations; this is audited local reconciliation.
"""
import json
import math
from pathlib import Path
import sqlite3
import time

from .domain import BridgeError
from .lock import ProcessLock
from .poe_text import BOT, OwnerTextHost, history_valid, question_display, text_hash, text_valid
from .poe_test import CHAT, MESSAGE
from .store import Store


def read_observation(path):
    if path.stat().st_size > 512000:
        raise ValueError()
    raw = path.read_bytes()
    proof = json.loads(raw.decode('utf-8'))
    if (not isinstance(proof,dict) or set(proof) != {'v','source','pages'}
        or type(proof['v']) is not int or proof['v'] != 1 or proof['source'] != 'operator_read_only_poe_dom'
        or not isinstance(proof['pages'],list) or len(proof['pages']) != 2):
        raise ValueError()
    first,last = proof['pages']
    keys = {'observed_at','tab_id','url','bot','draft_empty','messages'}
    if any(not isinstance(p,dict) or set(p) != keys for p in (first,last)):
        raise ValueError()
    times = [p['observed_at'] for p in (first,last)]
    if (any(type(t) not in (int,float) or not math.isfinite(t) for t in times)
        or not 1 <= times[1]-times[0] <= 60 or not 0 <= time.time()-times[1] <= 120
        or {k:v for k,v in first.items() if k!='observed_at'} != {k:v for k,v in last.items() if k!='observed_at'}
        or type(last['tab_id']) is not int or last['tab_id'] < 1 or last['bot'] != BOT or last['draft_empty'] is not True
        or not isinstance(last['url'],str) or not CHAT.fullmatch(last['url'])
        or not isinstance(last['messages'],list) or not 4 <= len(last['messages']) <= 20 or len(last['messages'])%2):
        raise ValueError()
    ids = set()
    for i,row in enumerate(last['messages']):
        if (not isinstance(row,dict) or set(row) != {'id','role','complete','text','copy','follow'}
            or not isinstance(row['id'],str) or not MESSAGE.fullmatch(row['id']) or row['id'] in ids
            or row['role'] != ('assistant' if i%2 else 'user') or row['complete'] is not True
            or not text_valid(row['text'],4500) or type(row['copy']) is not bool or type(row['follow']) is not bool
            or i%2 and (row['copy'] is not True or row['follow'] is not True)):
            raise ValueError()
        ids.add(row['id'])
    return last,text_hash(raw.decode('utf-8'))


def reconcile_text_answer(root,task_id,proof_path,*,confirmed=False,schema7=False,native_interrupted=False):
    if confirmed is not True:
        raise BridgeError('POE_TEXT_OBSERVATION_CONFIRMATION_REQUIRED')
    if type(schema7) is not bool:
        raise BridgeError('POE_TEXT_REVIEW_SCHEMA_REJECTED')
    if type(native_interrupted) is not bool or native_interrupted and not schema7:
        raise BridgeError('POE_TEXT_REVIEW_MODE_REJECTED')
    root = Path(root).resolve()
    path = Path(proof_path)
    path = (path if path.is_absolute() else root/path).resolve()
    if not path.is_relative_to(root/'.local') or not (root/'.local/state.sqlite3').is_file():
        raise BridgeError('POE_TEXT_OBSERVATION_PATH_REJECTED')
    try:
        page,proof_hash = read_observation(path)
        with ProcessLock(root/'.local/browser-executor.lock'):
            if schema7:
                from .owner_text_gateway7 import RuntimeOwnerTextHost7, check_text_work
                validator = RuntimeOwnerTextHost7(root)
                # This local reader understands the persisted parameter proof;
                # it never opens a Native session or performs browser actions.
                validator.parameters_capable = True
                store = validator._open_store(root/'.local/state.sqlite3')
            else:
                store = Store(root/'.local/state.sqlite3')
                validator = OwnerTextHost(root)
            with store.transaction() as c:
                task = c.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
                execution = c.execute('SELECT * FROM poe_execution WHERE task_id=?',(task_id,)).fetchone()
                if schema7:
                    check_text_work(c)
                    if task is not None: store._text_task(c,task)
                if (task is None or execution is None or task['state'] != 'NEEDS_REVIEW'
                    or execution['phase'] != 'SUBMITTED' or task['result'] is not None
                    or execution['assistant_message_id'] is not None or execution['answer_hash'] is not None
                    or not execution['document_id'] or not execution['permit']
                    or c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING') OR (state='NEEDS_REVIEW' AND id<>?)",(task_id,)).fetchone()):
                    raise BridgeError('POE_TEXT_RECONCILE_STATE_CONFLICT')
                task = dict(task); task['snapshot'] = json.loads(task['snapshot'])
                if task['snapshot'].get('bot', {}).get('id') != BOT:
                    raise BridgeError('POE_MULTI_TEXT_RECONCILE_UNVERIFIED')
                job,session = validator._validate_task(c,task)
                if native_interrupted and 'parameters_schema' not in task['snapshot']:
                    raise BridgeError('POE_TEXT_RECONCILE_PARAMETERS_UNVERIFIED')
                if schema7 and 'parameters_schema' in task['snapshot']:
                    check = c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?',(task_id,)).fetchone()
                    times = [] if check is None else [check['checked_at'],check['before_submit_at'],execution['updated']]
                    if (check is None or check['document_id'] != execution['document_id']
                        or any(type(t) not in (int,float) or not math.isfinite(t) for t in times)
                        or not times[0] <= times[1] <= times[2] or times[1]-times[0] >= 150):
                        raise BridgeError('POE_TEXT_RECONCILE_PARAMETERS_UNVERIFIED')
                history = json.loads(job['base_history'])
                if (not history or not history_valid(history) or len(page['messages']) != 2*(len(history)+1)
                    or page['tab_id'] != execution['tab_id'] or page['url'] != execution['chat_url']
                    or page['url'] != session['chat_url'] or page['url'] != job['target_url']):
                    raise BridgeError('POE_TEXT_OBSERVATION_MISMATCH')
                paused_id = text_hash('poe-text-paused:'+task_id+':'+task['lease'])[:40]
                pause = c.execute('SELECT * FROM outbox WHERE id=?',(paused_id,)).fetchone()
                reason = 'SCHEMA7_TEXT_NATIVE_INTERRUPTED' if native_interrupted else 'POE_QUESTION_ID_CHANGED'
                expected_pause = f'Poe 问答已暂停：{reason}。请查看网页和 /status 核对；不会自动重发。'
                if (pause is None or pause['content'] != expected_pause or pause['scope'] != task['scope']
                    or pause['chat_id'] != task['snapshot']['reply_chat_id']):
                    raise BridgeError('POE_TEXT_RECONCILE_REASON_REJECTED')
                for i,prior in enumerate(history):
                    u,a = page['messages'][i*2:i*2+2]
                    if (u['id'] != prior['user_message_id'] or a['id'] != prior['assistant_message_id']
                        or text_hash(question_display(u['text'])) != prior['question_hash'] or text_hash(a['text']) != prior['answer_hash']):
                        raise BridgeError('POE_TEXT_OBSERVATION_MISMATCH')
                user,answer = page['messages'][-2:]
                # Native-loss review is limited to the exact question already
                # recorded as submitted. It cannot also repair an unknown ID.
                same_question_id = user['id'] == execution['user_message_id']
                if (question_display(user['text']) != question_display(task['snapshot']['question'])
                    or same_question_id != native_interrupted):
                    raise BridgeError('POE_TEXT_OBSERVATION_MISMATCH')
                result = f'[Poe / {BOT}]\n'+answer['text']
                if c.execute('SELECT 1 FROM outbox WHERE id=?',(text_hash('result:'+task_id)[:40],)).fetchone():
                    raise BridgeError('POE_TEXT_RECONCILE_STATE_CONFLICT')
                history.append({'user_message_id':user['id'],'assistant_message_id':answer['id'],
                                'question_hash':text_hash(question_display(task['snapshot']['question'])),'answer_hash':text_hash(answer['text'])})
                action = 'POE_TEXT_NATIVE_INTERRUPTION_RECONCILED' if native_interrupted else 'POE_TEXT_FINAL_ID_RECONCILED'
                audit = json.dumps({'action':action,'proof_sha256':proof_hash,
                    'previous_user_message_id':execution['user_message_id'],'confirmed_user_message_id':user['id'],
                    'assistant_message_id':answer['id'],'poe_resubmitted':False},sort_keys=True)
                now = time.time()
                c.execute('UPDATE poe_text_sessions SET history=? WHERE id=?',(json.dumps(history,ensure_ascii=False),session['id']))
                c.execute("UPDATE poe_execution SET phase='COMPLETED',user_message_id=?,assistant_message_id=?,answer_hash=?,updated=? WHERE task_id=?",
                    (user['id'],answer['id'],text_hash(answer['text']),now,task_id))
                c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?",(result,now,task_id))
                c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                    ('task',task_id,'NEEDS_REVIEW',audit,now))
                store.emit(c,'result:'+task_id,task['scope'],task['snapshot']['reply_chat_id'],result)
        return {'ok':True,'completed_from_observed_page':True,'result_queued':True,'poe_resubmitted':False,'quota_restored':False}
    except BridgeError:
        raise
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):
        raise BridgeError('POE_TEXT_OBSERVATION_INVALID') from None
