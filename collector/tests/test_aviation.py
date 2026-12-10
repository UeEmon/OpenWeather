import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aviation
from additional_sources import SOURCES, GLOBAL_KINDS, enabled, source_url
from server import Store, jobs

NOW = 1796904600  # 2026-12-10T12:10Z
SOURCE = {'stations': ['RJTT', 'RJAA', 'RJCC'], 'fir_ids': ['RJJJ']}

# Shapes copied from live AWC Data API responses on 2026-12-10 (trimmed).
METAR = [
    {'icaoId': 'RJTT', 'obsTime': NOW - 600, 'reportTime': '2026-12-10T12:00:00.000Z', 'temp': 9, 'dewp': 8, 'wdir': 350, 'wspd': 13,
     'visib': '6+', 'altim': 1018, 'wxString': '-RA', 'metarType': 'METAR', 'fltCat': 'IFR',
     'rawOb': 'METAR RJTT 101200Z 35013KT 9999 -RA FEW005 BKN008 BKN025 09/08 Q1018 TEMPO 4000 -RA BR',
     'lat': 35.553, 'lon': 139.781, 'elev': 5, 'name': 'Tokyo/Haneda Intl, 13, JP', 'clouds': [{'cover': 'FEW', 'base': 500}]},
    {'icaoId': 'RJTT', 'obsTime': NOW - 2400, 'rawOb': 'METAR RJTT 101130Z 34016KT 4000 -RA BR FEW004 BKN007 BKN009 08/08 Q1018 NOSIG'},
    {'icaoId': 'RJAA', 'obsTime': NOW - 600, 'visib': 1.86, 'rawOb': 'METAR RJAA 101200Z 32013KT 3000 RA BR BKN005 07/07 Q1017 BECMG -RA BR'},
    {'icaoId': 'KJFK', 'obsTime': NOW - 600, 'rawOb': 'METAR KJFK ...'},
]
TAF = [
    {'icaoId': 'RJTT', 'issueTime': '2026-12-10T11:05:00.000Z', 'validTimeFrom': NOW - 600, 'validTimeTo': NOW + 30 * 3600,
     'rawTAF': 'TAF RJTT 101105Z 1012/1118 34018KT 8000 -RA FEW005 BKN012', 'fcsts': [{'fcstChange': 'TEMPO', 'visib': 2.49}]},
    {'icaoId': 'RJTT', 'issueTime': '2026-12-10T05:05:00.000Z', 'validTimeFrom': NOW - 6 * 3600, 'validTimeTo': NOW + 24 * 3600,
     'rawTAF': 'TAF RJTT 100505Z ...'},
    {'icaoId': 'RJAA', 'issueTime': '2026-12-09T05:05:00.000Z', 'validTimeFrom': NOW - 30 * 3600, 'validTimeTo': NOW - 60,
     'rawTAF': 'TAF RJAA expired'},
]
ISIGMET = [
    {'icaoId': 'RJTD', 'firId': 'RJJJ', 'firName': 'RJJJ FUKUOKA', 'validTimeFrom': NOW - 3600, 'validTimeTo': NOW + 3600,
     'seriesId': 'U01', 'hazard': 'TURB', 'qualifier': 'SEV', 'base': 15000, 'top': 25000, 'geom': 'AREA',
     'coords': [{'lon': 134, 'lat': 32.333}, {'lon': 134, 'lat': 34.833}, {'lon': 141.5, 'lat': 36.833}, {'lon': 134, 'lat': 32.333}],
     'rawSigmet': 'WSJP31 RJTD 100822\nRJJJ SIGMET U01 VALID 100822/101222 RJTD-\nRJJJ FUKUOKA FIR SEV TURB FCST ...='},
    {'icaoId': 'RJTD', 'firId': 'RJJJ', 'validTimeFrom': NOW - 9000, 'validTimeTo': NOW - 1, 'rawSigmet': 'expired', 'coords': []},
    {'icaoId': 'YMMC', 'firId': 'YMMM', 'validTimeFrom': NOW, 'validTimeTo': NOW + 3600, 'rawSigmet': 'other FIR', 'coords': []},
    {'icaoId': 'RJTD', 'firId': 'RJJJ', 'validTimeFrom': NOW, 'validTimeTo': NOW + 3600, 'rawSigmet': 'bad coords',
     'coords': [{'lat': 'x', 'lon': 1}]},
]


def raw(data):
    return json.dumps(data).encode()


