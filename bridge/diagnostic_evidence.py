"""Bounded local evidence readers. They neither run checks nor grant admission."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tomllib

from .diagnostics import _json_pairs
from .extension_diagnostics import _file, _source_version
from .extension_debug import source_hashes

UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
REPORT_PATH = re.compile(r'\.local/extension-debug-runs/' + UUID + r'/report\.json')
COMPONENT_PATH = re.compile(r'\.local/[a-z0-9][a-z0-9-]{0,79}/verified\.json')
STEPS = ('bundles', 'python', 'javascript', 'demo')
MAX_REPORTS = 512
MAX_SOURCE_FILES = 4096
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024


def directory(root, parts):
    path = root
    for part in parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & 0x400):
            raise ValueError('DIAGNOSTIC_DIRECTORY_INVALID')
    return path


def read_json(root, relative, limit=MAX_JSON_BYTES):
    parts = relative.split('/')
    if any(not part or part in ('.', '..') or re.search(r'[:\\\x00]', part) for part in parts):
        raise ValueError('DIAGNOSTIC_PATH_INVALID')
    path = _file(root, parts)
    if path is None:
        return None
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('DIAGNOSTIC_EVIDENCE_TOO_LARGE')
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=_json_pairs)
    if type(value) is not dict:
        raise ValueError('DIAGNOSTIC_EVIDENCE_INVALID')
    return value, hashlib.sha256(raw).hexdigest()


def timestamp(value):
    try:
        return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None
    except OverflowError:
        return None


def freshness(value, now, *, seconds=86400):
    stamp = timestamp(value)
    age = now - stamp if stamp is not None else None
    state = 'UNKNOWN' if age is None else 'FUTURE' if age < 0 else 'RECENT' if age <= seconds else 'STALE'
    return dict(recorded_at=stamp, age_seconds=round(age, 1) if age is not None else None,
                freshness=state, freshness_window_seconds=seconds)


def package_version(root):
    try:
        path = _file(root, ('pyproject.toml',))
        if path is None:
            return None
        with path.open('rb') as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            return None
        project = tomllib.loads(raw.decode('utf-8')).get('project')
        value = project.get('version') if type(project) is dict else None
        pattern = r'[0-9]{1,3}(?:\.[0-9]{1,3}){2}(?:(?:a|b|rc)[0-9]{1,3}|\.dev[0-9]{1,3})?'
        return value if type(value) is str and re.fullmatch(pattern, value) else None
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def source_snapshot(root):
    result = dict(state='UNKNOWN', file_count=None, aggregate_sha256=None,
                  extension_version=_source_version(root), package_version=package_version(root))
    try:
        paths = []
        for name in ('package.json', 'package-lock.json', 'pyproject.toml'):
            path = _file(root, (name,))
            if path is None:
                return {**result, 'state':'MISSING'}, None
            paths.append(path)
        for name in ('bridge', 'extension', 'scripts', 'tests'):
            path = directory(root, (name,))
            if path is None:
                return {**result, 'state':'MISSING'}, None
            def fail_walk(error):
                raise error
            for parent, dirs, files in os.walk(path, followlinks=False, onerror=fail_walk):
                for child in dirs:
                    directory(root, (Path(parent) / child).relative_to(root).parts)
                for child in files:
                    candidate = Path(parent) / child
                    if candidate.suffix in ('.py', '.js', '.mjs', '.json', '.html', '.css', '.ps1'):
                        checked = _file(root, candidate.relative_to(root).parts)
                        if checked is None:
                            raise ValueError('DIAGNOSTIC_SOURCE_CHANGED')
                        paths.append(checked)
                        if len(paths) > MAX_SOURCE_FILES:
                            raise ValueError('DIAGNOSTIC_SOURCE_LIMIT')
        if sum(path.stat().st_size for path in paths) > MAX_SOURCE_BYTES:
            raise ValueError('DIAGNOSTIC_SOURCE_LIMIT')
        sources = source_hashes(root)
        if sources.keys() != {path.relative_to(root).as_posix() for path in paths}:
            raise ValueError('DIAGNOSTIC_SOURCE_CHANGED')
        digest = hashlib.sha256(json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        return {**result, 'state':'OBSERVED', 'file_count':len(sources), 'aggregate_sha256':digest}, sources
    except (OSError, ValueError, TypeError, RecursionError):
        return result, None


def step_results(value):
    steps = value.get('steps')
    valid = (type(steps) is list and len(steps) <= 32 and all(type(s) is dict for s in steps))
    result = []
    for name in STEPS:
        found = [s for s in steps if s.get('name') == name] if valid else []
        state, exit_code = ('NOT_RECORDED', None) if valid else ('UNKNOWN', None)
        if len(found) == 1:
            step = found[0]
            state = step.get('state') if step.get('state') in ('RUNNING', 'PASSED', 'FAILED', 'TIMED_OUT') else 'UNKNOWN'
            number = step.get('exit_code')
            exit_code = number if type(number) is int and -65536 <= number <= 65536 else None
            if state == 'PASSED' and exit_code != 0:
                state = 'UNKNOWN'
        elif len(found) > 1:
            state = 'UNKNOWN'
        result.append(dict(name=name, state=state, exit_code=exit_code))
    return result


def report_summary(root, relative, value, digest, sources, now):
    strict = False
    if sources is not None:
        from .attachment_refresh_cycle import validate_full_report
        from .domain import BridgeError
        try:
            # Validate exactly the value used below, not a second file read.
            validate_full_report(value, sources)
            strict = True
        except (ValueError, TypeError, RecursionError, BridgeError):
            pass
    try:
        after = read_json(root, relative, 1024 * 1024)
        stable = after is not None and after[1] == digest
    except (OSError, ValueError, TypeError, RecursionError):
        stable = False
    if not stable:
        return dict(report=relative, evidence_state='CHANGED_DURING_READ',
                    **freshness(None, now), started_at=None, full_regression=None,
                    source_matches_current=None, strict_same_source_full_passed=None,
                    steps=step_results({}))
    return dict(report=relative, evidence_state='STABLE', evidence_sha256=digest,
                **freshness(value.get('finished_at'), now),
                started_at=timestamp(value.get('started_at')),
                full_regression=value.get('full_regression') is True,
                source_matches_current=value.get('source_sha256') == sources if sources is not None else None,
                strict_same_source_full_passed=strict if sources is not None else None,
                steps=step_results(value))


def regression_report(root, sources, now):
    result = dict(state='UNKNOWN', report_count=0, unclassified_records=0,
                  latest_attempt=None, same_source_full=None, strict_same_source_full_passed=None,
                  snapshot_is_execution_permission=False)
    try:
        base = directory(root, ('.local', 'extension-debug-runs'))
        if base is None:
            return {**result, 'state':'MISSING'}
        children = list(base.iterdir())
        if len(children) > MAX_REPORTS:
            return {**result, 'state':'LIMIT_EXCEEDED'}
        records, unknown, total = [], 0, 0
        for child in children:
            if not re.fullmatch(UUID, child.name):
                continue
            relative = '.local/extension-debug-runs/' + child.name + '/report.json'
            try:
                pair = read_json(root, relative, 1024 * 1024)
                if pair is None:
                    unknown += 1
                    continue
                value = pair[0]
                total += 1
                if type(value.get('full_regression')) is not bool:
                    unknown += 1
                elif value['full_regression']:
                    if timestamp(value.get('started_at')) is None:
                        unknown += 1
                    else:
                        summary = report_summary(root, relative, value, pair[1], sources, now)
                        if summary['evidence_state'] != 'STABLE':
                            unknown += 1
                        records.append((value['started_at'], relative, summary))
            except (OSError, ValueError, TypeError, RecursionError):
                unknown += 1
        records.sort(key=lambda r:(r[0], r[1]), reverse=True)
        summaries = [row[2] for row in records]
        passed = next((r for r in summaries if r['strict_same_source_full_passed']), None)
        covered = True if passed else None if sources is None or unknown else False
        return {**result, 'state':'PARTIAL' if unknown else 'OBSERVED', 'report_count':total,
                'unclassified_records':unknown, 'latest_attempt':summaries[0] if summaries else None,
                'same_source_full':passed, 'strict_same_source_full_passed':covered}
    except (OSError, ValueError, TypeError, RecursionError):
        return result


def deployment_report(root, checkpoint, sources, now):
    result = dict(state='UNKNOWN', reference_source='LOCAL_CHECKPOINT', report=None,
                  version=None, control_version=None, original_reference_matches=None,
                  extension_bytes_match_current=None, live_browser_observed=False,
                  snapshot_is_execution_permission=False, **freshness(None, now, seconds=90))
    try:
        relative = checkpoint.get('latest_deployment_check', checkpoint.get('deployment_report'))
        identity = checkpoint.get('original_chrome_instance')
        if relative is None:
            return {**result, 'state':'MISSING'}
        if type(relative) is not str or not REPORT_PATH.fullmatch(relative):
            return result
        pair = read_json(root, relative, 1024 * 1024)
        if pair is None:
            return {**result, 'state':'MISSING'}
        value = pair[0]
        after, before = value.get('instance_after'), value.get('instance_before')
        valid = (value.get('ok') is True and value.get('reload_verified') is True
                 and value.get('code') == 'DEBUG_RELOAD_PASSED' and value.get('mode') == 'reload'
                 and type(after) is dict and type(before) is dict
                 and type(identity) is str and re.fullmatch(UUID, identity)
                 and before.get('instance_id') == after.get('instance_id') == identity)
        if not valid:
            return result
        origin = before.get('extension_id')
        if (type(origin) is not str or not re.fullmatch('[a-p]{32}', origin)
                or after.get('extension_id') != origin
                or any(type(item.get('boot_id')) is not str or not re.fullmatch(UUID, item['boot_id'])
                       for item in (before, after))):
            return result
        version = value.get('expected_version')
        if (type(version) is not str or not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,3}){2}', version)
                or after.get('manifest_version') != version or after.get('background_version') != version
                or type(after.get('control_version')) is not int or not 1 <= after['control_version'] <= 1000):
            return result
        recorded = value.get('source_sha256')
        current_ext = {k:v for k,v in sources.items() if k.startswith('extension/')} if sources is not None else None
        recorded_ext = {k:v for k,v in recorded.items() if k.startswith('extension/')} if type(recorded) is dict else None
        match = bool(current_ext) and recorded_ext == current_ext if current_ext is not None else None
        return {**result, 'state':'RECORDED', 'report':relative, 'version':version,
                'control_version':after['control_version'], 'original_reference_matches':True,
                'extension_bytes_match_current':match, **freshness(value.get('finished_at'), now, seconds=90)}
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return result


def component_report(root, checkpoint, sources, now):
    """Read the existing component record, never repackage it as a full report."""
    result = dict(state='UNKNOWN', report=None, source_matches_current=None,
                  reference_python=None, direct_javascript=None, page_bundles=None,
                  strict_same_source_full_passed=False, **freshness(None, now))
    try:
        relative = checkpoint.get('current_incremental_report')
        if relative is None:
            return {**result, 'state':'MISSING'}
        if type(relative) is not str or not COMPONENT_PATH.fullmatch(relative):
            return result
        pair = read_json(root, relative)
        if pair is None:
            return {**result, 'state':'MISSING'}
        value = pair[0]
        exits = value.get('step_exits')
        if (value.get('verified') is not True or value.get('current_components_verified') is not True
                or value.get('strict_current_full_report_available') is not False
                or value.get('python_reexecuted') is not False
                or type(exits) is not dict or set(exits) != {'bundles', 'javascript', 'demo'}
                or any(type(exit_code) is not int or exit_code != 0 for exit_code in exits.values())):
            return result
        counts = [value.get(k) for k in ('reference_python_tests', 'direct_javascript', 'page_bundles')]
        if any(type(n) is not int or not 1 <= n <= 1000000 for n in counts):
            return result
        ref = value.get('reference_full_report')
        if type(ref) is not str or not REPORT_PATH.fullmatch(ref):
            return result
        full = read_json(root, ref, 1024 * 1024)
        if full is None or full[1] != value.get('reference_full_report_sha256'):
            return result
        python = next(s for s in step_results(full[0]) if s['name'] == 'python')
        if python['state'] != 'PASSED' or python['exit_code'] != 0:
            return result
        return {**result, 'state':'RECORDED', 'report':relative,
                'source_matches_current':value.get('source_sha256') == sources if sources is not None else None,
                'reference_python':dict(kind='PRIOR_REPORT_STEP', tests=counts[0], report=ref,
                    source_matches_current=full[0].get('source_sha256') == sources if sources is not None else None),
                'direct_javascript':dict(kind='COMPONENT_RECORD', tests=counts[1], exit_code=0),
                'page_bundles':counts[2], 'demo_exit_code':0, **freshness(value.get('at'), now)}
    except (OSError, ValueError, TypeError, RecursionError):
        return result
