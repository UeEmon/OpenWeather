"""The analysis of the upper air: figures from the forecast, close-ups of the charts and what is drawn on them. Without the network."""
import json
import math
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from cavok import aloft, analysis, charts, flight, point, synoptic, upper
from tests.samples import PLAN, at, datasets
from tests.test_charts import bundle, offline
from tests.test_documents import study, written


def pdf(width, height):
    """An empty page of this size."""
    parts = [b'<</Type/Catalog/Pages 2 0 R>>', b'<</Type/Pages/Kids[3 0 R]/Count 1>>', b'<</Type/Page/Parent 2 0 R/MediaBox[0 0 %f %f]/Contents 4 0 R>>' % (width, height), b'<</Length 13>>stream\n0 0 9 9 re f\n\nendstream']
    out, places = b'%PDF-1.4\n', []
    for i, p in enumerate(parts, 1):
        places.append(len(out))
        out += b'%d 0 obj%s\nendobj\n' % (i, p)
    return out + b'xref\n0 5\n0000000000 65535 f \n' + b''.join(b'%010d 00000 n \n' % n for n in places) + b'trailer<</Size 5/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF' % len(out)


def sky(trough=130, speed=10, ground=None):
    """Open-Meteo's answer for a wave whose trough is at this longitude at the last time and goes east with this many degrees in 12 hours."""
    def get(address):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(address).query).items()}
        start, end = (flight.epoch(q[k] + '+00:00') for k in ('start_hour', 'end_hour'))
        times, out = list(range(start, end + 1, 3600)), []
        for lat, lon in zip(map(float, q['latitude'].split(',')), map(float, q['longitude'].split(','))):
            def value(field, t):
                if field == 'geopotential_height_500hPa':
                    return 5500 - 60 * (lat - 38) - 120 * math.cos(math.radians((lon - trough - speed * (t - end) / 43200) * 9))
                return {'wind_speed_300hPa': 130 - 4 * abs(lat - 36), 'temperature_500hPa': -20 - (t - start) / 43200, **(ground or {})}.get(field, 5)
            out.append({'hourly': {'time': times, **{f: [value(f, t) for t in times] for f in q['hourly'].split(',')}}})
        return json.dumps(out if len(out) > 1 else out[0])
    return get


class Pattern(unittest.TestCase):
    def setUp(self):
        upper._cache.clear()
        self.addCleanup(upper._cache.clear)

    def fact(self, **more):
        return synoptic.pattern_fact([(35.5, 139.8), (39.6, 140.2)], at(22, 8), at(22, 10), sky(**more))

    def test_a_trough_a_jet_and_their_movement(self):
        found = self.fact()
        last = found['times'][-1]
        self.assertEqual([t['time'] for t in found['times']], [at(21, 12), at(22, 0), at(22, 12)])
        trough = last['troughs'][0]
        self.assertTrue(all(abs(lon - 130) < 1 for _, lon in trough['line']), trough)
        self.assertEqual([lat for lat, _ in trough['line']], sorted((lat for lat, _ in trough['line']), reverse=True))
        self.assertTrue(abs(trough['east_kt'] - 10 * 60 * math.cos(math.radians(38)) / 12) < 4, trough)
        self.assertTrue(all(abs(lon - 150) < 1 or abs(lon - 110) < 1.5 for r in last['ridges'] for _, lon in r['line']))
        self.assertTrue(all(abs(lat - 36) < 2 for lat, _ in last['jets'][0]['line']))
        self.assertEqual([p['t500_change_12h'] for p in found['along']], [-1, -1, -1])

    def test_no_wave_gives_no_line(self):
        get = sky()
        flat = lambda address: json.dumps([{'hourly': {k: v if k == 'time' else [50] * len(v) for k, v in d['hourly'].items()}} for d in json.loads(get(address))])
        found = synoptic.pattern_fact([(35.5, 139.8), (39.6, 140.2)], at(22, 5), at(22, 7), flat)
        self.assertEqual([(t['troughs'], t['ridges'], t['jets']) for t in found['times']], [([], [], [])] * 3)

    def test_labels_do_not_cover_each_other(self):
        import re
        found = [tuple(map(float, re.search(r'<text x="([\d.]+)" y="([\d.]+)"', s).groups())) for s in aloft.labels([(500, 400, '計算の-36℃線', '#000'), (510, 405, '本州の湿った域', '#111'), (505, 410, '寒気', '#222'), (9999, -50, '端の名前', '#333')], (1000, 800))]
        near = sorted(y for x, y in found[:3])
        self.assertTrue(all(b - a >= aloft.LETTERS + 8 for a, b in zip(near, near[1:])), found)
        self.assertTrue(found[3][0] < 1000 and found[3][1] > 0)

    def test_the_edge_of_the_cold_air(self):
        field = [[-20 - 1.5 * (lat - 30)] * len(synoptic.LONS) for lat in synoptic.LATS]
        found = synoptic.isotherms(field, 500, [(35.5, 139.8), (39.6, 140.2)])
        self.assertEqual([c['temp_c'] for c in found], [-30, -36])
        self.assertTrue(all(abs(lat - (30 + 10 / 1.5)) < .1 for lat, _ in found[0]['line']), found[0])
        self.assertEqual(synoptic.isotherms([[18] * len(synoptic.LONS)] * len(synoptic.LATS), 850, [(35, 139), (39, 140)]), [])

    def test_the_lines_of_cold_air_belong_on_the_maps_of_that_level(self):
        near = {'id': 'chart:forecast-500/1', 'level': None, 'name': '500hPaの気温と700hPaの湿り（T-Tdが3℃未満の域）の予想', 'size': [1000, 800], 'fit': [2740.563, 834.968, -779.818]}
        facts = [{'id': 'pattern', 'available': True, 'times': [{'time': 5, 'jets': [], 'troughs': [], 'ridges': [], 'cold': [{'level': v, 'temp_c': t, 'line': [[38, 130], [38, 140]]} for v, t in ((500, -30), (850, -6))]}]}]
        self.assertEqual([(k, t) for k, _, t in aloft.computed(near, {'valid': 5}, facts)], [('isotherm', '計算の-30℃線')])
        self.assertEqual(aloft.computed({**near, 'name': '500hPaの高度と渦度の予想'}, {'valid': 5}, facts), [])

    def test_without_the_forecast_it_says_so(self):
        with self.assertLogs(level='WARNING'):
            self.assertFalse(synoptic.pattern_fact([(35, 139), (39, 140)], at(22, 5), at(22, 7), offline)['available'])
            self.assertFalse(synoptic.ground_fact(bundle()['airports'], offline)['available'])

    def test_fog_and_unstable_air_become_attention_points(self):
        titles = lambda **ground: [p['title'] for p in flight.gather(datasets().get, flight.validate(PLAN), sky(ground=ground))['attention']]
        calm = {'temperature_2m': 3, 'dew_point_2m': 2, 'wind_speed_10m': 3, 'lifted_index': 4, 'cape': 0}
        self.assertTrue(any('霧の出やすい' in t for t in titles(**calm)))
        upper._cache.clear()
        stormy = titles(**{**calm, 'wind_speed_10m': 12, 'lifted_index': -3, 'cape': 900})
        self.assertFalse(any('霧の出やすい' in t for t in stormy))
        self.assertTrue(any('不安定' in t for t in stormy))


