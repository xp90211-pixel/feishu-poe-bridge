"""Explicit schema7 local card review CLI; never starts SDK/Native/browser work."""
import argparse
import json
from pathlib import Path
import sqlite3

from .attachment_store import AttachmentStore7
from .card_review import CardReview7
from .card_review_records import OWNER_FIELDS
from .card_settings_preview import require
from .domain import BridgeError, Scope
from .lock import ProcessLock


def read_evidence(path):
    # Bounded read; no executable instructions or linked resources are followed.
    with Path(path).open('rb') as stream:
        raw = stream.read(8193)
    require(len(raw) <= 8192, 'CARD_REVIEW_EVIDENCE_INVALID')
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'CARD_REVIEW_EVIDENCE_INVALID')
            result[key] = value
        return result
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_pairs)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Inspect or close one unconfirmed card; no resend or settings changes.')
    parser.add_argument('mode', choices=('list', 'inspect', 'close-without-retry'))
    parser.add_argument('--root', type=Path, required=True)
    for name in OWNER_FIELDS:
        parser.add_argument('--' + name.replace('_', '-'), required=True)
    parser.add_argument('--send-id')
    parser.add_argument('--evidence', type=Path)
    args = parser.parse_args(argv)
    if (args.mode == 'list' and (args.send_id or args.evidence)
            or args.mode != 'list' and not args.send_id
            or args.mode == 'inspect' and args.evidence
            or args.mode == 'close-without-retry' and args.evidence is None):
        parser.error('list accepts neither ID nor evidence; inspect needs an ID; closure needs both.')
    try:
        operator = Scope(*(getattr(args, k) for k in OWNER_FIELDS))
        root = args.root.absolute()
        require((root / '.local/state.sqlite3').is_file(), 'STATE_FILE_MISSING')
        if args.mode == 'close-without-retry':
            proof = read_evidence(args.evidence)
            with ProcessLock(root / '.local/gateway.lock') as gate, \
                 ProcessLock(root / '.local/browser-executor.lock') as executor:
                reviewer = CardReview7(AttachmentStore7(root / '.local/state.sqlite3'), operator)
                result = reviewer.close(args.send_id, evidence=proof, gateway_lock=gate, executor_lock=executor)
        else:
            reviewer = CardReview7(AttachmentStore7(root / '.local/state.sqlite3'), operator)
            result = reviewer.list() if args.mode == 'list' else reviewer.inspect(args.send_id)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except BridgeError as exc:
        code = exc.code
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, sqlite3.Error):
        code = 'CARD_REVIEW_INVALID'
    print(json.dumps({'ok': False, 'code': code, 'automatic_retry': False}, ensure_ascii=False))
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
