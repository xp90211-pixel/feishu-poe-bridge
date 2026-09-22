"""Read-only binding of an attachment start to one frozen task and file profile."""
from contextlib import closing
import copy
import re

from .attachment_acceptance import AttachmentAcceptanceRepository, case_profile
from .attachment_acceptance_entry import prepared
from .attachment_drafts import AttachmentDrafts
from .attachment_formats import TXT, PDF, PNG
from .attachment_repository import require, object_json
from .poe_test import ENTRY


def validate_attachment_target(target):
    require(type(target) is dict and set(target) == {
        'tab_id', 'url', 'task_id', 'case_id', 'case_sha256'}, 'ATTACHMENT_START_TARGET_INVALID')
    require(type(target['tab_id']) is int and 0 < target['tab_id'] < 2147483648
            and target['url'] == ENTRY, 'ATTACHMENT_START_TARGET_INVALID')
    for key, size in (('task_id', 32), ('case_id', 32), ('case_sha256', 64)):
        require(type(target[key]) is str and re.fullmatch('[0-9a-f]{%d}' % size, target[key]) is not None,
                'ATTACHMENT_START_TARGET_INVALID')


def inspect_attachment_start_target(root, target, profile):
    """No policy, task, lease, recovery, or quota writes. Does not open Chrome."""
    require(profile in (TXT, PDF, PNG), 'ATTACHMENT_START_TARGET_INVALID')
    validate_attachment_target(target)
    target = copy.deepcopy(target)
    store, policy, _, case, checksum = prepared(root)
    require(case_profile(case) == profile, 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')
    require(case['case_id'] == target['case_id'] and checksum == target['case_sha256'],
            'ATTACHMENT_START_CASE_CHANGED')
    with closing(store._open('ro')) as connection:
        connection.execute('BEGIN')
        row = connection.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
        current_health = object_json(row[0], 'ATTACHMENT_ACCEPTANCE_GATEWAY_REQUIRED') if row else {}
        repository_type = AttachmentAcceptanceRepository
        if current_health.get('schema7_owner_mixed') is True:
            from .owner_mixed import MixedAttachmentRepository
            repository_type = MixedAttachmentRepository
        repository = repository_type(store, AttachmentDrafts(store, policy, None, profile=profile))
        health, _, grant, task, job, batch, _, _ = repository._job(connection, target['task_id'])
        require(task['state'] == 'QUEUED' and task['lease'] is None and task['lease_until'] is None
                and job['phase'] == 'QUEUED' and job['binding'] is None,
                'ATTACHMENT_START_REVIEW_REQUIRED')
        require(connection.execute('SELECT 1 FROM poe_execution WHERE task_id=?',
                                   (target['task_id'],)).fetchone() is None,
                'ATTACHMENT_START_REVIEW_REQUIRED')
        pending = connection.execute("SELECT id FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchall()
        require(len(pending) == 1 and pending[0]['id'] == target['task_id'], 'ATTACHMENT_START_OTHER_WORK')
        return dict(ok=True, code='ATTACHMENT_START_TARGET_READY', read_only=True,
                    target=target, manifest_sha256=batch.manifest_sha256,
                    upload_expires_at=grant['expires'], case_expires_at=case['expires_at'],
                    gateway_run_id=health['run_id'], task_claimed=False, poe_send_enabled=False)


validate_png_target = validate_attachment_target


def inspect_png_start_target(root, target):
    return inspect_attachment_start_target(root, target, PNG)
