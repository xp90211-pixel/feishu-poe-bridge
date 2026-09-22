"""Explicit schema7 owner-text compatibility preview, absent from Native/CLI.

Only synthetic tests instantiate this Host. The default Host still opens its
schema6 Store; adding this module neither migrates nor activates a live runtime.
"""
import json
import time
import uuid

from .attachment_store import AttachmentStore7, require
from .domain import BridgeError
from .poe_text import OwnerTextHost, text_hash
from .poe_channels import channel
from .store import Store


class OwnerTextStore7(AttachmentStore7):
    def __init__(self, path, *, task_validator):
        require(callable(task_validator), 'SCHEMA7_TEXT_VALIDATOR_REQUIRED')
        self._task_validator = task_validator
        super().__init__(path)

    @staticmethod
    def _text_task(c, row):
        require(row is not None, 'SCHEMA7_TEXT_TASK_TYPE_REQUIRED')
        try:
            task = dict(row); task['snapshot'] = json.loads(task['snapshot'])
            snapshot = task['snapshot']
            require(type(snapshot) is dict and snapshot.get('mode') == 'poe_owner_text'
                    and snapshot.get('attachments') == []
                    and c.execute('SELECT 1 FROM poe_text_jobs WHERE task_id=?', (task['id'],)).fetchone() is not None
                    and c.execute('SELECT 1 FROM attachment_upload_jobs WHERE task_id=?', (task['id'],)).fetchone() is None,
                    'SCHEMA7_TEXT_TASK_TYPE_REQUIRED')
            return task
        except BridgeError:
            raise
        except (TypeError, ValueError, KeyError):
            raise BridgeError('SCHEMA7_TEXT_TASK_TYPE_REQUIRED') from None

    def claim(self, seconds=180, validator=None):
        require(type(seconds) is int and seconds == 180 and callable(validator), 'SCHEMA7_TEXT_VALIDATOR_REQUIRED')
        with self.transaction() as c:
            validator(c)
            now = time.time()
            expired = c.execute("SELECT * FROM tasks WHERE state='RUNNING' AND lease_until < ?", (now,)).fetchall()
            for row in expired: self._text_task(c, row)
            # Reject a mixed expired set before making any partial recovery.
            for row in expired:
                c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (row['id'],))
            if c.execute("SELECT 1 FROM tasks WHERE state IN ('RUNNING','NEEDS_REVIEW') LIMIT 1").fetchone():
                return None
            row = c.execute("SELECT * FROM tasks WHERE state='QUEUED' ORDER BY created,id LIMIT 1").fetchone()
            if row is None: return None
            # Do not filter the SELECT by type and skip an incompatible head.
            # Validate type and original owner/grant/history before the lease.
            task = self._text_task(c, row)
            self._task_validator(c, task)
            lease = uuid.uuid4().hex
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?",
                      (lease, now+seconds, task['id']))
            return {**task, 'state':'RUNNING', 'lease':lease, 'lease_until':now+seconds}

    def hold_for_review(self, task_id, lease):
        with self.transaction() as c:
            self._text_task(c, c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=? AND lease=? AND state='RUNNING'",
                      (task_id, lease))

    def cancel_queued(self, c, task_id, scope):
        self._text_task(c, c.execute('SELECT * FROM tasks WHERE id=? AND scope=?', (task_id, scope)).fetchone())
        return Store.cancel_queued(self, c, task_id, scope)

    def finish(self, task_id, lease, result, validator=None):
        require(callable(validator), 'SCHEMA7_TEXT_VALIDATOR_REQUIRED')
        require(type(result) is str, 'SCHEMA7_TEXT_COMPLETION_REQUIRED')
        def checked(c):
            task = self._text_task(c, c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
            self._task_validator(c, task)
            prefix = '[Poe / ' + channel(task['snapshot']['bot']['id']).display_name + ']\n'
            require(type(result) is str and result.startswith(prefix), 'SCHEMA7_TEXT_COMPLETION_REQUIRED')
            execution = c.execute('SELECT phase FROM poe_execution WHERE task_id=?', (task_id,)).fetchone()
            require(task['state'] == 'RUNNING' and task['lease'] == lease and execution is not None
                    and execution['phase'] == 'SUBMITTED', 'SCHEMA7_TEXT_COMPLETION_REQUIRED')
            # The original Host validator binds the final answer and updates
            # history/execution inside this same transaction. A no-op callback
            # cannot turn the generic finish method into unproved success.
            validator(c)
            execution = c.execute('SELECT phase,answer_hash,assistant_message_id FROM poe_execution WHERE task_id=?',
                                  (task_id,)).fetchone()
            require(execution is not None and execution['phase'] == 'COMPLETED'
                    and execution['answer_hash'] == text_hash(result[len(prefix):])
                    and execution['assistant_message_id'], 'SCHEMA7_TEXT_COMPLETION_REQUIRED')
        return Store.finish(self, task_id, lease, result, validator=checked)


class OwnerTextHost7(OwnerTextHost):
    def _open_store(self, path):
        return OwnerTextStore7(path, task_validator=self._validate_task)
