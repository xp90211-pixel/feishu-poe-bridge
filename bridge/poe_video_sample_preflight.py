"""Read one frozen first-sample case before any grant, SDK or page action.

The exact local declaration is not proof of a fee cap or an observed page.
This command never registers an intake or starts the fixed Native action.
"""
import argparse
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from .attachment_migration import plan_schema7
from .attachment_store import AttachmentStore7
from .domain import BridgeError, Scope
from .extension_dev import ACTIONS
from .poe_video_first_sample import FirstSamplePurpose, check_source, freeze_first_sample
from .poe_video_intake import require_intake_cost_bound
from .poe_video_intake_records import build_intake_record
from .poe_video_preflight import video_preflight
from .poe_video_records import MARKER, PREFIX, digest, require
from .poe_video_request import BOT_ID, ENTRY_URL, MAX_SAFE_INTEGER
from .poe_video_service import _now
from .poe_video_storage import VideoRecords
from .poe_video_wire import UUID, decode, matches, shape

FORMAT = 'poe_video_first_sample_case_v1'
FIELDS = {'format', 'owner', 'intake', 'source_sha256', 'source_version', 'browser_instance',
          'tab_id', 'document_id', 'max_submissions', 'max_samples', 'expected_outcome'}
MAX_SPEC_BYTES = 32768
PAGE_GAP = 'POE_VIDEO_FIRST_SAMPLE_PAGE_UNVERIFIED'
START_GAP = 'POE_VIDEO_FIRST_SAMPLE_START_UNAVAILABLE'


def case_digest(value):
    """Hash the whole manifest except its own nested case checksum."""
    require(type(value) is dict and type(value.get('intake')) is dict, 'POE_VIDEO_SAMPLE_CASE_INVALID')
    value = deepcopy(value)
    value['intake'].pop('case_sha256', None)
    return digest(value)


def read_case(root, path):
    path = Path(path)
    if not path.is_absolute(): path = root/path
    path = path.absolute()
    require(path.resolve(strict=True).is_relative_to(root/'.local'), 'POE_VIDEO_SAMPLE_CASE_PATH_REJECTED')
    identity = AttachmentStore7._path_signature(path)
    # A Windows 8.3 alias can name the same permitted file. Validate the raw
    # path for reparse points before using its canonical spelling.
    path = path.resolve(strict=True)
    require(AttachmentStore7._path_signature(path) == identity, 'POE_VIDEO_SAMPLE_CASE_CHANGED')
    with path.open('rb') as stream: raw = stream.read(MAX_SPEC_BYTES+1)
    require(0 < len(raw) <= MAX_SPEC_BYTES, 'POE_VIDEO_SAMPLE_CASE_SIZE_INVALID')
    require(AttachmentStore7._path_signature(path) == identity, 'POE_VIDEO_SAMPLE_CASE_CHANGED')
    return decode(raw), path, identity, sha256(raw).hexdigest()


def validate_case(value, root, *, now):
    shape(value, FIELDS, 'POE_VIDEO_SAMPLE_CASE_INVALID')
    shape(value['owner'], {'app_id', 'tenant_key', 'user_id', 'chat_id'}, 'POE_VIDEO_SAMPLE_CASE_INVALID')
    require(value['format'] == FORMAT and value['expected_outcome'] == 'ORIGINAL_TASK_REVIEW',
            'POE_VIDEO_SAMPLE_CASE_INVALID')
    require(type(value['max_submissions']) is int and value['max_submissions'] == 1
            and type(value['max_samples']) is int and value['max_samples'] == 1, 'POE_VIDEO_SAMPLE_CASE_INVALID')
    require(matches(value['browser_instance'], UUID) and type(value['tab_id']) is int
            and 0 < value['tab_id'] <= MAX_SAFE_INTEGER and matches(value['document_id'], r'[A-Za-z0-9-]{1,80}'),
            'POE_VIDEO_SAMPLE_TARGET_INVALID')
    owner = Scope(**value['owner'])
    intake = build_intake_record(owner, value['intake'])
    require(intake['case_sha256'] == case_digest(value), 'POE_VIDEO_SAMPLE_CASE_CHANGED')
    require(intake['created'] <= now < intake['expires'], 'POE_VIDEO_INTAKE_EXPIRED')
    purpose = FirstSamplePurpose(intake['id'], intake['task_id'], intake['plan_sha256'],
                                 value['source_sha256'], value['source_version'])
    plan = freeze_first_sample(intake, purpose, owner, root, now=now)
    return owner, intake, plan


