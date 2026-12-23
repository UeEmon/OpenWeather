import datetime
import json
import re
import unittest
import urllib.parse

from cavok import aip, detour, flight, geo, mapsvg, routes, upper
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

    def follows(self, route):
        """Every leg between two points of the route is an airway that is open in that direction at the altitude."""
        for a, b in zip(route['waypoints'], route['waypoints'][1:]):
            self.assertTrue(any(name == b['via'] and base <= 28000 and ((p, q) == (a['name'], b['name']) or not one_way and (q, p) == (a['name'], b['name']))
                                for p, q, name, base, one_way in routes.AIRWAYS['segments']), (a['name'], b['name'], b['via']))

    def test_one_way_airways_are_not_flown_backwards(self):
        for departure, arrival in (('RJTT', 'RJFF'), ('RJFF', 'RJTT'), ('RJTT', 'RJCC'), ('RJCC', 'RJTT'), ('RJTT', 'ROAH'), ('ROAH', 'RJTT')):
            found = [r for r in self.ask(departure=departure, arrival=arrival)['routes'] if not r['direct']]
            self.assertGreaterEqual(len(found), 2, (departure, arrival))
            for r in found:
                self.follows(r)

    def test_data_says_whether_it_covers_the_flight(self):
        until = datetime.datetime.fromisoformat(routes.AIRWAYS['until']).replace(tzinfo=routes.JST).timestamp()
        self.assertTrue(routes.current(until - 1, until - 9999))
        self.assertFalse(routes.current(until, until - 9999))  # the flight is in the next cycle
        self.assertFalse(routes.current(until - 1, until))  # the data is old, whatever the plan says
        self.assertEqual(self.ask()['data'], {'from': routes.AIRWAYS['from'], 'until': routes.AIRWAYS['until'], 'current': routes.current(flight.epoch(WEST['etd']))})

    def test_data_is_whole(self):
        for a, b, airway, base, one_way in routes.AIRWAYS['segments']:
            self.assertIs(type(one_way), bool)
            self.assertRegex(airway, r'^[A-Z]\d{1,3}$')
            self.assertTrue(a in routes.POINTS and b in routes.POINTS and 0 <= base < 60000)

    def test_candidates_follow_airways_and_differ(self):
        answer = self.ask()
        found = answer['routes']
        self.assertGreaterEqual(len(found), 3)
        self.assertEqual([r['direct'] for r in found], [False] * (len(found) - 1) + [True])
        self.assertEqual(len({r['text'] for r in found}), len(found))
        for r in found:
            self.follows(r)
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

    def test_a_point_without_an_airway_is_not_a_candidate(self):
        for r in self.ask(departure='RJFO', arrival='RJOA', altitude_ft=7000)['routes']:
            self.assertTrue(r['direct'] or any(p['via'] for p in r['waypoints']), r['text'])

    def test_flight_back_to_the_same_place_starts_empty(self):
        answer = self.ask(arrival='RJTT')
        self.assertEqual([r['waypoints'] for r in answer['routes']], [[]])
        self.assertIn('経由地を加えるか', answer['notes'][0])
        point = {'lat': 35, 'lon': 136, 'name': 'A'}
        self.assertGreater(self.ask(arrival='RJTT', waypoints=[point], evaluate=True)['routes'][0]['distance_nm'], 50)
        self.assertGreater(len(self.ask(wind(20, 270), arrival='RJTT', waypoints=[point], section=[0, 1])['routes']), 1)

    def test_places_the_plan_names_stay_in_every_route(self):
        stop = {'lat': 34.2, 'lon': 135.0, 'name': '監視点', 'hold_min': 45}
        found = self.ask(waypoints=[stop])['routes']
        self.assertGreaterEqual(len(found), 3)
        for r in found:
            self.assertEqual([p['name'] for p in r['waypoints'] if 'hold_min' in p], ['監視点'])
            flight.validate({**WEST, 'waypoints': r['waypoints']})
        whole = found[0]['waypoints']
        for r in self.ask(waypoints=whole, section=[0, len(whole) + 1])['routes']:
            self.assertIn('監視点', [p['name'] for p in r['waypoints']])
        home = self.ask(arrival='RJTT', waypoints=[stop])['routes']
        self.assertGreater(len(home), 1)
        calm = wind(0, 270)
        stay = [self.ask(calm, waypoints=[{**stop, 'hold_min': n}], evaluate=True)['routes'][0]['minutes'] for n in (0, 45)]
        self.assertEqual(stay[1] - stay[0], 45)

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


