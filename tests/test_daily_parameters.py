"""Typed model forms and historical frozen contracts; no external calls."""
import copy
import json
from pathlib import Path
import unittest

from bridge.daily_catalog import DailyCatalog, PARAMETER_PROFILES
from bridge.domain import BridgeError
import test_daily_seedance as seedance_fixtures
from test_daily_seedance import seedance_entry


def form_values(model, parameters):
    return {key: value if model['parameters'][key].get('type') == 'text' else json.dumps(value)
            for key, value in parameters.items()}


class ParameterCatalogTests(unittest.TestCase):
    def setUp(self):
        self.model = seedance_entry('seedance-25-el-video-v2')
        self.catalog = DailyCatalog([self.model])
        self.values = self.catalog.defaults(self.model['id'])

    def test_full_seedance_contract_and_defaults(self):
        self.assertEqual(set(self.values), {'task','draft','resolution','aspect_ratio','custom','duration',
                                            'generate_audio','format','seed','negative'})
        self.assertEqual(self.values, {'task':'Auto','draft':'off','resolution':'480p','aspect_ratio':'16:9',
            'custom':True,'duration':'4','generate_audio':False,'format':'mp4','seed':'','negative':''})
        values = {**self.values,'draft':'draft','aspect_ratio':'auto','custom':False,'format':'mov'}
        self.assertEqual(self.catalog.validate(self.model['id'], values), values)

    def test_raw_text_and_integer_precision_are_preserved(self):
        for seed in ('', '0', '-1', '900719925474099312345678901234567890', '000123'):
            with self.subTest(seed=seed):
                values = {**self.values,'seed':seed,'negative':'"true"\\n\n 中文：不要文字，4'}
                result = self.catalog.parse_form(self.model['id'],form_values(self.model, values))
                self.assertEqual(result, values)
                self.assertIs(type(result['seed']), str)
                self.assertIs(result['custom'], True)

    def test_seed_rejects_noninteger_text_and_coercion(self):
        for seed in (None, True, 123, '1.5', '1e3', ' 7 ', '-', '１２', 'null', '"123"'):
            with self.subTest(seed=seed), self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
                self.catalog.validate(self.model['id'],{**self.values,'seed':seed})

    def test_negative_text_has_no_unobserved_bridge_length_or_content_limit(self):
        text = '避免 模糊 "false"\n' * 1000
        values = {**self.values,'negative':text}
        self.assertEqual(self.catalog.validate(self.model['id'],values)['negative'],text)
        for value in (False, [], {}, None, 1, 'bad\x00text', 'bad\x1ftext'):
            with self.subTest(value=value), self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
                self.catalog.validate(self.model['id'],{**self.values,'negative':value})

    def test_typed_spec_cannot_change_type_add_options_or_remove_format(self):
        for key, replacement in (
            ('seed', {'type':'text','default':''}),
            ('seed', {'type':'text','format':'integer','default':'not a number'}),
            ('seed', {'type':'number','format':'integer','default':0}),
            ('seed', {'type':'text','format':'integer','default':'','options':['']}),
            ('negative', {'type':'text','format':'integer','default':''}),
            ('negative', {'type':'text','default':False}),
        ):
            model=copy.deepcopy(self.model);model['parameters'][key]=replacement
            with self.subTest(key=key,replacement=replacement), self.assertRaises(BridgeError):
                DailyCatalog([model])

    def test_form_requires_exact_keys_and_enum_types(self):
        raw = form_values(self.model,self.values)
        for malformed in ({}, {**raw,'custom':'1'}, {**raw,'duration':'4'},
                          {**raw,'format':'"avi"'}, {**raw,'seed':123}, {**raw,'unknown':'x'}):
            with self.subTest(malformed=malformed), self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
                self.catalog.parse_form(self.model['id'],malformed)

    def test_hidden_fixed_field_is_supplied_but_cannot_be_enabled_by_a_forged_form(self):
        entries=json.loads((Path(__file__).resolve().parents[1]/'config/models.example.json').read_text(encoding='utf-8'))
        for mid in ('Claude-Fable-5.2','Claude-Opus-5.5'):
            model=next(m for m in entries if m['id']==mid)
            catalog=DailyCatalog([model]); defaults=catalog.defaults(mid)
            raw={k:json.dumps(v) for k,v in defaults.items() if k!='show_reasoning'}
            with self.subTest(mid=mid):
                self.assertEqual(catalog.parse_form(mid,raw),defaults)
                self.assertIs(defaults['show_reasoning'],False)
                for invalid in ({**raw,'show_reasoning':'true'}, {**raw,'show_reasoning':'0'},
                                {**raw,'show_reasoning':False}, {**raw,'unknown':'false'},
                                {'reasoning_effort':'"low"'}):
                    with self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
                        catalog.parse_form(mid,invalid)
                for spec in ({'options':[False,True],'default':False,'hidden':True},
                             {'options':[False],'default':False,'hidden':'true'}):
                    malformed=copy.deepcopy(model);malformed['parameters']['show_reasoning']=spec
                    with self.assertRaisesRegex(BridgeError,'DAILY_CATALOG_INVALID'):
                        DailyCatalog([malformed])

    def test_old_five_field_seedance_profile_remains_unchanged(self):
        old = seedance_entry(); catalog=DailyCatalog([old])
        self.assertEqual(set(catalog.defaults(old['id'])),
                         {'task','resolution','aspect_ratio','duration','generate_audio'})
        self.assertEqual(set(PARAMETER_PROFILES[old['profile']][1]),set(old['parameters']))
        with self.assertRaisesRegex(BridgeError,'MODEL_PARAMETERS_INVALID'):
            catalog.validate(old['id'],self.values)

    def test_omni_new_modes_do_not_mutate_old_frozen_contract(self):
        entries=json.loads((Path(__file__).resolve().parents[1]/'config/models.example.json').read_text(encoding='utf-8'))
        model=dict(next(m for m in entries if m['id']=='Gemini-Omni-1.2-Flash'),enabled=True)
        catalog=DailyCatalog([model]);values=catalog.defaults(model['id'])
        self.assertEqual(model['profile'],'omni-12-video-v2')
        for mode in ('Auto','Use references','First and last frame (2 images)','Extend scene'):
            self.assertEqual(catalog.validate(model['id'],{**values,'task':mode})['task'],mode)
        self.assertEqual(PARAMETER_PROFILES['omni-12-video-v1'][1]['task'],['Auto','Use references'])