class AviationParseTests(unittest.TestCase):
    def test_metar_keeps_raw_text_filters_stations_and_reports_missing(self):
        data = aviation.parse('aviation-metar', raw(METAR), SOURCE, NOW)
        self.assertEqual(data['latest']['RJTT']['rawOb'], METAR[0]['rawOb'])
        self.assertEqual(data['latest']['RJTT']['visib'], '6+')  # provider value kept as-is
        self.assertEqual(len(data['reports']), 3)
        self.assertNotIn('KJFK', data['latest'])
        self.assertEqual(data['stations_without_report'], ['RJCC'])
        self.assertFalse(data['official_briefing'])
        self.assertEqual(data['latest']['RJTT']['obsTimeIso'], '2026-12-10T12:00:00Z')

    def test_metar_rejects_stale_empty_and_error_responses(self):
        old = [{**METAR[0], 'obsTime': NOW - 4 * 3600}]
        for body in [raw(old), b'', raw({'status': 'error', 'error': 'Unexpected query parameter provided'}), b'{"a":1}']:
            with self.assertRaises(ValueError):
                aviation.parse('aviation-metar', body, SOURCE, NOW)

    def test_taf_picks_latest_valid_issue_and_does_not_claim_absence(self):
        data = aviation.parse('aviation-taf', raw(TAF), SOURCE, NOW)
        self.assertEqual(data['forecasts']['RJTT']['issueTime'], '2026-12-10T11:05:00.000Z')
        self.assertNotIn('RJAA', data['forecasts'])
        self.assertEqual(data['stations_without_taf'], ['RJAA', 'RJCC'])
        self.assertIn('断定しない', data['scope'])
        # 204 No Content is a valid "nothing returned" answer for TAF.
        self.assertEqual(aviation.parse('aviation-taf', b'', SOURCE, NOW)['forecasts'], {})

    def test_isigmet_filters_fir_and_validity_and_sanitises_coords(self):
        data = aviation.parse('aviation-isigmet', raw(ISIGMET), SOURCE, NOW)
        self.assertEqual([s['rawSigmet'] for s in data['sigmets']], [ISIGMET[0]['rawSigmet'], 'bad coords'])
        self.assertEqual(data['sigmets'][0]['coords'][0], {'lon': 134, 'lat': 32.333})
        self.assertEqual(data['sigmets'][1]['coords'], [])
        self.assertIn('保証ではない', data['scope'])
        self.assertEqual(aviation.parse('aviation-isigmet', b'', SOURCE, NOW)['count'], 0)

    def test_urls_use_only_documented_parameters(self):
        self.assertEqual(aviation.url('aviation-isigmet', SOURCE), 'https://aviationweather.gov/api/data/isigmet?format=json')
        self.assertEqual(aviation.url('aviation-metar', SOURCE),
                         'https://aviationweather.gov/api/data/metar?ids=RJTT,RJAA,RJCC&format=json&hours=2')
        self.assertNotIn('hours', aviation.url('aviation-taf', SOURCE))
        for bad in [{'stations': []}, {'stations': ['RJTT&x=1']}, {'stations': ['RJTT'] * 81}]:
            with self.assertRaises(ValueError):
                aviation.url('aviation-metar', bad)

    def test_fetch_sends_custom_user_agent(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return raw(ISIGMET)
        with patch('urllib.request.urlopen', return_value=Response()) as urlopen:
            aviation.fetch('aviation-isigmet', SOURCE)
        request = urlopen.call_args[0][0]
        self.assertTrue(request.get_header('User-agent').startswith('Umibiyori-Collector/'))
        self.assertNotIn('Python-urllib', request.get_header('User-agent'))


class AviationIntegrationTests(unittest.TestCase):
    def test_ledger_and_global_schedule(self):
        for kind in aviation.KINDS:
            self.assertTrue(enabled(kind))
            self.assertIn(kind, GLOBAL_KINDS)
            self.assertIn('https://aviationweather.gov/data/api/', SOURCES[kind]['terms_urls'])
            self.assertTrue(source_url(kind).startswith('https://aviationweather.gov/api/data/'))
            # At most one request per dataset per collection: far below 100 requests/minute.
            self.assertGreaterEqual(SOURCES[kind]['minimum_collection_interval_seconds'], 300)
        self.assertIn('RJJJ', SOURCES['aviation-isigmet']['fir_ids'])
        self.assertIn('RJTT', SOURCES['aviation-metar']['stations'])
        self.assertEqual(SOURCES['aviation-metar']['stations'], SOURCES['aviation-taf']['stations'])

    def test_collected_once_globally_not_per_area(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'db')
            pairs = [pair for pair in jobs(store) if pair[0] in aviation.KINDS]
            self.assertEqual(sorted(pairs), sorted((k, '_global') for k in aviation.KINDS))
            self.assertTrue(store.collect('aviation-isigmet', '_global', lambda *_: aviation.parse('aviation-isigmet', raw(ISIGMET), SOURCE, NOW)))
            data = store.read('aviation-isigmet', '_global')
            self.assertEqual(data['_meta']['source_url'], 'https://aviationweather.gov/api/data/isigmet?format=json')
            self.assertIn('Aviation Weather Center', data['_meta']['attribution'])


if __name__ == '__main__':
    unittest.main()
