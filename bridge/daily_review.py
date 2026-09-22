"""Explicit local review of daily unknown work; never send or invoke Poe.

Callers supply an authenticated SDK get-message function. Receipt confirmation
uses the existing store/service transaction, including initial question queueing
for start_topic. A SENDING transition is a local receipt-processing marker only;
it is never placed back in PENDING or handed to the delivery transport.
"""
from contextlib import closing
import json
from pathlib import Path
import re
import time

from .config import valid_identifier
from .daily_store import encoded, require
from .domain import BridgeError, Scope
from .feishu_threads import ThreadReceipt

_TOKEN = re.compile(r'[0-9a-f]{32}\Z')
_SAFE = re.compile(r'[A-Z][A-Z0-9_]{0,95}\Z')
_ITEM_FIELDS = ('id', 'scope', 'chat_id', 'content', 'session_id', 'reply_to',
                'thread_id', 'reply_in_thread', 'msg_type', 'purpose')


def _identifier(value):
    require(isinstance(value, str) and _TOKEN.fullmatch(value), 'DAILY_REVIEW_ID_INVALID')
    return value


def _code(value):
    return value if isinstance(value, str) and _SAFE.fullmatch(value) else None


def _item(c, outbox_id):
    row = c.execute('SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.msg_type,d.purpose,'
                    'd.platform_message_id FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.id=?',
                    (outbox_id,)).fetchone()
    require(row is not None, 'DAILY_REVIEW_OUTBOX_NOT_FOUND')
    item = dict(row)
    item['reply_in_thread'] = bool(item['reply_in_thread'])
    return item


def review_status(store, *, limit=100):
    """Bounded operational IDs/states only: no questions, answers or files."""
    require(type(limit) is int and 1 <= limit <= 1000, 'DAILY_REVIEW_LIMIT_INVALID')
    result, truncated = {}, {}
    with closing(store.connect()) as c:
        selections = {
            'unknown_outbox': ("SELECT o.id,d.session_id,o.state,d.msg_type,d.purpose,o.error_code "
                "FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state='UNKNOWN' ORDER BY o.rowid LIMIT ?"),
            'review_tasks': ("SELECT t.id,j.session_id,t.state,j.phase,j.error_code FROM tasks t "
                "JOIN daily_jobs j ON j.task_id=t.id WHERE t.state='NEEDS_REVIEW' ORDER BY t.rowid LIMIT ?"),
            'review_topics': ("SELECT id,state FROM daily_sessions WHERE state='REVIEW' ORDER BY rowid LIMIT ?"),
        }
        for key, sql in selections.items():
            rows = c.execute(sql, (limit + 1,)).fetchall()
            truncated[key] = len(rows) > limit
            values = []
            for row in rows[:limit]:
                value = dict(row)
                if 'error_code' in value:
                    value['error_code'] = _code(value['error_code'])
                if 'purpose' in value:
                    purpose = value['purpose'].split(':', 1)[0]
                    value['purpose'] = purpose if re.fullmatch('[a-z_]{1,32}', purpose) else 'unclassified'
                values.append(value)
            result[key] = values
        executor = c.execute('SELECT task_id,tab_id,document_id,clean,code FROM daily_executor WHERE id=1 AND clean!=1').fetchone()
        result['dirty_executor'] = dict(executor) if executor else None
        if executor:
            result['dirty_executor']['code'] = _code(executor['code'])
    return {**result, 'truncated': truncated}


def close_task_without_retry(store, task_id):
    """Close one uncertain task; leave page ownership and files untouched."""
    _identifier(task_id)
    with store.transaction() as c:
        row = c.execute('SELECT t.*,j.session_id,j.batch_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id '
                        'WHERE t.id=?', (task_id,)).fetchone()
        require(row is not None, 'DAILY_REVIEW_TASK_NOT_FOUND')
        if row['state'] == 'CLOSED_UNCONFIRMED':
            return {'ok': True, 'state': 'CLOSED_UNCONFIRMED', 'task_id': task_id,
                    'session_id': row['session_id'], 'already_closed': True, 'resubmitted': False}
        require(row['state'] == 'NEEDS_REVIEW', 'DAILY_REVIEW_STATE_CONFLICT')
        topic = store.topic(c, row['session_id'], row['scope'])
        require(topic['thread_id'] and topic['root_id'], 'DAILY_REVIEW_ROUTE_UNVERIFIED')
        now = time.time()
        c.execute("UPDATE tasks SET state='CLOSED_UNCONFIRMED',finished=? WHERE id=?", (now, task_id))
        # Keep the original job checkpoint, submission ID and snapshot intact.
        c.execute("UPDATE daily_batches SET state='CLOSED_UNCONFIRMED' WHERE id=?", (row['batch_id'],))
        queued = c.execute("SELECT t.id,j.batch_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
                           "WHERE j.session_id=? AND t.scope=? AND t.state='QUEUED'",
                           (topic['id'], topic['scope'])).fetchall()
        for future in queued:
            store.cancel_queued(c, future['id'], topic['scope'])
            c.execute("UPDATE daily_batches SET state='CANCELLED' WHERE id=?", (future['batch_id'],))
        c.execute("UPDATE daily_sessions SET state='REVIEW',revision=revision+1 WHERE id=?", (topic['id'],))
        c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                  ('task', task_id, 'NEEDS_REVIEW', 'close-without-retry', now))
        notice = store.emit_daily(c, 'review-close:' + task_id, topic,
            '该问题已按未确认关闭，不会重新提交；本话题继续暂停。'
            '已取消本话题尚未执行的排队问题，请使用新话题继续。', purpose='review_close')
    return {'ok': True, 'state': 'CLOSED_UNCONFIRMED', 'task_id': task_id,
            'session_id': row['session_id'], 'cancelled_queued': len(queued), 'notice_id': notice,
            'resubmitted': False, 'browser_cleanup_performed': False}