def _original_idle(root, owner, intake):
    # Construction checks an existing schema7 database using mode=ro only.
    store = AttachmentStore7(root/'.local/state.sqlite3')
    with closing(store._open('ro')) as c:
        c.execute('PRAGMA query_only=ON'); c.execute('BEGIN')
        owners = c.execute('SELECT app_id,tenant_key,user_id,chat_id FROM principals LIMIT 2').fetchall()
        require(len(owners) == 1 and Scope(*tuple(owners[0])) == owner, 'POE_VIDEO_SAMPLE_OWNER_CHANGED')
        require(plan_schema7(c)['ready'], 'POE_VIDEO_SAMPLE_REQUIRES_IDLE')
        require(c.execute('SELECT 1 FROM tasks WHERE id=?', (intake['task_id'],)).fetchone() is None
                and c.execute('SELECT 1 FROM poe_text_sessions WHERE id=?', (intake['session_id'],)).fetchone() is None,
                'POE_VIDEO_SAMPLE_ALREADY_REGISTERED')
        initialized = c.execute('SELECT 1 FROM meta WHERE key=?', (MARKER,)).fetchone() is not None
        if initialized:
            records = VideoRecords(store, owner)
            originals = records.all(c, 'intake')
            require(not any(row['state']=='PENDING' for row in originals), 'POE_VIDEO_INTAKE_PENDING')
            require(all(all(row[k] != intake[k] for k in ('id', 'task_id', 'session_id', 'grant_id', 'case_id'))
                        for row in originals), 'POE_VIDEO_SAMPLE_ALREADY_REGISTERED')
            require(all(row['id'] != intake['grant_id'] and row['case_id'] != intake['case_id']
                        for row in records.all(c, 'grant')), 'POE_VIDEO_SAMPLE_ALREADY_REGISTERED')
        else:
            require(c.execute('SELECT 1 FROM meta WHERE key GLOB ? LIMIT 1', (PREFIX+'*',)).fetchone() is None,
                    'POE_VIDEO_STORAGE_CHANGED')
        store._check_path()
    return initialized


def inspect(root, *, spec_path, clock=time.time):
    result = dict(ok=False, format='poe_video_first_sample_preflight_v1', code='POE_VIDEO_SAMPLE_PREFLIGHT_RUNNING',
        read_only=True, first_sample_backend_implemented=True, first_sample_command_implemented=True,
        spec_validated=False, original_owner_checked=False, business_idle_observed=False, control_ready=False,
        cost_checked=False, cost_bound_verified=False, completion_profile_verified=False, page_checked=False,
        target_is_declared_only=True, full_regression_verified=False, lock_ownership_verified=False,
        intake_registered=False, grant_created=False, submission_permitted=False,
        first_sample_generation_available=False, automatic_completion_allowed=False,
        automatic_completion_blockers=['POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED'],
        first_sample_blockers=[PAGE_GAP], automatic_retry=False, manual_fallback=False,
        next_action='KEEP_LOCAL_CHECKS_ONLY')
    try:
        root = Path(root).absolute().resolve(strict=True)
        value, path, identity, raw_sha = read_case(root, spec_path)
        now = _now(clock)
        owner, intake, plan = validate_case(value, root, now=now)
        result.update(spec_validated=True, spec_sha256=raw_sha, case_sha256=intake['case_sha256'],
            intake_id=intake['id'], task_id=intake['task_id'], intake_plan_sha256=intake['plan_sha256'],
            source_sha256=plan['source_sha256'], source_version=plan['source_version'],
            instance_id=value['browser_instance'], tab_id=value['tab_id'], document_id=value['document_id'],
            expected_outcome='ORIGINAL_TASK_REVIEW', maximum_submissions=1, maximum_samples=1,
            expires_at=intake['expires'], entry_url=ENTRY_URL, bot_id=BOT_ID)
        result['video_namespace_initialized'] = _original_idle(root, owner, intake)
        result.update(original_owner_checked=True, business_idle_observed=True)
        control = video_preflight(root, instance=value['browser_instance'], clock=clock, bot_id=BOT_ID, actions=ACTIONS)
        result['control'] = {k:control[k] for k in ('instance_id', 'instance_checked', 'control_ready')}
        result['control']['code'] = control['video_preflight']['control_code']
        for key in ('instance', 'expected_version'):
            if key in control: result['control'][key] = control[key]
        result['control_ready'] = control['control_ready']
        require(control['control_ready'], control['code'])
        try:
            # This server verifier currently always rejects. A supplied hash,
            # budget, control report or CLI option cannot replace it.
            result['cost_checked'] = True
            require_intake_cost_bound(intake, now=_now(clock))
            result['cost_bound_verified'] = True
        except BridgeError as error:
            result['first_sample_blockers'].insert(0, error.code)
        final = _now(clock)
        require(final >= now and final < intake['expires'], 'POE_VIDEO_INTAKE_EXPIRED')
        check_source(plan, root)
        again, final_path, final_identity, final_sha = read_case(root, path)
        require(final_identity == identity and final_sha == raw_sha, 'POE_VIDEO_SAMPLE_CASE_CHANGED')
        # Reobserve only. No lock/session/owner/namespace is created or taken.
        require(_original_idle(root, owner, intake) == result['video_namespace_initialized'],
                'POE_VIDEO_STORAGE_CHANGED')
        result['code'] = result['first_sample_blockers'][0]
    except BridgeError as error:
        result['code'] = error.code
        if error.code not in result['first_sample_blockers']: result['first_sample_blockers'].insert(0, error.code)
    except (OSError,ValueError,TypeError,KeyError,RecursionError,sqlite3.Error):
        result['code'] = 'POE_VIDEO_SAMPLE_PREFLIGHT_LOCAL_ERROR'
        result['first_sample_blockers'].insert(0, result['code'])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Inspect one first-video sample case only; never register or generate.')
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--spec', type=Path, required=True)
    args = parser.parse_args(argv)
    result = inspect(args.root, spec_path=args.spec)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result['ok'] else 3


if __name__ == '__main__': raise SystemExit(main())
