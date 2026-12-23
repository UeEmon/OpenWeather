import json
import re
import unittest

from cavok import analysis, mapsvg, places
from cavok.charts import region


class Places(unittest.TestCase):
    def test_table_is_complete_and_in_japan(self):
        south, west, north, east = places.JAPAN
        for code, p in places.PLACES.items():
            self.assertRegex(code, r'^(R[JO][A-Z]{2}|[A-Z]\d{3})$')
            self.assertTrue(south <= p['lat'] <= north and west <= p['lon'] <= east, code)
            self.assertIn(p['kind'], places.KINDS)
            self.assertLessEqual(set(p['jma']), {'comment', 'table', 'climate'})
        self.assertEqual({p['kind'] for p in places.PLACES.values()}, set(places.KINDS))
        self.assertFalse(set(places.SITES.values()) & set(places.PLACES))

    def test_two_places_are_never_the_same_spot(self):
        # private heliports can share one block of addresses
        spots = [(p['lat'], p['lon']) for p in places.PLACES.values() if p['kind'] != 'private']
        self.assertEqual(len(spots), len(set(spots)))

    def test_nearest_has_a_limit(self):
        self.assertEqual(places.nearest(35.84, 139.41, ['RJTT', 'RJSK', 'XXXX'])[0], 'RJTT')
        self.assertIsNone(places.nearest(43.0, 141.0, ['RJTT']))
        self.assertIsNone(places.nearest(43.0, 141.0, []))

    def test_low_level_chart_of_the_area(self):
        self.assertEqual([region(c)[0] for c in ('RJCW', 'RJSI', 'RJSD', 'RJNO', 'RJKB', 'RODN')], ['fbsp', 'fbsn', 'fbtk', 'fbos', 'fbkg', 'fbok'])

    def test_address_search(self):
        asked = []

        def get(url):
            asked.append(url)
            return json.dumps([{'geometry': {'coordinates': [139.8, 35.6]}, 'properties': {'title': f'東京都江東区新木場{i}'}} for i in (1, 1, *range(2, 10), '4丁目 新木場 4')]).encode()
        found = places.search('新木場 4', get)
        self.assertEqual((len(found), found[0]['lat'], found[0]['lon']), (8, 35.6, 139.8))
        self.assertIn('新木場 4', found[0]['name'])  # the facility itself first
        self.assertEqual(len({p['name'] for p in found}), 8)
        self.assertNotIn(' ', asked[0])


class Kanji(unittest.TestCase):
    def test_chinese_forms_are_found(self):
        self.assertEqual(analysis.foreign_kanji('積乱雲と気流、龍ヶ崎、髙松'), [])
        self.assertEqual(analysis.foreign_kanji('\u98ce と \u6c14流'), ['\u6c14', '\u98ce'])  # the simplified forms of wind and air

    def test_pictures_name_japanese_fonts_only(self):
        self.assertFalse(re.search('WenQuanYi|sans-serif', mapsvg.FONT))
