"""One-use control commands. No business writes, grants, or database creation."""
from contextlib import closing
from pathlib import Path
import sqlite3
import time

from .attachment_store import AttachmentStore7
from .poe_video_records import canonical, require
from .poe_video_service import _now
from .poe_video_start import ACTION, inspect_video_start, validate_video_target
from .poe_video_wire import decode, encode


def enqueue_video_command(root, instance, params, *, ttl=90, clock=time.time):
    """Insert the already frozen command id once; ambiguous commits are not retried.

    The control write lock covers the read-only inspection and the insert. A
    changing business lease, source, or gateway is checked again at dispatch
    and Native entry; this transaction never claims the task itself.
    """
    params = decode(encode(params)); target = validate_video_target(params)
    require(type(instance) is str and instance == target.browser_instance,
            'POE_VIDEO_START_INSTANCE_CHANGED')
    require(type(ttl) is int and 1 <= ttl <= 120, 'POE_VIDEO_START_TTL_INVALID')
    root = Path(root).absolute()
    path = root / '.local/extension-dev/control.sqlite3'
    identity = AttachmentStore7._path_signature(path)
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=3)) as c:
        c.execute('BEGIN IMMEDIATE')
        try:
            checked = inspect_video_start(root, params, phase='enqueue', clock=clock)
            now = _now(clock)
            deadline = min(now+ttl, checked['command_deadline'], checked['grant_expires'])
            require(now < deadline, 'POE_VIDEO_START_EXPIRED')
            require(AttachmentStore7._path_signature(path) == identity, 'POE_VIDEO_START_CONTROL_CHANGED')
            c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,NULL)',
                      (target.command_id, instance, checked['boot_id'], ACTION,
                       canonical(params), deadline, 'QUEUED'))
            # The command id is consumed before the caller sees any receipt.
            # Do not delete it or substitute a new id if commit/return is lost.
            c.commit()
        except BaseException:
            c.rollback()
            raise
    return target.command_id


def inspect_queued_video(root, command, *, instance, boot_id, extension_id, report, clock):
    """Validate both the persisted target and the just-received control report."""
    from .poe_video_start import _video_report
    params = decode(command['params'].encode('utf-8'))
    target = validate_video_target(params)
    require(command['id'] == target.command_id and instance == target.browser_instance
            and extension_id == target.extension_id and boot_id == command['boot_id'],
            'POE_VIDEO_START_CLIENT_CHANGED')
    _video_report(report)
    require(report['business_busy'] is False and report['owner_state'] == 'stopped',
            'POE_VIDEO_START_CLIENT_BUSY')
    checked = inspect_video_start(root, params, phase='queued', clock=clock)
    require(checked['boot_id'] == boot_id and report['poe_permission'] is True
            and report['manifest_version'] == report['background_version'] == checked['source_version'],
            'POE_VIDEO_START_EXTENSION_CHANGED')
    return checked
