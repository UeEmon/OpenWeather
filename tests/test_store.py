import json
import tempfile
import unittest
from pathlib import Path

from cavok import collector
from cavok.store import Store
from tests.samples import at


class Collecting(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / 'x.sqlite3')

    def test_failure_keeps_the_last_good_data_and_backs_off(self):
        good = json.dumps([{'rawOb': 'UA', 'obsTime': 100, 'lat': 35, 'lon': 140}]).encode()
        self.assertTrue(collector.collect(self.store, 'aireport', lambda url: good))
        self.assertFalse(collector.collect(self.store, 'aireport', lambda url: b'{}'))
        self.assertEqual(len(self.store.read('aireport')['reports']), 1)
        state = self.store.status()['aireport']
        self.assertEqual((state['state'], state['error'], state['failures']), ('failing', 'ValueError', 1))
        self.store.fail('taf', 'HTTPError 429', retry_after=7200, now=1000)
        self.assertNotIn('taf', self.store.due(8199))
        self.assertIn('taf', self.store.due(8200))

    def test_nothing_collected_is_none(self):
        self.assertIsNone(self.store.read('metar'))

    def test_settings(self):
        for bad in ({}, {'enabled': 1, 'interval_seconds': 600}, {'enabled': True, 'interval_seconds': 1}, {'enabled': True, 'interval_seconds': True}):
            with self.assertRaises(ValueError):
                self.store.change('metar', bad)
        self.store.change('metar', {'enabled': False, 'interval_seconds': 1200})
        self.assertNotIn('metar', self.store.due())
        self.assertEqual(self.store.status()['metar']['state'], 'off')

    def test_parsers_keep_only_usable_items(self):
        now = at(22, 5)
        obs = lambda minute, **k: {'icaoId': 'RJTT', 'rawOb': f'METAR {minute}', 'obsTime': at(22, 4, minute), **k}
        self.assertEqual(collector.parse_metar([obs(0), obs(30), obs(10, icaoId='KJFK')], now)['latest']['RJTT']['rawOb'], 'METAR 30')
        with self.assertRaises(ValueError):
            collector.parse_metar([], now)
        ended = {'icaoId': 'RJTT', 'rawTAF': 'TAF', 'validTimeFrom': at(21, 0), 'validTimeTo': at(22, 0)}
        self.assertEqual(collector.parse_taf([ended], now), {'forecasts': {}})
        far = {'firId': 'RJJJ', 'rawSigmet': 'S', 'validTimeFrom': at(22, 0), 'validTimeTo': at(22, 6), 'coords': [{'lat': 100, 'lon': 0}]}
        self.assertEqual(collector.parse_sigmet([far], now)['sigmets'][0]['coords'], [])
        self.assertEqual(collector.decode(b''), [])
