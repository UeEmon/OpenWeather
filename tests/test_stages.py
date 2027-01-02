"""The smaller steps of the organisation's own AI, and the points that only a person can confirm on the original charts."""
import json
import unittest
from pathlib import Path
from unittest import mock

from cavok import analysis, grounding, original, stages
from tests.samples import PLAN
from tests.test_documents import written
from tests.test_grounding import Document, flown, typhoon
from tests.test_users import ADMIN, WORD, Site


class Stages(Document):
    def setUp(self):
        super().setUp()
        self.charts = [{**self.charts[0], 'id': 'chart:' + n} for n in ('surface-now', 'sigwx', 'upper-300', 'aerodrome-RJTT')]

    def test_charts_are_read_a_few_at_a_time_and_the_data_wins(self):
        asked = []
        sight = lambda value, place='日本海中部': {'kind': '高気圧・低気圧・台風', 'place': place, 'value': value, 'certain': 'はっきり'}

        def generate(provider, system, parts, schema, name, **how):
            asked.append((name, sum(isinstance(p, Path) for p in parts)))
            ids = list(schema['properties'])
            if 'chart:upper-300' in ids:
                raise OSError
            return {**{i: [] for i in ids}, ids[0]: [sight('1004hPaの低気圧'), sight('980hPaの低気圧')]}, 'm'
        with self.assertLogs(level='WARNING'):
            found = stages.read('inhouse', self.bundle, self.charts, self.folder, self.folder, generate)
        self.assertEqual(asked, [('chart_reading', 2)] * 2)
        self.assertEqual(([s['value'] for s in found['sees']], [s['value'] for s in found['against']], len(found['unread'])), (['1004hPaの低気圧'], ['980hPaの低気圧'], 2))
        self.assertIn('1004hPa', found['against'][0]['data'])

    def test_what_a_model_repeats_about_a_chart_is_taken_once(self):
        sight = lambda value, place='': {'kind': 'その他', 'place': place, 'value': value, 'certain': 'はっきり'}

        def generate(provider, system, parts, schema, name, **how):
            ids = list(schema['properties'])
            return {**{i: [] for i in ids}, ids[0]: [sight('雲域'), sight(' ')] * 3 + [sight(f'雲域{n}') for n in range(20)]}, 'm'
        found = stages.read('inhouse', self.bundle, self.charts[:1], self.folder, self.folder, generate)
        values = [s['value'] for s in found['sees']]
        self.assertEqual((len(values), len(set(values))), (stages.MOST, stages.MOST))

    def test_every_text_is_in_one_part_of_the_check(self):
        result = self.text()
        parts = stages.sections(result, self.charts)
        joined = {}
        for _, part, _, _ in parts:
            for k, v in part.items():
                joined[k] = joined.get(k, []) + v if k == 'charts' else v
        self.assertEqual(joined, result)

    def run_check(self, answer):
        with mock.patch.object(analysis, 'drawn_marks', return_value={}):
            return stages.check('inhouse', self.bundle, self.charts, [], self.text(), self.folder, self.folder, {}, answer)

    def test_two_runs_are_put_together(self):
        issues = iter([[{'where': '図 a', 'problem': '風速が違う'}], [{'where': '図 a', 'problem': '風速が違います'}, {'where': '図 a', 'problem': '移動の向きは北東ではなく南西です'}]] + [[]] * 20)
        sent = []

        def generate(provider, system, parts, *rest, **how):
            sent.append(parts)
            return {'issues': next(issues)}, 'm'
        found, model, lost = self.run_check(generate)
        self.assertEqual(([i['problem'] for i in found], model, lost, len(sent)), (['風速が違う', '移動の向きは北東ではなく南西です'], 'm', [], 10))
        facts = lambda parts: json.loads(next(p for p in parts if str(p).startswith('データ:\n'))[5:])['facts']
        self.assertEqual({f['type'] for f in facts(sent[0])} & {'METAR', 'NOTAM'}, set())
        study = next(p for p in sent if '"study"' in p[-1])
        self.assertIn('TAF判定', {f['type'] for f in facts(study)})  # its text speaks of the reports too
        self.assertIn('METAR', {f['type'] for f in facts(sent[-1])})

    def test_every_chart_has_its_own_place_in_the_form(self):
        form = analysis.schema(self.bundle, self.charts, [])
        named = stages.by_name(form)
        self.assertEqual(named['properties']['charts']['required'], [c['id'] for c in self.charts])
        self.assertEqual(set(named['properties']['airports']['properties']), set(self.bundle['airports']))
        self.assertEqual(named['properties']['points'], form['properties']['points'])
        text = self.text()
        keyed = {**text, 'charts': {c['id']: {k: c[k] for k in ('finding', 'impact')} for c in text['charts']}, 'airports': {a['role']: {k: v for k, v in a.items() if k != 'role'} for a in text['airports']}}
        self.assertEqual(stages.as_lists(keyed, form), text)

    def test_a_chart_without_a_word_is_asked_for_again(self):
        text = self.text()
        text['charts'][0]['finding'] = ' '
        with self.assertRaisesRegex(analysis.AnalysisError, '解説のない図'):
            analysis.verify(text, self.bundle, self.charts, first=True)
        self.assertTrue(analysis.verify(text, self.bundle, self.charts))
        grounding.mend(text, self.bundle, self.charts)
        self.assertTrue(text['charts'][0]['finding'].startswith(grounding.LACKS))

    def test_an_objection_to_the_notation_alone_is_none(self):
        for problem in ('「2,000ft〜13,000ft」と書いているが、FL020〜FL130と表記すべきである。', '2,000ftと書いているが、FL020は2,000ftであるため正しい。', '高度の表記ルールに反し、9,000ft〜FL170と混在して書かれている。',
                        '13,000ftと記載しているが、14,000ft未満はフィートで書くので、FL130の換算は13,000ftである。'):
            self.assertTrue(stages.no_error(problem), problem)
        for problem in ('着氷の高度を「2,000ft-FL160」と書いているが、域FはFL020-FL130である。', '「5,000ft〜13,000ft」と書いているが、図ではFL020〜FL130である。', '風速は30ktではなく20ktが正しい値です。', '13,000ftの乱気流域（FL130）の強さを強と書いているが、並である。'):
            self.assertFalse(stages.no_error(problem), problem)
        fact = {'id': 'hazard', 'type': '悪天予想図と経路', 'available': True, 'texts': ['CBの予想域はFL020〜FL130です。'], 'areas': [{}]}
        self.assertEqual(stages.in_words(fact)['texts'], ['CBの予想域は2,000ft〜13,000ftです。'])
        self.assertNotIn('areas', stages.in_words(fact))

    def test_a_copied_rule_is_no_issue(self):
        rule = {'where': '図 a', 'problem': 'データや図と食い違う（時刻と風速）'}
        real = {'where': '図 a', 'problem': 'データや図と食い違う。風速は18ktです'}
        self.assertEqual(stages.united([rule, real]), [real])

    def test_a_part_without_an_answer_is_not_called_checked(self):
        def generate(provider, system, *rest, **how):
            if '空港と経路' in system:
                raise OSError
            return {'issues': []}, 'm'
        with self.assertLogs(level='WARNING'):
            self.assertEqual(self.run_check(generate)[2], ['空港と経路'])
            with self.assertRaises(analysis.AnalysisError):
                self.run_check(mock.Mock(side_effect=OSError))

    def test_only_the_own_ai_works_in_these_steps(self):
        for provider, quality, names in (('inhouse', 'standard', ['chart_reading'] * 2 + ['briefing_document'] + ['fact_check'] * 10), ('inhouse', 'light', ['briefing_document', 'fact_check']), ('claude', 'standard', ['briefing_document', 'fact_check'])):
            seen = []

            def generate(who, system, parts, schema, name, **how):
                seen.append(name)
                return {'chart_reading': {'charts': []}, 'fact_check': {'issues': []}, 'briefing_document': self.text()}[name], 'm'
            result, checks = analysis.analyse(provider, provider, self.bundle, self.charts, [], self.folder, generate=generate, quality=quality)
            self.assertEqual((seen, checks[-1]['ok'], 'readings' in result['by']), (names, True, len(names) > 2))


