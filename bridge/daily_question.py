"""Canonical question text; never applied to attachment bytes."""
import re

from .domain import BridgeError


def normalize_question(value):
    if not isinstance(value,str):
        raise BridgeError('QUESTION_REQUIRED')
    value=value.replace('\r\n','\n').replace('\r','\n')
    # Same control contract as the page adapter: tabs and LF are supported.
    if re.search(r'[\x00-\x08\x0b-\x1f]',value):
        raise BridgeError('QUESTION_CONTROL_UNSUPPORTED')
    if len(value)>20_000:
        raise BridgeError('QUESTION_TOO_LONG')
    return value
