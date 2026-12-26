import unittest
from pathlib import Path

from cavok import analysis, taf, units


class Wind(unittest.TestCase):
    def test_a_direction_has_three_digits_and_north_is_360(self):
        wind = lambda d, kt: taf.describe({'wind': {'dir': d, 'speed_kt': kt, 'gust_kt': None}}, full=False)
        self.assertEqual([wind(10, 8), wind(0, 5), wind(360, 5), wind(0, 0), wind('VRB', 3)], ['010°8kt', '360°5kt', '360°5kt', '静穏', '風向不定3kt'])
        self.assertEqual(taf.describe({'wind_shear': {'height_ft': 2000, 'dir': 90, 'speed_kt': 40}}, full=False), 'WS 2000ft 090°40kt')

    def test_speeds_become_knots(self):
        for written, wanted in (('最大風速25m/s', '最大風速49kt'), ('海上で15〜20m/s', '海上で29〜39kt'), ('２５ｍ／ｓの風', '49ktの風'), ('風速18メートル', '風速35kt'), ('秒速10メートル', '19kt'),
                                ('49kt（25m/s）', '49kt'), ('25m/s（約49kt）', '49kt'), ('10.5 m/s', '20kt'), ('毎秒20mの風', '39ktの風'),
                                ('時速40kmで東へ進む', '22ktで東へ進む'), ('東へ約35km/h', '東へ約19kt'), ('時速約50キロで北上', '約27ktで北上'), ('毎時20〜30キロ', '11〜16kt'), ('60mph', '52kt'), ('20kt（37km/h）', '20kt')):
            self.assertEqual(units.in_knots(written), wanted)

    def test_distances_of_the_route_become_nautical_miles(self):
        for written, wanted in (('経路の北西約600kmに低気圧がある。', '経路の北西約320NMに低気圧がある。'), ('出発地から約300〜500kmの区間', '出発地から約160〜270NMの区間'), ('出発地から300km〜500km', '出発地から160〜270NM'),
                                ('経路の50km以内に降水', '経路の27NM以内に降水'), ('経路から約270NM（500km）の寒冷前線', '経路から約270NMの寒冷前線'), ('経路の全長は1,080km', '経路の全長は580NM')):
            self.assertEqual(units.house_style(written), wanted)

    def test_the_visibility_and_other_distances_stay_in_km(self):
        for text in ('到着地の視程は10km以上', '到着地は10km以上、もや5km', '経路上の視程は5km', '等圧線の間隔は約210km', '低気圧は東へ約900km進む', '到着地から最寄りの空港は約40km', '到着地から約40km離れた最寄りの空港', '40km先'):
            self.assertEqual(units.house_style(text), text)

    def test_other_figures_stay(self):
        for text in ('視程2000m', '波の高さ4メートル', '高度300mで風速30kt', '1m/sは約1.94kt', '1時間に30mm/hの雨', '40km先', '1km/hは0.54kt', '30kt（最大45kt）', '積雪10m、視程800m'):
            self.assertEqual(units.in_knots(text), text)

    def test_altitudes_are_feet_below_14000_and_flight_levels_above(self):
        self.assertEqual([units.feet(f) for f in (9500, 13900, 14000, 24000)], ['9,500ft', '13,900ft', 'FL140', 'FL240'])
        for written, wanted in (('24,000ftの風', 'FL240の風'), ('約24000フィート', '約FL240'), ('10,000〜26,000ft', '10,000ft〜FL260'), ('10,000ftから26,000ft', '10,000ftからFL260'), ('18,000〜24,000ftで', 'FL180〜FL240で'),
                                ('FL090付近', '9,000ft付近'), ('FL100/380の着氷', '10,000ft〜FL380の着氷'), ('FL100〜FL240', '10,000ft〜FL240'), ('FL050から100', '5,000ftから10,000ft'), ('14,000ftと13,000ft', 'FL140と13,000ft')):
            self.assertEqual(units.by_altimeter(written), wanted)
        for text in ('FL350', 'FL200/380', 'FL200〜FL240', '5,000〜10,000ft', '鉛直シアーは17kt/1,000ft', 'シーリング20,000ft', '雲底は約25,000ft', 'BKN200（20,000ft）', '層の厚さは15,000ft',
                     '平均海面から14,000フィート未満ではQNHを使う', '航空法施行規則は29,000ft以上について定める', 'FL350から100kt', '視程8,000m'):
            self.assertEqual(units.by_altimeter(text), text)
        self.assertEqual(units.house_style(['計画高度24,000ftの風は25m/s']), ['計画高度FL240の風は49kt'])

    def test_the_lowest_condition_is_never_called_the_worst(self):
        self.assertEqual(units.house_style({'summary': ['予定時刻は最悪IMC'], 'facts': []}), {'summary': ['予定時刻は最低IMC'], 'facts': []})

    def test_the_text_for_the_ai_is_in_knots(self):
        chart = {'id': 'c', 'name': '短期予報解説資料', 'available': True, 'valid_jst': None, 'issued_jst': '1/1', 'gap_hours': None, 'what': '', 'how': '', 'text': '沿岸で20m/sの風', 'file': 'x'}
        self.assertIn('沿岸で39ktの風', analysis.chart_parts([chart], Path('.'), Path('.'))[0])


if __name__ == '__main__':
    unittest.main()