class Originals(Site):
    def test_who_confirmed_what_stays_with_the_document(self):
        admin = self.start()
        did = self.call('/api/documents', {**PLAN, 'ai': {'writer': 'none'}}, admin)[1]['id']
        bundle = flown(typhoon())
        charts = [{'id': 'chart:sigwx', 'available': True}, {'id': 'chart:surface-now', 'available': True}]
        result = {**written(bundle, charts), 'by': {'label': 'x', 'model': 'y', 'values': {'unsure': []}}}
        document = {**bundle, 'charts': charts, 'result': result}
        self.assertEqual([p['key'] for p in original.points(document)], ['hazard', 'tops', 'typhoon'])
        self.assertEqual(original.points({**document, 'result': {**result, 'by': None}}), [])
        (self.app.documents.folder(did) / 'document.json').write_text(json.dumps(document), encoding='utf-8')
        path = f'/api/documents/{did}'
        marked = self.call(path + '/originals', {'key': 'hazard', 'done': True}, admin)[1]['originals']
        self.assertEqual((marked[0]['done']['by'], marked[1]['done']), (ADMIN.split('@')[0], None))
        self.assertEqual(self.call(path, cookie=admin)[1]['originals'], marked)
        self.assertIsNone(self.call(path + '/originals', {'key': 'hazard', 'done': False}, admin)[1]['originals'][0]['done'])
        for bad in ({'key': 'x', 'done': True}, {'key': 'hazard'}, []):
            self.assertEqual(self.call(path + '/originals', bad, admin)[0], 400)


del Site, Document  # their own tests run in their modules
if __name__ == '__main__':
    unittest.main()
