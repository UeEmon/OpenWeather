import json
import re
import unittest
import urllib.parse

from cavok import flight, geo, mapsvg, routes, upper
from tests.samples import PLAN, at, iso

WEST = {**PLAN, 'arrival': 'RJFF', 'eta': iso(22, 7), 'altitude_ft': 28000}


def wind(speed, direction, rh=30, above=0):
    """Open-Meteo's answer for any request: the same wind everywhere, stronger by above on the higher level."""
    def get(url):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        levels = sorted({int(n) for n in re.findall(r'_(\d+)hPa', query['hourly'][0])}, reverse=True)
        hours = [at(22, h) for h in range(3, 9)]
        block = {'time': hours}
        for i, level in enumerate(levels):
            for field, value in zip(upper.FIELDS, (-10, rh, speed + above * i, direction)):
                block[f'{field}_{level}hPa'] = [value] * len(hours)
        return json.dumps([{'hourly': block}] * len(query['latitude'][0].split(','))).encode()
    return get


def fails(url):
    raise OSError


class Routes(unittest.TestCase):
    def ask(self, get=fails, sigmets=(), **change):
        upper._cache.clear()
        return routes.answer({**WEST, **change}, {'sigmet': {'sigmets': list(sigmets)}}.get, get)

    def test_data_is_whole_and_says_its_age(self):
        self.assertFalse(routes.AIRWAYS['current'])
        self.assertIn('General Public License', routes.AIRWAYS['licence'])
        for a, b, airway, base in routes.AIRWAYS['segments']:
            self.assertRegex(airway, r'^[A-Z]\d{1,3}$')
            self.assertTrue(a in routes.POINTS and b in routes.POINTS and 0 <= base < 60000)

    def test_candidates_follow_airways_and_differ(self):
        answer = self.ask()
        found = answer['routes']
        self.assertGreaterEqual(len(found), 3)
        self.assertEqual([r['direct'] for r in found], [False] * (len(found) - 1) + [True])
        self.assertEqual(len({r['text'] for r in found}), len(found))
        joined = {(frozenset((a, b)), airway): base for a, b, airway, base in routes.AIRWAYS['segments']}
        for r in found:
            for a, b in zip(r['waypoints'], r['waypoints'][1:]):
                self.assertLessEqual(joined[frozenset((a['name'], b['name'])), b['via']], 28000)
            self.assertLess(r['distance_nm'], found[-1]['distance_nm'] * 1.5)
            flight.validate({**WEST, 'waypoints': r['waypoints']})  # a candidate is always a plan that can be sent
        self.assertEqual([r['distance_nm'] for r in found[:-1]], sorted(r['distance_nm'] for r in found[:-1]))
        self.assertIn('距離だけ', answer['notes'][0])

    def test_wind_gives_time_and_hazard_marks(self):
        head, tail = (self.ask(wind(100, d))['routes'][0] for d in (270, 90))
        self.assertGreater(head['minutes'], tail['minutes'] + 20)
        self.assertLess(head['tailwind_kt'], -80)
        self.assertGreater(tail['tailwind_kt'], 80)
        self.assertEqual((head['icing'], head['shear_kt']), (0, 0))
        marked = self.ask(wind(10, 270, 90, 80))['routes'][0]
        self.assertEqual(marked['icing'], routes.SAMPLES)
        self.assertGreater(marked['shear_kt'], 12)

    def test_ground_speed(self):
        blow = lambda d: {'wind_dir': d, 'wind_kt': 50}
        self.assertAlmostEqual(routes.ground_speed(200, 0, blow(360))[0], 150)  # flying north into a north wind
        self.assertAlmostEqual(routes.ground_speed(200, 0, blow(180))[0], 250)
        self.assertAlmostEqual(routes.ground_speed(200, 0, blow(90))[0], 193.6, 1)

    def test_route_through_a_sigmet_comes_after_a_clear_one(self):
        first = self.ask()['routes'][0]
        spot = next(p for p in first['waypoints'] if 134 < p['lon'] < 138)
        area = [{'lat': spot['lat'] + a, 'lon': spot['lon'] + o} for a, o in ((-.1, -.3), (-.1, .3), (.1, .3), (.1, -.3))]
        item = {'firId': 'RJJJ', 'rawSigmet': 'RJJJ SIGMET 1', 'hazard': 'TURB', 'base': 20000, 'top': 30000, 'coords': area, 'validFromIso': iso(22, 4), 'validToIso': iso(22, 8)}
        answer = self.ask(sigmets=[item])
        self.assertNotEqual(answer['routes'][0]['text'], first['text'])
        self.assertEqual(answer['routes'][0]['sigmets'], [])
        self.assertEqual(next(r for r in answer['routes'] if r['text'] == first['text'])['sigmets'], ['乱気流'])
        self.assertEqual(len(answer['areas']), 1)
        self.assertEqual(self.ask(sigmets=[{**item, 'top': 25000}])['areas'], [])

    def test_missing_sigmet_is_not_clear(self):
        self.assertIsNone(routes.answer(WEST, lambda kind: None, fails)['routes'][0]['sigmets'])

    def test_section_changes_only_that_part(self):
        kept = self.ask()['routes'][0]['waypoints']
        first, last = 2, len(kept) - 1
        found = self.ask(waypoints=kept, section=[first, last])['routes']
        self.assertGreaterEqual(len(found), 2)
        for r in found:
            self.assertNotEqual(r['waypoints'], kept)
            self.assertEqual(r['waypoints'][:first], kept[:first])
            self.assertEqual(r['waypoints'][-1], kept[-1])
            self.assertEqual(r['waypoints'][-2]['name'], kept[-2]['name'])
        self.assertTrue(found[-1]['direct'])
        for bad in ([3, 3], [-1, 2], [0, 99], [0], 'x'):
            with self.assertRaises(flight.RequestError, msg=bad):
                self.ask(waypoints=kept, section=bad)

    def test_changed_route_is_judged_as_it_is(self):
        point = {'lat': 35, 'lon': 135, 'name': '自分の点'}
        found = self.ask(waypoints=[point], evaluate=True)['routes']
        self.assertEqual([r['text'] for r in found], ['RJTT DCT 自分の点 DCT RJFF'])

    def test_no_airway_leaves_the_straight_line(self):
        answer = self.ask(altitude_ft=1000)
        self.assertEqual([r['direct'] for r in answer['routes']], [True])
        self.assertIn('高度を上げると', answer['notes'][0])

    def test_flight_back_to_the_same_place_starts_empty(self):
        answer = self.ask(arrival='RJTT')
        self.assertEqual([r['waypoints'] for r in answer['routes']], [[]])
        self.assertIn('経由地点を加えて', answer['notes'][0])
        point = {'lat': 35, 'lon': 139, 'name': 'A'}
        self.assertGreater(self.ask(arrival='RJTT', waypoints=[point], evaluate=True)['routes'][0]['distance_nm'], 50)
        self.assertGreater(len(self.ask(wind(20, 270), arrival='RJTT', waypoints=[point], section=[0, 1])['routes']), 1)

    def test_helicopter_from_a_landing_site(self):
        found = self.ask(aircraft='helicopter', altitude_ft=None, departure={'name': '河川敷', 'lat': 35.7, 'lon': 139.6}, arrival='RJTI')['routes']
        self.assertEqual(found[-1]['waypoints'], [])
        self.assertTrue(found[-1]['text'].startswith('河川敷 DCT '))


