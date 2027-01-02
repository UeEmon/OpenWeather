"""Practice documents: what may go to the AI of a company, and what a person makes of its objections."""
import copy
import json
import os
import unittest
from unittest import mock

from cavok import analysis, documents, flight, inhouse, practice, providers
from cavok.documents import write_json
from cavok.flight import RequestError
from tests.samples import datasets
from tests.test_charts import offline
from tests.test_users import ANN, Site

ISSUE = {'where': '図の解説', 'chart': '国内悪天予想図', 'kind': '悪天の域', 'quote': '並の乱気流が FL370 まであります。', 'problem': '風速25m/sの軸の高度です。', 'right': '域に付く表示の数字を読む。', 'basis': 'FBJPの表示'}
ONPREM = {'CAVOK_EDITION': 'onprem', 'CAVOK_AI_MODE': 'both', 'CAVOK_INHOUSE_URL': 'http://ai:8000/v1', 'CAVOK_INHOUSE_MODEL': 'own'}


class Shelf:
    def inside(self, passages):
        return [p for p in passages if p.get('source') == 'own-1']


def made():
    return {'practice': True, 'request': {'departure': 'RJTT', 'arrival': 'RJCC', 'altitude_ft': 37000, 'waypoints': []}, 'facts': [{'type': 'METAR'}, {'type': '悪天予想図と経路'}],
            'library': [{'source': 'jma-1'}], 'notams': [], 'navwarns': [], 'spots': [], 'charts': [], 'result': {'text': '並の乱気流がFL370まであります。', 'by': {'provider': 'inhouse'}}}


class Leaving(unittest.TestCase):
    def test_only_a_practice_document_goes_out(self):
        practice.outgoing({'practice': True}, made(), Shelf())
        for status, change in (({}, {}), ({'practice': 'yes'}, {}), ({'practice': True}, {'practice': False}), ({'practice': True}, {'notams': [{}]}), ({'practice': True}, {'navwarns': [{}]}), ({'practice': True}, {'spots': [{}]}),
                               ({'practice': True}, {'back': {}, 'request': {**made()['request'], 'return': {'etd': 'x'}}}), ({'practice': True}, {'library': [{'source': 'own-1'}]}), ({'practice': True}, {'facts': [{'type': 'NOTAM', 'available': True}]}), ({'practice': True}, {'facts': [{'type': '航行警報', 'available': False, 'raw': 'x'}]}),
                               ({'practice': True}, {'facts': [{'type': 'まだ決めていないもの'}]}), ({'practice': True}, {'request': {**made()['request'], 'altitude_ft': 9500}}),
                               ({'practice': True}, {'request': {**made()['request'], 'arrival': 'RJSK'}}), ({'practice': True}, {'request': {**made()['request'], 'waypoints': [{}]}})):
            asked = mock.Mock()
            with self.assertRaisesRegex(RequestError, '外部の生成AIに送れません', msg=(status, change)):
                practice.run('openai', status, {**made(), **change}, None, Shelf(), generate=asked)
            asked.assert_not_called()

    def test_the_objections(self):
        with mock.patch.object(analysis, 'parts_to_check', return_value=['parts']):
            found = practice.run('openai', {'practice': True}, made(), None, Shelf(), generate=lambda *_: ({'issues': [ISSUE, {**ISSUE, 'quote': 'ない文'}, {**ISSUE, 'problem': ' '}]}, 'm'))
        self.assertEqual((found['label'], found['model'], [i['quoted'] for i in found['issues']], found['issues'][0]['chart']), ('ChatGPT', 'm', [True, False], 'sigwx'))
        self.assertIn('49kt', found['issues'][0]['problem'])

    def test_the_program_makes_up_the_flight(self):
        store = mock.Mock()
        store.held.return_value = {'forecasts': {'RJCC': {'rawTAF': 'TAF RJCC TSRA SN FG BKN003'}}}
        for _ in range(20):
            req = flight.validate(practice.plan(store))
            self.assertIn((req['departure'], req['arrival'], req['altitude_ft']), [(a, b, feet) for a, b, _, feet in practice.FLIGHTS])
        first = practice.plan(store, pick=mock.Mock(choice=lambda flights: flights[0], randrange=lambda *_: 12))
        self.assertIn('RJCC', (first['departure'], first['arrival']))
        again = practice.plan(store, [f[:2] for f in practice.FLIGHTS[1:]], pick=mock.Mock(choice=lambda flights: flights[0], randrange=lambda *_: 12))
        self.assertEqual((again['departure'], again['arrival']), practice.FLIGHTS[0][:2])


