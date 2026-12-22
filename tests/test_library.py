import tempfile
import unittest
import urllib.error
from pathlib import Path

from cavok.library import Library, PageText, passages

PAGE = ('<main><h1>着氷</h1><p>' + '過冷却の雲粒が機体に当たると着氷が起きます。気温は0℃から零下20℃で起こりやすくなります。' * 2 + '</p><h2>霧</h2><p>'
        + '放射霧は風の弱い晴れた夜に地面が冷えて発生し、日の出の後に消えます。視程は1000m未満です。' * 4 + '</p></main>').encode()


class Books(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Library(Path(folder.name) / 'l.sqlite3')
        self.first = self.library.status()[0]['id']

    def write(self, url, target, modified=None):
        Path(target).write_bytes(PAGE)
        return 'Mon, 21 Dec 2026 00:00:00 GMT'

    def test_search_finds_the_passage_and_cites_it(self):
        self.assertTrue(self.library.refresh(self.first, self.write))
        found = self.library.search(['着氷しやすい気温'])
        self.assertIn('過冷却', found[0]['text'])
        self.assertTrue(found[0]['id'].startswith('doc:') and found[0]['url'].startswith('https://') and found[0]['publisher'])
        self.assertIn('放射霧', self.library.search(['霧はいつ消える'])[0]['text'])
        self.assertEqual(self.library.search(['"*) OR (']), [])

    def test_failure_or_no_change_keeps_the_text(self):
        self.library.refresh(self.first, self.write)

        def lost(url, target, modified=None):
            raise urllib.error.HTTPError(url, 503, '', {}, None)
        self.assertFalse(self.library.refresh(self.first, lost))
        self.assertEqual(self.library.status()[0]['error'], 'HTTPError 503')
        self.assertTrue(self.library.search(['着氷']))
        self.assertTrue(self.library.refresh(self.first, lambda *a: False))
        self.assertIsNone(self.library.status()[0]['error'])
        self.assertNotIn(self.first, self.library.due())

    def test_own_documents(self):
        sid = self.library.upload(' 社内規程 ', ('<script>の着陸は、滑走路視距離を確かめてから行う。' * 5).encode())
        found = self.library.search(['滑走路視距離'])[0]
        self.assertEqual((found['source'], found['title'], found['url']), (sid, '社内規程', None))
        self.assertIn('<script>', found['text'])
        for name, raw in (('', b'x' * 50), ('a', b'\xff\xfe\x00'), ('a', b'short'), ('a', b'%PDF-broken')):
            with self.assertRaises(ValueError):
                self.library.upload(name, raw)
        with self.assertRaises(ValueError):
            self.library.remove(self.first)
        self.library.remove(sid)
        self.assertEqual(self.library.search(['滑走路視距離']), [])

    def test_long_text_is_cut_at_sentences_and_kept_whole(self):
        text = '低気圧が発達します。' * 300
        cut = passages([(3, '低気圧', text)], 'ja')
        self.assertEqual(''.join(p[2] for p in cut), text)
        self.assertTrue(all(p[2].endswith('。') and p[0] == 3 for p in cut))

    def test_html_headings_become_sections(self):
        self.assertEqual([h for _, h, _ in PageText.html(PAGE)], ['着氷', '霧'])
