"""The clouds and the rain along the route, read from tiles, and the zooms at which JMA has such tiles."""
import json
import struct
import unittest
import zlib

from cavok import geo, mapsvg, sky

ROUTE = geo.densify([(35.5, 139.8), (39.6, 140.2)])
BASE = 'https://x/'
NOWC, SAT = BASE + 'jmatile/data/nowc/', BASE + 'himawari/data/satimg/'
RAIN_5 = (33, 140, 255, 255)  # 5 to 10 mm/h


def tile(colour):
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 256, 256, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(b''.join(b'\0' + bytes(colour) * 256 for _ in range(256)))) + chunk(b'IEND', b'')


def stamp(base, valid=None):
    return {'basetime': base, 'validtime': valid or base}


NOW = stamp('20261226085000')


def web(rain):
    """JMA's server: rain tells the colour of the tiles for a time."""
    lists = {NOWC + 'targetTimes_N1.json': [NOW, stamp('20261226075000')], NOWC + 'targetTimes_N2.json': [stamp('20261226085000', '20261226095000')], SAT + 'targetTimes_jp.json': [NOW]}

    def get(url):
        return json.dumps(lists[url]).encode() if url in lists else tile(rain(url))
    return get


class Sky(unittest.TestCase):
    def test_the_rain_on_the_route_is_read_now_before_and_later(self):
        get = web(lambda url: RAIN_5 if '/none/20261226095000/' in url else (0, 0, 0, 0))
        reading = sky.read('radar', {'route': ROUTE}, NOW, get, BASE)
        self.assertEqual([(r['when'], r['time_jst'], r['ways'][0]['share_percent']) for r in reading], [('1時間前の実況', '12/26 16:50 JST', 0), ('実況', '12/26 17:50 JST', 0), ('1時間後の予想', '12/26 18:50 JST', 100)])
        fact = sky.fact({'route': ROUTE}, [{'id': 'chart:radar', 'available': True, 'reading': reading}, {'id': 'chart:satellite', 'available': False}])
        self.assertEqual(sky.told({'facts': [fact]}), ['12/26 17:50 JSTのレーダーでは、経路の50km以内に、降水は写っていません。', '12/26 18:50 JSTの1時間後の予想では、出発地から約460kmまでは、経路に最大5〜10mm/hの降水があります。'])
        self.assertIsNone(sky.fact({'route': ROUTE}, [{'id': 'chart:radar', 'available': True, 'reading': None}]))

    def test_stretches_on_the_route_and_beside_it(self):
        values = [(-1, -1)] * 5 + [(1, 2), (-1, 2), (0, 2)] + [(-1, 4)] * 3 + [(-1, -1)] * (len(ROUTE) - 11)
        self.assertEqual([(s['from_km'], s['to_km'], s['on_route'], s['strongest']) for s in sky.sections(ROUTE, values)], [(100, 140, True, '1〜5mm/h'), (160, 200, False, '20〜30mm/h')])

    def test_the_brightness_only_compares_places(self):
        reading = sky.read('satellite', {'route': ROUTE, 'back': {'route': ROUTE[::-1]}}, NOW, web(lambda url: (128, 128, 128, 255)), BASE)
        self.assertEqual((len(reading), len(reading[0]['ways']), len(reading[0]['ways'][0]), reading[0]['ways'][0][0]['brightness']), (1, 2, sky.SPOTS, 50))  # an hour ago is not in the list

    def test_the_nowcast_is_asked_for_at_even_zooms_only(self):
        for zoom in (5, 6, 7):
            asked = []
            view = mapsvg.View((34, 137, 40, 143), 1200, 900, (zoom, zoom))
            for template in (NOWC + '{z}/{x}/{y}.png', SAT + '{z}/{x}/{y}.jpg'):
                self.assertTrue(mapsvg.tiles(view, 'image/png', template, lambda url: asked.append(url) or b''))
            zooms = lambda root: {int(url.removeprefix(root).split('/')[0]) for url in asked if url.startswith(root)}
            self.assertEqual((zooms(NOWC), zooms(SAT)), ({zoom + zoom % 2}, {zoom}))


if __name__ == '__main__':
    unittest.main()
