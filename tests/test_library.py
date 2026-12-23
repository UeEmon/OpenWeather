import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from cavok import laws
from cavok.library import Library, PageText, passages

PAGE = ('<main><h1>着氷</h1><p>' + '過冷却の雲粒が機体に当たると着氷が起きます。気温は0℃から零下20℃で起こりやすくなります。' * 2 + '</p><h2>霧</h2><p>'
        + '放射霧は風の弱い晴れた夜に地面が冷えて発生し、日の出の後に消えます。視程は1000m未満です。' * 4 + '</p></main>').encode()


LAW = """<law_data_response><revision_info><amendment_enforcement_date>2026-10-01</amendment_enforcement_date><amendment_law_num>令和八年国土交通省令第八十二号</amendment_law_num>
<repeal_status>None</repeal_status></revision_info><law_full_text><Law><LawBody><LawTitle>%s</LawTitle><TOC><TOCLabel>目次</TOCLabel></TOC><MainProvision><Chapter Num="1"><ChapterTitle>第一章　総則</ChapterTitle>
<Article Num="5"><ArticleCaption>（%s）</ArticleCaption><ArticleTitle>第五条</ArticleTitle><Paragraph Num="1"><ParagraphNum/><ParagraphSentence><Sentence>次に<Ruby>掲<Rt>かか</Rt></Ruby>げる条件とする。</Sentence></ParagraphSentence>
<Item Num="1"><ItemTitle>一</ItemTitle><ItemSentence><Column><Sentence>飛行視程</Sentence></Column><Column><Sentence>五千メートル以上</Sentence></Column></ItemSentence></Item></Paragraph></Article>
<Article Num="5_2"><ArticleTitle>第五条の二</ArticleTitle><Paragraph Num="1"><ParagraphNum/><ParagraphSentence><Sentence>短い条。</Sentence></ParagraphSentence></Paragraph>
<Paragraph Num="2"><ParagraphNum>２</ParagraphNum><ParagraphSentence><Sentence>次の項。</Sentence></ParagraphSentence></Paragraph></Article>
<Article Num="6"><ArticleTitle>第六条</ArticleTitle><Paragraph Num="1"><ParagraphNum/><ParagraphSentence><Sentence>削除</Sentence></ParagraphSentence></Paragraph></Article></Chapter></MainProvision>
<SupplProvision><Paragraph Num="1"><ParagraphSentence><Sentence>附則の文。</Sentence></ParagraphSentence></Paragraph></SupplProvision>
<AppdxTable Num="1"><AppdxTableTitle>別表第一</AppdxTableTitle><TableStruct><Table><TableRow><TableColumn rowspan="2"><Sentence>灯火</Sentence></TableColumn><TableColumn><Sentence>白色</Sentence></TableColumn></TableRow><TableRow><TableColumn><Sentence>赤色</Sentence></TableColumn></TableRow></Table></TableStruct></AppdxTable>
</LawBody></Law></law_full_text></law_data_response>"""
RULE, ACT = 'law-327m50000800056', 'law-327ac0000000231'