class Stability(unittest.TestCase):
    def levels(self, *rows):
        return [{'hpa': p, 'ft': round(upper.pressure_altitude_ft(p)), 'temp_c': t, 'rh': rh, 'wind_kt': 10, 'wind_dir': 270} for p, t, rh in rows]

    def test_lifted_air(self):
        self.assertAlmostEqual(upper.lifted(20, -40, 850, 700), 293.15 * (700 / 850) ** .2857 - 273.15, 1)  # dry all the way
        for t, wanted in ((0, -29.6), (10, -14.7), (16, -5.5), (20, .4)):  # where the equivalent potential temperature (Bolton 1980) stays the same
            self.assertAlmostEqual(upper.lifted(t, t, 850, 500), wanted, delta=.4)
        self.assertAlmostEqual(upper.dew_point(20, 100), 20, 3)

    def test_indices(self):
        warm = upper.indices(self.levels((1000, 27, 85), (925, 23, 85), (850, 19, 90), (700, 8, 80), (500, -9, 60)))
        self.assertTrue(warm['showalter'] < 0 and warm['k_index'] > 35, warm)
        cold = upper.indices(self.levels((1000, 2, 60), (925, 4, 40), (850, 1, 40), (700, -5, 30), (500, -20, 20)))
        self.assertTrue(cold['showalter'] > 5, cold)
        self.assertEqual([round(v['warmer_c']) for v in cold['inversions']], [2])
        self.assertIsNone(upper.indices(self.levels((1000, 2, 60), (925, 4, 40)))['showalter'])

    def test_turbulence_under_thick_middle_cloud(self):
        under = lambda *rh: upper.indices(self.levels((850, 2, 40), (700, -6, rh[0]), (500, -18, rh[1]), (400, -28, rh[2])))['cloud_base_ft']
        self.assertEqual(under(30, 95, 90), round(upper.pressure_altitude_ft(500)))
        self.assertIsNone(under(75, 95, 90))
        self.assertIsNone(under(30, 95, 20))


