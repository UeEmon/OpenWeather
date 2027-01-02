"""The words of the video, how they are read, and the captions that follow the voice."""
import array
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cavok import guides, places, providers, script, speech, video

CHAPTERS = [{'id': 'overview', 'kind': 'overview', 'title': '全体の見通し', 'seconds': 20, 'plain': ['羽田を13:50に出発し、秋田に15:00に到着します。'], 'notes': ['視程2000mの予報です。']},
            {'id': 'summary', 'kind': 'summary', 'title': '確認', 'seconds': 12, 'plain': [script.CLOSING], 'notes': [], 'fixed': True}]


class Script(unittest.TestCase):
    def write(self, texts, issues=()):
        self.calls, self.systems, texts, issues = [], {}, iter(texts), iter(issues)

        def generate(provider, system, parts, schema, name, model=None):
            self.calls.append((provider, parts, model))
            self.systems[name] = system
            answer = next(texts if name == 'video_script' else issues)
            if isinstance(answer, Exception):
                raise answer
            return ({'overview': answer} if name == 'video_script' else {'issues': [{'chapter': 'overview', 'problem': p} for p in answer]}), 'model'
        with mock.patch.object(script, 'chapters', lambda *_: [dict(c) for c in CHAPTERS]):
            listed, about = script.write({}, 'short', 'claude', 'gemini', generate, 'akane')
        self.assertTrue(listed[0]['text'].startswith(guides.GREETINGS['akane']))
        return listed[0]['text'].removeprefix(guides.GREETINGS['akane']), about, listed

    def test_the_guide_words_the_script_and_only_that(self):
        self.write(['{{overview_1}}に出ます。'], [[]])
        self.assertIn(guides.STYLES['akane'], self.systems['video_script'])
        self.assertEqual(self.systems['video_check'], script.CHECK)

    def test_the_code_puts_the_figures_in(self):
        text, about, listed = self.write(['羽田を{{overview_1}}に出て、秋田は{{overview_3}}の予報です。'], [[]])
        self.assertEqual(text, '羽田を13:50に出て、秋田は2000mの予報です。')
        self.assertEqual((about['by']['model'], about['checked'], about['note']), ('model', 'Gemini', None))
        self.assertEqual(listed[-1]['text'], script.CLOSING)
        self.assertNotIn('13:50', self.calls[0][1][0].split('"values"')[0])

    def test_a_figure_or_an_unknown_name_is_sent_back(self):
        for wrong in ('視程は2000mです。', '高さは三千フィートです。', '{{overview_9}}に着きます。', '', '气象です。', '{{overview_1}}に出ますね。', '{{overview_1}}に出るよ！', 'あ' * 400):
            text, about, _ = self.write([wrong, '{{overview_1}}に出ます。'], [[]])
            self.assertEqual((text, about['note']), ('13:50に出ます。', None), wrong)
            self.assertIn('指摘', self.calls[1][1][1])
            self.assertEqual([c[2] for c in self.calls if c[0] == 'claude'], [providers.SCRIPT_MODELS['claude'], None])  # the usual model puts it right

    def test_ordinary_words_with_a_kanji_figure_are_not_figures(self):
        for fine in ('{{overview_1}}に出て、一時的に悪くなります。', '一時、雪になります。', '燃料は十分に見込みます。', 'もう一度確かめます。', '三陸沖と四国の南です。'):
            self.assertEqual(self.write([fine], [[]])[1]['note'], None, fine)
        for figure in ('午後一時に着きます。', '一時間遅れます。', '一時三十分です。', '十分後です。', '三十分です。', '二十一度です。', '百ノットです。', '一日です。'):
            self.assertTrue(script.KANJI_FIGURE.search(figure), figure)

    def test_only_the_chapter_that_fails_is_read_from_the_data(self):
        two = [CHAPTERS[0], {'id': 'route', 'kind': 'route', 'title': '経路と上空', 'seconds': 20, 'plain': ['風は50ktです。'], 'notes': []}, CHAPTERS[1]]
        seen = []

        def generate(provider, system, parts, schema, name, model=None):
            if name == 'video_script':
                return {'overview': '{{overview_1}}に出ます。', 'route': self.bad}, 'model'
            seen.append([c['chapter'] for c in script.json.loads(parts[0])])
            return {'issues': self.issues}, 'model'
        for self.bad, self.issues, checks in (('風は50ktです。', [], [['overview']]), ('風は弱まります。', [{'chapter': 'route', 'problem': '材料にない変化を足している'}], [['overview', 'route']] * 2)):
            seen.clear()
            with mock.patch.object(script, 'chapters', lambda *_: [dict(c) for c in two]), self.assertLogs(level='WARNING'):
                listed, about = script.write({}, 'short', 'claude', 'gemini', generate, 'akane')
            self.assertEqual((listed[0]['text'].removeprefix(guides.GREETINGS['akane']), listed[1]['text'], seen), ('13:50に出ます。', '風は50ktです。', checks))
            self.assertTrue(about['note'].startswith('「経路と上空」の章だけ、') and about['by'] and about['checked'], about)

    def test_the_data_is_read_when_the_ai_fails(self):
        for texts, issues in ((['{{overview_1}}に出ます。'] * 2, [['原因を足している']] * 2), ([providers.ProviderError('AIの上限です。')], [])):
            text, about, _ = self.write(texts, issues)
            self.assertEqual(text, CHAPTERS[0]['plain'][0])
            self.assertIn('データから作った文', about['note'])
            self.assertIsNone(about['by'])

    def test_a_date_and_its_time_are_one_token(self):
        said, _, values = script.tokenised({'id': 'a', 'plain': ['実況は12/23 15:00 JSTのもの。視程4000m、24日00:00〜06:00。'], 'notes': []})
        self.assertEqual(list(values.values()), ['12/23 15:00 JST', '4000m', '24日00:00〜06:00'])
        self.assertEqual(said, ['実況は{{a_1}}のもの。視程{{a_2}}、{{a_3}}。'])

    def test_weather_groups_in_words(self):
        self.assertEqual(script.worded('視程3000m・-SHRA BR・TSSN'), '視程3000m・弱のしゅう雨・もや・雷を伴う並の雪')
        self.assertEqual(script.worded('+TSRA RA VCSH BLSN TS +SN'), '雷を伴う強の雨・並の雨・しゅう雨・吹き上げられた雪・雷・強の雪')
        self.assertEqual(script.worded('RJTT VFR SIGMET'), 'RJTT VFR SIGMET')


