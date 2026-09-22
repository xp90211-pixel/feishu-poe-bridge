"""Opt-in same-enterprise daily service configuration, without question grants."""
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from .config import valid_identifier
from .daily_store import require


@dataclass(frozen=True)
class DailyConfig:
    app_id: str
    tenant_key: str
    extension_id: str
    app_secret: str = field(default='',repr=False)

    def __post_init__(self):
        require(valid_identifier(self.app_id) and valid_identifier(self.tenant_key)
                and isinstance(self.extension_id,str) and re.fullmatch(r'[a-p]{32}',self.extension_id),
                'DAILY_CONFIG_INVALID')


def load_daily_config(root, *, secret=''):
    path=Path(root)/'.local/daily-service.json'
    require(path.is_file(),'DAILY_SERVICE_NOT_CONFIGURED')
    with path.open('rb') as stream:
        raw=stream.read(8193)
    require(len(raw)<=8192,'DAILY_CONFIG_INVALID')
    try:
        data=json.loads(raw.decode('utf-8-sig'))
        require(type(data) is dict and set(data)=={'app_id','tenant_key','extension_id','enabled'}
                and data['enabled'] is True,'DAILY_SERVICE_NOT_ENABLED')
        return DailyConfig(data['app_id'],data['tenant_key'],data['extension_id'],secret)
    except (ValueError,TypeError,UnicodeError,KeyError):
        require(False,'DAILY_CONFIG_INVALID')
