"""TAFs of military aerodromes that a user types in."""
import json
import unittest
from unittest import mock

from cavok import flight, script, tac, taf, typed
from tests.samples import PLAN, at, iso
from tests.test_documents import Running
from tests.test_users import BOB, Site

NOW = at(22, 4)
IRUMA = 'TAF RJTJ 220305Z 2203/2309 34010KT 9999 FEW030 TEMPO 2205/2208 0800 FG BKN002 BECMG 2212/2214 18015G25KT'
PLAN_TO_IRUMA = {**PLAN, 'arrival': 'RJTJ'}


class Reading(unittest.TestCase):
    def read(self, text, station='RJTJ', now=NOW):
        return typed.read(text, station, now)

    def test_as_people_paste_it(self):
        want = self.read(IRUMA)
        self.assertEqual((want['validTimeFrom'], want['validTimeTo'], len(want['fcsts'])), (at(22, 3), at(23, 9), 3))
        for text in (IRUMA + '=', IRUMA.lower(), IRUMA.replace(' BECMG', '\n  BECMG'), IRUMA.replace('TAF RJTJ ', ''), 'FTJP31 RJTD 220300 ' + IRUMA, IRUMA.replace('9999', '９９９９')):
            self.assertEqual(self.read(text), want, text)
        self.assertTrue(self.read(IRUMA.replace('TAF ', 'TAF AMD '))['rawTAF'].startswith('TAF AMD RJTJ 220305Z'))

    def test_text_of_the_us_forces(self):
        """A TAF as Futenma writes it, with a layer that lacks a figure."""
        got = self.read('TAF ROTM 220000Z 2201/2301 10010G18KT 9999 -SHRA FEW025 BKN060 QNH3017INS TEMPO 2202/2208 8000 SHRA BR SCT020 OVC060 BECMG 2209/2211 10008G18KT 9999 NSW SCT020 540809 QNH3011INS '
                        'FM222000 11006KT BKN015 BKN25 QNH3010INS LAST NO AMDS AFT 2201 NEXT 2221 TX22/2203Z TN19/2219Z', 'ROTM')
        self.assertEqual([g['fcstChange'] for g in got['fcsts']], [None, 'TEMPO', 'BECMG', 'FM'])
        last = got['fcsts'][-1]
        self.assertEqual((last['notDecoded'], 'visib' in last, taf.elements(last)['ceiling']), ('BKN25', False, {'ft': 1500}))  # 2201 is a time, not a visibility
        self.assertIn('NSW', typed.shown(got)['groups'][2]['text'])

    def test_what_cannot_be_right_is_refused(self):
        for text, why in (('', '入れてください'), (IRUMA.replace('RJTJ', 'RJTY'), 'RJTYの電文'), ('TAF RJTJ 220305Z NIL', '有効期間'), (IRUMA.replace('2212/2214', '2212-2214'), 'BECMG'),
                          (IRUMA.replace('2212/2214', '2412/2414'), '合いません'), (IRUMA.replace('2212/2214', '2214/2212'), '合いません'), (IRUMA.replace('2203/2309', '2203/2109'), '正しくありません'),
                          (IRUMA.replace('220305Z', '220905Z'), '今より後'), (IRUMA + '= ' + IRUMA, '1つだけ'), (IRUMA + ' ' + IRUMA, '1つだけ'), ('TAF RJTJ 220305Z 2203/2309 ABC', '風・視程・雲'), (IRUMA + ' あ', '使わない文字'), ('A' * 2001, '2,000')):
            with self.assertRaisesRegex(ValueError, why, msg=text):
                self.read(text)
        with self.assertRaisesRegex(ValueError, '終わった'):
            self.read(IRUMA, now=at(23, 9))
        with self.assertRaisesRegex(ValueError, '共用'):
            self.read(IRUMA.replace('RJTJ', 'RJTT'), 'RJTT')

    def test_a_ceiling_without_a_height_is_not_a_clear_sky(self):
        got = self.read('TAF RJTJ 220305Z 2203/2309 34010KT 9999 FEW030 BKN0O8')
        self.assertIsNone(taf.judge(got, iso(22, 6))['at_time'][0]['category'])

    def test_probability_with_tempo_is_one_group(self):
        got = tac.forecast('TAF RJTY 220300Z 2203/2309 34010KT 9999 FEW030 PROB30 TEMPO 2205/2208 3000 -SN PROB40 2210/2212 0500 FG', 'RJTY', NOW)
        self.assertEqual([(g['fcstChange'], g['probability']) for g in got['fcsts']], [(None, None), ('TEMPO', 30), ('PROB', 40)])


