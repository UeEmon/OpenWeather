"""The highs and lows of the surface chart: read from JMA's message, named by its map, and told in the video."""
import json
import unittest
import urllib.error

from cavok import pressure, script, speech, waters

ROUTE = [(35.5, 139.8), (39.6, 140.2)]


def system(kind, where, direction, knots, said, pressure_hpa):
    return f"""<Item><Kind><Property><Type>{kind}</Type><CenterPart><e:Coordinate type="中心位置（度）">{where}/</e:Coordinate>
<e:Direction type="移動方向" unit="度（真方位）">{direction}</e:Direction><e:Speed description="{said}" type="移動速度" unit="km/h"></e:Speed>
<e:Speed type="移動速度" unit="ノット">{knots}</e:Speed><e:Pressure type="中心気圧" unit="hPa">{pressure_hpa}</e:Pressure></CenterPart></Property></Kind></Item>"""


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


def web(url):
    if url not in FILES:
        raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
    return FILES[url]


MORNING, EVENING = 1797886800, 1797940800  # 06:00 and 21:00 on the 22nd in Japan


class Pressure(unittest.TestCase):
    def test_the_systems_are_read_nearest_first(self):
        fact = pressure.fact(ROUTE, [MORNING], web)
        self.assertEqual([(c['time_jst'], c['forecast']) for c in fact['charts']], [('12/22 06:00 JST', False)])
        self.assertEqual([(s['kind'], s['area'], s['pressure_hpa'], s['toward'], s['speed_kt'], s['moving']) for s in fact['charts'][0]['systems']],
                         [('低気圧', '日本海中部', 1004, '東', None, '東へゆっくり'), ('低気圧', '千島近海', 972, '北東', 30, '北東へ30kt'), ('高気圧', 'モンゴル付近', 1072, None, None, 'ほとんど停滞')])
        self.assertEqual(fact['charts'][0]['systems'][1]['where'], '経路の北東約700km')

    def test_a_forecast_chart_nearer_to_the_flight_is_added(self):
        now, ahead = pressure.fact(ROUTE, [EVENING], web)['charts']
        self.assertEqual((ahead['time_jst'], ahead['forecast'], ahead['systems'][0]['moving']), ('12/22 21:00 JST', True, None))
        self.assertFalse(now['forecast'])

    def test_what_cannot_be_read_is_said(self):
        for get in (lambda url: b'{}', lambda url: web(url) if 'VZSA50' not in url else report('実況', '2026-12-22T06:00:00+09:00', status='訓練')):
            with self.assertLogs(level='WARNING'):
                fact = pressure.fact(ROUTE, [MORNING], get)
            self.assertFalse(fact['available'])
            self.assertEqual(pressure.told({'facts': [fact]}), [])

    def test_the_video_tells_place_pressure_and_movement(self):
        said = pressure.told({'facts': [pressure.fact(ROUTE, [EVENING], web)]})
        self.assertEqual(said, ['12/22 06:00 JSTの地上天気図では、日本海中部に、中心の気圧が1004hPaの低気圧があり、東へゆっくり進んでいます。',
                                '千島近海に、中心の気圧が972hPaの低気圧があり、北東へ30ktで進んでいます。', 'モンゴル付近に、中心の気圧が1072hPaの高気圧があり、ほとんど停滞しています。',
                                '12/22 21:00 JSTの予想図では、三陸沖に、中心の気圧が996hPaの低気圧があります。'])
        self.assertEqual(speech.spoken(said[1]), 'チシマ近海に、中心の気圧がキュウヒャクナナジュウフタヘクトパスカルの低気圧があり、北東へサンジュウノットで進んでいます。')
        self.assertEqual(script.tokenised({'id': 'w', 'plain': [said[1]], 'notes': []})[0], ['千島近海に、中心の気圧が{{w_1}}の低気圧があり、北東へ{{w_2}}で進んでいます。'])

    def test_positions_are_named_as_jma_does(self):
        for lat, lon, name in ((44, 138, '日本海北部'), (40, 135, '日本海中部'), (37, 131.5, '日本海西部'), (31, 133.5, '四国の南'), (36, 144, '関東の東'), (36, 150, '日本の東'), (36, 160, '日本のはるか東'),
                               (55, 150, 'オホーツク海'), (36, 123, '黄海'), (45, 125, '中国東北区付近'), (30, 115, '華中付近'), (40, -175, 'アリューシャンの南'), (15, 145, 'マリアナ諸島付近'), (0, 0, None)):
            self.assertEqual(waters.name(lat, lon), name, (lat, lon))


if __name__ == '__main__':
    unittest.main()
