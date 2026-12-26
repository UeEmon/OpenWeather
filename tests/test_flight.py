import json
import unittest

from cavok import flight, taf, upper
from tests.samples import PLAN, datasets, iso, metar, upper_air


class Plan(unittest.TestCase):
    def test_bad_plans_are_refused(self):
        for change in ({'arrival': 'XXXX'}, {'arrival': 'RJTT'}, {'eta': PLAN['etd']}, {'etd': 'soon'}, {'altitude_ft': 100}, {'altitude_ft': '24000'},
                       {'eta': iso(23, 6)}, {'waypoints': [{'lat': 91, 'lon': 0}]}, {'waypoints': [{}]}, {'other': 1}):
            with self.assertRaises(flight.RequestError, msg=change):
                flight.validate({**PLAN, **change})
        with self.assertRaises(flight.RequestError):
            flight.validate([])

    def test_time_without_a_zone_is_japan_time(self):
        self.assertEqual(flight.validate({**PLAN, 'etd': '2026-12-22T10:00', 'eta': '2026-12-22T11:00'})['etd'], '2026-12-22T10:00+09:00')


    def test_only_a_helicopter_uses_heliports_and_landing_sites(self):
        site = {'name': ' 河川敷  A ', 'lat': '35.7', 'lon': 139.6}
        for place in ('RJTI', site):
            with self.assertRaises(flight.RequestError):
                flight.validate({**PLAN, 'departure': place})
            req = flight.validate({**PLAN, 'departure': place, 'aircraft': 'helicopter'})
        self.assertEqual((req['names']['departure'], req['sites'][req['departure']]['lat']), ('河川敷 A', 35.7))
        for bad in ({'lat': 139.6, 'lon': 35.7}, {'name': 'x'}, {'lat': 'nan', 'lon': 139}):
            with self.assertRaises(flight.RequestError, msg=bad):
                flight.validate({**PLAN, 'departure': bad, 'aircraft': 'helicopter'})
        with self.assertRaises(flight.RequestError):
            flight.validate({**PLAN, 'aircraft': 'balloon'})
        with self.assertRaises(flight.RequestError):  # the same spot twice, under two names
            flight.validate({**PLAN, 'departure': site, 'arrival': {**site, 'name': 'B'}, 'aircraft': 'helicopter'})

    def test_military_aerodromes_can_be_chosen(self):
        self.assertEqual(flight.validate({**PLAN, 'departure': 'RJTJ', 'alternate': 'RJTY'})['names']['alternate'], '横田（米軍）')


class Bundles(unittest.TestCase):
    def bundle(self, change=None, air=None, **plan):
        upper._cache.clear()
        data = datasets()
        data.update(change or {})

        def get(url):
            if air is None:
                raise OSError
            return json.dumps(air).encode()
        return flight.gather(data.get, flight.validate({**PLAN, **plan}), get)

    def titles(self, bundle):
        return [(p['level'], p['title']) for p in bundle['attention']]


