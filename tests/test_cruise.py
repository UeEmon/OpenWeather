"""The recommended cruising altitude: the rule of the direction, the MEA, and what is weighed after them."""
import unittest

from cavok import cruise, flight, geo, routes, upper
from tests.samples import PLAN, iso, upper_air
from tests.test_flight import Bundles


def profile(wind=lambda ft: 20, direction=270, temp=lambda ft: 15 - ft / 500, rh=lambda ft: 30):
    levels = [{'hpa': p, 'ft': ft, 'temp_c': temp(ft), 'rh': rh(ft), 'wind_kt': wind(ft), 'wind_dir': direction} for p, ft in zip(upper.LEVELS, upper.ALTITUDES)]
    return {'available': True, 'points': [{'fraction': i / 8, 'levels': levels, 'layers': upper.layers(levels)} for i in range(9)]}


def way(departure, arrival, altitude=None, **plan):
    """A plan along the first airways found, and its corners."""
    req = flight.validate({**PLAN, 'altitude_ft': None, 'departure': departure, 'arrival': arrival, **plan})
    ends = [flight.place_of(req, r) for r in ('departure', 'arrival')]
    req['waypoints'] = routes.paths(ends, altitude)[0][0]
    return req, [routes.at(p) for p in (ends[0], *req['waypoints'], ends[1])]


class Cruise(unittest.TestCase):
    def ask(self, departure='RJTT', arrival='RJFF', air=None, sigmets=None, **plan):
        return cruise.recommend(*way(departure, arrival, **plan), air or profile(), sigmets or {'sigmets': []})

    def test_article_177(self):
        self.assertEqual(cruise.allowed(True, 28000, 41000), [29000, 31000, 33000, 35000, 37000, 39000, 41000])
        self.assertEqual(cruise.allowed(False, 9500, 15000), [10000, 12000, 14000])

    def test_direction_is_magnetic(self):
        self.assertAlmostEqual(cruise.variation(35.7, 139.7), 7.6, delta=.3)
        self.assertAlmostEqual(cruise.variation(43.1, 141.3), 9.6, delta=.3)
        self.assertAlmostEqual(cruise.variation(26.2, 127.7), 5.1, delta=.3)
        self.assertFalse(cruise.eastbound((35, 139), (33, 139)))  # true south is 188 degrees magnetic
        self.assertTrue(cruise.eastbound((33, 139), (35, 139)))
        self.assertTrue(cruise.eastbound((33, 139), (35, 138.8)))  # 355 true, 003 magnetic

    def test_west_is_even_and_east_is_odd(self):
        west, east = self.ask(), self.ask('RJFF', 'RJTT')
        self.assertEqual((west['altitude_ft'] // 1000 % 2, east['altitude_ft'] // 1000 % 2), (0, 1))
        self.assertIn('第177条', west['why'][0])

    def test_never_below_the_mea(self):
        for kind in ('jet', 'turboprop', 'piston'):
            for pair in (('RJTT', 'RJFF'), ('RJFF', 'RJTT'), ('RJTT', 'RJSK'), ('RJSK', 'RJTT'), ('RJCC', 'RJTT'), ('RJTT', 'ROAH')):
                req, corners = way(*pair, performance=kind)
                found = cruise.recommend(req, corners, profile(), {'sigmets': []})
                known = [base for a, b in zip(req['waypoints'], req['waypoints'][1:]) for p, q, airway, base, _ in routes.AIRWAYS['segments'] if airway == b['via'] and {p, q} == {a['name'], b['name']}]
                if found['available']:
                    self.assertEqual(found['mea_ft'], max(known))
                    self.assertTrue(all(c['altitude_ft'] >= max(known) for c in found['compared']))
                    self.assertGreaterEqual(found['band_ft'][0], max(known))
                else:
                    self.assertTrue(found['note'])

    def test_a_stretch_without_an_mea_gets_no_altitude(self):
        req, corners = way('RJTT', 'RJFF')
        for p in req['waypoints'][:3]:
            p['via'] = ''
        found = cruise.recommend(req, corners, profile(), None)
        self.assertFalse(found['available'])
        self.assertIn('MEA', found['note'])
        straight = {**req, 'waypoints': []}
        self.assertFalse(cruise.recommend(straight, [corners[0], corners[-1]], profile(), None)['available'])

    def test_a_strong_headwind_aloft_brings_it_down(self):
        calm = self.ask(performance='turboprop')
        windy = self.ask(performance='turboprop', air=profile(wind=lambda ft: 10 if ft < 19000 else 10 + (ft - 19000) / 120))
        self.assertLess(windy['altitude_ft'], calm['altitude_ft'])

    def test_ice_and_shear_are_avoided_for_little_fuel_only(self):
        free = self.ask()['altitude_ft']
        # Moist and just below freezing from FL300 up, dry below: the next levels down cost less than the margin.
        icy = self.ask(air=profile(temp=lambda ft: -10, rh=lambda ft: 95 if ft > 34000 else 10))
        self.assertLess(icy['altitude_ft'], free)
        everywhere = self.ask(air=profile(temp=lambda ft: -10, rh=lambda ft: 95))
        self.assertEqual(everywhere['altitude_ft'], free)
        for found in (icy, everywhere):
            chosen = next(c for c in found['compared'] if c['altitude_ft'] == found['altitude_ft'])
            self.assertLessEqual(chosen['fuel_percent'], 10.1)

    def test_a_sigmet_comes_before_the_fuel(self):
        ring = [{'lat': a, 'lon': o} for a, o in ((30, 128), (30, 143), (40, 143), (40, 128))]
        item = {'firId': 'RJJJ', 'rawSigmet': 'x', 'hazard': 'TURB', 'qualifier': 'SEV', 'base': 26000, 'top': 45000, 'coords': ring, 'validFromIso': iso(22, 0), 'validToIso': iso(22, 12)}
        found = self.ask(sigmets={'sigmets': [item]})
        self.assertLess(found['altitude_ft'], 26000)

    def test_a_short_flight_stays_lower(self):
        self.assertLessEqual(self.ask('RJTT', 'RJSK')['altitude_ft'], 28000)


class InTheDocument(Bundles):
    def test_the_altitude_is_used_and_marked(self):
        back = way('RJSK', 'RJTT')[0]['waypoints']
        b = self.bundle(air=upper_air(), altitude_ft=None, waypoints=way('RJTT', 'RJSK')[0]['waypoints'], **{'return': {'etd': iso(22, 7), 'eta': iso(22, 8), 'waypoints': back}})
        there, home = (next(f for f in b['facts'] if f['id'] == i) for i in ('cruise', 'cruise-return'))
        self.assertEqual((there['altitude_ft'] // 1000 % 2, home['altitude_ft'] // 1000 % 2), (1, 0))
        self.assertEqual((b['request']['altitude_ft'], b['request']['altitude_by']), (there['altitude_ft'], 'CAVOK'))
        self.assertEqual(b['request']['return']['altitude_ft'], home['altitude_ft'])
        self.assertFalse([p for p in b['attention'] if '計画高度' in p['title'] or '未入力' in p['title']])

    def test_an_altitude_of_the_person_stays(self):
        b = self.bundle(air=upper_air())
        self.assertNotIn('altitude_by', b['request'])
        self.assertFalse([f for f in b['facts'] if f['id'].startswith('cruise')])


if __name__ == '__main__':
    unittest.main()
