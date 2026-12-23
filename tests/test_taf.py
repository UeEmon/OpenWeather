"""TAF judgement. Groups below follow the shape decoded by the AWC data API (checked 2026-12-21)."""
import datetime as dt
import unittest

from cavok import taf as taf_judge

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
    def test_all_becmg_are_reported_with_the_tempo_on_each_side(self):
        j = taf_judge.judge(RJSK, iso(22, 5))
        self.assertEqual([c['kind'] for c in j['permanent_changes']], ['BECMG', 'BECMG'])
        self.assertEqual([(t['position'], t['text']) for t in j['temporary_changes']],
                         [('after', '視程3000m BR'), ('before', '視程4000m -SHSN -SHRA')])
        self.assertEqual((j['worst_at_time']['category'], j['worst_overall']['category']), ('VMC', 'IMC'))
        self.assertEqual(j['at_time'][0]['text'], '視程8000m シーリング3000ft -SHSN -SHRA 130°6kt')

    def test_nearest_tempo_counts_at_any_distance_but_the_next_but_one_does_not(self):
        positions = lambda t: [(x['position'], x['from'][:8]) for x in taf_judge.judge(RJSK, t)['temporary_changes']]
        self.assertEqual(positions(iso(22, 2)), [('at_time', '12/22 09'), ('after', '12/22 19')])
        self.assertEqual(positions(iso(22, 3)), [('after', '12/22 19'), ('before', '12/22 09')])
        self.assertEqual(positions(iso(22, 12)), [('at_time', '12/22 19'), ('after', '12/23 09'), ('before', '12/22 09')])
        self.assertEqual(positions(iso(22, 20)), [('after', '12/23 09'), ('before', '12/22 19')])
        far = taf(group(None, at(22, 0), at(23, 6), **CLEAR), group('TEMPO', at(23, 4), at(23, 6), visib=0.5, wxString='FG'))
        j = taf_judge.judge(far, iso(22, 1))  # 27 hours away
        self.assertEqual((j['worst_at_time']['category'], j['worst_overall']['category']), ('VMC', 'IMC'))

    def test_becmg_before_is_applied_and_both_states_count_during_the_transition(self):
        winds = lambda t: [s['wind']['dir'] for s in taf_judge.judge(RJSK, t)['at_time']]
        self.assertEqual(winds(iso(22, 7)), [130])
        self.assertEqual(winds(iso(22, 8)), [130, 330])
        self.assertEqual(winds(iso(22, 10)), [330])
        self.assertEqual(winds(iso(22, 16)), [130])
        self.assertEqual([c['phase'] for c in taf_judge.judge(RJSK, iso(22, 13))['permanent_changes']], ['before', 'in_progress'])

    def test_becmg_text_names_only_what_changes(self):
        texts = lambda item: [c['text'] for c in taf_judge.judge(item, iso(22, 5))['permanent_changes']]
        self.assertEqual(texts(RJSK), ['330°4kt', '130°5kt'])
        rain = {**CLEAR, 'wxString': 'RA'}
        self.assertEqual(texts(taf(group(None, at(22, 0), at(22, 8), **rain),
                                   group('BECMG', at(22, 8), at(23, 6), at(22, 9), **CLEAR))), ['NSW'])

    def test_far_becmg_counts_in_overall_worst_but_not_at_the_time(self):
        item = taf(group(None, at(22, 0), at(22, 20), **CLEAR),
                   group('BECMG', at(22, 20), at(23, 6), at(22, 22), **{**CLEAR, 'visib': 0.5, 'wxString': 'FG'}))
        j = taf_judge.judge(item, iso(22, 5))
        self.assertEqual((j['worst_at_time']['category'], j['worst_overall']['category']), ('VMC', 'IMC'))
        self.assertEqual((j['permanent_changes'][0]['trend'], j['permanent_changes'][0]['phase']), ('悪化', 'after'))

    def test_becmg_keeps_elements_it_does_not_state_and_fm_does_not(self):
        base = group(None, at(22, 0), at(22, 6), wdir=10, wspd=8, visib=1.24, clouds=[cloud('BKN', 400)])
        kept = taf_judge.judge(taf(base, group('BECMG', at(22, 6), at(23, 6), at(22, 8), wdir=90, wspd=5)), iso(22, 12))
        self.assertEqual((kept['at_time'][0]['ceiling']['ft'], kept['at_time'][0]['category']), (400, 'IMC'))
        fresh = taf_judge.judge(taf(base, group('FM', at(22, 6), at(23, 6), wdir=90, wspd=5)), iso(22, 12))
        self.assertIsNone(fresh['at_time'][0]['category'])
        self.assertIn('シーリング不明', fresh['at_time'][0]['text'])

    def test_missing_elements_are_unknown_not_vmc(self):
        no_sky = taf_judge.judge(taf(group(None, at(22, 0), at(23, 6), wdir=10, wspd=8, visib='6+')), iso(22, 5))
        self.assertIsNone(no_sky['worst_at_time']['category'])
        self.assertEqual(no_sky['worst_at_time']['ceiling'], '不明')
        low_vis = taf_judge.judge(taf(group(None, at(22, 0), at(23, 6), visib=0.5)), iso(22, 5))
        self.assertEqual(low_vis['at_time'][0]['category'], 'IMC')
        no_height = taf_judge.elements(group(None, 0, 1, clouds=[cloud('OVX', None)]))
        self.assertNotIn('ceiling', no_height)

    def test_category_boundaries_vertical_visibility_and_nsc(self):
        cat = lambda v, base: taf_judge.category(taf_judge.elements(group(None, 0, 1, visib=v, clouds=[cloud('OVC', base)])))
        self.assertEqual([cat('6+', b) for b in (400, 500, 900, 1000, 3000, 3100)], ['IMC'] * 3 + ['VMC'] * 3)
        self.assertEqual([cat(v, 5000) for v in (0.5, 2.9, 3.04, 3.11, 5, 5.59)], ['IMC'] * 3 + ['VMC'] * 3)  # 3.04 is 4,900 m and 3.11 is 5,000 m
        fog = taf_judge.elements(group(None, 0, 1, visib=0.5, vertVis=200, clouds=[cloud('OVX', None)]))
        self.assertEqual(fog['ceiling']['ft'], 200)
        # RJSK 221705Z: AWC keeps vertVis 100 in "BECMG 2300/2302 6000 -SHRA FEW003 BKN012" after "0300 FG VV001".
        lifted = taf_judge.elements(group('BECMG', 0, 1, visib=3.73, vertVis=100, clouds=[cloud('FEW', 300), cloud('BKN', 1200)]))
        self.assertEqual(lifted['ceiling']['ft'], 1200)
        no_layer = taf_judge.elements(group(None, 0, 1, visib=0.5, vertVis=100))
        self.assertEqual(no_layer['ceiling']['ft'], 100)
        self.assertEqual(taf_judge.category(taf_judge.elements(group(None, 0, 1, **CLEAR))), 'VMC')
        self.assertEqual([taf_judge.metres(v) for v in (0.31, 0.5, 1.86, 2.49, 4.97)], [500, 800, 3000, 4000, 8000])

    def test_severity_tells_worse_weather_apart_inside_one_category(self):
        level = lambda v, base: taf_judge.severity(taf_judge.elements(group(None, 0, 1, visib=v, clouds=[cloud('OVC', base)])))
        self.assertEqual([level('6+', 5000), level('6+', 3000), level(4.97, 5000), level(3.04, 5000), level('6+', 400)], [0, 1, 1, 2, 3])
        # Low cloud is VMC only when the visibility is known too.
        self.assertIsNone(taf_judge.category(taf_judge.elements(group(None, 0, 1, clouds=[cloud('OVC', 2000)]))))

    def test_metar_is_judged_from_its_values_not_the_american_category(self):
        # RJAA 231930Z: the provider says MVFR, but 4,900 m is below the 5,000 m of the Japanese VMC.
        rain = {'rawOb': 'METAR RJAA 231930Z AUTO 34010KT 4900 -RA BR FEW002 SCT013 BKN050 06/06', 'visib': 3.04, 'fltCat': 'MVFR',
                'clouds': [cloud('FEW', 200), cloud('SCT', 1300), cloud('BKN', 5000)]}
        self.assertEqual(taf_judge.observed(rain), 'IMC')
        clear = {'rawOb': 'METAR RJFF 232100Z 15003KT CAVOK 06/05', 'visib': '6+', 'clouds': [], 'cover': 'CAVOK'}
        self.assertEqual(taf_judge.observed(clear), 'VMC')
        self.assertIsNone(taf_judge.observed({**clear, 'cover': None}))
        layer = lambda ft, end='': taf_judge.observed({'rawOb': f'METAR RJTT 232130Z 35012KT 9999 FEW{ft // 100:03d} {end}', 'visib': '6+', 'clouds': [cloud('FEW', ft)]})
        self.assertEqual([layer(1000, 'BKN///'), layer(600, 'BKN///'), layer(600, 'NOSIG BKN///')], ['VMC', None, 'VMC'])

    def test_prob_and_gust_and_unread_groups(self):
        item = taf(group(None, at(22, 0), at(23, 6), **CLEAR, notDecoded='19015G25KT'),
                   group('PROB', at(22, 4), at(22, 6), probability=30, visib=0.5, wxString='FG'),
                   group('TEMPO', at(22, 5), at(22, 7), probability=40, wdir=200, wspd=20, wgst=35))
        j = taf_judge.judge(item, iso(22, 5))
        self.assertEqual([t['kind'] for t in j['temporary_changes']], ['PROB30', 'PROB40 TEMPO'])
        self.assertEqual(j['worst_at_time']['max_wind_kt'], 35)
        self.assertIn('読み取れていません', j['limits'][0])

    def test_outside_validity_or_undecoded_is_not_judged(self):
        for item, when in ((RJSK, iso(21, 23)), (RJSK, iso(23, 7)), ({'rawTAF': 'TAF RJSK NIL'}, iso(22, 5))):
            j = taf_judge.judge(item, when)
            self.assertFalse(j['available'])
            self.assertIn('判定していません', j['note'])
        self.assertTrue(taf_judge.judge(RJSK, iso(23, 6))['at_time'])
