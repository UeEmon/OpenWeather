"""The highs and lows of the surface chart: read from JMA's message, named by its map, and told in the video."""
import json
import math
import unittest
import urllib.error

from cavok import analysis, geo, pressure, script, speech, surface, waters

ROUTE = [(35.5, 139.8), (39.6, 140.2)]


def system(kind, where, direction, knots, said, pressure_hpa):
    return f"""<Item><Kind><Property><Type>{kind}</Type><CenterPart><e:Coordinate type="中心位置（度）">{where}/</e:Coordinate>
<e:Direction type="移動方向" unit="度（真方位）">{direction}</e:Direction><e:Speed description="{said}" type="移動速度" unit="km/h"></e:Speed>
<e:Speed type="移動速度" unit="ノット">{knots}</e:Speed><e:Pressure type="中心気圧" unit="hPa">{pressure_hpa}</e:Pressure></CenterPart></Property></Kind></Item>"""


def drawn(kind, points, hpa=''):
    where = '/'.join(f'{a:+.2f}{b:+.2f}' for a, b in points)
    part = 'IsobarPart' if hpa else 'CoordinatePart'
    return f'<Item><Kind><Property><Type>{kind}</Type><{part}><e:Pressure>{hpa}</e:Pressure><e:Line>{where}/</e:Line></{part}></Property></Kind></Item>'


def report(kind, when, *systems, status='通常'):
    return f"""<?xml version="1.0" encoding="UTF-8"?><Report xmlns="http://xml.kishou.go.jp/jmaxml1/"><Control><Status>{status}</Status></Control>
<Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/" xmlns:e="http://xml.kishou.go.jp/jmaxml1/elementBasis1/"><MeteorologicalInfos><MeteorologicalInfo>
<DateTime type="{kind}">{when}</DateTime><Item><Kind><Property><Type>等圧線</Type></Property></Kind></Item>{''.join(systems)}</MeteorologicalInfo></MeteorologicalInfos></Body></Report>""".encode()


NOW = report('実況', '2026-12-22T06:00:00+09:00', system('高気圧', '+47.85+094.58', '', '', 'ほとんど停滞', 1072),
             system('低気圧', '+43.00+147.46', 50, 30, '５５ｋｍ／ｈ', 972), system('低気圧', '+39.70+134.80', 90, '', 'ゆっくり', 1004))
AHEAD = report('予想　２４時間後', '2026-12-22T21:00:00+09:00', system('低気圧', '+38.00+142.00', '', '', '', 996))
NAME = '{}_0_Z__C_010000_{}_MET_CHT_JCIspas_JCP600x581_JRcolor_Tjmahp_image.png'
FILES = {
    pressure.LISTING: json.dumps({'near': {'now': [NAME.format('20261221230030', '20261221210000')], 'ft24': [NAME.format('20261221190000', '20261221120000')]}}).encode(),
    pressure.XML + 'data/20261221230100_0_VZSA50_010000.xml': NOW,
    pressure.XML + 'data/20261221190001_0_VZSF50_010000.xml': AHEAD,
    pressure.XML + 'feed/regular.xml': b'<id>https://x/data/20261221230100_0_VZSA50_010000.xml</id> data/20261221200000_0_VZSA50_010000.xml',
}


def web(url, files=FILES):
    if url not in files:
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
    return files[url]


MORNING, EVENING = 1797886800, 1797940800  # 06:00 and 21:00 on the 22nd in Japan


