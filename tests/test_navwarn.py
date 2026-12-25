import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from cavok import collector, flight, latest, mapsvg, navwarn, script, swim
from cavok.store import Store

JST = navwarn.JST
NOW = dt.datetime(2026, 12, 26, 9, tzinfo=JST).timestamp()


def at(month, day, hour, minute=0, year=2026, zone=JST):
    return int(dt.datetime(year, month, day, hour, minute, tzinfo=zone).timestamp())


def feature(name, body, points, number='日本航行警報：26-4695', shape='Polygon', issued='2026年11月26日20時'):
    ring = [[lon, lat] for lat, lon in points]
    return {'type': 'Feature', 'geometry': {'type': shape, 'coordinates': [ring + ring[:1]] if shape == 'Polygon' else ring[0] if shape == 'Point' else ring},
            'properties': {'name': name, 'description': f'<a href="x">{number[:6]}</a>{number[6:]}\n発表日時：{issued}<hr size="1">{body}\n<a href="y">[利用上の制限事項]</a>\n'}}


SQUARE = [(32, 132), (32, 133), (33, 133), (33, 132)]
BOMBING = feature('都井岬東北東、爆撃（12月分）', '都井岬東北東、\n爆撃、12月1日−4日、7日−11日、28日−31日毎日0800−1700、\n32−00N  132−00E  32−00N  133−00E\n33−00N  133−00E  33−00N  132−00Eで囲まれる海面。', SQUARE)
TWIN = feature('都井岬東北東、爆撃（12月分）', '都井岬東北東、\n爆撃、12月28日−31日毎日0800−1700、で囲まれる海面。', SQUARE, 'NAVTEX航行警報：26-2268')
WRECK = feature('10-260009 九州東岸、都井岬付近、沈船存在', '九州東岸、都井岬付近、\n沈船が存在しています。', [(32.5, 132.5)], '十管区地域航行警報　番号9、2026年1月11日1745発表、', 'Point')


def data(*features, saved=NOW):
    found, unread = navwarn.from_features({'features': list(features)}, saved)
    return {'warnings': [{**w, 'saved': saved} for w in navwarn.join(found)], 'unread': unread, 'by': 'api', 'fetched_at': '2026-12-26T00:00:00+00:00'}


def leg(start, minutes=60, altitude=20000, line=((32.5, 131), (32.5, 134)), points=()):
    begin = dt.datetime.fromtimestamp(start, JST)
    return flight.moments('', {'etd': begin.isoformat(), 'eta': (begin + dt.timedelta(minutes=minutes)).isoformat(), 'altitude_ft': altitude, 'waypoints': list(points)}, list(line))


class Reading(unittest.TestCase):
    def spans(self, text, issued=at(12, 25, 20)):
        return navwarn.spans(text, issued)

    def test_days_and_hours(self):
        self.assertEqual(self.spans('射撃、12月28日、29日毎日0800−1500、30日、31日毎日0800−1800、34−41−04N  128−43−27E'),
                         [[at(12, d, 8), at(12, d, h), False] for d, h in ((28, 15), (29, 15), (30, 18), (31, 18))])
        self.assertEqual(self.spans('12月27日、28日毎日2300Z−翌日0900Z'), [[at(12, 28, 8), at(12, 28, 18), False], [at(12, 29, 8), at(12, 29, 18), False]])
        self.assertEqual(self.spans('12月29日毎日0430Z−0630Z、0830Z−1030Z'), [[at(12, 29, 13, 30), at(12, 29, 15, 30), False], [at(12, 29, 17, 30), at(12, 29, 19, 30), False]])
        self.assertEqual(self.spans('爆撃、12月31日−9年1月1日毎日0600−2400')[-1], [at(1, 1, 6, year=2027), at(1, 2, 0, year=2027), False])
        self.assertEqual(self.spans('12月1日0800Z−9年1月1日0800Z'), [[at(12, 1, 17), at(1, 1, 17, year=2027), False]])

    def test_months_that_are_not_written(self):
        found = self.spans('11月30日−3日、6日−7日毎日2300Z−翌日0900Z', at(11, 26, 20))
        self.assertEqual([dt.datetime.fromtimestamp(a, dt.timezone.utc).strftime('%m%d') for a, _, _ in found], ['1130', '1201', '1202', '1203', '1206', '1207'])
        self.assertEqual(self.spans('1月2日毎日0800−1000')[0][0], at(1, 2, 8, year=2027))

    def test_reserve_days_and_days_left_out(self):
        self.assertEqual([r for _, _, r in self.spans('（1）12月28日0148Z−0611Z、（予備29日0134Z−0557Z、9年1月1日0052Z−0515Z）、32−05N  119−08W')], [False, True, True])
        found = self.spans('12月1日～31日（日曜日及び祝日を除く）0700～1700まで')
        self.assertEqual((len(found), at(12, 6, 7) in [a for a, _, _ in found]), (27, False))

    def test_open_and_unreadable(self):
        self.assertEqual(self.spans('危険な訓練、当分の間、')[0][1:], [None, False])
        self.assertIsNone(self.spans('射撃、日没まで実施'))
        self.assertIsNone(self.spans('12月40日毎日0800−1000'))
        self.assertEqual(len(self.spans('GUNNERY. 2300Z TO 0900Z COMMENCING DAILY 30 NOV TO 30 DEC.')), 31)

    def test_a_saved_text_reads_like_the_api(self):
        text = ('航行警報\n日本航行警報：26-4695\n発表日時：2026年11月26日20時\n都井岬東北東、\n爆撃、12月28日−31日毎日0800−1700、\n32−00N  132−00E  32−00N  133−00E\n33−00N  133−00E  33−00N  132−00Eで囲まれる海面。\n'
                '日本航行警報：26-5131\n発表日時：2026年12月25日20時\n済州島南、\n射撃、12月28日毎日0300Z−0900Z、32−30N  126−00Eを中心とする半径6海里の円内。（日本航行警報 26-5000削除）\n')
        (a, b), unread = navwarn.from_text(text, NOW)
        self.assertEqual((a['number'], a['place'], a['what'], a['group'], len(a['spans']), unread), ('日本航行警報 26-4695', '都井岬東北東', '爆撃', 'air', 4, 0))
        self.assertEqual(a['areas'], [{'shape': 'area', 'points': SQUARE}])
        self.assertAlmostEqual(navwarn.apart((32.5, 126 + 16 / 60 / 0.8434), b['areas'][0]), 10, delta=0.2)
        self.assertEqual(navwarn.places('北緯34度26.3分　東経130度59.6分')[0]['shape'], 'point')
        self.assertEqual(len(navwarn.places('24−22N  24−36N  062−30E  063−15Eの各線で囲まれる海面')[0]['points']), 4)


