"""Nano controls observed in the real Additional input panel on 2026-09-07.

These are web controls, not mock configuration or prompt preferences. This
module only saves desired values; the browser must apply and read them back.
"""
import json

from .domain import BridgeError

CAPABILITY = 'poe_parameters_v1'
DEFAULTS = {'web_search': True, 'verbosity': 'medium', 'reasoning_effort': 'none'}
OPTIONS = {'verbosity': ('low', 'medium', 'high'),
           'reasoning_effort': ('none', 'low', 'medium', 'high', 'xhigh')}


def values_valid(values):
    return (isinstance(values, dict) and set(values) == set(DEFAULTS)
            and type(values['web_search']) is bool
            and all(isinstance(values[k], str) and values[k] in options for k, options in OPTIONS.items()))


def version_valid(value):
    return type(value) is int and 1 <= value <= 2147483647


def load_saved(c, scope):
    row = c.execute('SELECT version,settings FROM poe_text_settings WHERE scope=?', (scope,)).fetchone()
    try:
        if row is None or not version_valid(row['version']) or len(row['settings']) > 2048:
            raise ValueError()
        settings = json.loads(row['settings'])
        if not values_valid(settings):
            raise ValueError()
        return row['version'], settings
    except (ValueError, TypeError, KeyError):
        raise BridgeError('POE_PARAMETERS_SAVED_INVALID') from None


def initialize(c, scope):
    c.execute('INSERT OR IGNORE INTO poe_text_settings(scope,version,settings) VALUES(?,1,?)',
              (scope, json.dumps(DEFAULTS)))
    load_saved(c, scope)


def report(c, scope):
    version, saved = load_saved(c, scope)
    last = c.execute('SELECT r.*,t.state FROM poe_text_parameter_checks r JOIN tasks t ON t.id=r.task_id '
                     'WHERE t.scope=? AND r.before_submit_at IS NOT NULL ORDER BY r.before_submit_at DESC LIMIT 1',
                     (scope,)).fetchone()
    observed = None
    if last:
        try:
            values = json.loads(last['observed'])
        except (ValueError, TypeError):
            raise BridgeError('POE_PARAMETERS_READBACK_INVALID') from None
        if not values_valid(values) or not version_valid(last['config_version']):
            raise BridgeError('POE_PARAMETERS_READBACK_INVALID')
        observed = {'values': values, 'version': last['config_version'],
                    'checked_at': last['before_submit_at'], 'task_state': last['state']}
    return {'saved': saved, 'version': version, 'apply_to': 'next_question',
            'last_readback_before_send': observed,
            'saved_matches_last_readback': bool(observed and observed['version'] == version and observed['values'] == saved)}


def configure(c, scope, command):
    parts = command.split(' ', 2)
    if len(parts) != 3 or not parts[1] or not parts[2].strip():
        raise BridgeError('SET_REQUIRES_JSON_VALUE')
    name = parts[1]
    if name not in DEFAULTS:
        raise BridgeError('POE_PARAMETER_UNAVAILABLE')
    try:
        value = json.loads(parts[2], parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, TypeError):
        raise BridgeError('INVALID_JSON_VALUE') from None
    version, saved = load_saved(c, scope)
    wanted = {**saved, name: value}
    if not values_valid(wanted):
        raise BridgeError('POE_PARAMETER_VALUE_INVALID')
    if wanted != saved:
        if version == 2147483647:
            raise BridgeError('POE_PARAMETER_VERSION_LIMIT')
        version += 1
        c.execute('UPDATE poe_text_settings SET version=?,settings=? WHERE scope=?',
                  (version, json.dumps(wanted), scope))
    return {'ok': True, 'text': f'网页参数已保存（V{version}）：{name}={json.dumps(value, ensure_ascii=False)}。'
            '将在下一条问题发送前设置并回读；已排队问题保留原参数。/settings 可查看上次发送前回读值。'}


HELP = ('Nano 网页参数：\n/set web_search false 或 true（联网搜索）\n'
        '/set verbosity "low"、"medium"、"high"（回答详略）\n'
        '/set reasoning_effort "none"、"low"、"medium"、"high"、"xhigh"（思考强度）\n'
        '保存后用于下一条问题；/settings 查看已保存及上次发送前回读。'
        '参数可能影响 Poe 点数；原授权限制次数，不限制点数。')