class Gather(Bundles):
    def test_missing_data_is_said_and_never_filled(self):
        b = self.bundle({'sigmet': None, 'aireport': None})
        facts = {f['id']: f for f in b['facts']}
        for key in ('taf:RJTT', 'judge:departure', 'sigmet:none', 'aireport:none', 'upper', 'notam', 'navwarn'):
            self.assertFalse(facts[key]['available'], key)
            self.assertTrue(facts[key]['note'])
        self.assertIn(('unknown', '羽田の予報を判定できていません'), self.titles(b))
        self.assertIn(('unknown', '上空の予報がありません'), self.titles(b))
        self.assertGreater(b['distance_nm'], 200)

    def test_each_airport_is_judged_at_its_own_time(self):
        b = self.bundle(departure='RJSK', arrival='RJSK', waypoints=[{'lat': 39, 'lon': 139}], eta=iso(22, 9))
        judged = {f['id']: f for f in b['facts']}
        self.assertEqual(len(judged['judge:departure']['at_time']), 1)
        self.assertEqual(len(judged['judge:arrival']['at_time']), 2)
        self.assertEqual(sum(f['id'] == 'metar:RJSK' for f in b['facts']), 1)

    def test_place_without_reports_shows_the_nearest_ones_as_a_hint(self):
        fog = {'RJTT': metar('RJTT', 35.55, 139.78, 0.5)}
        b = self.bundle({'metar': {'latest': fog, 'stale': False}}, departure='RJTJ')  # Iruma, about 46 km from Haneda
        facts = {f['id']: f for f in b['facts']}
        self.assertFalse(facts['metar:RJTJ']['available'])
        self.assertTrue(facts['metar:RJTT']['available'])
        self.assertEqual(b['airports']['departure']['near']['metar']['icao'], 'RJTT')
        self.assertNotIn('taf', b['airports']['departure']['near'])  # Akita is too far to say anything about Iruma
        self.assertIn(('unknown', '入間の実況がありません'), self.titles(b))
        self.assertTrue(any(level == 'caution' and '参考の羽田' in title for level, title in self.titles(b)))

    def test_nothing_collected_is_unknown_everywhere(self):
        b = self.bundle({'metar': None, 'taf': None})
        self.assertEqual({p['level'] for p in b['attention'] if p['place'].startswith(('出発', '到着'))}, {'unknown'})

    def test_forecast_of_the_nearest_airport_never_becomes_a_warning_of_the_place(self):
        b = self.bundle(arrival={'name': '河川敷', 'lat': 39.7, 'lon': 140.1}, aircraft='helicopter')
        judged = {f['id']: f for f in b['facts']}
        self.assertTrue(judged['judge:arrival-near']['available'])
        self.assertFalse(judged['judge:arrival']['available'])
        self.assertFalse([p for p in b['attention'] if p['level'] == 'warning' and p['place'].startswith('到着')])

    def test_sigmet_counts_by_area_time_and_altitude(self):
        area = lambda lat: [{'lat': lat + a, 'lon': 140 + o} for a, o in ((-1, -2), (-1, 2), (1, 2), (1, -2))]
        item = {'firId': 'RJJJ', 'rawSigmet': 'RJJJ SIGMET 1', 'hazard': 'TURB', 'qualifier': 'SEV', 'base': 20000, 'top': 30000, 'coords': area(37),
                'validFromIso': iso(22, 4), 'validToIso': iso(22, 8)}
        level = lambda **k: [p[0] for p in self.titles(self.bundle({'sigmet': {'sigmets': [{**item, **k}]}})) if 'SIGMET' in p[1]]
        self.assertEqual(level(), ['warning'])
        self.assertEqual(level(top=22000), ['caution'])
        self.assertEqual(level(validFromIso=iso(22, 7)), ['caution'])
        self.assertEqual(level(coords=area(20)), [])
        self.assertEqual(level(coords=[]), ['caution'])

    def test_upper_shear_is_a_guide_and_not_an_icao_class(self):
        b = self.bundle(air=upper_air(), altitude_ft=22000)
        found = next(p for p in b['attention'] if '鉛直シアー' in p['title'])
        self.assertEqual(found['level'], 'warning')
        self.assertIn('可能性', found['detail'])
        self.assertIn('ICAOの区分ではない', found['rule'])
        self.assertFalse([p for p in self.bundle(air=upper_air(), altitude_ft=6000)['attention'] if '鉛直シアー' in p['title']])

    def test_without_an_altitude_shear_and_ice_are_told_by_height(self):
        b = self.bundle(air=upper_air(), altitude_ft=None)
        found = {p['title']: p for p in b['attention'] if '未入力' in p['title']}
        self.assertEqual([p['level'] for p in found.values()], ['caution', 'caution', 'unknown'])
        self.assertIn('18.9kt/1,000ft', found['鉛直シアーの大きい高度帯（巡航高度が未入力）']['detail'])
        self.assertIn('9/9地点', found['着氷しやすい気温と湿りの高度帯（巡航高度が未入力）']['detail'])
        self.assertFalse([p for p in b['attention'] if '計画高度' in p['title'] + p['detail']])
        self.assertIn('全ての高度', next(f['note'] for f in b['facts'] if f['id'] == 'aireport:none'))
        self.assertFalse([p for p in self.bundle(air=upper_air())['attention'] if '未入力' in p['title']])

    def test_without_an_altitude_a_helicopter_is_looked_at_low(self):
        titles = [t for _, t in self.titles(self.bundle(air=upper_air(), altitude_ft=None, aircraft='helicopter'))]
        self.assertIn('巡航高度が未入力', titles)
        self.assertFalse([t for t in titles if '鉛直シアー' in t])  # it is above 20,000 ft

    def test_without_an_altitude_and_forecast_only_the_gap_is_told(self):
        self.assertEqual([p[1] for p in self.titles(self.bundle(altitude_ft=None)) if '未入力' in p[1]], ['巡航高度が未入力'])

    def test_low_level_wind_shear_report(self):
        data = datasets()['metar']
        data['latest']['RJTT']['rawOb'] = 'METAR RJTT 220400Z 13006KT 9999 FEW030 WS R34L'
        self.assertIn(('warning', '羽田で低層ウインドシアーの報告'), self.titles(self.bundle({'metar': data})))


