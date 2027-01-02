"""The figures of an AI's text against the data: what is wrong is found, what is right or cannot be judged is left alone."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cavok import analysis, flight, forecaster, grounding, pressure, providers, upper
from tests.samples import PLAN, at, datasets, iso, png, upper_air
from tests.test_charts import offline
from tests.test_documents import study, written
from tests.test_pressure import MORNING, ROUTE, report, system, web


def typhoon():
    """One message with a typhoon south-west of the route."""
    fact = {'id': 'pressure', 'type': '地上天気図の解析', 'available': True, 'changes': [], 'note': ''}
    read = pressure.read(report('実況', '2026-12-22T06:00:00+09:00', system('台風', '+32.00+136.00', 45, 25, '４５ｋｍ／ｈ', 965)), [(ROUTE, MORNING)])
    return {**fact, 'charts': [{**{k: read[k] for k in ('time', 'time_jst', 'forecast')}, 'systems': [{**s, 'toward': '北東'} for s in read['systems']], 'fronts': [], 'gradient': []}]}


def flown(surface=None):
    """Haneda to Akita with reports of its own, the surface chart of test_pressure and 110 kt from the west at FL240."""
    held = datasets()
    held['metar']['latest']['RJTT'].update(rawOb='METAR RJTT 220400Z 34018G30KT 9999 FEW030 12/03 Q1013', temp=12, dewp=3, wspd=18, wgst=30, wdir=340)
    with mock.patch.object(upper, 'fetch', side_effect=lambda *_: upper_air()), mock.patch.object(pressure, 'fact', side_effect=lambda ways, get: copy.deepcopy(surface) if surface else real(ways, web)):
        return flight.gather(held.get, flight.validate(PLAN), offline)


real = pressure.fact


class Comparing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = flown()
        cls.data = grounding.Data(cls.bundle)

    def found(self, text, **more):
        return [(i['problem'], i['sure']) for i in grounding.examine(text, self.data, **more)]

    def test_what_is_right_or_cannot_be_judged_is_left_alone(self):
        for text in ('羽田の13:00の観測では、340°18ktで、最大30ktの突風があり、気温は12℃でした。', '羽田の視程は10km以上で、雲底は3,000ftです。',
                     '秋田は到着予定時刻の15:00にVMCで、視程8,000m、シーリング3,000ftの見込みです。', '秋田は19:00以降、一時的に視程3,000mのIMCとなる見込みです。',
                     '視程5,000m未満か雲高1,000ft未満をIMCとする目安です。', '秋田がIMCになる予報はありません。',
                     '日本海中部に1004hPaの低気圧があり、東へゆっくり進んでいます。', '低気圧は三陸沖に移り、996hPaになる見込みです。', '1012hPaの等圧線が低気圧の南にあります。', '500hPaの天気図では、低気圧の西に谷があります。',
                     '到着が1時間遅れて16:00になっても、VMCの見込みです。', '離陸後の14:20ごろに通過します。', '例えば、台風の中心気圧が935hPaのときは、風が強くなります。',
                     '図ではおよそ-42℃の寒気があります。', '気温が0℃から-20℃の層では着氷に注意します。', '羽田の気温は5℃下がる見込みです。', '羽田の上空3,000ftでは、風が10ktです。', ''):
            self.assertEqual(self.found(text), [], text)

    def test_what_the_data_contradicts_is_found_with_the_right_value(self):
        for text, right in (('羽田の13:00の観測では、340°38ktでした。', '18kt'), ('羽田の気温は25℃でした。', '12℃'), ('秋田は視程1,200mの見込みです。', '3,000m'), ('秋田のシーリングは700ftの見込みです。', '3,000ft'),
                            ('羽田の観測はIMCでした。', 'VMC'), ('秋田は到着予定時刻にIMCの見込みです。', 'VMC'), ('秋田は到着予定時刻の18:00にVMCの見込みです。', '15:00'),
                            ('日本海中部に982hPaの低気圧があります。', '1004hPa'), ('東シナ海に1004hPaの低気圧があります。', '日本海中部'), ('1004hPaの低気圧は、西へ進んでいます。', '東'), ('1004hPaの低気圧は経路の東にあります。', '西'),
                            ('台風の中心気圧は950hPaです。', '台風はありません'), ('22:47に通過します。', 'どのデータ')):
            problems = self.found(text)
            self.assertTrue(problems and problems[0][1] and right in problems[0][0], (text, problems))

    def test_what_is_in_no_data_is_only_asked_about(self):
        self.assertEqual([sure for _, sure in self.found('経路では280ktの風が吹きます。-63℃の寒気があります。')], [False, False])
        self.assertEqual(self.found('ジェット気流の軸は280ktです。', reading=True), [])  # of a chart: nobody else has the value

    def test_a_chart_of_an_airport_has_figures_of_its_own_but_not_for_the_scheduled_time(self):
        sure = lambda text: [s for _, s in self.found(text, reading=True)]
        self.assertEqual((sure('秋田の時系列予報では、風速55ktの時間帯があります。'), sure('秋田の時系列予報では、予定時刻の風速は55ktです。')), ([False], [True]))

    def test_a_later_low_visibility_is_not_that_of_the_arrival(self):
        for text in ('到着時に視程3,000mまで低下する可能性があります。', '到着時にIMCとなる可能性があります。', '秋田到着時刻の15:00に視程3,000mとなる見込みです。'):
            self.assertTrue(any(s for _, s in self.found(text)), text)
        for text in ('到着後に視程3,000mまで低下します。', '到着時は視程8,000mの見込みです。', '到着時にVMCの見込みです。', '到着が遅れて19:00の到着時には視程3,000mとなる見込みです。', '到着時にIMCとなる予報ではありません。'):
            self.assertEqual(self.found(text), [], text)

    def test_a_text_about_one_airport_need_not_name_it(self):
        self.assertFalse(self.found('風は38ktの見込みです。')[0][1])
        self.assertTrue(self.found('風は38ktの見込みです。', role='arrival')[0][1])

    def test_head_and_tail_wind_are_computed(self):
        points = [{'fraction': i / 8, 'cruise': {'wind_dir': 360 if i < 4 else 180, 'wind_kt': 50}} for i in range(9)]
        found = flight.wind_along(points, [(30, 140), (40, 140)])
        self.assertEqual([(s['kind'], s['kt'], s['from_nm']) for s in found['sections']], [('向かい風', 50, 0), ('向かい風', 17, 150), ('追い風', 50, 300), ('追い風', 50, 450)])
        across = flight.wind_along([{**p, 'cruise': {'wind_dir': 270, 'wind_kt': 40}} for p in points], [(30, 140), (40, 140)])
        self.assertEqual((across['mean_tailwind_kt'], across['sections'][0]['kind'], across['sections'][0]['cross_from'], across['sections'][0]['cross_kt']), (0, '弱い', '左', 40))
        self.assertIsNone(flight.wind_along([{**p, 'cruise': None} for p in points], [(30, 140), (40, 140)]))
        bundle = copy.deepcopy(self.bundle)
        next(f for f in bundle['facts'] if f['id'] == 'upper')['wind_along'] = {'mean_tailwind_kt': -40, 'sections': [{'kind': '向かい風', 'kt': 40, 'cross_kt': 5}] * 4}
        data = grounding.Data(bundle)
        said = lambda text: [i['problem'] for i in grounding.examine(text, data)]
        self.assertEqual((said('FL240では40ktの向かい風です。'), said('滑走路では追い風になります。')), ([], []))
        self.assertIn('向かい風', said('FL240では追い風となる見込みです。')[0])
        self.assertIn('90kt', said('向かい風の成分は90ktです。')[0])

    def test_the_jet_and_the_freezing_level_as_the_model_has_them(self):
        bundle = copy.deepcopy(self.bundle)
        next(f for f in bundle['facts'] if f['id'] == 'pattern')['jet_to_route'] = {'time_jst': 'x', 'text': '300hPaのジェット気流の軸は、最大約190ktで、経路の南側、約110NMにある見込みです。'}
        for p in next(f for f in bundle['facts'] if f['id'] == 'upper')['points']:
            p['freezing_ft'] = 2000
        data = grounding.Data(bundle)
        said = lambda text: [i['problem'] for i in grounding.examine(text, data)]
        for text in ('ジェット気流の軸は経路の南側にあります。', '経路はジェット軸の北側を通ります。', '0℃の高度は約2,000ftです。', '経路の0℃線は1,500ftから3,000ftです。', '予想図では、ジェット軸の南側で並以上の乱気流が予想されています。'):
            self.assertEqual(said(text), [], text)
        for text in ('ジェット気流の軸は経路の北側に位置しています。', '飛行経路はジェット軸の南側を通ります。', '0℃線は10,000ft付近にあります。'):
            self.assertEqual(len(said(text)), 1, text)

    def test_ten_kilometres_are_not_given_to_the_ai_as_six(self):
        decoded = json.loads(analysis.data_part(self.bundle, [], []))['facts'][0]['decoded']
        self.assertEqual((decoded['visibility'], 'visib' in decoded), ('10,000m以上', False))

    def test_airports_as_seen_from_a_typhoon(self):
        bundle = flown(typhoon())
        centre = next(f for f in bundle['facts'] if f['id'] == 'pressure')['charts'][0]['systems'][0]
        self.assertEqual([(a['name'], a['direction']) for a in centre['airports']], [('羽田', '北東'), ('秋田', '北北東')])
        data = grounding.Data(bundle)
        self.assertEqual(grounding.examine('羽田は台風の北東側に入ります。', data), [])
        self.assertIn('北東', grounding.examine('羽田は台風の西側に入ります。', data)[0]['problem'])


class Document(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / 'a.png').write_bytes(png())
        self.bundle = flown()
        self.charts = [{'id': 'chart:' + n, 'name': '図', 'available': True, 'file': 'a.png', 'valid_jst': None, 'issued_jst': 'x', 'gap_hours': None, 'what': '', 'how': '等圧線を見ます。'} for n in 'ab']
        self.airports = [{'role': 'arrival', 'explanation': '秋田は一時的にIMCとなる見込みです。', 'facts': []}]

    def text(self, **change):
        return written(self.bundle, self.charts, **{'airports': copy.deepcopy(self.airports), **change})

    def test_wrong_sentences_are_taken_out_and_gaps_are_filled(self):
        result = self.text(headline='秋田の風は95ktの見込みです。', summary=['羽田はVMCです。羽田の気温は30℃です。', '秋田は視程100mです。'],
                           study=study('解析', ()) | {'surface': {'text': '低気圧の中心は960hPaです。', 'charts': []}})
        done = grounding.mend(result, self.bundle, self.charts)
        self.assertEqual((result['summary'], len(done['cut'])), (['羽田はVMCです。'], 4))
        self.assertTrue(result['headline'] and '95kt' not in result['headline'])
        self.assertEqual(result['study']['surface']['text'], grounding.GONE)
        self.assertTrue(analysis.verify(result, self.bundle, self.charts))

    def test_what_a_reader_has_to_know_is_added(self):
        judged = next(f for f in self.bundle['facts'] if f['id'] == 'judge:arrival')
        judged['temporary_changes'][0]['given'].update(wind={'dir': 300, 'speed_kt': 20, 'gust_kt': 35}, weather='TSRA')
        result = self.text(airports=[])
        done = grounding.mend(result, self.bundle, self.charts)
        self.assertEqual([a['what'] for a in done['added']], ['秋田の予定時刻の予報', '秋田の突風', '秋田の雷・積乱雲', '秋田のIMCの時間帯'])
        told = result['airports'][0]
        self.assertEqual((told['role'], '35kt' in told['explanation'], '22日19:00〜23日03:00' in told['explanation']), ('arrival', True, True))
        self.assertEqual(grounding.mend(result, self.bundle, self.charts), {'cut': [], 'added': [], 'unsure': []})  # what was added is right itself
        storm = flown(typhoon())
        result = written(storm, self.charts)
        self.assertEqual([a['what'] for a in grounding.mend(result, storm, self.charts)['added'] if '台風' in a['what']], ['台風の位置と気圧'])
        self.assertIn('965hPaの台風', result['study']['surface']['text'])

    def test_the_forecast_for_the_scheduled_time_is_never_lost(self):
        cut = [{'role': 'arrival', 'explanation': '観測はVMCです。予定時刻には風290°55ktの見込みです。', 'facts': []}]
        result = self.text(airports=cut)
        done = grounding.mend(result, self.bundle, self.charts)
        self.assertEqual(len(done['cut']), 1)
        told = next(a for a in result['airports'] if a['role'] == 'arrival')['explanation']
        self.assertTrue('予定時刻の15:00に' in told and '8000m' in told and '55kt' not in told, told)

    def test_only_the_gust_itself_counts_as_told(self):
        judged = next(f for f in self.bundle['facts'] if f['id'] == 'judge:arrival')
        judged['temporary_changes'][0]['given'].update(wind={'dir': 300, 'speed_kt': 20, 'gust_kt': 35})
        for words, missing in (('一時的に最大35ktの風が吹く見込みです。', False), ('上空では最大110ktの西風が吹きます。', True)):
            result = self.text(airports=[], summary=['秋田では、' + words])
            self.assertEqual('秋田の突風' in [o['what'] for o in grounding.left_out(result, self.bundle)], missing, words)

    def analyse(self, texts, provider='claude', checker=None):
        calls, texts = [], iter(texts)

        def generate(who, system, parts, *rest, **how):
            if rest[1] == 'chart_reading':
                return {'charts': []}, 'm'
            calls.append(parts[-1])
            return ({'issues': []} if who == 'gemini' else next(texts)), 'm'
        return (*analysis.analyse(provider, checker, self.bundle, self.charts, [], self.folder, generate=generate), calls)

    def test_the_ai_gets_the_right_value_and_what_stays_wrong_is_not_shown(self):
        wrong = lambda: self.text(headline='羽田の気温は30℃です。')
        result, _, calls = self.analyse([wrong(), self.text(headline='羽田の気温は12℃です。')], checker='gemini')
        self.assertEqual((len(calls), result['headline'], result['by']['values']['cut']), (4, '羽田の気温は12℃です。', []))
        self.assertIn('ある値: 3℃・12℃', calls[2])
        result, _, calls = self.analyse([wrong(), wrong()])
        self.assertEqual((len(calls), [c['sentence'] for c in result['by']['values']['cut']]), (2, ['羽田の気温は30℃です。']))
        self.assertNotIn('30℃', result['headline'])

    def test_only_the_own_ai_writes_again_for_what_is_unsure(self):
        doubt = self.text(headline='経路では280ktの風が吹きます。')
        self.assertEqual(len(self.analyse([doubt])[2]), 1)
        result, _, calls = self.analyse([doubt, doubt], provider='inhouse')
        self.assertEqual((len(calls), result['headline'], len(result['by']['values']['unsure'])), (2, doubt['headline'], 1))

    def test_only_the_broken_parts_of_a_text_are_replaced(self):
        broken = self.text(headline='RJOOへ向かいます。', charts=[{'id': 'chart:a', 'finding': '見える', 'impact': ''}], points=[], study=study() | {'jet': {'text': 'The jet stream lies south of the route with strong winds.', 'charts': []}})
        with self.assertLogs(level='WARNING'):
            result = self.analyse([copy.deepcopy(broken), copy.deepcopy(broken)])[0]
        self.assertEqual((result['study']['sky']['text'], result['charts'][0]['finding']), ('解析', '見える'))
        self.assertIn('等圧線を見ます', result['charts'][1]['finding'])
        self.assertNotIn('The jet', result['study']['jet']['text'])
        self.assertNotIn('RJOO', result['headline'])
        self.assertTrue(result['points'])
        with self.assertRaises(analysis.AnalysisError):  # next to nothing is left of it
            self.analyse([self.text(charts=[], study=study(' '))] * 2)


class Answers(unittest.TestCase):
    def setUp(self):
        self.bundle = flown()

    def put(self, text, second=None, heard=''):
        asked = []

        def again(issues):
            asked.append(issues)
            if second is None:
                raise OSError
            return second
        return (*forecaster.put_right(text, self.bundle, [], heard, again), asked)

    def test_an_answer_is_compared_before_it_stays(self):
        good = '羽田の風は340°18ktです。[metar:RJTT] 秋田はVMCです。'
        self.assertEqual(self.put(good), (good, {'cut': [], 'rewritten': False}, []))
        bad = '羽田の風は340°58ktです。[metar:RJTT] 秋田はVMCです。'
        text, done, asked = self.put(bad, good)
        self.assertEqual((text, done), (good, {'cut': [], 'rewritten': True}))
        self.assertIn('18kt', asked[0][0]['problem'])
        for second in (bad, None):
            if second is None:
                with self.assertLogs(level='WARNING'):
                    text, done, _ = self.put(bad, second)
            else:
                text, done, _ = self.put(bad, second)
            self.assertEqual((text, len(done['cut'])), ('秋田はVMCです。', 1))
        self.assertIn('作れませんでした', self.put('羽田の風は340°58ktです。', '羽田の風は340°58ktです。')[0])

    def test_figures_of_the_question_may_be_taken_up(self):
        text = '低気圧が22:47に近づくかは、読み取れません。'
        self.assertEqual(self.put(text, heard='22:47の天気は？')[0], text)


if __name__ == '__main__':
    unittest.main()
