"""Read-only aggregate receipt state shared by execution and presentation."""
import uuid


def _receipts(connection, ids):
    """Bound the SQL parameter count and retain missing expected IDs."""
    rows = {}
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        rows.update((row['id'], row) for row in connection.execute(
            'SELECT o.id,o.state,d.platform_message_id,d.session_id,d.purpose,d.msg_type '
            'FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.id IN ('
            + ','.join('?' for _ in batch) + ')', batch))
    return rows


def _state(ids, rows, session=None):
    selected = [rows.get(mid) for mid in ids]
    if any(not row or row['state'] not in ('WAITING_FILE','PENDING','SENDING','SENT')
           or row['state']=='SENT' and not row['platform_message_id']
           or session is not None and (row['session_id']!=session or row['purpose']!='answer'
                                       or row['msg_type']!='text') for row in selected):
        return 'UNCONFIRMED'
    return 'SENT' if all(row['state']=='SENT' for row in selected) else 'PENDING'


def receipt_state(connection, ids):
    if not isinstance(ids, list) or not ids or any(not isinstance(mid,str) or not mid for mid in ids) or len(set(ids)) != len(ids):
        return 'UNCONFIRMED'
    return _state(ids, _receipts(connection, ids))


def _expected(row):
    from .daily_model_support import IMAGE_MODELS
    from .daily_video_results import VIDEO_MODELS
    if row['model'] in (*VIDEO_MODELS, *IMAGE_MODELS):
        return None
    if not isinstance(row['result'],str) or not row['result'].strip():
        return []
    from .daily_execution import answer_parts
    try:
        return [uuid.uuid5(uuid.NAMESPACE_URL,f"poe-bridge-daily:answer:{row['id']}:{i}").hex
                for i,_ in enumerate(answer_parts(row['result']))]
    except UnicodeError:
        return []


def text_receipt_state(c, task):
    """Reconstruct every expected text segment, including a missing outbox."""
    row=c.execute("SELECT t.id,json_extract(t.snapshot,'$.model.id') AS model,t.result,t.state,j.session_id "
                  'FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',(task,)).fetchone()
    if not row or row['state']!='SUCCEEDED':
        return None
    ids = _expected(row)
    if ids is None:
        return None
    if not ids:
        return 'UNCONFIRMED'
    return _state(ids, _receipts(c, ids), row['session_id'])


def topic_text_delivered(c, session):
    tasks=c.execute("SELECT t.id,json_extract(t.snapshot,'$.model.id') AS model,t.result "
                    "FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=? AND t.state='SUCCEEDED'",
                    (session,))
    # No cross-call cache: deleted, uncertain or rerouted receipts must block the
    # very next claim. Reconstruct expected parts in bounded history batches.
    while batch := tasks.fetchmany(128):
        ids = []
        for row in batch:
            expected = _expected(row)
            if expected == []:
                return False
            if expected is not None:
                ids.extend(expected)
        if ids and _state(ids, _receipts(c, ids), session) != 'SENT':
            return False
    return True
