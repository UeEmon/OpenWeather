import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path

from cavok import charts, flight, point
from tests.samples import PLAN, at, datasets, iso, png


def offline(url):
    raise OSError(url)


def bundle(**plan):
    return flight.gather(datasets().get, flight.validate({**PLAN, **plan}), offline)


class ForTheAI(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.work = Path(folder.name), Path(folder.name) / 'work'
        self.work.mkdir()

    def draw(self, name, *boxes, width=400, height=600):
        """A white picture with a dark frame around each (x, y, w, h)."""
        rows = [bytearray(b'\xff' * width) for _ in range(height)]
        for x, y, w, h in boxes:
            for i in range(y, y + h):
                for j in range(x, x + w):
                    if i in (y, y + h - 1) or j in (x, x + w - 1):
                        rows[i][j] = 0
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', f'{width}x{height}', '-i', '-', str(self.folder / name)], input=b''.join(rows), check=True)
        return {'id': 'chart:' + name.split('.')[0], 'file': name, 'issued': at(22, 0), 'valid': at(22, 6)}

    def test_blank_margins_are_cut_off_and_nothing_is_made_smaller(self):
        entry = self.draw('a.png', (50, 100, 200, 300))
        picture, note = charts.for_ai(entry, self.folder, self.work)
        self.assertEqual((picture.parent, note), (self.work, ''))
        self.assertEqual(point.size_of(picture), (200 + 2 * charts.MARGIN, 300 + 2 * charts.MARGIN))
        ink = point.cropped(picture, (0, 0, *point.size_of(picture)), ['rawvideo'], 'gray').translate(charts.INK)
        self.assertEqual(sum(ink), 2 * (200 + 300) - 4)  # the whole frame is still there

    def test_only_the_half_of_the_cross_section_for_the_flight(self):
        entry = self.draw('section.png', (20, 20, 360, 250), (40, 320, 300, 260))
        for hours, size, word in ((6, (360, 250), '上段'), (12, (300, 260), '下段')):
            picture, note = charts.for_ai({**entry, 'valid': at(22, hours)}, self.folder, self.work)
            self.assertEqual(point.size_of(picture), tuple(v + 2 * charts.MARGIN for v in size))
            self.assertIn(word, note)

    def test_the_whole_chart_when_something_is_unexpected(self):
        full, joined = self.draw('b.png', (0, 0, 400, 600)), self.draw('section.png', (20, 20, 360, 560))
        self.assertEqual(charts.for_ai(full, self.folder, self.work), (self.folder / 'b.png', ''))
        with self.assertLogs(level='WARNING'):  # no gap between the halves
            self.assertEqual(charts.for_ai(joined, self.folder, self.work), (self.folder / 'section.png', ''))
        (self.folder / 'c.png').write_bytes(b'not a picture')
        with self.assertLogs(level='WARNING'):
            self.assertEqual(charts.for_ai({'id': 'chart:c', 'file': 'c.png'}, self.folder, self.work)[0], self.folder / 'c.png')


class Charts(unittest.TestCase):
    def ids(self, **plan):
        return [c['id'].split(':')[1] for c in charts.plan(bundle(**plan), at(22, 4), offline)]

    def test_altitude_chooses_the_charts(self):
        high, low, both = self.ids(), self.ids(altitude_ft=8000), self.ids(altitude_ft=None)
        self.assertIn('section', high)
        self.assertNotIn('low-fbsn', high)
        self.assertNotIn('section', low)
        self.assertTrue({'low-fbtk', 'low-fbsn'} <= set(low))
        self.assertTrue({'section', 'low-fbtk'} <= set(both))
        self.assertTrue({'surface-now', 'discussion', 'satellite', 'radar', 'sigwx', 'aerodrome-RJTT', 'aerodrome-RJSK'} <= set(high) & set(low))

    def test_helicopter_without_an_altitude_gets_the_low_level_charts(self):
        ids = self.ids(altitude_ft=None, aircraft='helicopter')
        self.assertTrue({'low-fbtk', 'low-fbsn'} <= set(ids))
        self.assertNotIn('section', ids)

    def test_the_way_back_has_its_own_forecast_charts(self):
        back = {'etd': iso(22, 13), 'eta': iso(22, 15), 'altitude_ft': 8000}
        ids = self.ids(**{'return': back})
        self.assertTrue({'section', 'low-fbtk-return', 'low-fbsn-return'} <= set(ids))
        self.assertFalse({'section-return', 'low-fbtk'} & set(ids))
        self.assertEqual(len(ids), len(set(ids)))
        soon = self.ids(**{'return': {'etd': iso(22, 6, 10), 'eta': iso(22, 6, 50)}})  # the same issue shows both ways
        self.assertNotIn('section-return', soon)

    def test_place_without_a_chart_uses_the_nearest_airport(self):
        planned = {c['id']: c for c in charts.plan(bundle(departure='RJTJ', arrival='RJKB'), at(22, 4), offline)}
        self.assertIn('最寄り', planned['chart:aerodrome-RJTT']['why'])  # Iruma has none
        self.assertIn('時系列予報', planned['chart:aerodrome-RJKB']['name'])  # Okinoerabu has the table but no commentary

    def test_detail_charts_need_a_reason(self):
        quiet = {**bundle(), 'attention': []}
        ids = lambda b: {c['id'] for c in charts.plan(b, at(22, 4), offline) if c['level'] == 'detail'}
        self.assertEqual(ids(quiet), set())
        quiet['request']['detail'] = True
        self.assertIn('chart:elements', ids(quiet))

    def test_forecast_nearest_to_the_flight_comes_first(self):
        found = charts.issues(lambda b, o: f'{charts.hour(b)}+{o}', at(22, 4), 3, 2 * 3600, [6, 12], at(22, 6))
        self.assertEqual(found[0], ('00+6', at(22, 0), at(22, 6)))

    def test_an_overwritten_file_is_not_shown_under_a_wrong_time(self):
        chart = {'verify': 24}
        self.assertEqual(charts.settle(chart, at(22, 3), at(22, 0), at(22, 6)), (at(22, 0), at(22, 6)))
        self.assertIsNone(charts.settle(chart, at(21, 3), at(22, 0), at(22, 6)))
        self.assertIsNone(charts.settle(chart, None, at(22, 0), at(22, 6)))

    def test_fetch_falls_back_and_says_what_is_missing(self):
        def get(url):
            if 'fxjp106_00' in url:
                raise urllib.error.HTTPError(url, 404, '', {}, None)
            if 'fxjp106_18' in url:  # its 12-hour forecast shows the same hour
                return png(), at(21, 20)
            if 'ADJH01_RJTT' in url:
                return b'<html>', at(22, 3)
            raise OSError
        b = bundle()
        planned = [c for c in charts.plan(b, at(22, 4), offline) if c['id'] in ('chart:section', 'chart:aerodrome-RJTT', 'chart:radar')]
        with tempfile.TemporaryDirectory() as folder:
            found = {c['id']: c for c in charts.collect(planned, b, Path(folder), get, suffix='-x')}
            self.assertTrue((Path(folder) / 'section-x.png').is_file())
        self.assertEqual(found['chart:section']['issued_jst'], '12/22 03:00 JST')
        for name in ('chart:aerodrome-RJTT', 'chart:radar'):
            self.assertFalse(found[name]['available'])
            self.assertTrue(found[name]['note'])
