"""The upper air and the hazards in a video. Without the network."""
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from cavok import overhead, script, video
from tests.test_charts import bundle
from tests.test_documents import study, written

LEVEL = lambda ft, temp, rh: {'hpa': 700, 'ft': ft, 'temp_c': temp, 'rh': rh, 'wind_kt': 40, 'wind_dir': 270}
AREA = [(35.5, 139.8), (39.6, 140.2)]


def profile(shear=8, rh=90, showalter=4):
    return {'levels': [LEVEL(5000, 2, 90), LEVEL(9900, -8, rh), LEVEL(18300, -25, 90)], 'layers': [{'base_ft': 9900, 'top_ft': 18300, 'shear_kt': shear, 'ri': 2}], 'freezing_ft': 6000,
            'showalter': showalter, 'k_index': 5, 'inversions': [], 'cloud_base_ft': None, 'cruise': None, 'fraction': 0, 'time_jst': '12/22 08:00 JST'}


def pattern(trough=135, jet=36):
    return {'id': 'pattern', 'type': '', 'available': True, 'along': [{'t500_c': -30, 't500_change_12h': -1}, {'t500_c': -34, 't500_change_12h': -4.5}],
            'times': [{'time_jst': '12/22 09:00 JST', 'troughs': [{'line': [[46, trough], [30, trough]], 'east_kt': 25}], 'ridges': [{'line': [[46, 150], [30, 150]], 'east_kt': 20}], 'cold': [{'level': 500, 'temp_c': -30, 'line': [[37, 130], [37, 150]]}, {'level': 850, 'temp_c': -6, 'line': [[33, 130], [33, 150]]}], 'jets': [{'line': [[jet, 130], [jet, 150]], 'max_kt': 130}]}]}


def picture(cid, **more):
    return {'id': cid, 'name': cid, 'file': 'x.png', 'available': True, 'valid_jst': '12/22 09:00 JST', 'issued_jst': None, 'what': '図', 'credit': '', **more}