def _parse_content(raw):
    require(isinstance(raw, str) and len(raw) <= 1_000_000, 'DAILY_REVIEW_CONTENT_UNVERIFIED')

    def pairs(values):
        result = {}
        for key, value in values:
            require(key not in result, 'DAILY_REVIEW_CONTENT_UNVERIFIED')
            result[key] = value
        return result

    try:
        value = json.loads(raw, object_pairs_hook=pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        require(type(value) is dict, 'DAILY_REVIEW_CONTENT_UNVERIFIED')
        return encoded(value)
    except (ValueError, TypeError, RecursionError):
        raise BridgeError('DAILY_REVIEW_CONTENT_UNVERIFIED') from None


def _optional_id(value):
    if value in (None, ''):
        return None
    require(valid_identifier(value), 'DAILY_REVIEW_ROUTE_UNVERIFIED')
    return value


def _verify_message(response, message_id, item, topic):
    require(type(getattr(response, 'code', None)) is int and response.code == 0
            and callable(getattr(response, 'success', None)) and response.success() is True,
            'DAILY_REVIEW_FETCH_UNVERIFIED')
    items = getattr(getattr(response, 'data', None), 'items', None)
    require(isinstance(items, list) and len(items) == 1, 'DAILY_REVIEW_MESSAGE_UNVERIFIED')
    msg = items[0]
    require(getattr(msg, 'message_id', None) == message_id and getattr(msg, 'chat_id', None) == item['chat_id']
            and getattr(msg, 'deleted', None) is False and not getattr(msg, 'upper_message_id', None),
            'DAILY_REVIEW_MESSAGE_UNVERIFIED')
    sender = getattr(msg, 'sender', None)
    # A bot open_id is not an app_id. Unsupported sender identity forms remain
    # unknown; the caller may not silently substitute the configured app ID.
    require(getattr(sender, 'sender_type', None) == 'app' and getattr(sender, 'id_type', None) == 'app_id'
            and getattr(sender, 'id', None) == topic['app_id']
            and getattr(sender, 'tenant_key', None) == topic['tenant_key'], 'DAILY_REVIEW_SENDER_UNVERIFIED')
    require(getattr(msg, 'msg_type', None) == item['msg_type'], 'DAILY_REVIEW_TYPE_MISMATCH')
    actual = _parse_content(getattr(getattr(msg, 'body', None), 'content', None))
    expected = _parse_content(item['content'])
    if item['msg_type'] == 'file':
        actual_file, expected_file = json.loads(actual), json.loads(expected)
        # GetMessage includes the platform's file_name, whereas send/reply
        # accepts only file_key. Do not accept other metadata or weaken route
        # and sender verification; this never triggers another upload/send.
        require(set(expected_file) == {'file_key'} and set(actual_file) in
                ({'file_key'}, {'file_key','file_name'})
                and actual_file['file_key'] == expected_file['file_key']
                and ('file_name' not in actual_file or isinstance(actual_file['file_name'],str)
                     and 0 < len(actual_file['file_name']) <= 1024
                     and not re.search(r'[\x00-\x1f]',actual_file['file_name'])),
                'DAILY_REVIEW_CONTENT_MISMATCH')
    else:
        require(actual == expected, 'DAILY_REVIEW_CONTENT_MISMATCH')
    thread, root, parent = (_optional_id(getattr(msg, key, None)) for key in ('thread_id', 'root_id', 'parent_id'))
    purpose = item['purpose']
    if purpose.startswith('update_card:'):
        # GET may expose a rendered card without the original interactive
        # controls, and the root card can acquire a thread after its creation.
        # No deployed evidence establishes an exact update receipt here yet.
        raise BridgeError('DAILY_REVIEW_PURPOSE_UNSUPPORTED')
    if purpose == 'start_topic':
        require(topic['state'] == 'STARTING' and thread is not None and root == parent == item['reply_to'] == topic['root_id'],
                'DAILY_REVIEW_ROUTE_UNVERIFIED')
        require(item['thread_id'] is None or item['thread_id'] == thread, 'DAILY_REVIEW_ROUTE_UNVERIFIED')
    elif not item['reply_to']:
        require(purpose.startswith('card:') and item['msg_type'] == 'interactive' and not item['reply_in_thread']
                and thread is None and root is None and parent is None, 'DAILY_REVIEW_ROUTE_UNVERIFIED')
    else:
        require(item['reply_in_thread'] and item['thread_id'] and thread == item['thread_id'] == topic['thread_id']
                and root == topic['root_id'] and parent == item['reply_to'], 'DAILY_REVIEW_ROUTE_UNVERIFIED')
    return ThreadReceipt(message_id, item['chat_id'], thread, root, parent)


def _handler(store, item, receipt_handler):
    if receipt_handler is None:
        require(item['purpose'] != 'start_topic', 'DAILY_START_RECEIPT_HANDLER_REQUIRED')
        return store.delivered_receipt
    from .daily_service import DailyService
    service = getattr(receipt_handler, '__self__', None)
    require(isinstance(service, DailyService)
            and getattr(receipt_handler, '__func__', None) is DailyService.delivered_receipt
            and Path(service.store.path).resolve() == Path(store.path).resolve(),
            'DAILY_REVIEW_HANDLER_UNVERIFIED')
    return receipt_handler


def confirm_delivery(store, outbox_id, message_id, *, fetch_message, receipt_handler=None):
    """Confirm by official get-message evidence; inability leaves UNKNOWN.

    fetch_message(message_id) returns the SDK GetMessageResponse. For start_topic
    provide the existing DailyService.delivered_receipt bound method, so thread
    binding and the saved first question commit in the original transaction.
    Unsupported card transformations/purposes are explicitly not confirmed.
    """
    _identifier(outbox_id)
    require(valid_identifier(message_id) and callable(fetch_message), 'DAILY_REVIEW_MESSAGE_ID_INVALID')
    with closing(store.connect()) as c:
        item = _item(c, outbox_id)
        if item['state'] == 'SENT' and item['platform_message_id'] == message_id:
            return {'ok': True, 'state': 'SENT', 'already_confirmed': True, 'resent': False}
        require(item['state'] == 'UNKNOWN', 'DAILY_REVIEW_STATE_CONFLICT')
        require(item['session_id'] is not None, 'DAILY_REVIEW_ROUTE_UNVERIFIED')
        topic = store.topic(c, item['session_id'], item['scope'])
        require(Scope(topic['app_id'], topic['tenant_key'], topic['user_id'], topic['chat_id']).key() == item['scope']
                and topic['chat_id'] == item['chat_id'], 'DAILY_REVIEW_ROUTE_UNVERIFIED')
    handler = _handler(store, item, receipt_handler)
    try:
        receipt = _verify_message(fetch_message(message_id), message_id, item, topic)
    except Exception as error:
        return {'ok': False, 'state': 'UNKNOWN', 'code': error.code if isinstance(error, BridgeError)
                else 'DAILY_REVIEW_FETCH_FAILED', 'resent': False}
    with store.transaction() as c:
        current = _item(c, outbox_id)
        require(current['state'] == 'UNKNOWN' and all(current[key] == item[key] for key in _ITEM_FIELDS),
                'DAILY_REVIEW_STATE_CONFLICT')
        require(not c.execute('SELECT 1 FROM daily_outbox WHERE platform_message_id=? AND id!=?',
                              (message_id, outbox_id)).fetchone(), 'DAILY_REVIEW_MESSAGE_ALREADY_BOUND')
        # No PENDING state is ever introduced. If the process exits now, the
        # existing recover_delivery puts this marker back into UNKNOWN.
        c.execute("UPDATE outbox SET state='SENDING' WHERE id=?", (outbox_id,))
    failure = None
    try:
        handler(item, receipt)
    except Exception as error:
        failure = error.code if isinstance(error, BridgeError) else 'DAILY_REVIEW_RECEIPT_FAILED'
    with store.transaction() as c:
        current = _item(c, outbox_id)
        if current['state'] == 'SENT' and current['platform_message_id'] == message_id:
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) '
                      'VALUES(?,?,?,?,?)', ('delivery', outbox_id, 'UNKNOWN', 'confirmed-sent', time.time()))
            return {'ok': True, 'state': 'SENT', 'outbox_id': outbox_id,
                    'platform_message_id': message_id, 'resent': False}
        if current['state'] == 'SENDING':
            c.execute("UPDATE outbox SET state='UNKNOWN',error_code=? WHERE id=?",
                      (failure or 'DAILY_REVIEW_RECEIPT_INCOMPLETE', outbox_id))
        return {'ok': False, 'state': current['state'] if current['state'] != 'SENDING' else 'UNKNOWN',
                'code': failure or 'DAILY_REVIEW_RECEIPT_INCOMPLETE', 'resent': False}
