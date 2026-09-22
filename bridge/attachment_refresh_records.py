"""Append-only records for one idle refresh of one completed TXT/PDF origin.

These records never replace attachment completion journals or task snapshots.
OBSERVED is deliberately insufficient for admitting a new follow-up.
"""
import json
import math
import re

from .attachment_repository import require
from .attachment_transfer import canonical, sha256
from .domain import BridgeError

FORMAT = 'attachment_idle_refresh_v1'
FOLLOWUP_FORMAT = 'attachment_text_followup_v2'
FOLLOWUP_CAPABILITY = 'poe_attachment_followup_v2'
PREFIX = 'attachment_idle_refresh_'
KINDS = {'INTENT': PREFIX + 'intent_v1', 'OBSERVED': PREFIX + 'observed_v1',
         'ACTIVE': PREFIX + 'active_v1', 'CLOSED': PREFIX + 'closed_v1'}
CODE = 'ATTACHMENT_REFRESH_RECORD_CHANGED'
HEX32 = re.compile('[0-9a-f]{32}\\Z')
HEX64 = re.compile('[0-9a-f]{64}\\Z')
UUID = re.compile('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\\Z')
DOCUMENT = re.compile('[a-zA-Z0-9-]{1,80}\\Z')
CHAT = re.compile('https://poe\\.com/chat/[a-zA-Z0-9]{8,64}\\Z')


def matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def exact(value, keys):
    return type(value) is dict and set(value) == set(keys)


def integer(value, low=1, high=2147483647):
    return type(value) is int and low <= value <= high


def digest(value):
    return sha256(canonical(value))


def _decode(row):
    require(type(row['decision']) is str and len(row['decision'].encode('utf-8')) <= 65536, CODE)
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, CODE)
            value[key] = item
        return value
    value = json.loads(row['decision'], object_pairs_hook=unique)
    canonical(value)
    require(type(value) is dict and value.get('format') == FORMAT and
            matches(HEX32, value.get('refresh_id')) and value.get('origin_task_id') == row['object_id'], CODE)
    stamp = {'INTENT': 'created_ms', 'OBSERVED': 'observed_ms', 'ACTIVE': 'activated_ms', 'CLOSED': 'closed_ms'}[row['previous_state']]
    require(integer(value.get(stamp), high=9007199254740991)
            and row['created'] == value[stamp] / 1000, CODE)
    return value


def _intent(value):
    require(exact(value, ('format', 'refresh_id', 'origin_task_id', 'created_ms', 'expires_ms',
                         'instance_id', 'boot_id', 'extension_id', 'source_version', 'review', 'review_sha256')), CODE)
    require(value['refresh_id'] != value['origin_task_id'] and
            all(matches(UUID, value[k]) for k in ('instance_id', 'boot_id')) and
            type(value['extension_id']) is str and re.fullmatch('[a-p]{32}', value['extension_id']) and
            type(value['source_version']) is str and re.fullmatch(r'\d{1,3}(?:\.\d{1,3}){2}', value['source_version']) and
            integer(value['expires_ms'], high=9007199254740991) and
            0 < value['expires_ms'] - value['created_ms'] <= 90000, CODE)
    review = value['review']
    require(exact(review, ('origin_task_id', 'origin_sha256', 'scope', 'session_id', 'grant_id', 'policy_hash',
        'case_id', 'case_sha256', 'opt_in_sha256', 'target', 'history_hash', 'completed_turns', 'manifest_sha256',
        'file_count', 'origin_ui_sha256', 'parameter_version', 'parameters_sha256', 'expires_at',
        'used_messages', 'max_messages', 'remaining_messages', 'config_sha256')), CODE)
    require(review['origin_task_id'] == value['origin_task_id'] and
            all(matches(HEX32, review[k]) for k in ('origin_task_id', 'session_id', 'grant_id', 'case_id')) and
            all(matches(HEX64, review[k]) for k in ('origin_sha256', 'scope', 'policy_hash', 'case_sha256',
                'opt_in_sha256', 'history_hash', 'manifest_sha256', 'origin_ui_sha256', 'parameters_sha256')) and
            integer(review['completed_turns'], high=9) and type(review['file_count']) is int and review['file_count'] == 1 and
            integer(review['parameter_version']) and integer(review['max_messages'], high=50) and
            integer(review['used_messages'], high=review['max_messages'] - 1) and
            type(review['remaining_messages']) is int and
            review['remaining_messages'] == review['max_messages'] - review['used_messages'] and
            type(review['expires_at']) in (int, float) and math.isfinite(review['expires_at']) and
            value['expires_ms'] <= int(review['expires_at'] * 1000), CODE)
    target = review['target']
    require(exact(target, ('tab_id', 'original_document_id', 'chat_url')) and integer(target['tab_id']) and
            matches(DOCUMENT, target['original_document_id']) and matches(CHAT, target['chat_url']), CODE)
    require(exact(review['config_sha256'], ('access.json', 'poe-text-policy.json', 'attachment-acceptance.json', 'attachment-followup.json'))
            and all(matches(HEX64, v) for v in review['config_sha256'].values()) and
            value['review_sha256'] == digest(review), CODE)