class Overhead(unittest.TestCase):
    def document(self, said=None, **more):
        made = bundle()
        facts = [f for f in made['facts'] if f['id'] not in ('upper', 'pattern', 'ground')] + [{'id': 'upper', 'type': '上空の予報', 'available': True, 'points': [profile(**more)]}, pattern()]
        charts = [picture('chart:upper-300', near=[{'id': 'chart:upper-300/1', 'name': '300hPa', 'file': 'n.png', 'marked': 'm.png'}]), picture('chart:forecast-vorticity'), picture('chart:forecast-500', near=[{'id': f'chart:forecast-500/{n}', 'name': 'x', 'file': f'{n}.png', 'marked': None} for n in (1, 2)]), picture('chart:sigwx')]
        return {**made, 'corners': AREA, 'facts': facts, 'charts': charts, 'collected_at': '2026-12-22T06:00:00+09:00', 'route_map': {'file': 'x.png', 'credit': ''}, 'result': {**written(made, []), 'study': said, 'by': None}}

    def test_the_pattern_is_told_from_the_forecast(self):
        said = ''.join(overhead.aloft(self.document()))
        for part in ('12/22 09:00 JSTの数値予報', '最大約130ktで', '経路を横切る見込みです', '気圧の谷は、日本海', '東へ約25ktで進む見込みです', '気圧の尾根は、', '東へ約20ktで進む見込みです'):
            self.assertIn(part, said)
        self.assertIn('経路の南側、約210NM', overhead.jet(pattern(jet=32)['times'][0]['jets'], AREA))
        self.assertIn('現れていません', overhead.trough(pattern(trough=170)['times'][0]['troughs'], AREA))
        self.assertIn('現れていません', overhead.jet([], AREA))

    def test_the_cold_and_the_moist_air_are_told_from_the_forecast(self):
        said = ''.join(overhead.air(self.document()))
        for part in ('500hPaの-30℃の線は、', '経路を横切る見込みです', '850hPaの-6℃の線は、経路の南側', '-34℃から-30℃', '最大4.5℃下がる見込みです'):
            self.assertIn(part, said)
        points = [{'fraction': f, 'levels': [LEVEL(9900, -8, rh)]} for f, rh in ((0, 40), (.25, 90), (.5, 95), (.75, 30), (1, 90))]
        document = {**self.document(), 'distance_nm': 400}
        document['facts'][-2]['points'] = points
        self.assertEqual(overhead.moist(document), ['700hPaの湿った域（気温と露点の差が3℃未満）は、出発地から約100〜200NMの区間と出発地から約400NMの付近にかかる見込みです。'])

    def test_the_hazards_are_told_from_the_forecast(self):
        found = overhead.hazards(self.document(shear=14, showalter=-1))
        self.assertIn('9,900ftからFL183', found['turbulence'])
        self.assertIn('目安を超えています', found['turbulence'])
        self.assertEqual(found['icing'], '気温が0℃から-20℃で湿った層が、約9,900ft付近にある見込みです。雲の中では、着氷の可能性があります。')
        self.assertIn('発達しやすい', found['convection'])
        calm = overhead.hazards(self.document(rh=40))
        self.assertIn('下回る見込みです', calm['turbulence'])
        self.assertIn('保証ではありません', calm['icing'])

    def test_the_study_comes_before_the_figures(self):
        listed = {c['id']: c for c in script.chapters(self.document(study('最初の文です。次の文です。')), 'standard')}
        self.assertEqual([c['file'] for c in listed['aloft']['charts']], ['m.png', 'x.png'])
        self.assertEqual([c['file'] for c in listed['air']['charts']], ['1.png', '2.png'])
        self.assertIn('乱気流については、最初の文です。', listed['hazards']['plain'])
        self.assertEqual(listed['hazards']['parts']['icing'], '最初の文です。次の文です。')
        self.assertTrue(any('ジェット気流の軸' in n for n in listed['aloft']['notes']))

    def test_the_length_and_the_shear_told_once(self):
        for said in (None, study()):
            for length, most in (('short', 120), ('standard', 300)):
                listed = script.chapters(self.document(said, shear=14), length)
                self.assertLessEqual(sum(c['seconds'] for c in listed), most)
                self.assertEqual([c['id'] for c in listed if c['id'] in ('aloft', 'air', 'hazards')], ['hazards'] if length == 'short' else ['aloft', 'air', 'hazards'])
                self.assertFalse(any('鉛直シアー' in t for c in listed if c['kind'] == 'route' for t in c['plain']))

    def test_a_short_video_with_notices_tells_it_with_the_route(self):
        with mock.patch.object(script, 'warnings', lambda *_: {'told': [], 'more': 1}):
            listed = {c['id']: c for c in script.chapters(self.document(study('乱れます。'), shear=14), 'short')}
        self.assertNotIn('hazards', listed)
        self.assertIn('乱気流: 乱れます。', listed['route']['notes'])
        self.assertTrue(any('鉛直シアー' in t for t in listed['route']['plain']))

    def test_the_notices_come_after_the_whole_weather(self):
        document = self.document(study())
        point = lambda title, *refs: {'level': 'warning', 'title': title, 'when': '', 'analysis': '', 'impact': '', 'check': '', 'attention_ids': [], 'facts': list(refs), 'charts': [], 'docs': []}
        document['result']['points'] = [point('滑走路の閉鎖', 'notam:H0001-26'), point('霧', 'judge:arrival', 'notam'), point('射撃', 'navwarn:26-1')]
        with mock.patch.object(script, 'warnings', lambda *_: {'told': [], 'more': 1}):
            standard, short = script.chapters(document, 'standard'), script.chapters(document, 'short')
            document['result']['points'] = document['result']['points'][:1]
            alone = script.chapters(document, 'short')
        ids = [c['id'] for c in standard]
        self.assertEqual(ids[:3] + ids[-6:], ['overview', 'aloft', 'air', 'airports', 'route', 'notams', 'point2', 'point3', 'summary'])
        self.assertEqual([(c['title'], c['number']) for c in standard if c['kind'] == 'point'], [('霧', (1, 3)), ('滑走路の閉鎖', (2, 3)), ('射撃', (3, 3))])
        self.assertEqual([c['id'] for c in short][-6:], ['points', 'airports', 'route', 'notams', 'points_notices', 'summary'])
        self.assertLessEqual(sum(c['seconds'] for c in short), 120)
        self.assertEqual([c['title'] for c in alone][-3:-1], ['航行警報', 'NOTAMと航行警報の注意点'])
        self.assertNotIn('注意すること', [c['title'] for c in alone])  # not told as if there were none

    def test_a_short_video_leaves_the_pattern_aloft_to_the_document(self):
        made = self.document({**study('乱れます。'), 'overview': '谷が通ります。', 'trough': {'text': '深い谷です。', 'charts': []}})
        listed = script.chapters(made, 'short')
        self.assertFalse(any('谷' in t for c in listed for t in c['plain'] + c['notes']))
        self.assertIn('上空の気圧配置は、資料で確かめてください。', listed[-1]['plain'][0])
        self.assertNotIn('上空の気圧配置', script.chapters(made, 'standard')[-1]['plain'][0])

    def test_the_slides_are_drawn(self):
        document = {**self.document(study('長い文です。' * 60)), 'voice_credit': '', 'script_credit': ''}
        with mock.patch.object(Path, 'read_bytes', lambda _: b'x'):
            for charts in (document['charts'], []):
                listed = script.chapters({**document, 'charts': charts}, 'standard')
                for i in (i for i, c in enumerate(listed) if c['id'] in ('aloft', 'hazards')):
                    ET.fromstring(video.slide(document, listed, i, Path('.')))


if __name__ == '__main__':
    unittest.main()
