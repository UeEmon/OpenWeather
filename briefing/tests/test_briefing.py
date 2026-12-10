import json
from pathlib import Path
import sys
import tempfile
import unittest
import wave
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import facts
import providers
import scriptgen
import speech

SIGMET_CROSS = {'firId': 'RJJJ', 'hazard': 'TURB', 'qualifier': 'SEV', 'base': 15000, 'top': 25000,
                'rawSigmet': 'RJJJ SIGMET U01 VALID 100822/101222 RJTD- SEV TURB=', 'validFromIso': '2026-12-10T08:22:00Z',
                'validToIso': '2026-12-10T12:22:00Z',
                'coords': [{'lat': 32.3, 'lon': 134}, {'lat': 34.8, 'lon': 134}, {'lat': 36.8, 'lon': 141.5}, {'lat': 32.3, 'lon': 134}]}
SIGMET_FAR = {**SIGMET_CROSS, 'rawSigmet': 'far away', 'coords': [{'lat': 10, 'lon': 120}, {'lat': 11, 'lon': 120}, {'lat': 11, 'lon': 121}]}
SIGMET_NEAR = {**SIGMET_CROSS, 'rawSigmet': 'near', 'hazard': 'ICE',
               'coords': [{'lat': 33.0, 'lon': 132.5}, {'lat': 33.0, 'lon': 133.0}, {'lat': 33.3, 'lon': 133.0}]}
API = {
    '/api/v1/aviation-metar': {'latest': {
        'RJTT': {'rawOb': 'METAR RJTT 101200Z 35013KT 9999 -RA FEW005 09/08 Q1018', 'obsTimeIso': '2026-12-10T12:00:00Z',
                 'wdir': 350, 'wspd': 13, 'visib': '6+', 'wxString': '-RA', 'fltCat': 'IFR', 'lat': 35.553, 'lon': 139.781},
        'RJFF': {'rawOb': 'METAR RJFF 101200Z 31008KT 9999 FEW030 12/05 Q1020', 'obsTimeIso': '2026-12-10T12:00:00Z',
                 'wdir': 310, 'wspd': 8, 'lat': 33.586, 'lon': 130.451}}},
    '/api/v1/aviation-taf': {'forecasts': {'RJTT': {'rawTAF': 'TAF RJTT 101105Z 1012/1118 34018KT', 'issueTime': '2026-12-10T11:05:00Z',
                                                    'validFromIso': '2026-12-10T12:00:00Z', 'validToIso': '2026-12-11T18:00:00Z'}}},
    '/api/v1/aviation-isigmet': {'sigmets': [SIGMET_CROSS, SIGMET_FAR, SIGMET_NEAR]},
    '/api/v1/areas': {'tokyo': {'name': '相模湾沖', 'lat': 35.0, 'lon': 139.4}},
    '/api/v1/marine?area=tokyo': {'current': {'time': '2026-12-10T21:00', 'wave_height': 1.4, 'wave_period': 6.2}},
    '/api/v1/weather?area=tokyo': None,
}


def fetch(base, path):
    return API.get(path)


def bundle(**req):
    return facts.gather('http://collector', facts.validate_request({'departure': 'RJTT', 'arrival': 'RJFF', **req}), fetch)


class RequestTests(unittest.TestCase):
    def test_normalises_and_rejects_bad_input(self):
        req = facts.validate_request({'departure': 'rjtt', 'arrival': 'RJFF', 'etd': '2026-12-10T22:00',
                                      'waypoints': [{'lat': '34.5', 'lon': 135.5}]})
        self.assertEqual(req['departure'], 'RJTT')
        self.assertEqual(req['etd'], '2026-12-10T22:00+09:00')
        self.assertEqual(req['waypoints'][0]['name'], 'WP1')
        for bad in ({'departure': 'TOKYO', 'arrival': 'RJFF'}, {'departure': 'RJTT', 'arrival': 'RJFF', 'x': 1},
                    {'departure': 'RJTT', 'arrival': 'RJFF', 'waypoints': [{'lat': 95, 'lon': 0}]},
                    {'departure': 'RJTT', 'arrival': 'RJFF', 'waypoints': [{'lat': 1, 'lon': 1}] * 21},
                    {'departure': 'RJTT', 'arrival': 'RJFF', 'sea_area': '../x'},
                    {'departure': 'RJTT', 'arrival': 'RJFF', 'etd': 'tonight'}):
            with self.assertRaises(facts.RequestError):
                facts.validate_request(bad)


class FactTests(unittest.TestCase):
    def test_keeps_raw_text_and_marks_missing_data_without_filling(self):
        b = bundle(sea_area='tokyo')
        by_id = {f['id']: f for f in b['facts']}
        self.assertEqual(by_id['metar:RJTT']['raw'], API['/api/v1/aviation-metar']['latest']['RJTT']['rawOb'])
        self.assertFalse(by_id['taf:RJFF']['available'])
        self.assertIn('断定しない', by_id['taf:RJFF']['note'])
        self.assertFalse(by_id['notam']['available'])
        self.assertFalse(by_id['navwarn']['available'])
        self.assertEqual(by_id['sea']['values'], {'有義波高 m': 1.4, '波周期 秒': 6.2})
        self.assertGreater(b['distance_nm'], 450)

    def test_sigmets_are_filtered_by_route(self):
        sig = [f for f in bundle()['facts'] if f['type'] == 'SIGMET']
        self.assertEqual([(s['raw'], s['relation']) for s in sig],
                         [(SIGMET_CROSS['rawSigmet'], 'crosses'), ('near', 'near')])

    def test_no_sigmet_is_not_reported_as_all_clear(self):
        with patch.dict(API, {'/api/v1/aviation-isigmet': {'sigmets': [SIGMET_FAR]}}):
            sig = [f for f in bundle()['facts'] if f['type'] == 'SIGMET']
        self.assertEqual(len(sig), 1)
        self.assertIn('保証ではありません', sig[0]['note'])

    def test_unknown_airport_position_is_an_error(self):
        with self.assertRaises(facts.RequestError):
            facts.gather('x', facts.validate_request({'departure': 'RJTT', 'arrival': 'RJCC'}), fetch)

    def test_waypoints_change_route_and_focus_options(self):
        b = bundle(waypoints=[{'lat': 34.5, 'lon': 135.5, 'name': 'KEC'}], sea_area='tokyo')
        self.assertEqual(b['corners'][1], [34.5, 135.5])
        self.assertEqual(facts.focus_options(b), ['route', 'airport:departure', 'airport:arrival', 'sigmet:0', 'sigmet:1', 'sea'])