class Choosing(unittest.TestCase):
    def brief(self, *legs, features=(BOMBING,), notams=None):
        return navwarn.brief(data(*features), legs, notams, NOW)

    def test_area_and_time_decide(self):
        found, facts, points = self.brief(leg(at(12, 28, 9)), features=(BOMBING, TWIN, WRECK), notams=[])
        self.assertEqual([(w['number'], w['level'], w['also'], w['notams']) for w in found], [('日本航行警報 26-4695', 'warning', ['NAVTEX航行警報 26-2268'], [])])
        self.assertIn('1件あります。それより後', facts[0]['note'])  # the wreck is only counted
        self.assertEqual((points[0]['level'], points[0]['refs']), ('warning', ['navwarn:日本航行警報-26-4695']))
        self.assertIn('見当たりません。航空局の情報で確かめてください', points[0]['detail'])
        self.assertEqual(self.brief(leg(at(12, 27, 9)))[0], [])  # not on this day
        self.assertEqual(self.brief(leg(at(12, 28, 19)))[0], [])  # two hours after it ends
        self.assertEqual(len(self.brief(leg(at(12, 28, 17, 30)))[0]), 1)  # within the hour after it
        self.assertEqual(self.brief(leg(at(12, 28, 9), line=((33.3, 131), (33.3, 134))))[0], [])  # 18 NM away
        near, = self.brief(leg(at(12, 28, 9), line=((33.1, 131), (33.1, 134))))[0]
        self.assertEqual((near['level'], near['uses'][0]['lies']), ('caution', '経路から約6NM'))

    def test_reserve_days_and_unreadable_periods_are_told_as_such(self):
        reserve = feature('北方、ロケット打上げ', 'ロケット打上げ、12月27日0900−1000、（予備28日0900−1000）', SQUARE)
        found, = self.brief(leg(at(12, 28, 9)), features=(reserve,))[0]
        self.assertEqual((found['level'], found['uses'][0]['period'][:3]), ('caution', '予備日'))
        found, facts, points = self.brief(leg(at(12, 28, 9)), features=(feature('北方、射撃', '射撃、日没まで', SQUARE),))
        self.assertEqual((found[0]['level'], found[0]['uses'][0]['period'], points[0]['level']), ('unknown', '期間を読み取れません', 'unknown'))

    def test_low_kinds_only_low_or_where_the_flight_stays(self):
        search = feature('日向灘、捜索救難', '捜索救難活動、当分の間', SQUARE)
        self.assertEqual(self.brief(leg(at(12, 28, 9)), features=(search,))[0], [])
        self.assertEqual(self.brief(leg(at(12, 28, 9), altitude=1500), features=(search,))[0][0]['level'], 'caution')
        stay = {'lat': 32.5, 'lon': 132.5, 'name': 'X', 'hold_min': 30}
        self.assertEqual(len(self.brief(leg(at(12, 28, 9), 90, line=((32.5, 131), (32.5, 132.5), (32.5, 134)), points=[stay]), features=(search,))[0]), 1)

    def test_a_notam_for_the_same_area_is_named(self):
        base = {'number': 'P0001/26', 'code': 'QRTCA', 'centre': (32.5, 132.5), 'radius_nm': 40, 'from': at(12, 28, 8), 'to': at(12, 28, 17)}
        found, = self.brief(leg(at(12, 28, 9)), notams=[base, {**base, 'number': 'P0002/26', 'code': 'QMRLC'}, {**base, 'number': 'P0003/26', 'from': at(12, 30, 8), 'to': None}])[0]
        self.assertEqual(found['notams'], ['P0001/26'])

    def test_nothing_taken_in_and_old_ones(self):
        found, facts, points = navwarn.brief(None, [])
        self.assertEqual((found, facts[0]['available'], points), ([], False, []))
        points = navwarn.brief(data(BOMBING), [leg(at(12, 28, 9))], None, NOW + 4 * 3600)[2]
        self.assertEqual(points[0]['title'], '航行警報が古くなっています')

    def test_told_in_a_video(self):
        found = self.brief(leg(at(12, 28, 9)), features=(BOMBING, feature('日向灘、射撃', '射撃、12月28日0900−1000', SQUARE, '日本航行警報：26-5000')))[0]
        words = ''.join(script.warning_words(script.warnings({'navwarns': found}, 1)))
        self.assertIn('都井岬東北東の爆撃で、28日08:00〜17:00です。計画の経路が、その区域を通ります。', words)
        self.assertIn('ほかに1件あります。', words)
        self.assertIsNone(script.warnings({}, 1))

    def test_drawn_on_the_map(self):
        found = self.brief(leg(at(12, 28, 9)))[0]
        svg = mapsvg.warned(mapsvg.View((30, 130, 35, 135), 800, 600), found)
        self.assertIn('<polygon', svg)
        self.assertIn('爆撃', svg)


