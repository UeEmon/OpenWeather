import tempfile
import unittest
import urllib.error
from pathlib import Path

from cavok import charts, flight
from tests.samples import PLAN, at, datasets, iso, png


def offline(url):
    raise OSError(url)


def bundle(**plan):
    return flight.gather(datasets().get, flight.validate({**PLAN, **plan}), offline)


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
