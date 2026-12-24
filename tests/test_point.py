import subprocess
import tempfile
import unittest
from pathlib import Path

from cavok import analysis, charts, flight, point, script
from tests.samples import PLAN, at, datasets, iso
from tests.test_documents import study

SEA = {'lat': 37.6, 'lon': 142.0, 'name': '訓練海域', 'hold_min': 60}


def offline(url):
    raise OSError(url)


def bundle(**stop):
    return flight.gather(datasets().get, flight.validate({**PLAN, 'waypoints': [{**SEA, **stop}], 'eta': iso(22, 8)}), offline)


def picture(path, size, spots=(), ink=None):
    """A white chart with coloured rectangles (x, y, width, height, colour) and, for ink, black pixels."""
    w, h = size
    raw = bytearray(b'\xff' * (w * h * 3))
    for x, y, a, b, colour in spots:
        for row in range(y, y + b):
            raw[(row * w + x) * 3:(row * w + x + a) * 3] = bytes(colour) * a
    for x, y in ink or ():
        raw[(y * w + x) * 3:(y * w + x) * 3 + 3] = b'\0\0\0'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{w}x{h}', '-i', '-', str(path)], input=bytes(raw), check=True)


class Reading(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source, self.out = Path(folder.name) / 'whole.png', Path(folder.name) / 'cut.png'

    def test_aerodrome_marks_are_where_the_chart_prints_them(self):
        for area, code, printed in (('fbtk', 'RJTH', (324, 412)), ('fbtk', 'RJSD', (256, 80)), ('fbsn', 'RJAA', (290, 432)), ('fbok', 'ROYN', (44, 431)), ('fbsp', 'RJSI', (146, 438))):
            place = flight.PLACES[code]
            x, y = point.spot(point.LOW[area][1:], place['lat'], place['lon'])
            self.assertLess(max(abs(x - printed[0]), abs(y - printed[1])), 4, code)
        self.assertEqual([round(v, 6) for v in point.position(point.SURFACE, *point.spot(point.SURFACE, 37.6, 142))], [37.6, 142])

    def test_each_area_has_its_low_level_chart_and_the_far_ocean_has_none(self):
        self.assertEqual([point.low_area(*p) for p in ((37.6, 142), (44.5, 147), (32, 134), (24.5, 124.5), (28, 150))], ['fbsn', 'fbsp', 'fbos', 'fbok', None])

    def test_colours_at_the_point_and_beside_it(self):
        x, y = (round(v) for v in point.spot(point.LOW['fbsn'][1:], 37.6, 142))
        vis = (x + point.LOW_RIGHT + 14, y - 8, 12, 16, point.COLOURS['vis5'])
        picture(self.source, point.LOW_SIZE, [(x - 20, y - 20, 40, 40, point.COLOURS['rain']), vis])
        found = point.cut_low(self.source, SEA, self.out, 'fbsn', 0)
        self.assertEqual((found['rain'], found['snow'], found['vis5'], found['covered']), ({'at': True}, {'at': False}, {'at': False, 'side': '東側'}, False))
        self.assertTrue(self.out.exists())
        self.assertIn('地点は雨の予想域の中', point.low_words(found, [('snow', '雪の予想域'), ('rain', '雨の予想域')], ''))
        self.assertIn('東側に視程5km未満', point.low_words(found, [('vis5', '視程5km未満の予想域')], '視程5km未満の予想域'))

    def test_a_chart_with_a_new_layout_is_not_read(self):
        picture(self.source, (900, 700))
        for reader in point.CUT.values():
            with self.assertRaises(ValueError):
                reader(self.source, SEA, self.out, 'fbsn', 0)

    def test_every_digit_is_read_and_scribble_is_not(self):
        for n, glyph in point.GLYPHS.items():
            self.assertEqual(point.digit(glyph << 27 | 0x3ff), n)  # a pixel off its place, with a piece of the coast
        self.assertIsNone(point.digit(0b111))
        self.assertEqual(point.digit(int('10' * 442, 2)), 0)

    def test_cloud_index_of_the_nearest_number(self):
        x, y = point.spot(point.ELEMENTS, 37.6, 142)
        column, row = round((x + 1155 - point.GRID[0]) / point.STEP[0]), round((y + 982 - point.GRID[1]) / point.STEP[1])
        left, top = round(point.GRID[0] + column * point.STEP[0]) - 13, round(point.GRID[1] + row * point.STEP[1]) - 17
        bits = format(point.GLYPHS[5], '0884b')
        picture(self.source, point.ELEMENTS_SIZE, ink=[(left + i % 26, top + i // 26) for i, b in enumerate(bits) if b == '1'])
        self.assertEqual(point.cut_elements(self.source, SEA, self.out, None, 0), {'index': 5})
        self.assertEqual(point.cut_elements(self.source, {**SEA, 'lat': 39.5}, self.out, None, 0), {'index': None})


class Words(unittest.TestCase):
    def chart(self, kind, reading, valid=at(22, 6), **more):
        return {'id': 'chart:spot-stop1-' + kind, 'name': '図', 'available': True, 'valid': valid, 'valid_jst': '1/1 00:00 JST', 'reading': reading, 'spot': {'kind': kind, 'roles': ['stop1']}, **more}

    def low(self, **seen):
        return self.chart('low', {'covered': False, **{k: {'at': False} for k in point.COLOURS}, **seen})

    def test_only_points_without_an_aerodrome_nearby_get_their_own_charts(self):
        ids = lambda b: [c['id'] for c in charts.plan(b, at(22, 4), offline) if c['group'] == 'point']
        self.assertEqual(ids(bundle()), [f'chart:spot-stop1-{k}' for k in ('low', 'elements', 'surface', 'satellite', 'radar')])
        self.assertEqual(ids(bundle(lat=39.7, lon=140.0)), [])  # Akita has a TAF
        self.assertEqual([c['id'][-7:] for c in charts.spots(bundle(), at(21, 0))], ['surface'])  # the others are not issued yet

    def test_two_visits_share_a_picture_of_the_same_time(self):
        b = bundle()
        b['airports']['stop2'] = b['airports']['stop1']
        self.assertTrue(all(c['spot']['roles'] == ['stop1', 'stop2'] for c in charts.spots(b, at(22, 4))))

    def test_what_was_read_takes_the_place_of_no_forecast(self):
        b, found = bundle(), [self.low(vis1={'at': True}, snow={'at': True}), self.chart('elements', {'index': 5})]
        self.assertIn('滞空する訓練海域の近くに予報のある空港がありません', [p['title'] for p in b['attention']])
        facts = point.facts(b, found)
        titles = {p['title']: p['level'] for p in point.points(b, facts, found)}
        self.assertEqual(titles['滞空する訓練海域は視程1km未満の予想域の中'], 'warning')
        self.assertEqual(titles['滞空する訓練海域は雪の予想域の中'], 'caution')
        self.assertNotIn('滞空する訓練海域の近くに予報のある空港がありません', titles)
        words = {i['item']: ' '.join(l['text'] for l in i['lines']) for i in facts[0]['items']}
        self.assertIn('「多い」〜「散在」', words['cloud_low'])
        self.assertIn('「全天」〜「多い」', words['cloud_high'])
        self.assertEqual(words['wind'], '')

    def test_nothing_read_stays_unknown(self):
        b = bundle()
        facts = point.facts(b, [{**self.low(), 'available': False}])
        self.assertFalse(facts[0]['available'])
        self.assertIn('取得できなかった図', facts[0]['note'])
        self.assertEqual(point.points(b, facts, []), b['attention'])

    def test_a_chart_for_another_time_is_told_but_raises_no_point(self):
        b, late = bundle(), {**self.low(vis1={'at': True}), 'valid': at(22, 12)}
        facts = point.facts(b, [late])
        self.assertGreater(facts[0]['items'][2]['lines'][0]['gap_hours'], 3)
        self.assertFalse([p for p in point.points(b, facts, [late]) if '視程1km' in p['title']])

    def test_model_values_that_are_missing_are_left_out(self):
        hour = {'wind_dir': 268, 'wind_kt': 21.4, 'gust_kt': None, 'rain_mm': .2, 'code': 95, 'visibility_m': None, 'low': 80, 'mid': None, 'high': 5}
        told = point.model_lines([hour, {**hour, 'wind_dir': 358, 'rain_mm': 1, 'low': 100}])
        self.assertEqual(told['wind'], '海面・地面から10mの風は270°から21kt、のち360°から21kt')
        self.assertEqual(told['precipitation'], '1時間の降水量は0.2〜1.0mm・雷雨')
        self.assertEqual(sorted(told), ['cloud_high', 'cloud_low', 'precipitation', 'wind'])

    def test_ai_must_write_every_item_of_the_point(self):
        b = bundle()
        found = [self.low()]
        b['facts'] += point.facts(b, found)
        form = analysis.schema(b, found, [])['properties']['places']['items']['properties']
        self.assertTrue(set(point.ITEMS) <= set(form))
        good = {'headline': '題', 'summary': ['要点'], 'points': [], 'charts': [{'id': found[0]['id'], 'finding': '', 'impact': ''}], 'airports': [], 'route': {'explanation': ''}, 'study': study(),
                'places': [{'role': 'stop1', 'overview': '', **{k: {'text': '図では', 'charts': []} for k in point.ITEMS}}]}
        self.assertTrue(analysis.verify(good, {**b, 'attention': []}, found))
        good['places'][0]['wind']['text'] = ' '
        with self.assertRaises(analysis.AnalysisError):
            analysis.verify(good, {**b, 'attention': []}, found)
        self.assertIn('気象図', ''.join(script.airport_words(b, 'stop1')))


if __name__ == '__main__':
    unittest.main()