def _observed(value, intent):
    require(exact(value, ('format', 'refresh_id', 'origin_task_id', 'intent_sha256', 'command_id', 'observed_ms',
                         'document_id', 'frame_id', 'tab_id', 'target_url', 'history_hash', 'empty_draft', 'attachment_evidence')), CODE)
    target = intent['review']['target']
    require(value['refresh_id'] == intent['refresh_id'] and value['intent_sha256'] == digest(intent) and
            matches(UUID, value['command_id']) and matches(DOCUMENT, value['document_id']) and
            value['document_id'] != target['original_document_id'] and value['frame_id'] == 0 and
            type(value['frame_id']) is int and value['tab_id'] == target['tab_id'] and type(value['tab_id']) is int and
            value['target_url'] == target['chat_url'] and value['history_hash'] == intent['review']['history_hash'] and
            value['empty_draft'] is True and intent['created_ms'] <= value['observed_ms'] < intent['expires_ms'], CODE)
    proof = value['attachment_evidence']
    require(exact(proof, ('format', 'origin_task_id', 'origin_sha256', 'manifest_sha256', 'history_hash', 'ui')) and
            proof['format'] == 'poe_attachment_followup_v1' and proof['origin_task_id'] == intent['origin_task_id'] and
            all(proof[k] == intent['review'][k] for k in ('origin_sha256', 'manifest_sha256', 'history_hash')) and
            digest(proof['ui']) == intent['review']['origin_ui_sha256'], CODE)


def read(c, origin_task_id):
    """Validate the entire one-cycle chain; an orphan or duplicate is not idle."""
    require(matches(HEX32, origin_task_id), CODE)
    try:
        rows = c.execute('SELECT * FROM review_audit WHERE object_id=? AND object_type LIKE ? ORDER BY id LIMIT 6',
                         (origin_task_id, PREFIX + '%')).fetchall()
        require(len(rows) <= 4, CODE)
        stages = {}
        for row in rows:
            kind = row['previous_state']
            require(kind in KINDS and row['object_type'] == KINDS[kind] and kind not in stages, CODE)
            stages[kind] = _decode(row)
        if not stages:
            return None
        require(tuple(stages) in (('INTENT',), ('INTENT', 'OBSERVED'), ('INTENT', 'CLOSED'),
                                  ('INTENT', 'OBSERVED', 'ACTIVE'), ('INTENT', 'OBSERVED', 'CLOSED')), CODE)
        require('INTENT' in stages and not ('ACTIVE' in stages and 'CLOSED' in stages), CODE)
        intent = stages['INTENT']
        _intent(intent)
        if 'OBSERVED' in stages:
            _observed(stages['OBSERVED'], intent)
        if 'ACTIVE' in stages:
            require('OBSERVED' in stages, CODE)
            active, observed = stages['ACTIVE'], stages['OBSERVED']
            require(exact(active, ('format', 'refresh_id', 'origin_task_id', 'intent_sha256',
                                  'observation_sha256', 'activated_ms', 'command_receipt')) and
                    active['refresh_id'] == intent['refresh_id'] and active['intent_sha256'] == digest(intent) and
                    active['observation_sha256'] == digest(observed) and
                    observed['observed_ms'] <= active['activated_ms'] < intent['expires_ms'], CODE)
            command = active['command_receipt']
            require(exact(command, ('id', 'client_id', 'boot_id', 'action', 'params', 'deadline', 'state', 'result')) and
                    command['id'] == observed['command_id'] and command['client_id'] == intent['instance_id'] and
                    command['boot_id'] == intent['boot_id'] and command['action'] == 'inspect-attachment-refresh' and
                    command['params'] == command_params(intent) and command['state'] == 'DONE' and
                    command['result'] == {'ok': True, 'code': 'ATTACHMENT_REFRESH_PAGE_RECORDED'} and
                    type(command['deadline']) in (int, float) and math.isfinite(command['deadline']) and
                    active['activated_ms'] / 1000 < command['deadline'], CODE)
        if 'CLOSED' in stages:
            closed = stages['CLOSED']
            require(exact(closed, ('format', 'refresh_id', 'origin_task_id', 'intent_sha256', 'observation_sha256',
                                  'closed_ms', 'decision', 'reason')) and
                    closed['refresh_id'] == intent['refresh_id'] and closed['intent_sha256'] == digest(intent) and
                    closed['observation_sha256'] == (digest(stages['OBSERVED']) if 'OBSERVED' in stages else None) and
                    closed['decision'] == 'close-without-retry' and type(closed['reason']) is str and
                    1 <= len(closed['reason']) <= 256 and not any(ord(ch) < 32 for ch in closed['reason']) and
                    closed['closed_ms'] >= (stages['OBSERVED']['observed_ms'] if 'OBSERVED' in stages else intent['created_ms']), CODE)
        return stages
    except BridgeError:
        raise
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, RecursionError):
        raise BridgeError(CODE) from None


