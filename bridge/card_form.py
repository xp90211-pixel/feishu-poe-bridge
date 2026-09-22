"""Bounded Nano form payloads; pure local validation and card construction.

Only values with owner-only live parameter evidence are offered. The official
legacy form/input/button wire format is used, not a Card 2.0 layout. Rendering
or SDK construction does not establish live form callback/rendering support.
"""
import re

from .domain import BridgeError
from . import poe_parameters as parameters

NAME = 'nano_parameters_form_v1'
SUBMIT = 'save_nano_parameters'
COMMAND = '/settings-form'
FIELDS = {'web_search': ('false',), 'verbosity': ('low', 'high'), 'reasoning_effort': ('low',)}
LABELS = {'web_search': '联网搜索', 'verbosity': '回答详略', 'reasoning_effort': '推理强度'}


def require(condition, code):
    if not condition:
        raise BridgeError(code)


def specification():
    # Persist the actual permitted values with the action. Future changes must
    # not silently expand a previously issued form's capabilities.
    return {'v': 1, 'fields': {name: list(options) for name, options in FIELDS.items()}}


def normalize(action):
    values = action.get('form_value')
    require(action.get('name') == SUBMIT and type(values) is dict
            and set(values) == set(FIELDS), 'CARD_FORM_VALUES_INVALID')
    require(all(type(values[k]) is str and values[k] in options for k, options in FIELDS.items()),
            'CARD_FORM_VALUES_INVALID')
    return tuple((name, values[name]) for name in sorted(FIELDS))


def wanted(frozen, values):
    require(type(frozen) is dict and frozen == specification()
            and type(frozen.get('v')) is int, 'CARD_STATE_INVALID')
    require(type(values) is tuple and len(values) == len(FIELDS), 'CARD_FORM_VALUES_INVALID')
    normalized = normalize({'name': SUBMIT, 'form_value': dict(values)})
    require(values == normalized, 'CARD_FORM_VALUES_INVALID')
    result = dict(normalized)
    result['web_search'] = False
    require(parameters.values_valid(result), 'CARD_FORM_VALUES_INVALID')
    return result


def render(frozen, version, action, seconds):
    require(type(frozen) is dict and frozen == specification() and type(frozen.get('v')) is int
            and parameters.version_valid(version) and type(seconds) is int and 1 <= seconds <= 300,
            'CARD_SEND_CONTENT_INVALID')
    require(type(action) is dict and set(action) == {'v', 'action_id', 'nonce'}
            and type(action['v']) is int and action['v'] == 2
            and type(action['action_id']) is str and re.fullmatch('[0-9a-f]{32}', action['action_id'])
            and type(action['nonce']) is str and re.fullmatch('[0-9a-f]{64}', action['nonce']),
            'CARD_SEND_CONTENT_INVALID')
    plain = lambda text: {'tag': 'plain_text', 'content': text}
    inputs = [{'tag': 'input', 'name': name, 'max_length': max(map(len, options)),
               'label': plain(LABELS[name] + '（' + ' / '.join(options) + '）'),
               'label_position': 'top', 'placeholder': plain('填写 ' + ' 或 '.join(options))}
              for name, options in FIELDS.items()]
    return {'config': {'wide_screen_mode': True, 'update_multi': True},
            'header': {'title': plain('网页参数设置 · 本地预览')},
            'elements': [
                {'tag': 'div', 'text': plain(f'基于配置 V{version}。请填写全部三项，一次保存，用于之后的新问题。')},
                {'tag': 'form', 'name': NAME, 'elements': inputs + [
                    {'tag': 'button', 'name': SUBMIT, 'action_type': 'form_submit', 'type': 'primary',
                     'text': plain('保存全部设置'), 'value': dict(action)}]},
                {'tag': 'div', 'text': plain('保存后本卡片显示保存回执；Poe 会在下一条问题发送前应用并回读。\n'
                                            f'当前仅支持上面列出的值。有效期 {seconds} 秒。')}]}