def ai_script(b, narration_extra=''):
    return {'title': 'RJTT→RJFF', 'scenes': [
        {'kind': 'overview', 'title': '概要', 'narration': '羽田から福岡への便です。' + narration_extra, 'focus': 'route', 'refs': []},
        {'kind': 'departure', 'title': '出発', 'narration': '羽田は弱い雨です。', 'focus': 'airport:departure', 'refs': ['metar:RJTT']},
        {'kind': 'notam', 'title': 'NOTAM', 'narration': 'ノータムは未接続です。', 'focus': 'route', 'refs': ['notam', 'navwarn']},
        {'kind': 'summary', 'title': 'まとめ', 'narration': '正式な情報で確認してください。', 'focus': 'route', 'refs': []}]}


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.b = bundle(sea_area='tokyo')
        self.focus = facts.focus_options(self.b)

    def test_template_script_is_valid_and_mentions_unconnected_sources(self):
        script, meta = scriptgen.write(self.b, self.focus, 'template', 'none')
        self.assertEqual(meta['writer']['provider'], 'template')
        text = ''.join(s['narration'] for s in script['scenes'])
        self.assertIn('ノータム', text)
        self.assertIn('強い乱気流', text)
        self.assertNotIn('JST', text)  # times are spoken, not printed

    def test_schema_restricts_refs_and_focus_to_collected_facts(self):
        s = scriptgen.schema(self.b, self.focus)['properties']['scenes']['items']['properties']
        self.assertEqual(s['focus']['enum'], self.focus)
        self.assertIn('metar:RJTT', s['refs']['items']['enum'])
        self.assertNotIn('metar:RJAA', s['refs']['items']['enum'])

    def test_validation_rejects_invented_references_and_missing_notam_scene(self):
        bad = ai_script(self.b)
        bad['scenes'][1]['refs'] = ['metar:RJAA']
        with self.assertRaises(scriptgen.ScriptError):
            scriptgen.validate(bad, self.b, self.focus)
        bad = ai_script(self.b, 'RJBBも晴れです。')
        with self.assertRaises(scriptgen.ScriptError):
            scriptgen.validate(bad, self.b, self.focus)
        bad = ai_script(self.b)
        del bad['scenes'][2]
        with self.assertRaises(scriptgen.ScriptError):
            scriptgen.validate(bad, self.b, self.focus)

    def test_writer_and_checker_can_be_different_ais_and_revision_happens_once(self):
        calls = []

        def fake(provider, system, user, schema, name):
            calls.append((provider, name, '前回の原稿' in user))
            if name == 'briefing_script':
                return ai_script(self.b), f'{provider}-model'
            ok = sum(1 for c in calls if c[1] == 'fact_check') > 1
            return {'ok': ok, 'issues': [] if ok else [{'scene': 2, 'problem': '風速が違う'}]}, f'{provider}-model'
        with patch.object(providers, 'generate_json', fake):
            script, meta = scriptgen.write(self.b, self.focus, 'claude', 'gemini')
        self.assertEqual(calls, [('claude', 'briefing_script', False), ('gemini', 'fact_check', False),
                                 ('claude', 'briefing_script', True), ('gemini', 'fact_check', False)])
        self.assertEqual([c['ok'] for c in meta['checks']], [False, True])

    def test_unresolved_fact_check_issue_stops_the_video(self):
        def fake(provider, system, user, schema, name):
            if name == 'briefing_script':
                return ai_script(self.b), 'm'
            return {'ok': False, 'issues': [{'scene': 1, 'problem': '距離が違う'}]}, 'm'
        with patch.object(providers, 'generate_json', fake), self.assertRaises(scriptgen.ScriptError):
            scriptgen.write(self.b, self.focus, 'openai', 'claude')

    def test_provider_without_key_is_refused(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(providers.available(), [])
            with self.assertRaises(providers.ProviderError):
                providers.generate_json('openai', 's', 'u', {}, 'n')


class SpeechTests(unittest.TestCase):
    def test_timeline_follows_audio_lengths(self):
        scenes = [{'narration': 'a'}, {'narration': 'bb'}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'n.wav'
            times, total = speech.narrate('x', scenes, path, synth=lambda e, t: b'\0\0' * speech.RATE * len(t))
            with wave.open(str(path)) as w:
                self.assertAlmostEqual(w.getnframes() / w.getframerate(), total, places=3)
        gap = speech.GAP_SECONDS
        self.assertEqual(times[0], {'start': 0.0, 'end': round(1 + 2 * gap, 3)})
        self.assertAlmostEqual(times[1]['end'] - times[1]['start'], 2 + 2 * gap, places=2)

    def test_silent_mode_estimates_reading_time(self):
        self.assertEqual(len(speech.synthesize('none', 'あ' * 70)), 10 * speech.RATE * 2)


if __name__ == '__main__':
    unittest.main()