class Pressure(unittest.TestCase):
    def test_the_systems_are_read_nearest_first(self):
        fact = pressure.fact([(ROUTE, MORNING)], web)
        self.assertEqual([(c['time_jst'], c['forecast']) for c in fact['charts']], [('12/22 06:00 JST', False), ('12/22 21:00 JST', True)])
        self.assertEqual([(s['kind'], s['area'], s['pressure_hpa'], s['toward'], s['speed_kt'], s['moving']) for s in fact['charts'][0]['systems']],
                         [('低気圧', '日本海中部', 1004, '東', None, '東へゆっくり')])
        self.assertEqual((fact['charts'][0]['systems'][0]['where'], fact['charts'][0]['systems'][0]['why'], fact['charts'][0]['left_out']), ('経路の西約250NM', '経路から約250NM', 2))

    def kept(self, *parts, at=MORNING, route=ROUTE, kind='実況'):
        return [(s['kind'], s['why']) for s in pressure.read(report(kind, '2026-12-22T06:00:00+09:00', *parts), [(route, at)])['systems'] if s['why']]

    def test_a_centre_counts_where_it_will_be_at_the_time_of_the_flight(self):
        coming = system('低気圧', '+38.00+129.00', 90, 30, '５５ｋｍ／ｈ', 1000)  # 900 km west, 830 km on after 15 hours
        self.assertEqual(self.kept(coming), [])
        self.assertEqual(self.kept(coming, at=EVENING), [('低気圧', '経路から約120NM')])
        going = system('低気圧', '+38.00+142.00', 90, 30, '５５ｋｍ／ｈ', 1000)
        self.assertEqual((len(self.kept(going)), self.kept(going, at=EVENING)), (1, []))
        self.assertEqual([len(self.kept(system(k, '+38.00+148.00', '', '', '', 990))) for k in ('低気圧', '高気圧', '台風')], [0, 0, 1])

    def test_isobars_and_fronts_reach_farther_than_the_centre(self):
        ring = lambda west, east: drawn('等圧線', [(33, west), (33, (west + east) / 2), (33, east), (38, east), (43, east), (43, (west + east) / 2), (43, west), (38, west), (35, west), (33, west)])
        high, low = system('高気圧', '+38.00+148.00', '', '', '', 1030), system('低気圧', '+43.00+147.46', '', '', '', 980)
        self.assertEqual(self.kept(high, ring(139, 155)), [('高気圧', '経路が、この中心を囲む等圧線の中に入る')])
        self.assertEqual(self.kept(high, ring(143, 155)), [])
        self.assertEqual(self.kept(low, drawn('寒冷前線', [(43, 147.4), (40, 145), (37, 141)])), [('低気圧', 'この低気圧の前線が、経路の近くにかかる')])
        self.assertEqual(self.kept(low, drawn('寒冷前線', [(37, 141), (34, 138), (30, 132)])), [])  # another front
        self.assertEqual(self.kept(system('高気圧', '+38.00+165.00', '', '', '', 1030), ring(139, 170)), [])  # too far away in any case

    def test_a_forecast_chart_stands_beside_the_analysis(self):
        now, ahead = pressure.fact([(ROUTE, EVENING)], web)['charts']
        self.assertEqual((ahead['time_jst'], ahead['forecast'], ahead['systems'][0]['moving']), ('12/22 21:00 JST', True, None))
        self.assertFalse(now['forecast'])

    def test_what_cannot_be_read_is_said(self):
        for get in (lambda url: b'{}', lambda url: web(url) if 'VZSA50' not in url else report('実況', '2026-12-22T06:00:00+09:00', status='訓練')):
            with self.assertLogs(level='WARNING'):
                fact = pressure.fact([(ROUTE, MORNING)], get)
            self.assertFalse(fact['available'])
            self.assertEqual(pressure.told({'facts': [fact]}), [])

    def test_the_video_tells_place_pressure_and_movement(self):
        told = pressure.told({'facts': [pressure.fact([(ROUTE, EVENING)], web)]})
        self.assertEqual([c['forecast'] for c, _ in told], [False, True])
        said = [t for _, sentences in told for t in sentences]
        self.assertEqual(said, ['12/22 06:00 JSTの地上天気図では、日本海中部に、中心の気圧が1004hPaの低気圧があり、東へゆっくり進んでいます。',
                                '12/22 21:00 JSTの予想図までの変化です。', '日本海中部の低気圧は、約15時間で東南東へ約700km進んで三陸沖に移る見込みです。中心の気圧は、8hPa下がって996hPaになる見込みです。'])
        moving = '千島近海に、中心の気圧が972hPaの低気圧があり、北東へ30ktで進んでいます。'
        self.assertEqual(speech.spoken(moving), 'チシマ近海に、中心の気圧がキュウヒャクナナジュウニヘクトパスカルの低気圧があり、北東へサンジュウノットで進んでいます。')
        self.assertEqual(script.tokenised({'id': 'w', 'plain': [moving], 'notes': []})[0], ['千島近海に、中心の気圧が{{w_1}}の低気圧があり、北東へ{{w_2}}で進んでいます。'])

    def test_no_centre_that_matters_is_told(self):
        fact = pressure.fact([([(26.2, 127.6), (24.8, 125.3)], MORNING)], web)
        self.assertEqual([s for _, s in pressure.told({'facts': [fact]})], [['12/22 06:00 JSTの地上天気図では、この飛行に影響する範囲に、高気圧と低気圧の中心はありません。'], ['12/22 21:00 JSTの予想図では、経路の近くに、高気圧と低気圧の中心と前線はない見込みです。']])

    def charts(self, now, ahead, at=EVENING, route=ROUTE):
        """The fact and the sentences for these parts of the analysis and of the chart 15 hours later."""
        files = {**FILES, pressure.XML + 'data/20261221230100_0_VZSA50_010000.xml': report('実況', '2026-12-22T06:00:00+09:00', *now), pressure.XML + 'data/20261221190001_0_VZSF50_010000.xml': report('予想　２４時間後', '2026-12-22T21:00:00+09:00', *ahead)}
        fact = pressure.fact([(geo.densify(route), at)], lambda url: web(url, files))
        self.assertTrue(fact['available'])
        json.dumps(fact)
        return fact

    def test_a_front_is_told_with_its_low_and_what_it_moves_over(self):
        low = lambda where, hpa: system('低気圧', where, 90, 25, '４５ｋｍ／ｈ', hpa)
        down = lambda lon: [(42 - n / 5, lon) for n in range(50)]
        fact = self.charts([low('+42.00+134.50', 1000), drawn('寒冷前線', down(134.5))], [low('+42.00+145.00', 990), drawn('寒冷前線', down(145))])
        front = fact['charts'][0]['fronts'][0]
        self.assertEqual((front['kind'], front['where'], front['low']), ('寒冷前線', '経路の西約260NM', '日本海中部の低気圧'))
        change = fact['changes'][0]
        self.assertEqual((change['hours'], change['fronts'][0]['passes']), (15, ['出発地', '経路の中ほど', '到着地']))
        self.assertIn('通過する計算です', change['fronts'][0]['text'])
        self.assertEqual((change['systems'][0]['hpa_change'], change['systems'][0]['toward']), (-10, '東'))
        said = [t for _, sentences in pressure.told({'facts': [fact]}) for t in sentences]
        self.assertTrue(any('から伸びる寒冷前線が、' in t for t in said), said)

    def test_fronts_that_go_on_from_an_occluded_one_belong_to_its_low(self):
        occluded, cold, warm, other = [(45, 150), (43, 153)], [(43, 153.1), (35, 148)], [(42.9, 153), (40, 160)], [(30, 130), (30, 140)]
        self.assertEqual(surface.owners([cold, occluded, warm, other], [(45, 150), (20, 120)]), [0, 0, 0, None])

    def test_where_a_front_crosses_the_route(self):
        across = [(37.5, 135), (37.5, 145)]
        lies = surface.lies(across, [(geo.densify(ROUTE), 0)], [''])
        self.assertEqual((lies['km'], lies['where']), (0, '経路を横切る（出発地から約120NMの所）'))
        self.assertIsNone(surface.crossing(geo.densify(ROUTE), [(37.5, 141), (37.5, 145)]))
        self.assertEqual(surface.passes([(38, 138)] * 3, [(38, 138)] * 3, [('到着地', (39, 140))]), [])

    def test_the_spacing_of_the_isobars_gives_the_wind_above_the_surface(self):
        # Straight isobars from south to north, 4 hPa for every 2 degrees of longitude, lower in the east.
        lines = [(1020 - 2 * n, [(lat / 4, 134 + n) for lat in range(120, 180)]) for n in range(0, 13, 2)]
        s = surface.spacing((37.5, 140), lines)
        km = 2 * 111.2 * math.cos(math.radians(37.5))
        self.assertAlmostEqual(s['interval_km'], km, delta=6)
        self.assertEqual((s['pressure_hpa'], s['lower'], s['wind_from']), (1008, '東', '北'))
        self.assertAlmostEqual(s['geostrophic_kt'], 400 / (km * 1000) / 1.25 / (2 * 7.292e-5 * math.sin(math.radians(37.5))) * 1.944, delta=3)
        self.assertIsNone(surface.spacing((37.5, 140), lines[:1]))  # one isobar tells no gradient
        self.assertIsNone(surface.spacing((10, 100), lines))

    def test_isobars_that_close_up_until_the_forecast_are_told(self):
        lines = lambda step: [drawn('等圧線', [(lat / 4, 130 + n * step) for lat in range(120, 180)], 1020 - 4 * n) for n in range(int(20 / step))]
        fact = self.charts(lines(4), lines(2))
        self.assertTrue(all('狭まり、気圧の傾きが強まる見込みです' in g['text'] for g in fact['changes'][0]['gradient']), fact['changes'])
        self.assertIn('等圧線の間隔は', ''.join(t for _, said in pressure.told({'facts': [fact]}, 1, 1) for t in said))

    def test_what_has_no_counterpart_is_not_called_the_same(self):
        fact = self.charts([system('高気圧', '+38.00+138.00', '', '', '', 1030)], [system('低気圧', '+38.00+138.00', '', '', '', 1000)])
        self.assertEqual([c['text'] for c in fact['changes'][0]['systems']], ['日本海中部の高気圧（1030hPa）は、予想図に対応する中心がありません。', '予想図では、日本海中部に低気圧（1000hPa）がある見込みです。実況図に対応する中心はありません。'])

    def test_the_passages_follow_the_fronts_near_the_route(self):
        class Library:
            headed = staticmethod(lambda sid, headings: [{'id': f'{sid} {h}'} for h in headings])
            search = staticmethod(lambda queries, limit, rules: [{'id': queries[0]}])
        fact = lambda *kinds: {'id': 'pressure', 'available': True, 'charts': [{'fronts': [{'kind': k} for k in kinds]}], 'changes': []}
        topics = lambda *kinds: list(dict.fromkeys(t for t, _ in analysis.on_surface(Library, {'facts': [fact(*kinds)]})))
        self.assertEqual(topics(), ['前線と気圧配置', '等圧線の間隔と風'])
        self.assertEqual(topics('寒冷前線'), ['前線と気圧配置', '等圧線の間隔と風', '寒冷前線'])
        self.assertEqual(analysis.on_surface(Library, {'facts': [{'id': 'pressure', 'available': False}]}), [])

    def test_positions_are_named_as_jma_does(self):
        for lat, lon, name in ((44, 138, '日本海北部'), (40, 135, '日本海中部'), (37, 131.5, '日本海西部'), (31, 133.5, '四国の南'), (36, 144, '関東の東'), (36, 150, '日本の東'), (36, 160, '日本のはるか東'),
                               (55, 150, 'オホーツク海'), (36, 123, '黄海'), (45, 125, '中国東北区付近'), (30, 115, '華中付近'), (40, -175, 'アリューシャンの南'), (15, 145, 'マリアナ諸島付近'), (0, 0, None)):
            self.assertEqual(waters.name(lat, lon), name, (lat, lon))


if __name__ == '__main__':
    unittest.main()