class Ways(Bundles):
    """A stop on the way and a round trip."""
    SEA = {'lat': 38, 'lon': 142.5, 'name': '監視点', 'hold_min': 60}
    BACK = {'etd': iso(22, 9), 'eta': iso(22, 11), 'altitude_ft': 23000}

    def test_bad_stops_and_ways_back_are_refused(self):
        for change in ({'waypoints': [{**self.SEA, 'hold_min': n}]} for n in (-1, 601, '60', 1.5, True)):
            with self.assertRaises(flight.RequestError, msg=change):
                flight.validate({**PLAN, **change})
        for change in ({'waypoints': [{**self.SEA, 'hold_min': 70}]}, {'waypoints': [{**self.SEA, 'hold_min': 1}] * 6}, {'waypoints': [{**self.SEA, 'place': 'XXXX'}]}, {'waypoints': [{**self.SEA, 'place': 'RJTI'}]},
                       {'return': {**self.BACK, 'etd': iso(22, 5)}}, {'return': {**self.BACK, 'eta': iso(22, 9)}}, {'return': {**self.BACK, 'etd': iso(26, 9), 'eta': iso(26, 10)}}, {'return': {**self.BACK, 'departure': 'RJTT'}},
                       {'return': 'yes'}, {'arrival': 'RJTT', 'waypoints': [{**self.SEA, 'hold_min': 5}], 'return': self.BACK}):
            with self.assertRaises(flight.RequestError, msg=change):
                flight.validate({**PLAN, **change})

    def test_the_clock_stops_over_a_point(self):
        points = [{'hold_min': 30}, {}, {'hold_min': 10}]
        passage = flight.Passage([(35, 139), (35, 140), (35, 141), (35, 142), (35, 143)], points, 0, 8000)  # 5,600 s on the move, four equal legs
        self.assertEqual([round(passage.at(f)) for f in (0, 0.25, 0.26, 0.5, 0.75, 1)], [0, 1400, 3256, 4600, 6000, 8000])
        self.assertEqual([(round(a), round(b)) for _, _, a, b in passage.visits()], [(1400, 3200), (6000, 6600)])

    def test_a_flight_out_to_a_point_and_home_again(self):
        b = self.bundle(arrival='RJTT', waypoints=[self.SEA], eta=iso(22, 8))
        stop = b['airports']['stop1']
        self.assertEqual((stop['kind'], flight.epoch(stop['until']) - flight.epoch(stop['at'])), ('point', 3600))
        self.assertAlmostEqual(flight.epoch(stop['at']) - flight.epoch(PLAN['etd']), flight.epoch(iso(22, 8)) - flight.epoch(stop['until']), delta=61)
        self.assertIn('監視点（滞空60分）', b['route_text'])
        self.assertIn(('unknown', '滞空する監視点の近くに予報のある空港がありません'), self.titles(b))
        self.assertFalse([t for _, t in self.titles(b) if '監視点' in t and '実況' in t])  # nothing is ever observed at sea

    def test_a_point_uses_the_worst_forecast_nearby_while_the_flight_stays(self):
        near = {'lat': 39.7, 'lon': 139.6, 'name': '沖', 'hold_min': 180}
        b = self.bundle(arrival='RJTT', waypoints=[near], eta=iso(22, 13))
        facts = {f['id']: f for f in b['facts']}
        judged, stop = facts['judge:stop1-near'], b['airports']['stop1']
        rank = lambda t: taf.judge(datasets()['taf']['forecasts']['RJSK'], t)['worst_at_time']['severity']
        self.assertGreaterEqual(judged['worst_at_time']['severity'], max(rank(stop['at']), rank(stop['until'])))
        self.assertFalse([p for p in b['attention'] if p['level'] == 'warning' and p['place'].startswith('経由')])

    def test_an_aerodrome_on_the_way_has_its_own_reports(self):
        b = self.bundle(arrival='RJTT', waypoints=[{'place': 'RJSK', 'lat': 0, 'lon': 0, 'hold_min': 40}], eta=iso(22, 9))
        facts = {f['id']: f for f in b['facts']}
        self.assertEqual((b['airports']['stop1']['name'], b['request']['waypoints'][0]['lat']), ('秋田', flight.PLACES['RJSK']['lat']))
        self.assertTrue(facts['judge:stop1']['available'] and facts['metar:RJSK']['available'])

    def test_the_way_back_is_judged_at_its_own_times_and_altitude(self):
        b = self.bundle(air=None, **{'return': self.BACK})
        facts = {f['id']: f for f in b['facts']}
        self.assertEqual((b['airports']['return_departure']['icao'], b['airports']['return_arrival']['icao']), ('RJSK', 'RJTT'))
        self.assertNotEqual(facts['judge:arrival']['time_jst'], facts['judge:return_departure']['time_jst'])
        self.assertEqual((b['back']['route_text'], b['back']['corners']), ('RJSK DCT RJTT', b['corners'][::-1]))
        self.assertIn('upper-return', facts)
        self.assertEqual(sum('羽田の実況' in t for _, t in self.titles(b)), 0)
        self.assertEqual(flight.ways(b['request'])[1][2]['altitude_ft'], 23000)
        self.assertEqual(flight.ways(flight.validate({**PLAN, 'return': {'etd': iso(22, 9), 'eta': iso(22, 11)}}))[1][2].get('altitude_ft'), None)  # the other direction, another altitude

    def test_a_sigmet_only_on_the_way_back_counts_there(self):
        area = [{'lat': 37 + a, 'lon': 140 + o} for a, o in ((-1, -2), (-1, 2), (1, 2), (1, -2))]
        item = {'firId': 'RJJJ', 'rawSigmet': 'RJJJ SIGMET 1', 'hazard': 'TURB', 'base': 20000, 'top': 30000, 'coords': area, 'validFromIso': iso(22, 8), 'validToIso': iso(22, 12)}
        b = self.bundle({'sigmet': {'sigmets': [item]}}, **{'return': self.BACK})
        found = [p for p in b['attention'] if 'SIGMET' in p['title']]
        self.assertEqual([(p['level'], '復路で' in p['detail'], '往路と' in p['detail']) for p in found], [('warning', True, False)])
        both = self.bundle({'sigmet': {'sigmets': [{**item, 'validFromIso': iso(22, 4)}]}}, **{'return': self.BACK})
        self.assertEqual(sum(f['type'] == 'SIGMET' for f in both['facts']), 1)
        self.assertIn('往路と復路で', next(p for p in both['attention'] if 'SIGMET' in p['title'])['detail'])


class Upper(unittest.TestCase):
    def test_wind_direction_mixes_through_north(self):
        level = lambda ft, d: {'ft': ft, 'temp_c': 0, 'rh': 50, 'wind_kt': 20, 'wind_dir': d}
        self.assertIn(upper.at_altitude([level(0, 350), level(1000, 10)], 500)['wind_dir'], (0, 360))
        self.assertIsNone(upper.at_altitude([level(0, 350), level(1000, 10)], 2000))
