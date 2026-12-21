"""TAF judgement. Groups below follow the shape decoded by the AWC data API (checked 2026-12-21)."""
import datetime as dt
from pathlib import Path
import sys
import unittest
import xml.etree.ElementTree as ET
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import facts
import scriptgen
import server
import slides
import taf_judge

UTC = dt.timezone.utc


def at(day, hour, minute=0):
    return int(dt.datetime(2026, 12, day, hour, minute, tzinfo=UTC).timestamp())


def iso(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=UTC).isoformat()


def group(change, start, end, bec=None, **kw):
    base = {'fcstChange': change, 'timeFrom': start, 'timeTo': end, 'timeBec': bec, 'probability': None, 'wdir': None,
            'wspd': None, 'wgst': None, 'visib': '', 'vertVis': None, 'wxString': None, 'clouds': [], 'notDecoded': None}
    return {**base, **kw}


def cloud(cover, base, kind=None):
    return {'cover': cover, 'base': base, 'type': kind}


def taf(*groups, start=(22, 0), end=(23, 6)):
    return {'fcsts': list(groups), 'validFromIso': iso(*start), 'validToIso': iso(*end), 'rawTAF': 'TAF RJSK 212305Z 2200/2306 13006KT',
            'issueTime': iso(21, 23, 5), 'lat': 39.6, 'lon': 140.2}


# RJSK 212305Z, as decoded by AWC
SKY = [cloud('FEW', 1500), cloud('BKN', 3000)]
RJSK = taf(
    group(None, at(22, 0), at(22, 8), wdir=130, wspd=6, visib=4.97, wxString='-SHSN -SHRA', clouds=SKY),
    group('TEMPO', at(22, 0), at(22, 3), visib=2.49, wxString='-SHSN -SHRA'),
    group('BECMG', at(22, 8), at(22, 12), at(22, 10), wdir=330, wspd=4, visib=4.97, wxString='-SHSN -SHRA', clouds=SKY),
    group('TEMPO', at(22, 10), at(22, 18), visib=1.86, wxString='BR'),
    group('BECMG', at(22, 12), at(23, 6), at(22, 15), wdir=130, wspd=5, visib=4.97, wxString='-SHSN -SHRA', clouds=SKY),
    group('TEMPO', at(23, 0), at(23, 6), visib=2.49, wxString='-TSRA -TSGS BR',
          clouds=[cloud('FEW', 300), cloud('BKN', 800), cloud('FEW', 2000, 'CB')]))
CLEAR = dict(wdir=10, wspd=8, visib='6+', wxString='NSW', clouds=[cloud('NSC', None)])


