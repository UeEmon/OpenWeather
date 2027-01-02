"""Correction cases: who may write and confirm them, which are chosen, and that only the organisation's own AI gets them."""
import copy
from unittest import mock

from cavok import analysis, cases, inhouse
from tests.samples import PLAN
from tests.test_grounding import Document, flown, typhoon
from tests.test_users import ANN, Site

CASE = {'chart': 'sigwx', 'kind': '乱気流域', 'weather': ['冬型'], 'wrong': 'FL340で並の乱気流があります。', 'right': '乱気流域はFL370から上で、FL340は入らない。', 'basis': '国内悪天予想図の原図'}


class Choosing(Document):
    def setUp(self):
        super().setUp()
        self.cases = cases.Cases(self.folder / 'cases.sqlite3')
        self.charts = [{**self.charts[0], 'id': 'chart:sigwx'}, {**self.charts[0], 'id': 'chart:surface-now'}]

    def add(self, used=True, **more):
        self.cases.save({**CASE, 'weather': [], **more}, 'admin@example.com')
        cid = self.cases.all()[0]['id']
        if used:
            self.cases.act(cid, 'use', 'admin@example.com')
        return cid

    def test_only_confirmed_cases_of_a_shown_chart_and_alike_weather(self):
        always, storm = self.add(), self.add(weather=['台風'])
        self.add(used=False)
        self.add(chart='upper')
        self.add(weather=['夏'])
        picked = lambda bundle: [c['id'] for c in self.cases.for_ai('inhouse', bundle, self.charts)]
        self.assertEqual(picked(self.bundle), [always])
        self.assertEqual(picked(flown(typhoon())), [storm, always])
        self.cases.act(always, 'rest', 'x')
        self.assertEqual(picked(self.bundle), [])
        self.cases.save({**CASE, 'id': storm, 'weather': ['台風']}, 'x')  # other words have to be confirmed again
        self.assertEqual(picked(flown(typhoon())), [])

    def test_values_of_that_day_are_hidden(self):
        self.assertEqual(cases.hidden('300hPaの軸は190kt、FL３４０、12:30、-5℃、0℃の高度2,000ft'), '300hPaの軸は○kt、FL○、○、-○℃、0℃の高度○ft')
        self.add()
        given = cases.told(self.cases.for_ai('inhouse', self.bundle, self.charts))
        self.assertTrue('乱気流域はFL○から上' in given and '340' not in given)

    def test_no_other_ai_gets_them(self):
        self.add(wrong='部内だけの言葉')
        given = self.cases.for_ai('inhouse', self.bundle, self.charts)
        for provider in ('claude', 'openai', 'gemini', 'none'):
            self.assertEqual(self.cases.for_ai(provider, self.bundle, self.charts), [])
        for provider, quality in (('inhouse', 'standard'), ('inhouse', 'light'), ('claude', 'standard')):
            seen = {}

            def generate(who, system, parts, schema, name, **how):
                seen.setdefault(name, []).append('部内だけの言葉' in str(parts))
                return {'chart_reading': {'charts': []}, 'fact_check': {'issues': []}, 'briefing_document': self.text()}[name], 'm'
            result, _ = analysis.analyse(provider, provider, copy.deepcopy(self.bundle), self.charts, [], self.folder, generate=generate, quality=quality, cases=given)
            own = provider == 'inhouse'
            self.assertEqual((seen['briefing_document'], result['by'].get('cases')), ([own], 1 if own else None))
            self.assertFalse(any(seen['fact_check']))
            self.assertEqual(any(seen.get('chart_reading', [])), own and quality != 'light')

    def test_the_weather_of_a_flight(self):
        self.assertIn('台風', cases.weather(flown(typhoon())))
        gradient = lambda month, km: {'request': {'etd': f'2027-{month}-02T09:00'}, 'facts': [{'id': 'pressure', 'available': True, 'charts': [{'gradient': [{'interval_km': km, 'wind_from': '北西'}], 'systems': [], 'fronts': []}]}]}
        self.assertEqual([cases.weather(gradient(*x)) for x in (('01', 180), ('01', 600), ('07', 180))], [['冬型', '等圧線が狭い', '冬'], ['冬'], ['等圧線が狭い', '夏']])
        self.assertEqual(cases.weather({}), [])


class Keeping(Site):
    def test_an_administrator_writes_and_confirms(self):
        admin = self.start()
        _, ann = self.join(ANN, admin)
        self.assertEqual((self.call('/api/cases', CASE, ann)[0], self.call('/api/cases/1/use', {}, ann)[0], self.call('/api/cases', cookie=ann)[0]), (403, 403, 404))
        self.assertFalse(self.call('/api/cases', cookie=admin)[1]['usable'])
        with mock.patch.object(inhouse, 'allowed', return_value=True):
            made = self.call('/api/cases', CASE, admin)[1]
        self.assertEqual((made['usable'], made['cases'][0]['state'], made['cases'][0]['made_by']), (True, 'waiting', 'admin'))
        used = self.call('/api/cases/1/use', {}, admin)[1]['cases'][0]
        self.assertEqual((used['state'], used['confirmed_by']), ('used', 'admin'))
        for bad in ([], {}, {**CASE, 'chart': 'x'}, {**CASE, 'chart': []}, {**CASE, 'kind': None}, {**CASE, 'weather': ['x']}, {**CASE, 'weather': '冬'}, {**CASE, 'wrong': ' '}, {**CASE, 'right': 5}, {**CASE, 'basis': 'x' * 401}, {**CASE, 'id': 99}, {**CASE, 'id': 'x'}):
            self.assertEqual(self.call('/api/cases', bad, admin)[0], 400, bad)
        self.assertEqual(self.call('/api/cases/1/delete', {}, admin)[1]['cases'], [])
        self.assertEqual(self.call('/api/cases/1/use', {}, admin)[0], 400)
        did = self.call('/api/documents', {**PLAN, 'ai': {'writer': 'none'}}, admin)[1]['id']
        self.assertEqual((self.call(f'/api/documents/{did}/weather', cookie=admin)[1], self.call(f'/api/documents/{did}/weather', cookie=ann)[0]), ({'weather': []}, 404))


del Site, Document  # their own tests run in their modules
