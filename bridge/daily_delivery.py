"""Read-only aggregate receipt state shared by execution and presentation."""
import json
import uuid


def receipt_state(connection, ids):
    if not isinstance(ids, list) or not ids or any(not isinstance(mid,str) or not mid for mid in ids) or len(set(ids)) != len(ids):
        return 'UNCONFIRMED'
    rows = [connection.execute('SELECT o.state,d.platform_message_id FROM outbox o '
            'JOIN daily_outbox d ON d.id=o.id WHERE o.id=?', (mid,)).fetchone() for mid in ids]
    if any(not row or row['state'] not in ('WAITING_FILE','PENDING','SENDING','SENT')
           or row['state']=='SENT' and not row['platform_message_id'] for row in rows):
        return 'UNCONFIRMED'
    return 'SENT' if all(row['state']=='SENT' for row in rows) else 'PENDING'


def text_receipt_state(c, task):
    """Reconstruct every expected text segment, including a missing outbox."""
    row=c.execute("SELECT t.snapshot,t.result,t.state,j.session_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?",(task,)).fetchone()
    if not row or row['state']!='SUCCEEDED':
        return None
    snap=json.loads(row['snapshot'])
    if snap['model']['id'] in ('Gemini-Omni-1.1-Flash','GPT-Image-2.5-Sunburst'):
        return None
    if not isinstance(row['result'],str) or not row['result'].strip():
        return 'UNCONFIRMED'
    from .daily_execution import answer_parts
    try:
        ids=[uuid.uuid5(uuid.NAMESPACE_URL,f'poe-bridge-daily:answer:{task}:{i}').hex
             for i,_ in enumerate(answer_parts(row['result']))]
    except UnicodeError:
        return 'UNCONFIRMED'
    # The IDs are deterministic, but also verify their formal route and type.
    for mid in ids:
        out=c.execute('SELECT session_id,purpose,msg_type FROM daily_outbox WHERE id=?',(mid,)).fetchone()
        if not out or out['session_id']!=row['session_id'] or out['purpose']!='answer' or out['msg_type']!='text':
            return 'UNCONFIRMED'
    return receipt_state(c,ids)


def topic_text_delivered(c, session):
    tasks=c.execute("SELECT t.id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=? AND t.state='SUCCEEDED'",
                    (session,)).fetchall()
    return all(text_receipt_state(c,row['id']) in (None,'SENT') for row in tasks)