class Detours(unittest.TestCase):
    def setUp(self):
        upper._cache.clear()

    def find(self, get=fails, sigmets=(), **plan):
        read = lambda kind: {'sigmet': {'sigmets': list(sigmets)}}.get(kind)
        first = routes.answer(WEST, lambda kind: None, fails)['routes'][0]['waypoints'] if 'waypoints' not in plan else plan['waypoints']
        bundle = flight.gather(read, flight.validate({**WEST, 'waypoints': first, **plan}), get)
        return bundle, detour.find(bundle, bundle['request'], read, get)

    def spot(self):
        way = routes.answer(WEST, lambda kind: None, fails)['routes'][0]['waypoints']
        return geo.along([(35.55, 139.78), *map(routes.at, way), (33.58, 130.45)], .5)

    def block(self, lat, lon, size=.3, base=20000, top=30000):
        ring = [{'lat': lat + a * size, 'lon': lon + o * size} for a, o in ((-1, -1), (-1, 1), (1, 1), (1, -1))]
        return {'firId': 'RJJJ', 'rawSigmet': 'RJJJ SIGMET 1', 'hazard': 'TURB', 'base': base, 'top': top, 'coords': ring, 'validFromIso': iso(22, 4), 'validToIso': iso(22, 8)}

    def test_the_way_back_gets_its_own_offers_and_keeps_its_stops(self):
        stop = {'lat': 34.2, 'lon': 135.0, 'name': '監視点', 'hold_min': 20}
        back = routes.answer({**WEST, 'departure': 'RJFF', 'arrival': 'RJTT', 'waypoints': [stop]}, lambda kind: None, fails)['routes'][0]['waypoints']
        item = {**self.block(34.0, 133.0, .5), 'validFromIso': iso(22, 9), 'validToIso': iso(22, 13)}
        read = {'sigmet': {'sigmets': [item]}}.get
        bundle = flight.gather(read, flight.validate({**WEST, 'waypoints': [], 'return': {'etd': iso(22, 9), 'eta': iso(22, 12), 'waypoints': back}}), wind(30, 270))
        out, home = (detour.find(bundle, way, read, wind(30, 270), ending) for ending, _, way in flight.ways(bundle['request']))
        self.assertIsNone(out)  # the SIGMET starts after the way out
        self.assertTrue(any(r['kind'] == 'route' for r in home['routes']))
        self.assertTrue(all('監視点' in [p['name'] for p in r['waypoints']] for r in home['routes']))
        bundle['detour'], bundle['back']['detour'] = out, home
        self.assertTrue({l[0] for l in detour.lines(bundle)} <= set('DEF'))
        self.assertEqual((detour.fact(home, '-return', '復路の')['id'], detour.point(home, '-return', '復路の')['place']), ('detour-return', '復路の経路'))

    def test_good_weather_offers_nothing(self):
        self.assertIsNone(self.find(wind(30, 270))[1])

    def test_sigmet_on_the_route_gives_ways_around_and_above(self):
        spot = self.spot()
        bundle, found = self.find(wind(30, 270), [self.block(*spot)])
        self.assertEqual(found['plan']['sigmets'], ['乱気流'])
        self.assertIn('SIGMET', found['reasons'][0])
        self.assertEqual({r['kind'] for r in found['routes']}, {'route', 'altitude'})
        for r in found['routes']:
            self.assertEqual(r['sigmets'], [])
            self.assertGreaterEqual(r['altitude_ft'], 24000)
            flight.validate({**WEST, 'waypoints': r['waypoints'], 'altitude_ft': r['altitude_ft']})
            if r['kind'] == 'altitude':
                self.assertGreater(r['altitude_ft'], 30000)
            else:
                line = geo.densify([(35.55, 139.78), *map(routes.at, r['waypoints']), (33.58, 130.45)])
                self.assertFalse(any(abs(p[0] - spot[0]) < .3 and abs(p[1] - spot[1]) < .3 for p in line))
        bundle['detour'] = found
        self.assertEqual([l[0] for l in detour.lines(bundle)], ['ABC'[i] for i, r in enumerate(found['routes']) if r['kind'] == 'route'])
        self.assertEqual(detour.point(found)['level'], 'warning')
        self.assertEqual(len(detour.fact(found)['candidates']), len(found['routes']))
        self.assertIsNone(self.find(wind(30, 270), [self.block(*spot, top=25000)])[1])

    def test_without_wind_a_way_around_a_sigmet_is_still_offered(self):
        found = self.find(sigmets=[self.block(*self.spot())])[1]
        self.assertTrue(found['routes'])
        self.assertTrue(all(detour.UNKNOWN in r['remaining'] for r in found['routes']))

    def test_sigmet_over_the_destination_cannot_be_avoided(self):
        found = self.find(wind(30, 270), [self.block(33.58, 130.45, 1, 0, 50000)])[1]
        self.assertEqual(found['routes'], [])
        self.assertIn('到着地がSIGMETの範囲の中', found['note'])

    def test_strong_shear_is_avoided_by_altitude(self):
        def get(url):  # calm below 30,000 ft and very strong above
            data = json.loads(wind(20, 270)(url))
            for one in data:
                for key in one['hourly']:
                    if key.startswith('wind_speed') and int(key.split('_')[-1][:-3]) <= 250:
                        one['hourly'][key] = [200] * 6
            return json.dumps(data).encode()
        found = self.find(get, altitude_ft=32000)[1]
        self.assertIn('シアー', found['reasons'][0])
        self.assertTrue(found['routes'])
        self.assertTrue(all(r['kind'] == 'altitude' and r['shear_kt'] < flight.SHEAR_STRONG for r in found['routes']))

    def test_no_altitude_below_the_airway_or_the_limit(self):
        segment = next(s for s in routes.AIRWAYS['segments'] if s[3] >= 15000)
        points = [{'name': n, 'lat': routes.POINTS[n][0], 'lon': routes.POINTS[n][1], 'via': via} for n, via in ((segment[0], ''), (segment[1], segment[2]))]
        self.assertGreaterEqual(detour.lowest(points), segment[3])
        low = self.find(wind(10, 270, 90), altitude_ft=11000, waypoints=[])[1]
        self.assertTrue(all(r['altitude_ft'] >= detour.LOWEST for r in low['routes']))

    def test_a_flight_back_to_the_same_place_works(self):
        found = self.find(wind(30, 270), [self.block(35, 136)], arrival='RJTT', waypoints=[{'lat': 35, 'lon': 136, 'name': 'A'}])[1]
        self.assertTrue(all(r['kind'] == 'altitude' for r in found['routes']))

    def test_plan_screen_adds_ways_around(self):
        areas = [self.block(*self.spot(), .6)]
        found = routes.answer(WEST, lambda kind: {'sigmets': areas}, wind(30, 270))['routes']
        self.assertEqual(found[0]['sigmets'], [])
        self.assertFalse(found[0]['direct'])


