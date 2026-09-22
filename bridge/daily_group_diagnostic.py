"""Strict metadata-only receipt for the fixed extension group diagnostic."""
from .domain import BridgeError

PHASES = {'OBSERVED','BEFORE','EXPANDED','READY','BEFORE_SUBMIT','WAIT_ANSWER','ANSWER','CLEANUP','CLEANED','FAILED'}
IDS = {'tab_id','window_id','work_tab_id','focused_window_id','focused_tab_id'}
FLAGS = {'collapsed','active','frozen','discarded'}
TRACE_FLAGS = {'frozen_seen','active_seen','work_tab_changed','focus_changed','observation_failed'}


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def valid_row(row, now):
    return (isinstance(row, dict) and set(row) == IDS | FLAGS | {'at','phase','group_id'}
            and integer(row['at'], 0, now) and isinstance(row['phase'], str) and row['phase'] in PHASES
            and all(row[k] is None or integer(row[k], 1, 2147483647) for k in IDS)
            and (row['group_id'] is None or integer(row['group_id'], 0, 2147483647))
            and all(row[k] is None or type(row[k]) is bool for k in FLAGS))


def valid_trace(trace, now):
    return (isinstance(trace, dict)
            and set(trace) == TRACE_FLAGS | {'started_at','finished_at','sample_count','rows'}
            and integer(trace['started_at'], 0, now)
            and (trace['finished_at'] is None or integer(trace['finished_at'], trace['started_at'], now))
            and integer(trace['sample_count'], 0, 100000)
            and all(type(trace[k]) is bool for k in TRACE_FLAGS)
            and isinstance(trace['rows'], list) and len(trace['rows']) <= min(96, trace['sample_count'])
            and all(valid_row(row, now) and row['at'] >= trace['started_at']
                    and (i == 0 or row['at'] >= trace['rows'][i-1]['at']) for i,row in enumerate(trace['rows'])))


def validate_group_diagnostic(value, now):
    good = (isinstance(value, dict)
            and set(value) == {'ok','code','observed_at_ms','current','creation_pending','trace'}
            and value['ok'] is True and value['code'] == 'DAILY_GROUP_OBSERVED'
            and integer(value['observed_at_ms'], 0, now)
            and type(value['creation_pending']) is bool
            and valid_row(value['current'], value['observed_at_ms'])
            and (value['trace'] is None or valid_trace(value['trace'], value['observed_at_ms'])))
    if not good:
        raise BridgeError('DEV_RECEIPT_MISMATCH')