class ParameterCardTests(unittest.TestCase):
    def setUp(self):
        self.fixture=seedance_fixtures.SeedanceTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.n=self.fixture.n;self.f=self.n.f
        from bridge.daily_seedance_drafts import migrate_seedance_drafts
        self.n.host.close()
        migrate_seedance_drafts(self.n.root)
        # Only the authenticated card/store path is used below.
        self.model=seedance_entry('seedance-25-el-video-v2')
        self.f.service.catalog=DailyCatalog([self.model])
        self.defaults=self.f.service.catalog.defaults(self.model['id'])

    def draft(self, user='alice'):
        sid=self.f.message('keep this question',user=user)['session_id'];self.f.deliver()
        return sid

    def callback(self,sid,values=None,**extra):
        return self.f.callback(sid,form=form_values(self.model,values or self.defaults),**extra)

    def test_card_contains_ten_fields_and_final_is_not_a_new_topic_option(self):
        sid=self.draft()
        result=self.f.service.accept_card(self.f.callback(sid,'status'))
        elements=result['card']['data']['elements']
        form=next(e for e in elements if e['tag']=='form')
        fields={e['name']:e for e in form['elements'] if e['tag'] in ('input','select_static')
                and e['name']!='seedance_draft_id'}
        self.assertEqual(set(fields),set(self.defaults))
        self.assertEqual({k for k,v in fields.items() if v['tag']=='input'},{'seed','negative'})
        self.assertEqual(fields['seed']['default_value'],'')
        self.assertIn('随机',fields['seed']['placeholder']['content'])
        self.assertEqual(fields['negative']['input_type'],'multiline_text')
        self.assertEqual(fields['negative']['rows'],3)
        self.assertIs(fields['negative']['auto_resize'],True)
        self.assertNotIn('max_length',fields['negative'])
        self.assertEqual([json.loads(o['value']) for o in fields['draft']['options']],['off','draft'])
        notices='\n'.join(e['text']['content'] for e in elements if e['tag']=='div')
        self.assertIn('飞书输入框最多1000字符',notices)
        self.assertIn('会再次生成1080p并扣点',notices)

    def test_forged_final_new_topic_is_rejected_without_queue_or_binding(self):
        sid=self.draft();before=self.f.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        result=self.f.service.accept_card(self.callback(sid,{**self.defaults,'draft':'final'}))
        self.assertIn('DAILY_VIDEO_DRAFT_TOPIC_REQUIRED',result['toast']['content'])
        after=self.f.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        self.assertEqual(before,after)
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM tasks')['n'],0)

    def test_draft_resolution_conflict_is_explained_and_not_silently_changed(self):
        sid=self.draft();values={**self.defaults,'draft':'draft','resolution':'1080p','seed':'123'}
        result=self.f.service.accept_card(self.callback(sid,values))
        self.assertEqual(result['toast']['type'],'error')
        self.assertIn('480p',result['toast']['content'])
        self.assertEqual(self.f.row('SELECT state FROM daily_sessions')['state'],'DRAFT')
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM tasks')['n'],0)
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions')['parameters']),values)

    def test_historical_parameterless_model_snapshot_still_renders_frozen_values(self):
        sid=self.draft();model=dict(self.model,profile='candidate',parameters={})
        values={'aspect_ratio':'16:9','resolution':'360p','task':'Auto'}
        with self.f.store.transaction() as c:
            c.execute("UPDATE daily_sessions SET state='ACTIVE',model=?,parameters=? WHERE id=?",
                      (json.dumps(model),json.dumps(values),sid))
        result=self.f.service.accept_card(self.f.callback(sid,'status'))
        self.assertEqual(result['toast']['type'],'success')
        content='\n'.join(e['text']['content'] for e in result['card']['data']['elements'] if e['tag']=='div')
        self.assertIn('画面比例：16:9',content)

    def test_cross_user_form_cannot_write_text_parameters(self):
        sid=self.draft();result=self.f.service.accept_card(self.callback(sid,
            {**self.defaults,'seed':'99','negative':'do not copy'},operator='bob'))
        self.assertIn('CARD_ACCESS_DENIED',result['toast']['content'])
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions')['parameters']),self.defaults)

    def test_refresh_preserves_typed_text_and_supported_settings(self):
        sid=self.draft();values={**self.defaults,'seed':'0009007199254740993','negative':'"4"','format':'mov'}
        with self.f.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET parameters=? WHERE id=?',(json.dumps(values),sid))
        result=self.f.service.accept_card(self.f.callback(sid,'refresh_model'))
        self.assertEqual(result['toast']['type'],'success')
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions')['parameters']),values)
        fields=next(e for e in result['card']['data']['elements'] if e['tag']=='form')['elements']
        self.assertEqual(next(f for f in fields if f.get('name')=='negative')['default_value'],'"4"')

    def test_frozen_card_shows_text_as_text_not_enum_labels(self):
        sid=self.draft();values={**self.defaults,'seed':'4','negative':'low'}
        with self.f.store.transaction() as c:
            c.execute("UPDATE daily_sessions SET state='ACTIVE',parameters=? WHERE id=?",(json.dumps(values),sid))
        result=self.f.service.accept_card(self.f.callback(sid,'status'))
        content='\n'.join(e['text']['content'] for e in result['card']['data']['elements'] if e['tag']=='div')
        self.assertIn('种子：4\n',content)
        self.assertNotIn('种子：4秒',content)
        self.assertIn('负面提示词：low',content)
        forms=[e for e in result['card']['data']['elements'] if e['tag']=='form']
        self.assertEqual(forms,[])
        self.assertNotIn('seedance_draft_id',json.dumps(result))
        rejected=self.f.service.accept_card(self.callback(sid,{**values,'seed':'5'}))
        self.assertIn('TOPIC_CONFIGURATION_FROZEN',rejected['toast']['content'])
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions')['parameters']),values)

    def test_saving_draft_mode_toggles_id_controls_without_losing_other_settings_or_queuing(self):
        from bridge.daily_seedance_drafts import FORM_FIELD
        sid=self.draft()
        self.f.message(message_type='file',content=json.dumps({'file_key':'keep','file_name':'keep.bin'}));self.f.deliver()
        batch=self.f.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        file=self.f.row('SELECT * FROM daily_files WHERE batch_id=?',(batch['id'],))
        initial=self.f.service.accept_card(self.f.callback(sid,'status'))
        self.assertNotIn(FORM_FIELD,json.dumps(initial))
        values={**self.defaults,'draft':'draft','seed':'12345','negative':'keep these settings'}
        on=self.f.service.accept_card(self.f.callback(sid,'save_parameters',form=form_values(self.model,values)))
        self.assertEqual(on['toast']['type'],'success',on)
        self.assertIn(FORM_FIELD,json.dumps(on))
        off_values={**values,'draft':'off'}
        raw={**form_values(self.model,off_values),FORM_FIELD:'old-selection'}
        off=self.f.service.accept_card(self.f.callback(sid,'save_parameters',form=raw))
        self.assertEqual(off['toast']['type'],'success',off)
        self.assertNotIn(FORM_FIELD,json.dumps(off))
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions WHERE id=?',(sid,))['parameters']),off_values)
        self.assertEqual(self.f.row('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)),batch)
        self.assertEqual(self.f.row('SELECT * FROM daily_files WHERE id=?',(file['id'],)),file)
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM tasks')['n'],0)
        forged=self.f.callback(sid,'save_parameters',operator='bob',form=form_values(self.model,values))
        self.assertIn('CARD_ACCESS_DENIED',self.f.service.accept_card(forged)['toast']['content'])

    def test_submit_freezes_all_ten_values_once_and_defaults_only_affect_future_topic(self):
        sid=self.draft();values={**self.defaults,'draft':'draft','custom':False,'format':'mov',
            'seed':'900719925474099312345','negative':'"4"\n避免模糊'}
        callback=self.callback(sid,values)
        self.assertEqual(self.f.service.accept_card(callback)['toast']['type'],'success')
        self.f.deliver()
        snapshot=json.loads(self.f.row('SELECT snapshot FROM tasks')['snapshot'])
        self.assertEqual(snapshot['parameters'],values)
        self.assertEqual(snapshot['model']['profile'],'seedance-25-el-video-v2')
        self.assertEqual(self.f.service.accept_card(callback)['toast']['type'],'error')
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)
        self.assertEqual(self.f.service.accept_card(self.f.callback(sid,'default'))['toast']['type'],'success')
        next_sid=self.draft()
        self.assertNotEqual(sid,next_sid)
        future=json.loads(self.f.row('SELECT parameters FROM daily_sessions WHERE id=?',(next_sid,))['parameters'])
        self.assertEqual(future,values)
        changed={**future,'seed':'1','negative':'future only'}
        self.assertEqual(self.f.service.accept_card(self.callback(next_sid,changed))['toast']['type'],'success')
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions WHERE id=?',(sid,))['parameters']),values)
        self.assertEqual(json.loads(self.f.row('SELECT snapshot FROM tasks ORDER BY rowid LIMIT 1')['snapshot']),snapshot)

    def test_old_draft_requires_explicit_refresh_and_preserves_existing_question(self):
        self.f.service.catalog=DailyCatalog([seedance_entry()])
        sid=self.draft()
        old=json.loads(self.f.row('SELECT parameters FROM daily_sessions')['parameters'])
        self.f.service.catalog=DailyCatalog([self.model])
        result=self.f.service.accept_card(self.f.callback(sid))
        self.assertIn('刷新本模型设置',result['toast']['content'])
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM tasks')['n'],0)
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions')['parameters']),old)
        refreshed=self.f.service.accept_card(self.f.callback(sid,'refresh_model'))
        self.assertEqual(refreshed['toast']['type'],'success')
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions')['parameters']),{**self.defaults,**old})
        self.assertEqual(self.f.row('SELECT question FROM daily_batches')['question'],'keep this question')


if __name__=='__main__':unittest.main()
