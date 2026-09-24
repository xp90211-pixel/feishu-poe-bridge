"""Maintainable daily model mappings, separate from the historical mock catalog."""
import json
from pathlib import Path
import re

from .domain import BridgeError


# Versioned, observed Poe controls (2026-09-20). Old candidate snapshots remain
# parameterless; upgrading the catalog never upgrades a frozen topic in place.
PARAMETER_PROFILES = {
    'nano': ('GPT-5.4-Nano', {
        'web_search': [False, True], 'verbosity': ['low', 'medium', 'high'],
        'reasoning_effort': ['none', 'low', 'medium', 'high', 'xhigh']}),
    'claude-fable-v1': ('Claude-Fable-5.1', {
        'web_search': [False, True], 'reasoning_effort': ['low', 'medium', 'high', 'xhigh', 'max'],
        'show_reasoning': [False, True]}),
    'gemini-flash-v1': ('Gemini-3.8-Flash', {
        'web_search': [False, True], 'thinking_level': ['low', 'medium', 'high']}),
    'grok-v1': ('Grok-4.6', {
        'web_search': [False, True], 'reasoning_effort': ['low', 'medium', 'high', 'xhigh']}),
    'muse-v1': ('muse-spark-1-1', {
        'web_search': [False, True], 'reasoning_effort': ['low', 'medium', 'high']}),
    # Exact native control sets observed on these three pages, 2026-09-23.
    # Distinct profiles preserve every existing topic's frozen model contract.
    'grok-47-v1': ('Grok-4.7', {
        'web_search': [False, True], 'reasoning_effort': ['low', 'medium', 'high', 'xhigh']}),
    'astra-v1': ('GPT-6-Astra', {
        'web_search': [False, True], 'reasoning_effort': ['low', 'medium', 'high', 'xhigh', 'max']}),
    'claude-opus-v1': ('Claude-Opus-5.5', {
        'web_search': [False, True], 'reasoning_effort': ['low', 'medium', 'high', 'xhigh', 'max'],
        'show_reasoning': [False, True]}),
    'sunburst-image-v1': ('GPT-Image-2.5-Sunburst', {
        'aspect_ratio': ['auto', '1024x1024', '1536x1024', '1024x1536'],
        'quality': ['auto', 'low', 'medium', 'high', 'xhigh', 'max']}),
    # Observed controls for the versioned video adapter. Generation also needs
    # the output migration and a matching live gateway/Native capability.
    'omni-video-v1': ('Gemini-Omni-1.1-Flash', {
        'task': ['Auto'], 'resolution': ['360p', '720p', '1080p', '4K'],
        'aspect_ratio': ['16:9', '9:16']}),
    'omni-video-v2': ('Gemini-Omni-1.1-Flash', {
        'task': ['Auto', 'Use references'], 'resolution': ['360p', '720p', '1080p', '4K'],
        'aspect_ratio': ['16:9', '9:16']}),
}


class DailyCatalog:
    def __init__(self, entries):
        if not isinstance(entries, list) or not entries:
            raise BridgeError('DAILY_CATALOG_INVALID')
        self.entries = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise BridgeError('DAILY_CATALOG_INVALID')
            mid = entry.get('id')
            if (not isinstance(mid, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', mid)
                    or mid in self.entries or entry.get('url') != 'https://poe.com/' + mid
                    or entry.get('profile') not in (*PARAMETER_PROFILES, 'candidate') or type(entry.get('enabled')) is not bool
                    or not isinstance(entry.get('parameters'), dict)):
                raise BridgeError('DAILY_CATALOG_INVALID')
            params = entry['parameters']
            if entry['profile'] == 'candidate' and params:
                raise BridgeError('DAILY_PARAMETERS_UNVERIFIED')
            profile = PARAMETER_PROFILES.get(entry['profile'])
            if profile and (mid != profile[0] or set(params) != set(profile[1])):
                raise BridgeError('DAILY_PARAMETERS_UNVERIFIED')
            for name, spec in params.items():
                if (not isinstance(spec, dict)
                        or not isinstance(spec.get('options'), list) or not spec['options']
                        or not all(type(x) in (str, bool) for x in spec['options'])
                        or not any(type(spec.get('default')) is type(x) and spec['default'] == x for x in spec['options'])):
                    raise BridgeError('DAILY_CATALOG_INVALID')
                supported = profile[1][name]
                if not all(any(type(x) is type(y) and x==y for y in supported) for x in spec['options']):
                    raise BridgeError('DAILY_PARAMETERS_UNVERIFIED')
            self.entries[mid] = json.loads(json.dumps(entry))
        if not any(e['enabled'] for e in self.entries.values()):
            raise BridgeError('DAILY_NO_ENABLED_MODEL')

    @classmethod
    def load(cls, root):
        root = Path(root)
        path = root / '.local/models.json'
        if not path.exists():
            path = root / 'config/models.example.json'
        try:
            return cls(json.loads(path.read_text(encoding='utf-8-sig')))
        except (OSError, ValueError, TypeError) as error:
            if isinstance(error, BridgeError):
                raise
            raise BridgeError('DAILY_CATALOG_INVALID') from None

    def get(self, model_id):
        entry = self.entries.get(model_id)
        if not entry or not entry['enabled']:
            raise BridgeError('MODEL_UNAVAILABLE')
        return json.loads(json.dumps(entry))

    def default(self):
        return self.get(next(e['id'] for e in self.entries.values() if e['enabled']))

    def defaults(self, model_id):
        return {key: spec['default'] for key, spec in self.get(model_id)['parameters'].items()}

    def validate(self, model_id, values):
        model = self.get(model_id)
        if type(values) is not dict or set(values) != set(model['parameters']):
            raise BridgeError('MODEL_PARAMETERS_INVALID')
        for key, value in values.items():
            if not any(type(value) is type(option) and value == option for option in model['parameters'][key]['options']):
                raise BridgeError('MODEL_PARAMETERS_INVALID')
        return dict(values)