class Slides(unittest.TestCase):
    def test_long_words_are_made_smaller_before_they_are_cut(self):
        self.assertEqual(video.fitted('秋田は一時IMC', 20, 20, 1), (20, ['秋田は一時IMC']))
        size, lines = video.fitted('弱のしゅう雪・弱のしゅう雨・もや', 17, 13, 1)
        self.assertEqual((''.join(lines), len(lines)), ('弱のしゅう雪・弱のしゅう雨・もや', 1))
        self.assertTrue(17 * 0.7 <= size < 17)
        size, lines = video.fitted('寒冷前線が通ります。' * 9, 20, 20, 2)
        self.assertEqual(''.join(lines), '寒冷前線が通ります。' * 4 + '（続きは資料）')
        self.assertTrue(all(video.measure(t) * size <= 400 for t in lines))

    def test_no_line_is_wider_than_the_font_of_the_server(self):
        # advances of Noto Sans CJK JP Bold, in em
        for text, em in (('VMC WMO SIGMET', 9.6), ('NOTAM', 3.65), ('12/24 13:50 JST', 7.5), ('850hPa 25kt', 6.0), ('−36℃→', 3.6), ('mm/h', 2.95)):
            self.assertGreaterEqual(video.measure(text), em - 0.35, text)


class Voice(unittest.TestCase):
    def test_the_grades_are_read_as_names(self):
        for written, said in (('弱のしゅう雨、並の乱気流、強の着氷', 'ジャクのシュウウ、ナミの乱気流、キョウの着氷'), ('並以上の乱気流', 'ナミ以上の乱気流'), ('並から強', 'ナミからキョウ'), ('乱気流（並）', '乱気流（ナミ）'),
                              ('強度は強', '強度はキョウ'), ('強度並', '強度ナミ'), ('弱か並', 'ジャクかナミ')):
            self.assertEqual(speech.spoken(written), said)
        for usual in ('強い風', '風が強かった', '強風', '弱まる', '値の並び', '空港が並ぶ', '勉強の', '強めの雨', '強く吹く'):
            self.assertEqual(speech.spoken(usual), usual)

    def test_a_length_of_time_is_read_the_everyday_way(self):
        for written, said in (('1時間', 'イチジカン'), ('２時間', 'ニジカン'), ('前後1時間', '前後イチジカン'), ('1〜2時間', 'イチからニジカン'), ('1、2時間', 'イチ、ニジカン'), ('4時間と9時間', 'ヨジカンとクジカン'), ('24時間', 'ニジュウヨジカン'),
                              ('1.5時間', 'イッテンゴジカン'), ('2時間30分', 'ニジカンサンジュウ分'), ('22分', 'ニジュウニ分'), ('12時から1時間', 'ヒトフタマルマルからイチジカン'), ('12時22分', 'ヒトフタフタフタ'), ('12:00、1時間', 'ヒトフタマルマル、イチジカン')):
            self.assertEqual(speech.spoken(written), said, written)

    def test_knots_are_read_in_any_spelling(self):
        for written in ('20kt', '20Kt', '20 KT', '20kts', '２０Ｋｔ', '２０kt', '20ノット'):
            self.assertEqual(speech.spoken(written), 'フタジュウノット', written)
        self.assertEqual(speech.spoken('15～20Kt'), 'ジュウゴからフタジュウノット')
        self.assertEqual(speech.spoken('5,000FTと20Km'), 'ゴセンフィートとフタジュウキロ')

    def test_ten_oclock_is_read_digit_by_digit(self):
        for written in ('10:00', '１０：００', '10：00', '10時', '10 時', '10時00分', '午前10時', '1000JST', '10:00:00', '10:00 JST'):
            self.assertEqual(speech.spoken(written), 'ヒトマルマルマル', written)

    def test_a_time_is_always_read_in_four_digits(self):
        noon_to_one = 'ヒトフタマルマルからヒトサンマルマル'
        for written, said in (*((w, noon_to_one) for w in ('12:00〜13:00', '12〜13時', '12時から13時', '12から13時', '12-13時', '12:00-13:00', '正午から午後1時', '１２：００〜１３：００')),
                              ('6、9、12時', 'マルロクマルマル、マルキュウマルマル、ヒトフタマルマル'), ('12時半', 'ヒトフタサンマル'), ('午後1〜3時', 'ヒトサンマルマルからヒトゴウマルマル'), ('午後1時から3時半', 'ヒトサンマルマルからヒトゴウサンマル'),
                              ('午前9時から午後3時', 'マルキュウマルマルからヒトゴウマルマル'), ('21時〜翌3時', 'フタヒトマルマルから翌マルサンマルマル'), ('13時台', 'ヒトサンマルマル台'), ('0300UTC', 'マルサンマルマルUTC'), ('1200JST', 'ヒトフタマルマル'),
                              ('24日00〜06時', 'ニジュウヨッカ。マルマルマルマルからマルロクマルマル'), ('12〜13時間', 'ジュウニからジュウサンジカン'), ('12時から3時間', 'ヒトフタマルマルからサンジカン'), ('視程1200m', '視程センフタヒャクメートル')):
            self.assertEqual(speech.spoken(written), said, written)

    def test_clouds_are_read_in_english(self):
        for written, said in (('CAVOKの予報', 'キャボックの予報'), ('SKC', 'スカイクリア'), ('NSC', 'ノーシグニフィカントクラウド'), ('FEW・SCT', 'フュー・スキャッタード'),
                              ('BKN008とOVC120', 'ブロークンゼロゼロハチとオーバーキャストヒトフタゼロ'), ('VV001', 'バーティカルビジビリティゼロゼロヒト'), ('BKN008CB', 'ブロークンゼロゼロハチCB'),
                              ('雲量は3okta', 'ウンリョウはサンオクター'), ('4 oktas', 'ヨン オクター'), ('10分比で6', 'ジュウブンヒでロク'), ('10分後', 'ジュウ分後'), ('NSCX', 'NSCX')):
            self.assertEqual(speech.spoken(written), said)

    def test_the_trainee_is_eager_around_an_answer_and_strict_in_a_script(self):
        self.assertIn(guides.EAGER, guides.tone('harune'))
        self.assertNotIn(guides.STRICT, guides.tone('harune'))
        for text in (guides.tone('harune', script=True), guides.tone('aoto')):
            self.assertIn(guides.STRICT, text)
            self.assertNotIn(guides.EAGER, text)
        with mock.patch.object(script, '_write', side_effect=lambda *_: ([{'text': 'い。'}, {'text': 'ろ。'}], {})):
            self.assertEqual([c['text'] for c in script.write({}, 'short', guide='harune')[0]], [guides.GREETINGS['harune'] + 'い。', 'ろ。' + guides.CLOSINGS['harune']])
            self.assertEqual(script.write({}, 'short', guide='aoto')[0][-1]['text'], 'ろ。')

    def test_every_guide_has_a_way_of_speaking(self):
        for told, whose in ((guides.STYLES, guides.GUIDES), (guides.MANNERS, guides.GUIDES), (guides.GREETINGS, guides.GUIDES), (guides.INTRODUCTIONS, guides.SIX)):
            self.assertEqual((set(told), len(set(told.values()))), (set(whose), len(whose)))
        for who, name in guides.GUIDES.items():
            self.assertIn(f'AIの{name}です。', guides.GREETINGS[who])
            self.assertLessEqual(max(video.measure(c) * 2 for c in video.captions(guides.GREETINGS[who])), video.CAPTION_COLUMNS)
        for who in guides.SIX:
            self.assertIsNone(script.LOOSE.search(guides.GREETINGS[who]))
            self.assertIn(f'AIの{guides.GUIDES[who]}です。', guides.INTRODUCTIONS[who])
            self.assertIsNone(script.LOOSE.search(guides.INTRODUCTIONS[who] + guides.EXAMPLE))

    def test_a_runway_is_read_in_english_with_two_digits(self):
        for written, read in (('滑走路16', 'ランウェイ ワンシックス'), ('RWY 16R/34Lは', 'ランウェイ ワンシックスライト、スリーフォーレフトは'), ('滑走路4', 'ランウェイ ゼロフォー'), ('ランウェイ09Cに', 'ランウェイ ゼロナイナーセンターに'),
                              ('滑走路１６と34の風は10kt', 'ランウェイ ワンシックス、スリーフォーの風はジュウノット'), ('滑走路16、15時から', 'ランウェイ ワンシックス、ヒトゴウマルマルから'),
                              ('滑走路2本', '滑走路フタ本'), ('滑走路3,000m', '滑走路サンゼンメートル'), ('滑走路の閉鎖', '滑走路の閉鎖')):
            self.assertEqual(speech.spoken(written), read)

    def test_abbreviations_are_read_as_words(self):
        for written, read in (('12/23 15:00 JSTのもの', 'ジュウニガツニジュウサンニチ。ヒトゴウマルマルのもの'), ('5,000ftの風は10kt', 'ゴセンフィートの風はジュウノット'), ('-3℃', 'マイナスサン度'),
                              ('3/9地点', 'キュウ地点のうちサン地点'), ('24日03:00〜07:30', 'ニジュウヨッカ。マルサンマルマルからマルナナサンマル'), ('0.2mm/h', 'ゼロテンフタミリ毎時'), ('雲量は80%', 'ウンリョウはハチジュウパーセント'),
                              ('計画高度FL350の風は85kt', '計画高度フライトレベルスリーファイブゼロの風はハチジュウゴノット'), ('FL200/380', 'フライトレベルツーゼロゼロからスリーエイトゼロ'),
                              ('FL180〜FL240', 'フライトレベルワンエイトゼロからフライトレベルツーフォーゼロ'), ('フライトレベルFL350', 'フライトレベルスリーファイブゼロ'), ('フライトレベル290', 'フライトレベルツーナイナーゼロ'), ('FL350から100kt', 'フライトレベルスリーファイブゼロからヒャクノット'), ('FL200から380で', 'フライトレベルツーゼロゼロからスリーエイトゼロで'),
                              ('風は010°から12kt', '風はまるジュウ度からジュウニノット'), ('090°8kt', 'まるキュウジュウ度ハチノット'), ('風向は20度', '風向はまるフタジュウ度'), ('120°から6kt', 'ヒャクフタジュウ度からロクノット'),
                              ('風向0度', '風向サンビャクロクジュウ度'), ('風向は010〜040°', '風向はまるジュウ度からまるヨンジュウ度'), ('005°', 'まるまるゴ度'), ('気温は10度、北緯35.6°', '気温はジュウ度、北緯サンジュウゴテンロク度')):
            self.assertEqual(speech.spoken(written), read)

    def test_every_figure_is_said_the_aviation_way(self):
        for written, read in (('0 1 2 3 4 5 6 7 8 9 10', 'ゼロ ヒト フタ サン ヨン ゴ ロク ナナ ハチ キュウ ジュウ'), ('21 100 200 300 600 800', 'フタジュウイチ ヒャク フタヒャク サンビャク ロッピャク ハッピャク'),
                              ('1000 2000 3000 8000', 'セン フタセン サンゼン ハッセン'), ('12,000 10,000 24,000 1.5', 'イチマンフタセン イチマン フタマンヨンセン ヒトテンゴ'), ('FBJP112の図', 'FBJPヒトヒトフタの図'), ('12月24日', 'ジュウニガツニジュウヨッカ'), ('1/1 04:00', 'イチガツツイタチ。マルヨンマルマル'), ('13:50に出発', 'ヒトサンゴマルに出発'), ('24日午後3時、午前9時', 'ニジュウヨッカ。ヒトゴウマルマル、マルキュウマルマル'), ('24日 15時ごろ、9時5分、15時台', 'ニジュウヨッカ。ヒトゴウマルマルごろ、マルキュウマルゴ、ヒトゴウマルマル台'), ('4月20日から3日間', 'シガツハツカからミッカ間'), ('1日中、6時間', 'イチニチ中、ロクジカン'), ('1つ、2人、12件', '1つ、2人、ジュウニ件')):
            self.assertEqual(speech.spoken(written), read)

    def test_a_date_is_said_the_same_way_however_it_is_written(self):
        said = 'ジュウニガツニジュウヨッカ'
        for written, read in (('12/24', said), ('12／24', said), ('１２／２４', said), ('12/24 15:00', said + '。ヒトゴウマルマル'), ('12/24　15:00', said + '。ヒトゴウマルマル'), ('12/24(木) 15:00', said + '、木曜日。ヒトゴウマルマル'),
                              ('2026/12/24', 'ニセンニジュウロク年' + said), ('2026-12-24', 'ニセンニジュウロク年' + said), ('12/24〜12/25', said + 'からジュウニガツニジュウゴニチ'), ('出発 15:00', '出発 ヒトゴウマルマル')):
            self.assertEqual(speech.spoken(written), read)

    def test_the_spaces_inside_a_figure_stay_in_the_script(self):
        text = script.joined('{0} の 実況図では、\n西高東低 です。'.format('12/26 15:00 JST'))
        self.assertEqual(text, '12/26 15:00 JSTの実況図では、西高東低です。')
        self.assertEqual(speech.spoken(text), 'ジュウニガツニジュウロクニチ。ヒトゴウマルマルの実況図では、セイコウトウテイです。')

    def test_a_five_of_the_minutes_is_short(self):
        for written, read in (('1,000Ft', 'センフィート'), ('2,000Ft', 'フタセンフィート'), ('3,000Ft', 'サンゼンフィート'), ('１，０００Ft', 'センフィート'), ('1, 000ft', 'センフィート'), ('2千フィート', 'フタセンフィート'), ('1万2千ft', 'イチマンフタセンフィート'), ('2,000 feet', 'フタセンフィート'), ('1,000-3,000ft', 'センからサンゼンフィート'), ('6、120', 'ロク、ヒャクフタジュウ'), ('21:00', 'フタヒトマルマル'), ('21 : 00', 'フタヒトマルマル'), ('21:00:', 'フタヒトマルマル:'), ('夜9時', '夜フタヒトマルマル'), ('21:50', 'フタヒトゴマル'), ('19:30', 'ヒトキュウサンマル'), ('01:00', 'マルヒトマルマル'), ('12/2701:00JST', 'ジュウニガツニジュウシチニチ。マルヒトマルマル'), ('12/271:00JST', 'ジュウニガツニジュウシチニチ。マルヒトマルマル'), ('12/2619:30JST', 'ジュウニガツニジュウロクニチ。ヒトキュウサンマル'), ('15:00', 'ヒトゴウマルマル'), ('15:50', 'ヒトゴウゴマル'), ('23:15', 'フタサンヒトゴ'), ('17:55', 'ヒトナナゴウゴウ')):
            self.assertEqual(speech.spoken(written), read)

    def test_the_date_and_the_time_are_parted(self):
        day = 'ジュウニガツニジュウロクニチ'
        for written, read in (*((w, day + '。ヒトナナフタマル') for w in ('12/26 17:20 JST', '12/26 17:20', '12/26、17:20', '12月26日17:20', '12月26日 17時20分', '12月26日午後5時20分', '12/26 1720JST')),
                              ('12月26日の17:20', day + 'の、ヒトナナフタマル'), ('12/26 17:20 JSTの地上天気図', day + '。ヒトナナフタマルの地上天気図'), ('12/26 17:20〜18:00', day + '。ヒトナナフタマルからヒトハチマルマル'),
                              ('12/2617:20JSTの実況図', day + '。ヒトナナフタマルの実況図'), ('1/115:00', 'イチガツツイタチ。ヒトゴウマルマル'), ('12/26 17:20から12/27 09:00', day + '。ヒトナナフタマルからジュウニガツニジュウシチニチ。マルキュウマルマル'), ('到着、17:20', '到着、ヒトナナフタマル')):
            self.assertEqual(speech.spoken(written), read, written)

    def test_the_last_digit_after_others_is_said_the_everyday_way(self):
        for written, read in (('11 12 21 22', 'ジュウイチ ジュウニ フタジュウイチ フタジュウニ'), ('1 2 20 200 2000', 'ヒト フタ フタジュウ フタヒャク フタセン'), ('21kt、1012hPa、5,002ft', 'フタジュウイチノット、センジュウニヘクトパスカル、ゴセンニフィート'),
                              ('22,000 120,000', 'フタマンフタセン ジュウニマン'), ('21.2℃', 'フタジュウイチテンフタ度'), ('風は010°から12kt', '風はまるジュウ度からジュウニノット'), ('12:21', 'ヒトフタフタヒト'), ('FBJP112', 'FBJPヒトヒトフタ'),
                              ('西高東低の気圧配置', 'セイコウトウテイの気圧配置'), ('下層悪天予想図と下層雲、低層ウインドシアー、中・上層', 'カソウ悪天予想図とカソウウン、テイソウウインドシアー、中・ジョウソウ'), ('経路の30NM以内、1,080 NM、5海里', '経路のサンジュウマイル以内、センハチジュウマイル、ゴマイル'), ('弱のしゅう雪、しゅう雨性の雪', 'ジャクのシュウセツ、シュウウ性の雪')):
            self.assertEqual(speech.spoken(written), read)

    def test_names_of_aerodromes_are_read_right(self):
        self.assertEqual(speech.spoken('新田原と築城、新千歳と千歳、目達原'), 'ニュウタバルとツイキ、シンチトセとチトセ、メタバル')
        known = ' '.join(p['name'] for p in places.PLACES.values())
        self.assertEqual([n for n in places.NAME_READINGS if n not in known], [])
        self.assertTrue(all(re.fullmatch('[ァ-ヺー]+', r) for r in places.NAME_READINGS.values()))

    def test_a_letter_alone_is_said_in_the_phonetic_alphabet(self):
        self.assertEqual((len(speech.LETTERS), speech.LETTERS['Z']), (26, 'ズールー'))
        for written, read in (('代替空港の秋田、代替の経路、代替地、代替地点', 'ダイタイ空港の秋田、ダイタイの経路、ダイタイチ、ダイタイ地点'), ('候補Aと候補B', '候補アルファと候補ブラボー'), ('航空路Y10とV59', '航空路ヤンキーワンゼロとビクターファイブナイナー'), ('C-130とF-15', 'シーヒャクサンジュウとエフジュウゴ'), ('C-2、P-3C、UH-60J、KC-46', 'シーツー、ピースリーシー、ユーエイチロクジュウジェイ、ケーシーヨンジュウロク'), ('T-12とC-1', 'ティージュウニとシーワン'), ('AIのTAFとSIGMET、VMC、FBJP', 'AIのタフとシグメット、VMC、FBJP'),
                              ('気温-3°C', '気温マイナスサン度'), ('35°N 140°E', '北緯サンジュウゴ度 東経ヒャクヨンジュウ度'), ('FL350の風', 'フライトレベルスリーファイブゼロの風')):
            self.assertEqual(speech.spoken(written), read)

    def test_bursts_and_silence_around_the_voice_are_cut(self):
        tone, quiet = array.array('h', [9000, -9000]).tobytes(), b'\0\0'
        second = speech.RATE
        pcm = tone * (second // 20) + quiet * second + tone * (second // 2) + quiet * second
        self.assertAlmostEqual(len(speech.trimmed(pcm)) / 2 / second, 1.15, places=1)
        self.assertEqual(speech.trimmed(quiet * 100), quiet * 100)

    def test_captions_cover_the_voice_and_never_split_a_figure(self):
        listed = [{'text': '羽田を13:50に出発します。' + '視程は一時的に2000mまで下がり、' * 6 + '回復は遅れます。'}, {'text': '終わりです。'}]
        with tempfile.TemporaryDirectory() as folder:
            timeline = speech.narrate('none', listed, Path(folder) / 'a.wav')
        cues = video.cues(listed, timeline)
        self.assertEqual(''.join(c[2] for c in cues), ''.join(c['text'] for c in listed))
        self.assertTrue(all(a[1] <= b[0] + 0.01 and a[0] < a[1] for a, b in zip(cues, cues[1:])))
        self.assertTrue(all(video.measure(c[2]) * 2 <= video.CAPTION_COLUMNS for c in cues))
        self.assertAlmostEqual(cues[-1][1], timeline[-1]['voice'] + 0.4, places=1)
        self.assertEqual(video.wrap('視程は12000mです', 5, 9)[1][:6], '12000m')
        self.assertIn('（\\N', video.ass([(0, 1, '{\\N')]).replace('＼', '\\'))


if __name__ == '__main__':
    unittest.main()