def command_params(intent):
    target = intent['review']['target']
    return {'refresh_id': intent['refresh_id'], 'origin_task_id': intent['origin_task_id'],
            'review_sha256': intent['review_sha256'], 'tab_id': target['tab_id'], 'url': target['chat_url']}


def validate_params(params):
    require(exact(params, ('refresh_id', 'origin_task_id', 'review_sha256', 'tab_id', 'url')) and
            matches(HEX32, params['refresh_id']) and matches(HEX32, params['origin_task_id']) and
            params['refresh_id'] != params['origin_task_id'] and matches(HEX64, params['review_sha256']) and
            integer(params['tab_id']) and matches(CHAT, params['url']), 'ATTACHMENT_REFRESH_REQUEST_INVALID')


def append(c, stage, value):
    require(c.in_transaction and stage in KINDS and value.get('format') == FORMAT, CODE)
    stamp = {'INTENT': 'created_ms', 'OBSERVED': 'observed_ms', 'ACTIVE': 'activated_ms', 'CLOSED': 'closed_ms'}[stage]
    require(c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
                      (KINDS[stage], value['origin_task_id'])).fetchone() is None, 'ATTACHMENT_REFRESH_ALREADY_RECORDED')
    raw = canonical(value)
    require(len(raw) <= 65536, CODE)
    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
              (KINDS[stage], value['origin_task_id'], stage, raw.decode(), value[stamp] / 1000))
    read(c, value['origin_task_id'])


def binding(c, origin, history, *, pending_id=None):
    records = read(c, origin['origin_task_id'])
    if records is None:
        return None
    intent = records['INTENT']
    view = intent['review']
    require(all(view[k] == origin[k] for k in ('origin_task_id', 'origin_sha256', 'scope', 'session_id', 'grant_id', 'policy_hash'))
            and view['target'] == {'tab_id': origin['tab_id'], 'original_document_id': origin['document_id'], 'chat_url': origin['chat_url']}, CODE)
    from .poe_text import history_hash
    require(len(history) >= view['completed_turns'] and
            history_hash(history[:view['completed_turns']]) == view['history_hash'], CODE)
    require('CLOSED' not in records, 'ATTACHMENT_REFRESH_CLOSED_UNCONFIRMED')
    if 'ACTIVE' not in records:
        require(pending_id == intent['refresh_id'], 'ATTACHMENT_REFRESH_CONFIRMATION_REQUIRED')
        return None
    require(pending_id is None, 'ATTACHMENT_REFRESH_ALREADY_ACTIVE')
    return {'id': intent['refresh_id'], 'sha256': digest(records), 'document_id': records['OBSERVED']['document_id'],
            'base_turns': view['completed_turns'], 'review': view}