class Text(unittest.TestCase):
    def test_only_changes_of_airway_are_written(self):
        points = [{'lat': 35, 'lon': 139 - i, 'name': n, 'via': v} for i, (n, v) in enumerate((('AA', ''), ('BB', 'Y1'), ('CC', 'Y1'), ('DD', 'V2'), ('EE', '')))]
        req = flight.validate({**WEST, 'waypoints': points})
        self.assertEqual(flight.route_text(req), 'RJTT DCT AA Y1 CC V2 DD DCT EE DCT RJFF')
        with self.assertRaises(flight.RequestError):
            flight.validate({**WEST, 'waypoints': [{'lat': 35, 'lon': 139, 'via': '<b>'}]})
        view = mapsvg.View((30, 125, 40, 145), 600, 400)
        svg = mapsvg.overlay(view, {'facts': [], 'route': [[35, 139]], 'request': req, 'airports': {}})
        self.assertNotIn('>BB<', svg)  # passed on the way along Y1
        self.assertIn('>CC<', svg)


class Outline(unittest.TestCase):
    def test_only_points_near_japan(self):
        self.assertTrue(all(21 <= lat <= 46 and 122 <= lon <= 150 for lat, lon in routes.POINTS.values()))
        self.assertFalse([n for n, p in routes.POINTS.items() if geo.distance_km(p, (37.5, 127)) < 200])  # around Seoul