class Build(unittest.TestCase):
    FIXES = [('AAA', (35.0, 139.0)), ('BBB', (35.0, 138.0)), ('CCC', (34.0, 138.0))]

    def line(self, there='', back='', **change):
        return {'DESIGNATOR': 'Y1', 'MEA': 'FL150', 'TRUE_TR': there, 'MAG_TR': there, 'R_TRUE_TR': back, 'R_MAG_TR': back, **change}, (35.0, 139.0), (35.0, 138.0)

    def segments(self, *lines):
        return aip.build(self.FIXES, lines)[1]

    def test_direction_comes_from_the_published_track(self):
        self.assertEqual(self.segments(self.line('270.3', '89.7')), [['BBB', 'AAA', 'Y1', 15000, False]])
        self.assertEqual(self.segments(self.line('270.3')), [['AAA', 'BBB', 'Y1', 15000, True]])
        self.assertEqual(self.segments(self.line('', '270.3')), [['AAA', 'BBB', 'Y1', 15000, True]])
        self.assertEqual(self.segments(self.line('89.7', MEA='7000FT')), [['BBB', 'AAA', 'Y1', 7000, True]])

    def test_what_does_not_fit_stops_the_build(self):
        for bad in (self.line(), self.line('180'), self.line('270', MEA='?'), self.line('270', DESIGNATOR='<b>'), (self.line('270')[0], (35.0, 139.0), (35.0, 138.1))):
            with self.assertRaises(ValueError):
                self.segments(bad)


class Outline(unittest.TestCase):
    def test_points_are_in_and_around_the_fukuoka_fir(self):
        self.assertTrue(all(20 <= lat <= 50 and 122 <= lon <= 165 for lat, lon in routes.POINTS.values()))