class Making(Site):
    def setUp(self):
        super().setUp()
        self.admin = self.start()
        patch = mock.patch.dict(os.environ, ONPREM)
        patch.start()
        self.addCleanup(patch.stop)

    def test_nothing_that_is_not_public_is_read(self):
        store = self.app.store
        for kind, data in datasets().items():
            store.save(kind, {k: v for k, v in data.items() if k != 'stale'})
        store.save('notam', {'notams': [], 'unread': 0})
        secret = copy.deepcopy(datasets()['metar']['latest']['RJTT'])
        secret['rawOb'] = 'METAR RJTT SECRET'
        store.save('swim-weather', {'metar': {'RJTT': secret}, 'taf': {}})
        public = practice.Public(store)
        self.assertEqual((public.read('notam'), public.read('navwarn')), (None, None))
        self.assertNotIn('SECRET', json.dumps(public.read('metar')))

        with mock.patch.object(flight, 'upper_fact', side_effect=lambda *a, **k: {'id': 'upper', 'type': '上空の予報', 'available': False, 'raw': None, 'points': [], 'note': ''}):
            bundle = practice.without(flight.gather(public.read, flight.validate(practice.plan(store)), offline))
        held = {f['id']: f for f in bundle['facts']}
        self.assertIn('使いません', held['notam']['note'] + held['navwarn']['note'])
        self.assertFalse([p for p in bundle['attention'] if set(p['refs']) & {'notam', 'navwarn'}])
        practice.outgoing({'practice': True}, {**bundle, 'practice': True, 'library': []}, Shelf())

    def test_from_the_order_to_the_judgement(self):
        _, ann = self.join(ANN, self.admin)
        self.assertEqual((self.call('/api/practice', {}, ann)[0], self.call('/api/practice', cookie=ann)[0]), (403, 404))
        code, status, _ = self.call('/api/practice', {}, self.admin)
        self.assertEqual((code, status['practice'], status['ai']['writer'], status['ai']['checker']), (202, True, 'inhouse', 'inhouse'))
        did, folder = status['id'], self.app.documents.root / status['id']
        write_json(folder / 'document.json', {**made(), 'request': status['request'], 'library': []})
        self.app.documents.status(did, step='done')
        self.assertEqual(self.call(f'/api/practice/{did}/review', {'provider': 'openai'}, self.admin)[0], 400)  # no key
        with mock.patch.object(providers, 'configured', return_value=True), mock.patch.object(inhouse, 'allowed', side_effect=lambda name: name == 'inhouse'):
            self.assertEqual(practice.reviewers(), ['openai', 'claude', 'gemini'])  # the switch is asked by configured() itself
        with mock.patch.object(practice, 'reviewers', return_value=['openai']):
            self.assertEqual(self.call(f'/api/practice/{did}/review', {'provider': 'claude'}, self.admin)[0], 400)
            self.assertEqual(self.call(f'/api/practice/{did}/review', {'provider': 'openai'}, self.admin)[1]['review']['step'], 'running')
        with mock.patch.object(practice, 'run', return_value={'label': 'ChatGPT', 'model': 'm', 'issues': [dict(ISSUE)]}):
            self.app.documents.review(did, ('openai', None, None))
        judged = self.call(f'/api/practice/{did}/0', {'verdict': 'right'}, self.admin)[1]['review']['issues'][0]
        self.assertEqual((judged['verdict'], judged['by']), ('right', 'admin'))
        self.assertEqual(self.call('/api/practice', cookie=self.admin)[1]['documents'][0]['issues'], ['right'])
        self.assertNotIn('verdict', self.call(f'/api/practice/{did}/0', {'verdict': None}, self.admin)[1]['review']['issues'][0])
        for path, body in ((f'{did}/1', {'verdict': 'right'}), (f'{did}/0', {'verdict': 'x'}), (f'{did}/0', {'verdict': []}), (f'{did}/0', [])):
            self.assertEqual(self.call('/api/practice/' + path, body, self.admin)[0], 400, (path, body))
        self.assertEqual(self.call('/api/cases', cookie=self.admin)[1]['cases'], [])  # a right objection is no case yet

    def test_a_document_that_a_person_ordered_is_never_one(self):
        from tests.samples import PLAN
        self.assertEqual(self.call('/api/documents', {**PLAN, 'practice': True}, self.admin)[0], 400)
        did = self.call('/api/documents', {**PLAN, 'ai': {'writer': 'inhouse'}}, self.admin)[1]['id']
        write_json(self.app.documents.root / did / 'document.json', made())
        self.app.documents.status(did, step='done')
        with mock.patch.object(practice, 'reviewers', return_value=['openai']):
            code, told, _ = self.call(f'/api/practice/{did}/review', {'provider': 'openai'}, self.admin)
        self.assertEqual((code, '練習用の資料ではありません' in told['error']), (400, True))


del Site


if __name__ == '__main__':
    unittest.main()
