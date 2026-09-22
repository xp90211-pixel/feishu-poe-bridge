"""Fixed first-sample prerequisites. No declaration can supply page readiness."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from .attachment_store import AttachmentStore7
from .extension_debug import check_commands, source_hashes
from .poe_video_records import digest, require
from .poe_video_request import ENTRY_URL
from .poe_video_wire import UUID, matches


def _read(path, maximum):
    identity = AttachmentStore7._path_signature(path)
    with path.open('rb') as source: raw = source.read(maximum+1)
    require(len(raw) <= maximum and AttachmentStore7._path_signature(path) == identity,
            'POE_VIDEO_SAMPLE_EVIDENCE_CHANGED')
    return raw, identity


def regression(root, run_id, source_sha256, version):
    """Use the existing full check's exact source, commands and local logs."""
    require(matches(run_id, UUID), 'POE_VIDEO_SAMPLE_REGRESSION_REQUIRED')
    directory = root/'.local/extension-debug-runs'/run_id
    raw, identity = _read(directory/'report.json', 1048576)
    def unique(pairs):
        require(len(pairs) == len({key for key, _ in pairs}), 'POE_VIDEO_SAMPLE_EVIDENCE_CHANGED')
        return dict(pairs)
    report = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
    json.dumps(report, allow_nan=False)
    require(type(report) is dict and report.get('ok') is True and report.get('checks_passed') is True
            and report.get('full_regression') is True and report.get('mode') == 'check'
            and report.get('code') == 'DEBUG_CHECKS_PASSED' and report.get('native_commands') == []
            and report.get('automatic_retry') is False and report.get('expected_version') == version,
            'POE_VIDEO_SAMPLE_REGRESSION_REQUIRED')
    sources = source_hashes(root)
    require(report.get('source_sha256') == sources and digest(sources) == source_sha256,
            'POE_VIDEO_SAMPLE_REGRESSION_SOURCE_CHANGED')
    commands = check_commands(root, full=True); steps = report.get('steps')
    require(type(steps) is list and len(steps) == len(commands), 'POE_VIDEO_SAMPLE_REGRESSION_REQUIRED')
    logs = []
    for step, (name, argv) in zip(steps, commands):
        require(type(step) is dict and step.get('name') == name and step.get('state') == 'PASSED'
                and type(step.get('exit_code')) is int and step['exit_code'] == 0
                and step.get('argv') == argv, 'POE_VIDEO_SAMPLE_REGRESSION_REQUIRED')
        path = directory/(name+'.log')
        require(type(step.get('log')) is str and Path(step['log']).resolve(strict=True) == path.resolve(strict=True),
                'POE_VIDEO_SAMPLE_REGRESSION_LOG_CHANGED')
        content, log_identity = _read(path, 8*1048576)
        text = content.decode('utf-8')
        require(not any(value in text for value in ('ResourceWarning:', 'RuntimeWarning:',
                    'Task was destroyed but it is pending!', 'Exception ignored in:')),
                'POE_VIDEO_SAMPLE_REGRESSION_WARNINGS')
        if name == 'python':
            require(re.search(r'^Ran [1-9][0-9]* tests in [0-9.]+s\s*\n\s*OK\s*\Z', text, re.M) is not None,
                    'POE_VIDEO_SAMPLE_REGRESSION_LOG_CHANGED')
        if name == 'javascript':
            counts = {key:re.findall(r'^# '+key+r' ([0-9]+)\s*$', text, re.M)
                      for key in ('tests','pass','fail','cancelled','skipped','todo')}
            require(all(len(value)==1 for value in counts.values())
                    and int(counts['tests'][0]) > 0 and counts['tests'] == counts['pass']
                    and all(counts[key] == ['0'] for key in ('fail','cancelled','skipped','todo')),
                    'POE_VIDEO_SAMPLE_REGRESSION_LOG_CHANGED')
        logs.append((name, sha256(content).hexdigest(), log_identity))
    require(_read(directory/'report.json',1048576) == (raw,identity) and source_hashes(root) == sources,
            'POE_VIDEO_SAMPLE_EVIDENCE_CHANGED')
    return (run_id, sha256(raw).hexdigest(), identity, tuple(logs))


@dataclass(frozen=True, slots=True)
class FirstSamplePage:
    case_sha256: str
    source_sha256: str
    browser_instance: str
    boot_id: str
    extension_id: str
    tab_id: int
    document_id: str
    entry_url: str
    observed_at_ms: int


def original_page(root, case, *, now):
    """No verified original Omni empty-page/start profile exists yet."""
    require(False, 'POE_VIDEO_FIRST_SAMPLE_PAGE_UNVERIFIED')


def check_page(page, case, *, now):
    require(type(page) is FirstSamplePage
            and page.case_sha256 == case['intake']['case_sha256']
            and page.source_sha256 == case['source_sha256']
            and page.browser_instance == case['browser_instance']
            and page.tab_id == case['tab_id'] and type(page.tab_id) is int
            and page.document_id == case['document_id'] and page.entry_url == ENTRY_URL
            and matches(page.boot_id, UUID) and matches(page.extension_id, '[a-p]{32}')
            and type(page.observed_at_ms) is int and 0 <= int(now*1000)-page.observed_at_ms <= 15000,
            'POE_VIDEO_FIRST_SAMPLE_PAGE_CHANGED')
    return page
