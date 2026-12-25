import copy
import json
from pathlib import Path
import unittest

from bridge.daily_catalog import DailyCatalog
from bridge.domain import BridgeError


class DailyCatalogTests(unittest.TestCase):
    def setUp(self):
        self.models = json.loads((Path(__file__).resolve().parents[1] / 'config/models.example.json').read_text())

    def test_observed_text_models_have_distinct_supported_parameters(self):
        expected = {
            'GPT-5.4-Nano': {'web_search', 'verbosity', 'reasoning_effort'},
            'Claude-Fable-5.2': {'web_search', 'reasoning_effort', 'show_reasoning'},
            'Gemini-4-Neon': {'web_search', 'thinking_level'},
            'Muse-Wonder-1.0': {'reasoning_effort'},
            'Grok-4.7': {'web_search', 'reasoning_effort'},
            'GPT-6-Astra': {'web_search', 'reasoning_effort'},
            'Claude-Opus-5.5': {'web_search', 'reasoning_effort', 'show_reasoning'},
        }
        catalog = DailyCatalog(self.models)
        self.assertEqual({mid for mid,m in catalog.entries.items() if m['enabled']}, set(expected))
        for mid, keys in expected.items():
            with self.subTest(mid=mid):
                self.assertEqual(set(catalog.defaults(mid)), keys)
                self.assertEqual(catalog.validate(mid, catalog.defaults(mid)), catalog.defaults(mid))
        self.assertIn('max', catalog.get('Claude-Fable-5.2')['parameters']['reasoning_effort']['options'])
        self.assertEqual(catalog.get('Gemini-4-Neon')['parameters']['thinking_level']['options'],
                         ['low', 'medium', 'high', 'xhigh'])
        self.assertEqual(catalog.defaults('Gemini-4-Neon'), {'web_search': False, 'thinking_level': 'low'})
        self.assertEqual(catalog.entries['Gemini-4-Carbon']['parameters']['thinking_level']['options'],
                         ['low', 'medium', 'high'])

    def test_profiles_cannot_be_assigned_to_another_model_or_accept_unobserved_options(self):
        for index in range(len(self.models)):
            for mutation in ('id', 'extra', 'option', 'type', 'default'):
                with self.subTest(index=index, mutation=mutation):
                    entry = copy.deepcopy(self.models[index])
                    entry['enabled'] = True
                    if mutation == 'id':
                        entry['id'] = 'Unknown-Bot'; entry['url'] = 'https://poe.com/Unknown-Bot'
                    elif mutation == 'extra':
                        entry['parameters']['temperature'] = {'options': ['low'], 'default': 'low'}
                    elif mutation == 'option':
                        key = next(iter(entry['parameters']))
                        entry['parameters'][key]['options'].append('unobserved')
                    elif mutation == 'type':
                        entry['parameters']['web_search'] = {'options': [0, 1], 'default': 0}
                    else:
                        entry['parameters'][next(iter(entry['parameters']))]['default'] = 'unsupported'
                    with self.assertRaises(BridgeError):
                        DailyCatalog([entry])

    def test_sunburst26_complexity_is_distinct_from_the_frozen25_contract(self):
        new = dict(next(m for m in self.models if m['id']=='GPT-Image-2.6-Sunburst'),enabled=True)
        old = next(m for m in self.models if m['id']=='GPT-Image-2.5-Sunburst')
        self.assertFalse(old['enabled'])
        self.assertNotIn('complexity',old['parameters'])
        self.assertEqual(new['parameters']['complexity'],{'options':['low','medium','high'],'default':'low'})
        catalog = DailyCatalog([new,old])
        for value in ('low','medium','high'):
            self.assertEqual(catalog.validate(new['id'],{**catalog.defaults(new['id']),'complexity':value})['complexity'],value)
        for changed in ({**new,'profile':old['profile']},{**old,'enabled':True,'parameters':new['parameters']}):
            with self.assertRaisesRegex(BridgeError,'DAILY_PARAMETERS_UNVERIFIED'):
                DailyCatalog([changed])

    def test_selection_validation_is_exact_and_type_sensitive(self):
        catalog = DailyCatalog(self.models)
        for entry in self.models:
            if not entry['enabled']:
                with self.assertRaisesRegex(BridgeError,'MODEL_UNAVAILABLE'):catalog.get(entry['id'])
                continue
            mid = entry['id']
            for bad in ({}, {**catalog.defaults(mid), 'web_search': 0},
                        {**catalog.defaults(mid), 'temperature': 'low'}):
                with self.subTest(mid=mid, bad=bad), self.assertRaisesRegex(BridgeError, 'MODEL_PARAMETERS_INVALID'):
                    catalog.validate(mid, bad)
        historical = DailyCatalog([dict(entry, enabled=True) for entry in self.models])
        for mid in ('Grok-4.7', 'muse-spark-1-1', 'Muse-Wonder-1.0'):
            with self.assertRaisesRegex(BridgeError, 'MODEL_PARAMETERS_INVALID'):
                historical.validate(mid, {**historical.defaults(mid), 'reasoning_effort': 'max'})

    def test_legacy_parameterless_catalog_and_option_subsets_remain_valid(self):
        old = {'id': 'Grok-4.6', 'url': 'https://poe.com/Grok-4.6', 'profile': 'candidate',
               'enabled': True, 'parameters': {}}
        self.assertEqual(DailyCatalog([old]).defaults(old['id']), {})
        limited = copy.deepcopy(self.models[1])
        limited['parameters']['reasoning_effort']['options'] = ['low']
        self.assertEqual(DailyCatalog([limited]).defaults(limited['id'])['reasoning_effort'], 'low')
        old['parameters']['web_search'] = {'options': [False], 'default': False}
        with self.assertRaisesRegex(BridgeError, 'DAILY_PARAMETERS_UNVERIFIED'):
            DailyCatalog([old])

    def test_omni_contract_is_explicitly_disabled_until_local_deployment(self):
        entry = omni_entry()
        catalog = DailyCatalog([m for m in self.models if m['id']!=entry['id']] + [entry])
        self.assertEqual(catalog.defaults(entry['id']),
                         {'task':'Auto','resolution':'360p','aspect_ratio':'16:9'})
        for resolution in ('360p','720p','1080p','4K'):
            for ratio in ('16:9','9:16'):
                self.assertEqual(catalog.validate(entry['id'],
                    {'task':'Auto','resolution':resolution,'aspect_ratio':ratio})['resolution'], resolution)
        self.assertEqual(len(self.models), 19)
        self.assertFalse(next(m for m in self.models if m['id']==entry['id'])['enabled'])

    def test_omni_references_edits_and_native_aliases_are_not_declared_business_options(self):
        for key, value in (('task','Use references'),('task','auto'),('task','Extend scene'),
                           ('resolution','4k'),('resolution','8K'),('aspect_ratio','1:1')):
            entry = omni_entry()
            with self.subTest(key=key,value=value):
                catalog=DailyCatalog([entry])
                with self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
                    catalog.validate(entry['id'],{**catalog.defaults(entry['id']),key:value})
                entry['parameters'][key]['options'].append(value)
                with self.assertRaisesRegex(BridgeError,'DAILY_PARAMETERS_UNVERIFIED'):
                    DailyCatalog([entry])

    def test_reference_profile_is_explicit_and_preserves_legacy_auto_contract(self):
        model=omni_entry(reference=True);catalog=DailyCatalog([model])
        values={**catalog.defaults(model['id']),'task':'Use references'}
        self.assertEqual(catalog.validate(model['id'],values),values)
        with self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
            DailyCatalog([omni_entry()]).validate(model['id'],values)
        for value in ('First and last frame (2 images)','Extend scene','reference_to_video'):
            with self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
                catalog.validate(model['id'],{**values,'task':value})


def omni_entry(reference=False, version='1.1'):
    # Test-only enabled entry. No production catalog is edited by these tests.
    mid='Gemini-Omni-'+version+'-Flash'
    return {'id':mid,'url':'https://poe.com/'+mid,
            'profile':'omni-12-video-v1' if version=='1.2' else ('omni-video-v2' if reference else 'omni-video-v1'),'enabled':True,'parameters':{
                'task':{'options':['Auto','Use references'] if reference else ['Auto'],'default':'Auto'},
                'resolution':{'options':['360p','720p','1080p','4K'],'default':'360p'},
                'aspect_ratio':{'options':['16:9','9:16'],'default':'16:9'}}}