class Books(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Library(Path(folder.name) / 'l.sqlite3')
        self.first = 'kouku-obs'

    def source(self, sid):
        return next((s for s in self.library.status() if s['id'] == sid), None)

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
        self.assertEqual(self.source(self.first)['error'], 'HTTPError 503')
        self.assertTrue(self.library.search(['着氷']))
        self.assertTrue(self.library.refresh(self.first, lambda *a: False))
        self.assertIsNone(self.source(self.first)['error'])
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

    def law(self, sid=RULE, title='航空法施行規則', caption='計器気象状態'):
        def get(url, target, modified=None):
            self.assertTrue(url.startswith(laws.API + 'law_data/327'))
            Path(target).write_bytes((LAW % (title, caption)).encode())
            return ''
        self.assertTrue(self.library.refresh(sid, get))

    def test_a_law_is_kept_by_article(self):
        self.law()
        held = self.library.contents(RULE)['passages']
        self.assertEqual([p['heading'] for p in held], ['第5条（計器気象状態）', '第5条の2', '別表第一'])
        self.assertEqual(held[0]['text'], '次に掲げる条件とする。\n一　飛行視程　五千メートル以上')
        self.assertEqual((held[1]['text'], held[2]['text']), ('短い条。\n２　次の項。', '別表第一\n灯火｜白色\n灯火｜赤色'))
        self.assertEqual((held[0]['url'], held[0]['page']), ('https://laws.e-gov.go.jp/law/327M50000800056#Mp-Ch_1-At_5', None))
        self.assertIn('2026-10-01施行の版', held[0]['version'])

    def test_an_article_is_found_by_its_number_in_the_law_that_is_named(self):
        self.law()
        self.law(ACT, '航空法', '新規登録')
        found = lambda q: [(p['source'], p['heading']) for p in self.library.search([q], 4, rules=True)]
        self.assertEqual(found('航空法施行規則５条')[0], (RULE, '第5条（計器気象状態）'))
        self.assertEqual(found('航空法第五条')[0], (ACT, '第5条（新規登録）'))
        self.assertEqual(found('航空法施行規則 第5条の2と航空法第5条')[:2], [(RULE, '第5条の2'), (ACT, '第5条（新規登録）')])
        self.assertEqual({s for s, _ in found('第5条')[:2]}, {RULE, ACT})
        self.assertEqual([p['heading'] for p in self.library.articles(['航空法施行規則 第5条', '航空法 第99条'])], ['第5条（計器気象状態）'])
        self.assertEqual([laws.number(x) for x in ('百六十四', '十', '二十三', '一〇四', '73')], [164, 10, 23, 104, 73])

    def test_rules_and_meteorology_are_searched_apart(self):
        self.law()
        self.library.refresh(self.first, self.write)
        sources = lambda **k: {p['source'] for p in self.library.search(['視程'], **k)}
        self.assertEqual((sources(), sources(rules=True), sources(rules=False)), ({RULE, self.first}, {RULE}, {self.first}))

    def test_a_resting_source_is_not_searched_or_fetched(self):
        self.library.refresh(self.first, self.write)
        self.library.change(self.first, {'enabled': False})
        self.assertEqual(self.library.search(['着氷']), [])
        with self.assertRaises(ValueError):
            self.library.again(self.first)
        self.library.change(self.first, {'enabled': True})
        self.assertTrue(self.library.search(['着氷']))
        self.library.again(self.first)
        self.assertIn(self.first, self.library.due())
        Library(self.library.path)  # a restart keeps the choice and the text
        self.assertTrue(self.library.search(['着氷']))

    def test_own_documents_are_renamed_refiled_and_replaced(self):
        text = '着陸の前に、滑走路の状態を確かめる。' * 5
        sid = self.library.upload('規程', text.encode(), '規則')
        self.library.change(sid, {'title': '運航規程', 'topic': '航空'})
        self.assertEqual((self.source(sid)['title'], self.source(sid)['topic']), ('運航規程', '航空'))
        self.assertTrue(self.library.search(['運航規程']))
        new = self.library.upload('運航規程', (text + '改正。').encode(), '規則', sid)
        self.assertIsNone(self.source(sid))
        self.assertEqual(self.source(new)['topic'], '規則')
        for change in ({}, {'title': ''}, {'topic': '空港の気候'}, {'enabled': 1}, {'url': 'x'}):
            with self.assertRaises(ValueError):
                self.library.change(new, change)
        with self.assertRaises(ValueError):
            self.library.change(self.first, {'title': 'x'})
        with self.assertRaises(ValueError):
            self.library.upload('b', b'y' * 60, '規則', self.first)
        self.assertEqual(self.library.search(['yyyy']), [])

    def test_laws_are_added_by_id(self):
        find = lambda **q: [{'id': '325AC0000000131', 'title': '電波法', 'number': '昭和二十五年法律第百三十一号'}]
        self.library.add_law('325AC0000000131', find)
        sid = 'law-325ac0000000131'
        self.assertIn(sid, self.library.due())
        for bad in ('325AC0000000131', '327AC0000000231', '325AC0000000999', '../x', None):  # held, built in, unknown, malformed
            with self.assertRaises(ValueError):
                self.library.add_law(bad, find)
        self.library.remove(sid)
        with self.assertRaises(ValueError):
            self.library.remove(ACT)

    def test_find_reads_the_answer_of_e_gov(self):
        row = lambda i, title, repeal='None': {'law_info': {'law_id': i, 'law_num': 'n'}, 'current_revision_info': {'law_title': title, 'repeal_status': repeal}}
        answer = json.dumps({'laws': [row('325CO0000000173', '電波法による政令'), row('325AC0000000131', '電波法'), row('325AC0000000132', '廃止法', 'Repeal')]})
        self.assertEqual([x['title'] for x in laws.find(lambda url: answer, law_title='電波法')], ['電波法', '電波法による政令'])