class JudgeTests(unittest.TestCase):
    def test_all_becmg_are_reported_but_tempo_only_near_the_time(self):
        j = taf_judge.judge(RJSK, iso(22, 5))
        self.assertEqual([c['kind'] for c in j['permanent_changes']], ['BECMG', 'BECMG'])
        self.assertEqual(j['temporary_changes'], [])
        self.assertEqual(j['worst_in_window']['category'], 'MVFR')
        self.assertEqual(j['at_time'][0]['text'], '視程8000m シーリング3000ft -SHSN -SHRA 130°6kt')

    def test_tempo_is_used_within_one_hour_before_and_after(self):
        for when, found in ((iso(22, 3, 59), 1), (iso(22, 4), 0), (iso(22, 8, 59), 0), (iso(22, 9), 1)):
            self.assertEqual(len(taf_judge.judge(RJSK, when)['temporary_changes']), found, when)
        j = taf_judge.judge(RJSK, iso(22, 9))
        self.assertFalse(j['temporary_changes'][0]['at_time'])
        self.assertEqual((j['worst_in_window']['category'], j['worst_in_window']['visibility']), ('IFR', '3000m'))

    def test_becmg_before_is_applied_and_both_states_count_during_the_transition(self):
        winds = lambda t: [s['wind']['dir'] for s in taf_judge.judge(RJSK, t)['at_time']]
        self.assertEqual(winds(iso(22, 7)), [130])
        self.assertEqual(winds(iso(22, 8)), [130, 330])
        self.assertEqual(winds(iso(22, 10)), [330])
        self.assertEqual(winds(iso(22, 16)), [130])
        self.assertEqual([c['phase'] for c in taf_judge.judge(RJSK, iso(22, 13))['permanent_changes']], ['before', 'in_progress'])

    def test_far_becmg_shows_in_taf_worst_but_not_in_window_worst(self):
        item = taf(group(None, at(22, 0), at(22, 20), **CLEAR),
                   group('BECMG', at(22, 20), at(23, 6), at(22, 22), **{**CLEAR, 'visib': 0.5, 'wxString': 'FG'}))
        j = taf_judge.judge(item, iso(22, 5))
        self.assertEqual((j['worst_in_window']['category'], j['worst_permanent_in_taf']['category']), ('VFR', 'LIFR'))
        self.assertEqual((j['permanent_changes'][0]['trend'], j['permanent_changes'][0]['phase']), ('悪化', 'after'))

    def test_becmg_keeps_elements_it_does_not_state_and_fm_does_not(self):
        base = group(None, at(22, 0), at(22, 6), wdir=10, wspd=8, visib=1.24, clouds=[cloud('BKN', 400)])
        kept = taf_judge.judge(taf(base, group('BECMG', at(22, 6), at(23, 6), at(22, 8), wdir=90, wspd=5)), iso(22, 12))
        self.assertEqual((kept['at_time'][0]['ceiling']['ft'], kept['at_time'][0]['category']), (400, 'LIFR'))
        fresh = taf_judge.judge(taf(base, group('FM', at(22, 6), at(23, 6), wdir=90, wspd=5)), iso(22, 12))
        self.assertIsNone(fresh['at_time'][0]['category'])
        self.assertIn('シーリング不明', fresh['at_time'][0]['text'])

    def test_missing_elements_are_unknown_not_vfr(self):
        no_sky = taf_judge.judge(taf(group(None, at(22, 0), at(23, 6), wdir=10, wspd=8, visib='6+')), iso(22, 5))
        self.assertIsNone(no_sky['worst_in_window']['category'])
        self.assertEqual(no_sky['worst_in_window']['ceiling'], '不明')
        low_vis = taf_judge.judge(taf(group(None, at(22, 0), at(23, 6), visib=0.5)), iso(22, 5))
        self.assertEqual(low_vis['at_time'][0]['category'], 'LIFR')
        no_height = taf_judge.elements(group(None, 0, 1, clouds=[cloud('OVX', None)]))
        self.assertNotIn('ceiling', no_height)

    def test_category_boundaries_vertical_visibility_and_nsc(self):
        cat = lambda v, base: taf_judge.category(taf_judge.elements(group(None, 0, 1, visib=v, clouds=[cloud('OVC', base)])))
        self.assertEqual([cat('6+', b) for b in (400, 500, 900, 1000, 3000, 3100)], ['LIFR', 'IFR', 'IFR', 'MVFR', 'MVFR', 'VFR'])
        self.assertEqual([cat(v, 5000) for v in (0.5, 1, 2.9, 3, 5, 5.59)], ['LIFR', 'IFR', 'IFR', 'MVFR', 'MVFR', 'VFR'])
        fog = taf_judge.elements(group(None, 0, 1, visib=0.5, vertVis=200, clouds=[cloud('OVX', None)]))
        self.assertEqual(fog['ceiling']['ft'], 200)
        self.assertEqual(taf_judge.category(taf_judge.elements(group(None, 0, 1, **CLEAR))), 'VFR')
        self.assertEqual([taf_judge.metres(v) for v in (0.31, 0.5, 1.86, 2.49, 4.97)], [500, 800, 3000, 4000, 8000])

    def test_prob_and_gust_and_unread_groups(self):
        item = taf(group(None, at(22, 0), at(23, 6), **CLEAR, notDecoded='19015G25KT'),
                   group('PROB', at(22, 4), at(22, 6), probability=30, visib=0.5, wxString='FG'),
                   group('TEMPO', at(22, 5), at(22, 7), probability=40, wdir=200, wspd=20, wgst=35))
        j = taf_judge.judge(item, iso(22, 5))
        self.assertEqual([t['kind'] for t in j['temporary_changes']], ['PROB30', 'PROB40 TEMPO'])
        self.assertEqual(j['worst_in_window']['max_wind_kt'], 35)
        self.assertIn('読み取れていません', j['limits'][0])

    def test_outside_validity_or_undecoded_is_not_judged(self):
        for item, when in ((RJSK, iso(21, 23)), (RJSK, iso(23, 7)), ({'rawTAF': 'TAF RJSK NIL'}, iso(22, 5))):
            j = taf_judge.judge(item, when)
            self.assertFalse(j['available'])
            self.assertIn('判定していません', j['note'])
        self.assertIn('有効期間外', taf_judge.judge(RJSK, iso(22, 0, 30))['limits'][0])
        self.assertTrue(taf_judge.judge(RJSK, iso(23, 6))['at_time'])


