"""Explicit retirement of orphaned attachment work before runtime startup.

No current access/policy file, cache, credentials or browser is read. This API
does not start a service or grant execution permission; it only stops original
consumed work under both project process locks. Real entry points do not call it.
"""
from .attachment_lifecycle import AttachmentLifecycle
from .attachment_repository import object_json, require, submission_savepoint
from . import attachment_notices as notices


class AttachmentStartupRecovery:
    def __init__(self, store):
        self.lifecycle = AttachmentLifecycle(store)  # Existing schema7 only.
        self.store = store

    def retire(self, *, gateway_lock=None, executor_lock=None):
        self.lifecycle._locks(gateway_lock, executor_lock)
        with self.store.transaction() as c:
            return self.retire_in_transaction(c, gateway_lock=gateway_lock, executor_lock=executor_lock)

    def retire_in_transaction(self, c, *, gateway_lock=None, executor_lock=None):
        self.store.require_transaction(c)
        self.lifecycle._locks(gateway_lock, executor_lock)
        with submission_savepoint(c):
            return self._retire_locked(c, gateway_lock, executor_lock)

    def _retire_locked(self, c, gateway_lock, executor_lock):
        notices.check_pending_reviews(self.store, c)
        rows = c.execute("SELECT t.*,j.task_id AS attachment_task FROM tasks t LEFT JOIN attachment_upload_jobs j "
                         "ON j.task_id=t.id WHERE t.state='RUNNING' ORDER BY t.created,t.id").fetchall()
        loaded, other_active = [], 0
        for row in rows:
            snapshot = object_json(row['snapshot'], 'ATTACHMENT_STARTUP_TASK_TYPE_INVALID')
            # An attachment snapshot with a missing job is corruption, not an
            # unrelated task that can be silently skipped during startup.
            if row['attachment_task'] is not None or snapshot.get('mode') == 'poe_owner_attachment_preview':
                loaded.append(notices.load_task(c, row['id']))
            else:
                other_active += 1
        for task, job, *_ in loaded:
            require(job['phase'] in notices.RUNNING_PHASES, 'ATTACHMENT_RECOVERY_STATE_CONFLICT')
        self.lifecycle._locks(gateway_lock, executor_lock)
        for row in loaded:
            notices.hold(self.store, c, row, 'ATTACHMENT_RETIRED_BEFORE_START', source='attachment_lifecycle')
        # A caller dropping either lock while this transaction runs must not
        # commit a partial retirement. Borrowed transactions are never committed.
        self.lifecycle._locks(gateway_lock, executor_lock)
        return {'ok': True, 'retired': len(loaded), 'other_running_tasks': other_active,
                'new_execution_allowed': False, 'poe_resubmitted': False, 'quota_restored': False}
