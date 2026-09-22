"""Unified view of already recorded local state; no readiness or start decision."""
from pathlib import Path
import time

from .diagnostic_evidence import (component_report, deployment_report, freshness,
                                  read_json, regression_report, source_snapshot, timestamp)

PAUSE_CODES = frozenset((
    'PDF_GATEWAY_PREPARATION_TOOL_REFUSED', 'THINKING_CASE_PREPARATION_TOOL_REFUSED',
    'PNG_REFRESH_DEPENDS_ON_REFUSED_STEP', 'OMNI_COST_CAP_UNVERIFIED',
    'OMNI_FRAME_UNCLASSIFIED', 'OMNI_COMPLETION_UNVERIFIED',
    'UNKNOWN_CARD_SAMPLE_MISSING', 'NATIVE_EXIT2_UNDETERMINED',
))


def pause_report(checkpoint, now):
    result = dict(state='UNKNOWN', source='LOCAL_CHECKPOINT', codes=[],
                  independently_rechecked=False, **freshness(None, now))
    value = checkpoint.get('doctor_pause_context')
    if (type(value) is not dict or type(value.get('version')) is not int or value['version'] != 1
            or value.get('source') != 'COORDINATOR_HANDOFF' or type(value.get('codes')) is not list
            or len(value['codes']) > len(PAUSE_CODES)
            or any(type(code) is not str or code not in PAUSE_CODES for code in value['codes'])
            or len(value['codes']) != len(set(value['codes']))):
        return result
    return {**result, 'state':'RECORDED', 'codes':value['codes'],
            **freshness(value.get('reported_at'), now)}


def project_report(root, state, observation, extension):
    root = Path(root).resolve(); now = time.time()
    try:
        record = read_json(root, '.local/live-checkpoint.json', 1024 * 1024)
        checkpoint = record[0] if record else {}
        checkpoint_state = 'OBSERVED' if record else 'MISSING'
    except (OSError, ValueError, TypeError, RecursionError):
        checkpoint, checkpoint_state = {}, 'UNKNOWN'
    source, sources = source_snapshot(root)
    regression = regression_report(root, sources, now)
    deployment = deployment_report(root, checkpoint, sources, now)
    partial = component_report(root, checkpoint, sources, now)
    pauses = pause_report(checkpoint, now)
    known = state.get('present') is True and not state.get('code')
    tasks = state.get('tasks', {}); deliveries = state.get('deliveries', {})
    queue = dict(state='OBSERVED' if known else 'UNKNOWN',
                 queued_tasks=tasks.get('QUEUED', 0) if known else None,
                 running_tasks=tasks.get('RUNNING', 0) if known else None,
                 task_reviews=tasks.get('NEEDS_REVIEW', 0) if known else None,
                 pending_replies=deliveries.get('PENDING', 0) if known else None,
                 delivery_reviews=sum(deliveries.get(k, 0) for k in ('SENDING', 'DELIVERY_UNKNOWN')) if known else None)
    resources = observation['resources']
    occupied = [key for key, value in resources.items() if value['state'] == 'IN_USE']
    conflicts = []
    if occupied:
        conflicts.append('RUNTIME_RESOURCE_IN_USE')
    if any((v['resource_users'] or 0) > 1 for v in resources.values()):
        conflicts.append('MULTIPLE_RESOURCE_USERS_OBSERVED')
    for code in ('EXTENSION_CONTROL_MULTIPLE_INSTANCES', 'EXTENSION_BUSINESS_ACTIVE',
                 'EXTENSION_DEV_SESSION_ACTIVE', 'EXTENSION_COMMAND_REVIEW_REQUIRED'):
        if code in extension['codes']:
            conflicts.append(code)
    stamp = timestamp(checkpoint.get('heartbeat_updated_at'))
    stamp = stamp / 1000 if stamp is not None else None
    status = checkpoint.get('heartbeat_status')
    automation = dict(recorded_status=status if type(status) is str and status in ('ACTIVE', 'PAUSED') else None,
                      source='LOCAL_CHECKPOINT', scheduler_queried=False, **freshness(stamp, now))
    return dict(read_only=True, observed_at=now, source=source, deployment=deployment,
                regression=regression, component_evidence=partial, queue=queue,
                authorization=state.get('authorization', {'state':'UNKNOWN'}),
                potential_conflicts=dict(codes=conflicts, occupied_resources=occupied,
                    observation_complete=(set(resources) == {'gateway', 'native_executor'}
                        and all(v['state'] in ('IDLE', 'IN_USE', 'MISSING') for v in resources.values())),
                    exclusive_lock_ownership_verified=False),
                recorded_pauses=pauses, automation=automation, checkpoint=checkpoint_state,
                runtime_codes=observation['codes'], extension_codes=extension['codes'],
                end_to_end_verification='NOT_CHECKED', snapshot_is_execution_permission=False,
                automatic_actions_performed=False)
