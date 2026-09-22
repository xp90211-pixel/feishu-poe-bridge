"""Profile-gated atomic completion and exact original-task reconciliation.

The production verifier always rejects: there is no verified Omni completion
profile. Disposable tests replace only this server-side function to exercise
transactions; no CLI, Native frame, browser flag or constructor enables it.
The normal Host route uses this transaction; original-task review stays local.
This module never sends a request, chooses files or delivers an outbox message.
"""
from contextlib import closing
import hashlib
import hmac
import json

from .poe_video_completion_data import check_evidence, completion_content
from .poe_video_observations import VideoProgress, check_observation
from .poe_video_records import canonical, digest, require, _hex, _text
from .poe_video_result import bind_page_reference, require_verified_completion
from .poe_video_service import _now
from .poe_video_first_sample import original_sample


def verify_completion(context, reference, observation):
    """No observed completion profile exists. Data hashes cannot supply one."""
    require_verified_completion(context, reference)
    require(False, 'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')


def _snapshot(host, c, task_id):
    job, task, snapshot = host._job(c, task_id)
    execution = host.records.find(c, 'execution', task_id=task_id)
    require(execution is not None and execution['phase'] == 'SUBMITTED', 'POE_VIDEO_COMPLETION_POSTED_REQUIRED')
    grant = host.records.find(c, 'grant', id=job['grant_id'])
    previous = host.records.find(c, 'notice', task_id=task_id, status=job['notice_status'])
    require(previous is not None, 'POE_VIDEO_NOTICE_RECORD_REQUIRED')
    host.records._outbox(c, previous)
    host.records._execution_binding(c, execution)
    result = {'job':job, 'task':task, 'execution':execution, 'grant':grant, 'notice':previous}
    plan, sample = original_sample(host.records, c, task_id, job, execution)
    if plan is not None: result.update(first_sample_plan=plan, first_sample=sample)
    return result


def review_completion(host, task_id):
    """Read only the original submitted task, including its unchanged quota."""
    host._lock()
    with closing(host.store._open('ro')) as c:
        c.execute('PRAGMA query_only=ON'); c.execute('BEGIN')
        original = _snapshot(host, c, task_id)
        require(original['job']['phase'] == 'NEEDS_REVIEW', 'POE_VIDEO_REVIEW_REQUIRED')
        host._lock()
        return {'snapshot':original, 'snapshot_sha256':digest(original), 'read_only':True,
                'generation_allowed':False, 'automatic_retry':False, 'usage_restored':False}


def _result(value, duplicate):
    return {'state':'COMPLETED', 'code':'POE_VIDEO_COMPLETED', 'outbox_id':value['outbox_id'],
            'page_url':value['chat_url'], 'video_completion_verified':True, 'already_committed':duplicate,
            'automatic_retry':False, 'usage_restored':False}


def _sent_notices(host, c, task_id):
    notices = [n for n in host.records.all(c, 'notice') if n['task_id'] == task_id]
    require(bool(notices), 'POE_VIDEO_NOTICE_RECORD_REQUIRED')
    outbox = []
    for notice in notices:
        host.records._outbox(c, notice)
        row = dict(c.execute('SELECT * FROM outbox WHERE id=?', (notice['outbox_id'],)).fetchone())
        require(row['state'] == 'SENT', 'POE_VIDEO_PRIOR_NOTICE_UNCONFIRMED')
        outbox.append(row)
    return digest({'notices':notices, 'outbox':outbox})


def _check_review_witness(host, c, task_id, review):
    from .poe_video_start import source_state
    _hex(review['prior_notices_sha256'],64);_hex(review['review_source_sha256'],64)
    require(hmac.compare_digest(review['prior_notices_sha256'],_sent_notices(host,c,task_id)),
            'POE_VIDEO_PRIOR_NOTICE_CHANGED')
    require(hmac.compare_digest(review['review_source_sha256'],source_state(host.store._root)[0]),
            'POE_VIDEO_REVIEW_SOURCE_CHANGED')