class BriefingTests(unittest.TestCase):
    def bundle(self, item=RJSK, **req):
        api = {'/api/v1/aviation-taf': {'forecasts': {'RJSK': item}}, '/api/v1/aviation-metar': {'latest': {
            'RJSK': {'rawOb': 'METAR RJSK 220400Z 13006KT 8000', 'obsTimeIso': iso(22, 4), 'wdir': 130, 'wspd': 6, 'visib': 4.97,
                     'lat': 39.6, 'lon': 140.2}}}}
        request = facts.validate_request({'departure': 'RJSK', 'arrival': 'RJSK', **req})
        return facts.gather('x', request, lambda base, path: api.get(path))

    def test_departure_and_arrival_at_one_airport_get_their_own_judgement(self):
        by_id = {f['id']: f for f in self.bundle(etd=iso(22, 5), eta=iso(22, 9))['facts']}
        self.assertEqual(by_id['tafjudge:departure']['worst_in_window']['category'], 'MVFR')
        self.assertEqual(by_id['tafjudge:arrival']['worst_in_window']['category'], 'IFR')

    def test_missing_time_is_said_and_never_estimated(self):
        by_id = {f['id']: f for f in self.bundle(etd=iso(22, 5))['facts']}
        self.assertFalse(by_id['tafjudge:arrival']['available'])
        self.assertIn('到着予定時刻の入力がない', by_id['tafjudge:arrival']['note'])

    def test_eta_must_follow_etd(self):
        with self.assertRaises(facts.RequestError):
            self.bundle(etd=iso(22, 9), eta=iso(22, 5))
        with self.assertRaises(facts.RequestError):
            self.bundle(eta='soon')

    def test_narration_and_slide_carry_the_judgement(self):
        b = self.bundle(etd=iso(22, 5), eta=iso(22, 9))
        script, _ = scriptgen.write(b, facts.focus_options(b), 'template', 'none')
        dep, arr = (next(s for s in script['scenes'] if s['kind'] == k) for k in ('departure', 'arrival'))
        self.assertIn('MVFR区分', dep['narration'])
        self.assertIn('変化の途中', arr['narration'])
        self.assertIn('一時的に視程3000メートル', arr['narration'])
        self.assertTrue(all(len(s['narration']) <= scriptgen.NARRATION_MAX * 1.2 for s in script['scenes']))
        self.assertNotIn('"lines"', scriptgen.prompt_payload(b))
        times = [{'start': i, 'end': i + 1} for i in range(len(script['scenes']))]
        t = server.build_timeline(b, script, times, len(times), [], False)
        svg = slides.slide_svg(t, script['scenes'].index(arr), {}, False)
        ET.fromstring(svg)
        self.assertIn('ETA 12/22 18:00 JST', svg)
        self.assertIn('前後1時間の最悪: IFR', svg)
        self.assertEqual(svg.count('・BECMG'), 2)
        self.assertEqual(svg.count('8000m'), 4)  # two states now, two BECMG; values are not split between lines
        self.assertIn(arr['narration'][-8:], svg)  # the caption shows the narration to its end


if __name__ == '__main__':
    unittest.main()
