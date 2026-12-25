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
    # Exact logged-in controls observed 2026-11-10; retain the 5.1 contract.
    'claude-fable-52-v1': ('Claude-Fable-5.2', {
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
    'gemini-neon-v1': ('Gemini-4-Neon', {
        'web_search': [False, True], 'thinking_level': ['low', 'medium', 'high', 'xhigh']}),
    # Exact Carbon controls observed on the logged-in page, 2026-11-11.
    # Keep Argon's independent contract for every historical frozen topic.
    'gemini-carbon-v1': ('Gemini-4-Carbon', {
        'web_search': [False, True], 'thinking_level': ['low', 'medium', 'high']}),
    # Exact native controls observed on the logged-in pages, 2026-10-14.
    'gemini-argon-v1': ('Gemini-4-Argon', {
        'web_search': [False, True], 'thinking_level': ['low', 'medium', 'high']}),
    'muse-wonder-v1': ('Muse-Wonder-1.0', {
        'reasoning_effort': ['minimal', 'low', 'medium', 'high', 'xhigh']}),
    'claude-sonnet-v1': ('Claude-Sonnet-5.5', {
        'web_search': [False, True], 'reasoning_effort': ['low', 'medium', 'high', 'xhigh', 'max'],
        'show_reasoning': [False, True]}),
    'sunburst-image-v1': ('GPT-Image-2.5-Sunburst', {
        'aspect_ratio': ['auto', '1024x1024', '1536x1024', '1024x1536'],
        'quality': ['auto', 'low', 'medium', 'high', 'xhigh', 'max']}),
    # Exact controls observed in the logged-in dedicated Chrome, 2026-11-06.
    'sunburst-26-image-v1': ('GPT-Image-2.6-Sunburst', {
        'aspect_ratio': ['auto', '1024x1024', '1536x1024', '1024x1536'],
        'quality': ['auto', 'low', 'medium', 'high', 'xhigh', 'max'],
        'complexity': ['low', 'medium', 'high']}),
    # Observed controls for the versioned video adapter. Generation also needs
    # the output migration and a matching live gateway/Native capability.
    'omni-video-v1': ('Gemini-Omni-1.1-Flash', {
        'task': ['Auto'], 'resolution': ['360p', '720p', '1080p', '4K'],
        'aspect_ratio': ['16:9', '9:16']}),
    'omni-video-v2': ('Gemini-Omni-1.1-Flash', {
        'task': ['Auto', 'Use references'], 'resolution': ['360p', '720p', '1080p', '4K'],
        'aspect_ratio': ['16:9', '9:16']}),
    # Exact logged-in 1.2 controls observed 2026-11-06. The older profiles
    # remain bound to 1.1; no frozen conversation is upgraded in place.
    'omni-12-video-v1': ('Gemini-Omni-1.2-Flash', {
        'task': ['Auto', 'Use references'], 'resolution': ['360p', '720p', '1080p', '4K'],
        'aspect_ratio': ['16:9', '9:16']}),
    'omni-12-video-v2': ('Gemini-Omni-1.2-Flash', {
        'task': ['Auto', 'Use references', 'First and last frame (2 images)', 'Extend scene'],
        'resolution': ['360p', '720p', '1080p', '4K'], 'aspect_ratio': ['16:9', '9:16']}),
    'seedance-25-el-video-v1': ('Seedance-2.5-EL', {
        'task': ['Auto', 'Text-to-Video', 'First Frame', 'First + Last Frame', 'Multimodal Reference'],
        'resolution': ['480p', '720p', '1080p'],
        'aspect_ratio': ['21:9', '16:9', '4:3', '1:1', '3:4', '9:16'],
        'duration': [str(seconds) for seconds in range(4, 31)],
        'generate_audio': [False, True]}),
    # V1 snapshots retain their five-field contract and fixed advanced values.
    # Text fields preserve the entered string, including integer seed precision.
    'seedance-25-el-video-v2': ('Seedance-2.5-EL', {
        'task': ['Auto', 'Text-to-Video', 'First Frame', 'First + Last Frame', 'Multimodal Reference'],
        'draft': ['off', 'draft', 'final'],
        'resolution': ['480p', '720p', '1080p'],
        'aspect_ratio': ['auto', '21:9', '16:9', '4:3', '1:1', '3:4', '9:16'],
        'custom': [False, True],
        'duration': [str(seconds) for seconds in range(4, 31)],
        'generate_audio': [False, True],
        'format': ['mp4', 'mov'],
        'seed': {'type': 'text', 'format': 'integer'},
        'negative': {'type': 'text'}}),
}


def parameter_value_supported(spec, value):
    """Validate a catalog field without coercing its frozen value."""
    if spec.get('type') == 'text':
        return (type(value) is str and re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]',value) is None
                and (spec.get('format') != 'integer'
                or value == '' or re.fullmatch(r'-?[0-9]+', value) is not None))
    return any(type(value) is type(option) and value == option for option in spec.get('options', ()))


def model_option_label(model):
    suffix = {'GPT-5.4-Nano': '（仅调试用低级模型，请使用列表内其他高阶模型）',
              'Gemini-Omni-1.2-Flash': '（视频模型）',
              'Seedance-2.5-EL': '（非官方视频模型）',
              'GPT-Image-2.6-Sunburst': '（图片模型）'}.get(model['id'], '')
    return model['id'] + suffix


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
                supported = profile[1][name]
                if isinstance(supported, dict):
                    if (type(spec) is not dict or set(spec) != set(supported) | {'default'}
                            or any(spec[key] != value for key, value in supported.items())
                            or not parameter_value_supported(spec, spec.get('default'))):
                        raise BridgeError('DAILY_PARAMETERS_UNVERIFIED')
                    continue
                if (not isinstance(spec, dict)
                        or not isinstance(spec.get('options'), list) or not spec['options']
                        or not all(type(x) in (str, bool) for x in spec['options'])
                        or type(spec.get('hidden', False)) is not bool
                        or (spec.get('hidden') and len(spec['options']) != 1)
                        or not any(type(spec.get('default')) is type(x) and spec['default'] == x for x in spec['options'])):
                    raise BridgeError('DAILY_CATALOG_INVALID')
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
            if not parameter_value_supported(model['parameters'][key], value):
                raise BridgeError('MODEL_PARAMETERS_INVALID')
        return dict(values)

    def parse_form(self, model_id, raw):
        """Feishu form inputs are raw strings; select values retain JSON typing."""
        model = self.get(model_id)
        specs = model['parameters']
        visible = {key for key, spec in specs.items() if not spec.get('hidden')}
        if (type(raw) is not dict or not visible <= set(raw) <= set(specs)
                or any(type(v) is not str for v in raw.values())):
            raise BridgeError('MODEL_PARAMETERS_INVALID')
        try:
            values = {key: spec['default'] for key, spec in specs.items() if spec.get('hidden')}
            values.update({key: value if specs[key].get('type') == 'text' else json.loads(value)
                           for key, value in raw.items()})
        except (ValueError, TypeError):
            raise BridgeError('MODEL_PARAMETERS_INVALID') from None
        return self.validate(model_id, values)