def complete_video(host, task_id, lease, observation, *, review=None):
    """Persist one verified original-page receipt atomically; never regenerate.

    Live completion uses the original lease/deadline. A paused *submitted*
    task requires an explicit owner/reason and the exact read-only snapshot.
    Reconciliation can verify that original result after the old grant expires,
    but cannot reopen CLOSED_UNCONFIRMED or unknown SUBMIT_INTENT, extend an
    observation lease, refund usage or create another generation.
    """
    host._lock(); _hex(task_id, 32); _hex(lease, 32)
    with host.store.transaction() as c:
        original = _snapshot(host, c, task_id)
        job, task, execution = (original[k] for k in ('job','task','execution'))
        require(task['lease'] == lease == execution['lease_token']
                and task['lease_until'] == execution['observe_until'], 'POE_VIDEO_EXECUTION_CHANGED')
        if job['phase'] == 'COMPLETED':
            # Read back immutable success without any new proof, outbox or
            # grant operation. Generic delivery handles its original key.
            return _result(host.records._check_completion(c, job), True)
        now = _now(host.clock)
        require(now >= execution['updated'], 'POE_VIDEO_CLOCK_REGRESSED')
        if review is None:
            require('first_sample_plan' not in original, 'POE_VIDEO_FIRST_SAMPLE_REVIEW_REQUIRED')
            require(job['phase'] == 'SUBMITTED' and task['state'] == 'RUNNING', 'POE_VIDEO_REVIEW_REQUIRED')
            require(now < execution['observe_until'] and execution['observation_count'] < 180,
                    'POE_VIDEO_OBSERVATION_EXPIRED')
            require(now-execution['updated'] >= 5, 'POE_VIDEO_OBSERVATION_TOO_SOON')
            host._grant(c, job, now=now, cost=False)
            operator, reason = host.owner.key(), 'active_completion'
        else:
            require(type(review) is dict and set(review) in (
                        {'operator','reason','snapshot_sha256'},
                        {'operator','reason','snapshot_sha256','prior_notices_sha256','review_source_sha256'}),
                    'POE_VIDEO_COMPLETION_REVIEW_REQUIRED')
            require(job['phase'] == 'NEEDS_REVIEW' and task['state'] == 'NEEDS_REVIEW'
                    and job['notice_status'] == 'NEEDS_REVIEW', 'POE_VIDEO_REVIEW_REQUIRED')
            operator, reason = review['operator'], review['reason']; _text(reason,1000)
            require(operator == host.owner.key(), 'POE_VIDEO_ACCESS_DENIED')
            _hex(review['snapshot_sha256'],64)
            require(hmac.compare_digest(review['snapshot_sha256'],digest(original)), 'POE_VIDEO_REVIEW_STALE')
            if 'prior_notices_sha256' in review:
                _check_review_witness(host,c,task_id,review)
        context = check_observation(observation, VideoProgress, job['request'], execution, json.loads(task['snapshot']),
                                    now=now, after=execution['submitted_at'])
        require(observation.video_count == 1 and observation.completion_marker_visible is True,
                'POE_VIDEO_COMPLETION_OBSERVATION_INSUFFICIENT')
        reference = bind_page_reference(context, observation.location, bound_page_url=execution['chat_url'])
        evidence = check_evidence(verify_completion(context, reference, observation))
        final_now = _now(host.clock)
        require(final_now >= now, 'POE_VIDEO_CLOCK_REGRESSED')
        check_observation(observation, VideoProgress, job['request'], execution, json.loads(task['snapshot']),
                          now=final_now, after=execution['submitted_at'])
        if review is None:
            require(final_now < execution['observe_until'], 'POE_VIDEO_OBSERVATION_EXPIRED')
            host._grant(c, job, now=final_now, cost=False)
        require(canonical(_snapshot(host,c,task_id)) == canonical(original), 'POE_VIDEO_COMPLETION_BINDING_CHANGED')
        if review is not None and 'prior_notices_sha256' in review:
            _check_review_witness(host,c,task_id,review)
        key = 'poe-video-completed-v1:'+task_id
        value = dict(task_id=task_id, scope=host.owner.key(), request_sha256=job['request']['request_sha256'],
            grant_id=job['grant_id'], session_id=job['session_id'], tab_id=execution['tab_id'], document_id=execution['document_id'],
            chat_url=reference.page_url, user_message_id=execution['user_message_id'], evidence=evidence,
            observed_at_ms=observation.observed_at_ms, completed_at=final_now, previous_phase=job['phase'],
            previous_snapshot_sha256=digest(original), operator=operator, reason=reason, key=key,
            outbox_id=hashlib.sha256(key.encode()).hexdigest()[:40], content=completion_content(context,reference))
        host.records.insert(c,'completion',value)
        host.store.emit(c,key,host.owner.key(),host.owner.chat_id,value['content'])
        host.records._outbox(c,{**value,'chat_id':host.owner.chat_id})
        changed = c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=? AND state=? AND lease=?",
                            (value['content'],final_now,task_id,task['state'],lease)).rowcount
        require(changed == 1,'POE_VIDEO_EXECUTION_CHANGED')
        job = host.records.update(c,'job',job,phase='COMPLETED',updated=final_now)
        host.records.require_job(c,task_id)
        if review is not None and 'prior_notices_sha256' in review:
            _check_review_witness(host,c,task_id,review)
        host._lock()
    return _result(value,False)
