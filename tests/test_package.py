"""The ZIP of a whole document, and the PDF in it."""
import io
import json
import re
import subprocess
import zipfile
from unittest import mock

from cavok import OUTSIDE, package
from tests.samples import png
from tests.test_documents import Running

PAGE = '<!doctype html><html lang="ja"><body><main><header class="flight"><h1>羽田→秋田</h1></header><p>天気の解説</p>{}</main></body></html>'


class Package(Running):
    def pack(self, did, html=PAGE.format('')):
        code, raw, _ = self.call(f'/api/documents/{did}/package', {'html': html})
        return code, json.loads(raw)

    def test_everything_is_in_the_zip(self):
        did = self.made()
        folder = self.app.documents.folder(did)
        document = json.loads((folder / 'document.json').read_text(encoding='utf-8'))
        near = {'id': 'chart:a/0', 'name': '500hPa', 'file': 'a-near-1.png', 'marked': 'a-near-1-marked.png'}
        document['charts'] = [{'id': 'chart:a', 'name': '天気図 850/700hPa', 'available': True, 'file': 'a.png', 'near': [near]}, {'id': 'chart:b', 'name': 'ない図', 'available': False}]
        (folder / 'document.json').write_text(json.dumps(document), encoding='utf-8')
        (folder / 'chat.json').write_text(json.dumps([{'question': '雪は？', 'answer': '降ります。', 'charts': [{'id': 'chart:q', 'name': '質問の図', 'available': True, 'file': 'q.png'}]}]), encoding='utf-8')
        for name in ('a.png', 'a-near-1.png', 'a-near-1-marked.png', 'q.png'):
            (folder / name).write_bytes(png())
        (folder / 'video.mp4').write_bytes(b'film')
        self.app.documents.status(did, video={'step': 'done', 'chapters': [{'title': '見通し', 'text': '晴れます。'}]}, fund={'sponsor': 'somebody', 'usd': 1})
        code, told = self.pack(did)
        self.assertEqual((code, told['video']), (200, True), told)
        code, raw, headers = self.call(f'/api/documents/{did}/package.zip')
        self.assertEqual((code, len(raw), headers['Content-Disposition']), (200, told['size'], f'attachment; filename="cavok-{did}.zip"'))
        packed = zipfile.ZipFile(io.BytesIO(raw))
        self.assertIsNone(packed.testzip())
        top = f'cavok-{did}/'
        names = {n.removeprefix(top) for n in packed.namelist()}
        head = '気象図/01 天気図 850・700hPa'
        self.assertEqual(names, {'はじめに.txt', 'ブリーフィング資料.pdf', 'ブリーフィング動画.mp4', '動画の原稿.txt', '電文.txt', 'データ/収集データ.json', 'データ/解析結果.json', 'データ/質問と回答.json',
                                 '気象図/00 経路の地図.png', head + '.png', head + '（拡大 500hPa）.png', head + '（解析 500hPa）.png', '質問の図/問1-01 質問の図.png'})
        self.assertTrue(packed.read(top + 'ブリーフィング資料.pdf').startswith(b'%PDF-'))
        self.assertEqual(packed.read(top + 'ブリーフィング動画.mp4'), b'film')
        self.assertIn(OUTSIDE, packed.read(top + 'はじめに.txt').decode('utf-8-sig'))
        self.assertIn('TAF RJSK', packed.read(top + '電文.txt').decode('utf-8-sig'))
        self.assertIn('headline', json.loads(packed.read(top + 'データ/解析結果.json'))['result'])
        collected = json.loads(packed.read(top + 'データ/収集データ.json'))
        self.assertTrue(collected['facts'])
        self.assertNotIn('result', collected)
        self.assertFalse([n for n in packed.namelist() if n.endswith('.json') and b'somebody' in packed.read(n)])  # who pays stays here
        self.assertFalse(list(folder.glob('*.part*')))

    def test_the_screens_say_the_same_about_outsiders(self):
        self.assertIn(f"export const OUTSIDE = '{OUTSIDE}';", (package.ROOT / 'web' / 'common.js').read_text(encoding='utf-8'))

    def test_a_document_without_video_or_questions(self):
        did = self.made()
        self.assertFalse(self.pack(did)[1]['video'])
        packed = zipfile.ZipFile(self.app.documents.file(did, 'package.zip'))
        self.assertFalse([n for n in packed.namelist() if '動画' in n or '質問' in n])
        self.assertNotIn('動画', packed.read(f'cavok-{did}/はじめに.txt').decode('utf-8-sig'))

    def test_only_a_finished_document_of_ones_own(self):
        did = self.made()
        self.assertEqual(self.call(f'/api/documents/{did}/package.zip')[0], 404)
        for bad in (None, '', 5):
            self.assertEqual(self.pack(did, bad)[0], 400, bad)
        self.app.documents.status(did, step='analysing')
        self.assertEqual(self.pack(did)[0], 400)
        self.app.documents.status(did, step='done')
        with mock.patch.object(self.app.documents, 'open_to', return_value=False):
            self.assertEqual(self.pack(did)[0], 404)
        with mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1, b'', b'no memory')):
            code, told = self.pack(did)
        self.assertEqual(code, 500)
        self.assertIn('ZIP', told['error'])
        self.assertEqual(self.pack(did)[0], 200)  # a failure leaves nothing locked

    def test_the_page_shows_its_own_pictures_and_nothing_else(self):
        folder = self.app.documents.folder(self.made())
        (folder / 'a.png').write_bytes(png())
        (folder / 'secret.txt').write_text('secret')
        images = lambda src: len(re.findall(rb'/Subtype\s*/Image', package.paper(PAGE.format(f'<img src="{src}">'), folder).read_bytes()))
        self.assertEqual(images('/api/documents/x/a.png'), 1)
        self.assertEqual(images('hiyori.jpg'), 1)
        for other in ((folder / 'a.png').as_uri(), 'http://127.0.0.1/a.png', '/api/documents/x/none.png', '/api/documents/x/..%2Fa.png'):
            self.assertEqual(images(other), 0, other)
        attached = package.paper(PAGE.format(f'<link rel="attachment" href="{(folder / "secret.txt").as_uri()}"><a rel="attachment" href="/api/documents/x/secret.txt">x</a>'), folder).read_bytes()
        self.assertNotIn(b'/EmbeddedFile', attached)