class Keeping(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / 'x.sqlite3')

    def get(self, address, **headers):
        self.asked.append((address, headers))
        layer = address.split('MapServer/')[1][0]
        if layer == '3':
            return json.dumps({'features': [BOMBING], 'exceededTransferLimit': True} if 'resultOffset' not in address else {'features': [TWIN]}).encode()
        return json.dumps({'features': [WRECK] if layer == '1' else []}).encode()

    def test_from_the_api(self):
        self.asked = []
        self.assertTrue(collector.collect(self.store, 'navwarn', self.get))
        self.assertEqual(len(self.store.read('navwarn')['warnings']), 3)
        self.assertEqual((len(self.asked), self.asked[0][1]), (4, {'Ocp-Apim-Subscription-Key': navwarn.TRIAL}))
        self.store.change('navwarn', {'key': 'a1' * 16})
        self.assertIn('navwarn', self.store.due())
        self.assertTrue(collector.collect(self.store, 'navwarn', self.get))
        self.assertEqual(self.asked[-1][1], {'Ocp-Apim-Subscription-Key': 'a1' * 16})
        state = self.store.status()['navwarn']['own_key']
        self.assertEqual((state['set'], state['hint']), (True, '…a1a1'))
        self.assertNotIn('a1' * 16, json.dumps(self.store.status()))
        for bad in ('短い', 'x', 'a b' * 10, 5):
            with self.assertRaises(ValueError):
                self.store.change('navwarn', {'key': bad})
        with self.assertRaises(ValueError):
            self.store.change('metar', {'key': 'a1' * 16})
        self.store.change('navwarn', {'key': ''})
        self.assertIsNone(self.store.key('navwarn'))
        self.assertFalse(collector.collect(self.store, 'navwarn', lambda address, **_: b'{"features": []}'))  # an empty answer keeps the last good one
        self.assertEqual(len(self.store.read('navwarn')['warnings']), 3)

    def test_not_asked_again_within_a_quarter_of_an_hour(self):
        self.store.save('navwarn', {'warnings': []}, now=1000)
        self.assertNotIn('navwarn', self.store.older(120, now=1000 + 600))
        self.assertIn('navwarn', self.store.older(120, now=1000 + 1000))

    def test_from_files(self):
        take = lambda name, raw, saved=NOW: swim.take(self.store, '/nowhere', [(name, raw, saved)], NOW)
        self.assertIn('航行警報: 1件', take('a.geojson', json.dumps({'type': 'FeatureCollection', 'features': [BOMBING]}).encode())[0])
        page = '<html><body><pre>日本航行警報 26-5000\n2026年12月25日20時\n日向灘、\n射撃、12月28日0900−1000、32−00N 132−00E 32−00N 133−00E 33−00N 133−00Eで囲まれる海面。</pre></body></html>'
        take('b.html', page.encode('cp932', 'replace'))
        self.assertEqual([w['number'] for w in self.store.read('navwarn')['warnings']], ['日本航行警報 26-4695', '日本航行警報 26-5000'])
        with self.assertRaises(ValueError):
            take('old.html', page.encode(), NOW - 2 * 86400)
        with self.assertRaises(ValueError):
            take('c.txt', '晴れ'.encode())

    def test_news_only_when_this_flight_is_touched(self):
        plan = {'etd': '2026-12-28T09:00:00+09:00', 'eta': '2026-12-28T10:00:00+09:00', 'altitude_ft': 20000, 'waypoints': []}
        document = {'request': plan, 'corners': [[32.5, 131], [32.5, 134]], 'navwarns': []}
        self.assertTrue(latest.navwarns_differ(document, data(BOMBING), None))
        self.assertFalse(latest.navwarns_differ(document, data(WRECK), None))


if __name__ == '__main__':
    unittest.main()
