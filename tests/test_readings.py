"""The book of readings: true to the voice, searched, and with the operator's own words."""
import tempfile
import unittest
from pathlib import Path

from cavok import readings, speech, units
from cavok.library import Library


class Book(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Library(Path(folder.name) / 'l.sqlite3')
        self.readings = readings.Readings(self.library)

    def test_the_voice_does_what_the_book_says(self):
        for chapter in readings.BOOK:
            for rule in chapter['rules']:
                for written, said in rule.get('examples', {}).items():
                    self.assertEqual(speech.spoken(written), said, rule['title'])
                for before, after in rule.get('written', {}).items():
                    self.assertEqual(units.house_style(before), after, rule['title'])
        for name in {r['words'] for c in readings.BOOK for r in c['rules'] if 'words' in r} - {'SPARE'}:
            for written, said in readings.TABLES[name].items():
                self.assertEqual(speech.spoken(written), said)
        self.assertEqual({r['words'] for c in readings.BOOK for r in c['rules'] if 'words' in r}, set(readings.TABLES))

    def test_the_book_is_searched_only_when_it_is_asked_for(self):
        found = self.library.search(['新田原'], topic=readings.TOPIC)
        self.assertIn('新田原 → ニュウタバル', found[0]['text'])
        self.assertEqual(self.library.search(['新田原'], rules=False), [])
        for asked, wanted in (('FL350は何と読みますか', True), ('風速の呼び方は', True), ('新田原の読み方', True), ('天気図の読み方を教えて', False), ('風はどうなりますか', False)):
            self.assertEqual(bool(readings.ASKED.search(asked)), wanted, asked)

    def test_a_restart_leaves_the_passages_as_they_are(self):
        before = self.library.search(['風向'], topic=readings.TOPIC)
        readings.Readings(Library(self.library.path))
        self.assertEqual(self.library.search(['風向'], topic=readings.TOPIC), before)

    def test_own_words_come_first_and_can_rest(self):
        self.assertEqual(self.readings.active(), [])
        self.readings.save({'name': '下層', 'reading': 'したそう', 'note': '訓練用'})
        self.readings.save({'name': 'ＦＺＲＡ', 'reading': 'フリージングレイン', 'kind': '電文の略語'})
        self.assertEqual(self.readings.aloud('下層と最下層のFZRAは15:00'), 'シタソウとサイカソウのフリージングレインはヒトゴウマルマル')
        self.assertIn('訓練用', self.library.search(['下層 訓練用'], topic=readings.TOPIC)[0]['text'])
        self.library.change(readings.SOURCE, {'enabled': False})
        self.assertEqual((self.readings.aloud('下層'), len(self.readings.all()), self.library.search(['風向'], topic=readings.TOPIC)), ('カソウ', 2, []))

    def test_what_cannot_be_registered(self):
        self.readings.save({'name': '北基地', 'reading': 'きたきち'})
        for name, reading in (('', 'あ'), ('風', 'かぜ'), ('12:00', 'しょうご'), ('から', 'から'), ('南基地', '南'), ('南基地', ''), ('北基地', 'ほくきち')):
            with self.assertRaises(ValueError, msg=name):
                self.readings.save({'name': name, 'reading': reading})
        with self.assertRaises(ValueError):
            self.readings.save({'name': '南基地', 'reading': 'みなみきち', 'kind': 'x'})
        self.assertEqual([w['name'] for w in self.readings.all()], ['北基地'])
        self.readings.remove(self.readings.all()[0]['id'])
        self.assertEqual(self.readings.all(), [])

    def test_csv_goes_out_and_comes_back_whole_or_not_at_all(self):
        self.assertEqual(self.readings.take('書き方,読み,分類,メモ\n北基地,きたきち,地名と空港,\n海霧,ウミギリ,,\n'.encode('cp932')), 2)
        text = self.readings.csv()
        self.assertEqual((self.readings.take(text), self.readings.csv()), (2, text))
        for wrong in ('書き方,読み\n南基地,みなみきち\n東基地,東\n', '書き方,読み\n南基地,あ\n南基地,い\n', '書き方,分類\n南基地,\n', 'a,b\n1,2\n'):
            with self.assertRaises(ValueError):
                self.readings.take(wrong.encode())
        self.assertEqual(len(self.readings.all()), 2)
