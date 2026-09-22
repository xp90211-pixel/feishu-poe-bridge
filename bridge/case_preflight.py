"""Read-only synthetic-case spec checks, before creating any authorization."""
import argparse
import json
from pathlib import Path

from .attachment_acceptance import validate_case_spec
from .attachment_repository import require
from .domain import BridgeError

ROOT = Path(__file__).resolve().parents[1]
MAX_SPEC_BYTES = 8192


def inspect_case_spec(root, path):
    base = {'ok': False, 'read_only': True, 'authorization_created': False,
            'gateway_started': False, 'file_bytes_verified': False, 'poe_send_enabled': False}
    try:
        root = Path(root).resolve()
        path = Path(path)
        path = (path if path.is_absolute() else root / path).resolve()
        require(path.is_relative_to(root), 'ATTACHMENT_CASE_SPEC_OUTSIDE_PROJECT')
        with path.open('rb') as stream:
            raw = stream.read(MAX_SPEC_BYTES + 1)
        require(len(raw) <= MAX_SPEC_BYTES, 'ATTACHMENT_CASE_SPEC_TOO_LARGE')
        def unique(pairs):
            result = {}
            for key, value in pairs:
                require(key not in result, 'ATTACHMENT_CASE_SPEC_DUPLICATE_FIELD')
                result[key] = value
            return result
        spec = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
        return validate_case_spec(spec)
    except BridgeError as exc:
        return {**base, 'code': exc.code}
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        return {**base, 'code': 'ATTACHMENT_CASE_SPEC_INVALID'}


def main():
    parser = argparse.ArgumentParser(description='Check a synthetic attachment spec without creating authorization or starting services.')
    parser.add_argument('--spec', required=True, help='UTF-8 JSON path within the project; no grant, case ID or credentials needed.')
    args = parser.parse_args()
    result = inspect_case_spec(ROOT, args.spec)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['ok'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
