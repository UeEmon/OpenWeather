import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from cavok import atlas, server
from tests.samples import at, png

NOW = at(22, 4)


def stamp(t):
    return atlas.email.utils.formatdate(t, usegmt=True)


class Atlas(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.asked, self.answers = [], {}

    def get(self, url, modified=None):
        self.asked.append((url, modified))
        for part, answer in self.answers.items():
            if part in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise urllib.error.HTTPError(url, 404, '', {}, None)

    def open(self):
        return atlas.Atlas(self.folder.name, self.get)

    def test_catalogue_is_consistent(self):
        items = atlas.catalogue()
        ids = [f"{c['id']}-{v['key']}" for c in items for v in c['variants']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(re.fullmatch('[A-Za-z0-9-]+', i) for i in ids))
        self.assertEqual({c['group'] for c in items}, set(atlas.GROUPS))
        self.assertNotIn('commentary-ROYN', ids)

    def test_unchanged_file_is_asked_for_conditionally_and_kept(self):
        a = self.open()
        self.answers['fbjp.png'] = (png(), stamp(at(22, 2)))
        a.refresh('fbjp-latest', NOW)
        self.answers['fbjp.png'] = None
        a.refresh('fbjp-latest', NOW + 3600)
        self.assertEqual(self.asked[-1][1], stamp(at(22, 2)))
        s = self.open().state['fbjp-latest']  # as read again after a restart
        self.assertEqual((s['fetched'], s['checked'], s['modified_at'], s['error']), (NOW, NOW + 3600, at(22, 2), None))
        self.assertTrue(a.file('fbjp-latest.png') and a.file('fbjp-latest.jpg'))

    def test_failure_keeps_the_last_picture_and_says_so(self):
        a = self.open()
        self.answers['fbjp.png'] = (png(), stamp(at(22, 2)))
        a.refresh('fbjp-latest', NOW)
        kept = a.file('fbjp-latest.png').read_bytes()
        for answer, lost in ((OSError(), True), ((b'<html>', stamp(NOW)), False)):
            self.answers['fbjp.png'] = answer
            self.assertEqual(a.refresh('fbjp-latest', NOW + 3600), not lost)
            self.assertTrue(a.state['fbjp-latest']['error'])
            self.assertEqual(a.state['fbjp-latest']['modified_at'], at(22, 2))
            self.assertEqual(a.file('fbjp-latest.png').read_bytes(), kept)

    def test_file_of_an_earlier_issue_is_passed_over(self):
        a = self.open()
        self.answers = {'fxjp106_00': (png(), stamp(at(21, 2))), 'fxjp106_21': (png(), stamp(at(21, 23)))}
        a.refresh('fxjp106-latest', at(22, 3))
        s = a.state['fxjp106-latest']
        self.assertIn('fxjp106_21', s['url'])
        self.assertEqual(s['base'], at(21, 21))
        self.answers['fxjp106_00'] = None  # not changed since its issue time
        self.answers['fxjp106_21'] = None
        a.refresh('fxjp106-latest', at(22, 3, 20))
        self.assertEqual((a.state['fxjp106-latest']['base'], a.state['fxjp106-latest']['error']), (at(21, 21), None))

    def test_analysis_with_the_time_in_its_name_is_fetched_once(self):
        a = self.open()
        self.answers = {'list_maiji.js': (b'new ImageInfo("20261222030000", "x"); new ImageInfo("20261222020000", "x")', ''), 'WANLF125_': (png(), '')}
        a.refresh('analysis-plane-fl250', NOW)
        a.refresh('analysis-plane-fl250', NOW + 60)
        self.assertEqual(sum('WANLF125_RJTD_20261222030000' in u for u, _ in self.asked), 1)
        self.assertEqual(a.state['analysis-plane-fl250']['valid'], at(22, 3))

    def test_missing_chart(self):
        a = self.open()
        self.assertTrue(a.refresh('sigmet-qgma98', NOW))
        self.assertIn('まだ', a.state['sigmet-qgma98']['error'])
        self.assertIsNone(a.file('sigmet-qgma98.png'))
        self.assertIsNone(a.file('../index.json'))
        self.assertNotIn('sigmet-qgma98', a.due(NOW + 60))
        self.assertIn('sigmet-qgma98', a.due(NOW + 3600))

    def test_volcanic_ash_takes_the_newest_row(self):
        a = self.open()
        row = '<tr id=tr0><td>2026/12/22 0{0}:22:00</td><td>0{0}:22 UTC, 22 Dec. 2026</td><td>{1}</td><td>X</td><td><a onClick="opennewwide(\'VAG/2026/html/2026_{0}_PF15.html\')">VAG</a></td></tr>'
        self.answers = {'vaac_list.html': ((row.format(3, 'SAKURAJIMA') + row.format(1, 'MAYON')).encode(), ''), 'VAG/2026/Images/2026_3_PF15.png': (png(), '')}
        a.refresh('ash-vag', NOW)
        s = a.state['ash-vag']
        self.assertEqual((s['error'], s['note'], s['base']), (None, 'SAKURAJIMA', at(22, 3, 22)))

    def test_wind_barb(self):
        self.assertIn('<circle', atlas.barb(100, 100, 0.5, 0))
        west = atlas.barb(100, 100, 33.4, 0)  # 65 kt: a flag, a feather and a half feather
        self.assertEqual((west.count('Z'), west.count('M')), (1, 4))
        self.assertIn('L66.0,100.0', west)
        self.assertIn('87.0L', west)  # feathers towards the north

    def test_screen_reads_the_collection(self):
        a = self.open()
        self.answers['fbjp.png'] = (png(), stamp(at(22, 2)))
        a.refresh('fbjp-latest', NOW)
        web = server.serve(SimpleNamespace(atlas=a, users=SimpleNamespace(who=lambda token: {'id': 1, 'name': 'a@example.com', 'role': 'user'})), 0)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        root = f'http://127.0.0.1:{web.server_port}'
        data = json.load(urllib.request.urlopen(root + '/api/atlas'))
        self.assertEqual(data['ready'], 1)
        self.assertEqual(urllib.request.urlopen(root + '/api/atlas/fbjp-latest.jpg?v=1').headers['Content-Type'], 'image/jpeg')
        self.assertIn('気象図', urllib.request.urlopen(root + '/charts').read().decode())
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(root + '/api/atlas/index.json')


if __name__ == '__main__':
    unittest.main()
