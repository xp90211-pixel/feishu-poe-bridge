"""Narrow guards for explicitly enabled Nano cards on one mixed gateway."""
import json

from .attachment_acceptance import load_case
from .attachment_commands import AttachmentCommandRouter
from .card_settings_preview import require
from .owner_mixed import MixedOwnerGateway, MixedOwnerService, active_tasks
from .poe_test import fingerprint

ATTACHMENT_HINT = '附件草稿和附件话题沿用冻结参数；请先完成或核对附件，再用 /new 开始文字话题后设置。'


def mixed_card_context(gateway, authorize):
    require(type(gateway) is MixedOwnerGateway and type(gateway.service) is AttachmentCommandRouter,
            'CARD_GATEWAY_MIXED_REQUIRED')
    service, repository = gateway.service.owner, gateway.repository
    require(type(service) is MixedOwnerService and service.parameters_enabled is True
            and service.store is gateway.store and gateway.service.repo is repository
            and service.repository is repository and repository.store is gateway.store,
            'CARD_GATEWAY_MIXED_REQUIRED')
    require(authorize is None or callable(authorize), 'CARD_GATEWAY_OWNER_REQUIRED')
    policy = json.loads(json.dumps(service.policy))
    checksum, root = repository.case_sha256, repository.root
    require(checksum == gateway._case_sha256, 'CARD_GATEWAY_MIXED_REQUIRED')

    def allowed(scope):
        # Recheck before requests, sends and callbacks, not just on heartbeat.
        case, current = load_case(root)
        return (current == checksum and case['scope'] == policy['scope'] == scope.key()
                and case['grant_id'] == policy['grant_id']
                and case['policy_sha256'] == fingerprint(policy)
                and (authorize is None or authorize(scope) is True))

    def attachment_active(c):
        current = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?',
                            (policy['scope'],)).fetchone()
        require(current is not None, 'CARD_STATE_INVALID')
        # Follow-ups retain the original attachment parameters, even on success.
        if c.execute('SELECT 1 FROM poe_text_jobs j JOIN attachment_upload_jobs a ON a.task_id=j.task_id '
                     'WHERE j.session_id=?', (current['session_id'],)).fetchone():
            return True
        for row, kind, task in active_tasks(c):
            if row['scope'] == policy['scope'] and (kind == 'attachment' or 'attachment_followup' in task['snapshot']):
                return True
        return False

    return service, allowed, attachment_active