class OnTheCharts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.bundle = Path(folder.name), bundle()

    def sheet(self, name='fxfe502', cid='chart:forecast-vorticity', ahead=12, size=aloft.NEW):
        return {'id': cid, 'name': '図', 'available': True, 'file': 'w.png', 'valid': at(22, 0), 'valid_jst': 'x', 'issued_jst': 'x', 'gap_hours': 0, 'what': '', 'how': '',
                'near': aloft.close_ups(pdf(*size), f'https://x/{name}_12.pdf', ahead * 3600, self.bundle, self.folder / 'w.png', cid)}

    def mark(self, **more):
        return {'number': 1, 'chart': 'chart:forecast-vorticity/1', 'kind': 'trough', 'points': [{'lat': 44, 'lon': 134}, {'lat': 36, 'lon': 135}], 'label': '谷', 'basis': '曲がり', **more}

    def test_the_route_is_inside_every_close_up(self):
        for name, ahead, size, maps in (('aupq35', 0, aloft.OLD, 2), ('aupq78', 0, aloft.OLD, 2), ('fxfe5782', 24, aloft.NEW, 2), ('fxfe504', 36, aloft.NEW, 1)):
            near = self.sheet(name, 'chart:x', ahead, size)['near']
            self.assertEqual(len(near), maps)
            for n in near:
                self.assertEqual(point.size_of(self.folder / n['file']), tuple(n['size']))
                for lat, lon in self.bundle['route']:
                    x, y = aloft.spot(n, lat, lon)
                    self.assertTrue(0 < x < n['size'][0] and 0 < y < n['size'][1], (name, x, y))

    def test_a_new_layout_is_refused(self):
        with self.assertRaises(ValueError):
            self.sheet(size=(800, 600))
        with self.assertLogs(level='WARNING'):
            self.assertEqual(charts.near_route('https://x/fxfe502_12.pdf', pdf(800, 600), 43200, self.bundle, self.folder / 'w.png', 'chart:x'), [])

    def test_only_marks_that_can_be_placed_are_kept(self):
        sheet = [self.sheet()]
        bad = [self.mark(chart='chart:x/1'), self.mark(points=[{'lat': 44, 'lon': 134}]), self.mark(points=[{'lat': -30, 'lon': 10}, {'lat': 0, 'lon': 0}]), self.mark(kind='moist')]
        with self.assertLogs(level='WARNING'):
            kept = aloft.usable([self.mark(), *bad, self.mark(kind='cold', label='寒' * 99)], sheet)
        self.assertEqual([(m['kind'], len(m['points'])) for m in kept], [('trough', 2), ('cold', 1)])
        self.assertEqual(len(kept[1]['label']), aloft.LABEL)

    def test_marks_and_computed_lines_are_drawn_for_the_same_time_only(self):
        sheet, line = [self.sheet()], {'line': [[44, 133], [36, 134]], 'strength_m': 90}
        fact = lambda t: {'id': 'pattern', 'available': True, 'times': [{'time': t, 'troughs': [line], 'ridges': [], 'jets': []}]}
        self.assertEqual(aloft.draw(sheet, [fact(at(22, 12))], [], self.folder), {})
        self.assertEqual(aloft.draw(sheet, [fact(at(22, 0))], [], self.folder, ending='computed'), {'chart:forecast-vorticity/1': 'w-near-1-computed.png'})
        drawn = aloft.draw(sheet, [], [self.mark(), self.mark(kind='moist', points=[{'lat': a, 'lon': b} for a, b in ((40, 138), (40, 143), (36, 141))])], self.folder)
        self.assertNotEqual((self.folder / drawn['chart:forecast-vorticity/1']).read_bytes(), (self.folder / 'w-near-1.png').read_bytes())

    def test_the_second_ai_sees_what_was_drawn(self):
        (self.folder / 'w.png').write_bytes((self.folder / self.sheet()['near'][0]['file']).read_bytes())
        sheet, calls = [self.sheet()], []

        def generate(provider, system, parts, schema, *rest):
            calls.append(parts)
            if provider == 'gemini':
                return {'issues': [{'where': '印1', 'problem': 'ずれ'}] if len(calls) == 2 else []}, 'm'
            again = len(calls) > 2
            moved = self.mark(points=[{'lat': 44, 'lon': 130}, {'lat': 36, 'lon': 131}], label='', basis='')
            return written(self.bundle, sheet, study=study('' if again else '解析', [moved if again else self.mark()])), 'm'
        result, checks = analysis.analyse('claude', 'gemini', self.bundle, sheet, [], self.folder, generate=generate)
        names = lambda parts: [p.name for p in parts if isinstance(p, Path)]
        self.assertIn('w-near-1.png', names(calls[0]))
        self.assertIn('w-near-1-marked.png', names(calls[1]))
        self.assertNotIn('w-near-1.png', names(calls[1]))
        self.assertEqual([(m['points'][0]['lon'], m['label']) for m in result['study']['marks']], [(130, '谷')])
        self.assertEqual(result['study']['jet']['text'], '解析')
        self.assertTrue(checks[-1]['ok'])

    def test_a_mark_can_be_taken_back(self):
        first = written(self.bundle, [], study=study(marks=[self.mark(), self.mark(number=2)]))
        joined = analysis.merge(first, written(self.bundle, [], study=study('', [self.mark(points=[], label='', basis='')])))
        self.assertEqual([m['number'] for m in joined['study']['marks']], [2])

    def test_upper_air_charts_are_there_for_every_flight(self):
        for plan in ({}, {'altitude_ft': 3000, 'aircraft': 'helicopter'}, {'altitude_ft': 39000}):
            quiet = {**bundle(**plan), 'attention': []}
            ids = [c['id'].split(':')[1] for c in charts.plan(quiet, at(22, 4), offline)]
            self.assertTrue({'upper-300', 'upper-850', 'forecast-vorticity', 'forecast-500'} <= set(ids), plan)


if __name__ == '__main__':
    unittest.main()