class InDocuments(Running):
    def setUp(self):
        super().setUp()
        clock = mock.patch('time.time', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.cookie = 'cavok=' + self.app.users.login({'email': 'admin@example.com', 'password': 'a long password'}, 'x')

    def ask(self, path, body=None):
        code, raw, _ = self.call('/api/' + path, body)
        return code, json.loads(raw)

    def build(self):
        code, made = self.ask('documents', PLAN_TO_IRUMA)
        self.assertEqual(code, 202, made)
        self.app.documents.build(made['id'])
        return made['id'], self.ask('documents/' + made['id'])[1]['document']

    def test_a_typed_forecast_is_judged_named_and_offered_as_news(self):
        did, before = self.build()
        self.assertFalse(next(f for f in before['facts'] if f['id'] == 'judge:arrival')['available'])
        code, seen = self.ask('tafs/check', {'station': 'RJTJ', 'text': IRUMA})
        self.assertEqual((code, len(seen['groups'])), (200, 3))
        self.assertIsNone(self.ask('tafs')[1]['stations']['RJTJ']['typed'])  # a look keeps nothing
        self.assertEqual(self.ask('tafs', {'station': 'RJTJ', 'text': IRUMA})[1]['stations']['RJTJ']['typed']['raw'], IRUMA)
        news = self.ask(f'documents/{did}/news')[1]
        self.assertEqual([(c['name'], c['major']) for c in news['changes'] if c['type'] == 'TAF'], [('TAF RJTJ', True)])
        _, after = self.build()
        facts = {f['id']: f for f in after['facts']}
        self.assertEqual(facts['judge:arrival']['worst_at_time']['category'], 'IMC')
        for key in ('taf:RJTJ', 'judge:arrival'):
            self.assertIn('手で入力', facts[key]['source'])
        self.assertNotIn('taf', after['airports']['arrival']['near'])
        self.assertIn('入力した電文', script.airport_words(after, 'arrival')[0])
        point = next(p for p in after['attention'] if p['refs'][:1] == ['taf:RJTJ'])
        self.assertIn('手で入力', point['rule'])
        self.assertIsNone(self.ask('tafs/delete', {'station': 'RJTJ'})[1]['stations']['RJTJ']['typed'])

    def test_a_collected_forecast_comes_first(self):
        self.ask('tafs', {'station': 'RJTJ', 'text': IRUMA})
        own = typed.Own(self.app.store, 1)
        self.assertEqual(set(own.read('taf')['forecasts']), {'RJSK', 'RJTJ'})
        real = {**typed.read(IRUMA.replace('34010KT', '01005KT'), 'RJTJ', NOW), 'typed': None}
        self.app.store.save('taf', {'forecasts': {'RJTJ': real}})
        self.assertIn('01005KT', own.read('taf')['forecasts']['RJTJ']['rawTAF'])
        code, said = self.ask('tafs', {'station': 'RJTJ', 'text': IRUMA})
        self.assertEqual((code, '取得できています' in said['error']), (400, True))
        self.app.store.save('taf', {'forecasts': {'RJTJ': {**real, 'validTimeTo': NOW - 1}}})  # over, but not collected anew
        self.assertIn('34010KT', own.read('taf')['forecasts']['RJTJ']['rawTAF'])

    def test_it_ends_with_its_validity_and_works_before_anything_was_collected(self):
        typed.save(self.app.store, 1, 'RJTJ', IRUMA)
        with self.app.store.connect() as db:
            db.execute('DELETE FROM dataset')
        self.assertEqual(list(typed.Own(self.app.store, 1).read('taf')['forecasts']), ['RJTJ'])
        with mock.patch('time.time', return_value=at(23, 9)):
            self.assertIsNone(typed.Own(self.app.store, 1).read('taf'))

    def test_bad_requests(self):
        for path, body in (('tafs', []), ('tafs', {}), ('tafs/check', {'station': 'RJTJ', 'text': None}), ('tafs', {'station': ['x'], 'text': IRUMA})):
            self.assertEqual(self.ask(path, body)[0], 400, body)


class PerPerson(Site):
    def test_what_one_person_types_is_not_used_for_another(self):
        admin = self.start()
        uid, bob = self.join(BOB, admin)
        with mock.patch('cavok.typed.time.time', return_value=NOW):
            typed.save(self.app.store, uid, 'RJTJ', IRUMA)
            seen = lambda cookie: self.call('/api/tafs', cookie=cookie)[1]['stations']['RJTJ']['typed']
            self.assertEqual(typed.held(self.app.store, uid)['RJTJ']['rawTAF'], IRUMA)
            self.assertEqual(typed.held(self.app.store, 1), {})
        self.assertEqual(self.call('/api/tafs')[0], 401)
        self.assertIsNone(seen(admin))


if __name__ == '__main__':
    unittest.main()
