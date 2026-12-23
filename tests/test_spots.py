"""The operator's own names for places: how they are typed, kept, found and read aloud."""
import tempfile
import unittest
from pathlib import Path

from cavok import speech, spots
from cavok.library import Library
from cavok.places import PLACES


class Names(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Library(Path(folder.name) / 'l.sqlite3')
        self.spots = spots.Spots(self.library)

    def add(self, name='北訓練海域', where='38.5, 139.2', **more):
        self.spots.save({'name': name, 'where': where, **more})

    def test_positions_as_people_write_them(self):
        for text in ('35.6367, 139.8417', 'N35°38\'12" E139°50\'30"', '北緯35度38分12秒 東経139度50分30秒', 'N353812 E1395030', '353812N1395030E', '３５．６３６７，１３９．８４１７'):
            lat, lon, code = spots.position(text)
            self.assertAlmostEqual(lat, 35.6367, 3, text)
            self.assertAlmostEqual(lon, 139.8417, 3, text)
            self.assertIsNone(code)
        self.assertEqual(spots.position('rjtt'), (PLACES['RJTT']['lat'], PLACES['RJTT']['lon'], 'RJTT'))
        self.assertEqual(spots.position('S10 30, W120 15')[:2], (-10.5, -120.25))
        self.assertEqual(spots.position('-10.5, -120.25')[:2], (-10.5, -120.25))
        for text in ('', 'どこか', '35.6', '139.2, 38.5', "35 75, 139 10", '1, 2, 3'):
            self.assertIsNone(spots.position(text), text)

    def test_a_name_is_searched_and_can_rest(self):
        self.assertEqual(self.spots.active(), [])
        self.add(reading='きたくんれんかいいき', aliases='エリア北、北海域', note='灯台の北西')
        found = self.library.search(['エリア北'])[0]
        self.assertEqual((found['title'], found['heading']), ('地点の呼称', '北訓練海域'))
        self.assertIn('38.5000, 139.2000', found['text'])
        self.assertEqual(self.library.search(['エリア北'], rules=False), [])  # not among the explanations of the weather
        Library(self.library.path)  # a restart keeps them
        self.library.change(spots.SOURCE, {'enabled': False})
        self.assertEqual((self.spots.active(), len(self.spots.all())), ([], 1))
        self.spots.remove(self.spots.all()[0]['id'])
        self.assertNotIn(spots.SOURCE, [s['id'] for s in self.library.status()])

    def test_one_name_means_one_place(self):
        self.add(aliases='エリア北')
        self.add('羽田', 'RJTT')
        for name, where, aliases in (('北訓練海域', '1, 2', ''), ('南', '1, 2', ''), ('南海域', '1, 2', 'ｴﾘｱ北'), ('RJTT', '38.5, 139.2', ''), ('', '1, 2', ''), ('南海域', 'x', ''), ('南' * 21, '1, 2', '')):
            with self.assertRaises(ValueError, msg=name):
                self.add(name, where, aliases=aliases)
        with self.assertRaises(ValueError):
            self.add('南海域', '1, 2', reading='南')
        first = next(s for s in self.spots.all() if s['name'] == '北訓練海域')
        self.spots.save({'id': first['id'], 'name': '北海域', 'where': '38.6, 139.2'})
        self.assertEqual({s['name'] for s in self.spots.all()}, {'北海域', '羽田'})
        with self.assertRaises(ValueError):
            self.spots.save({'id': 999, 'name': '北', 'where': '1, 2'})

    def test_csv_goes_out_and_comes_back_whole_or_not_at_all(self):
        self.add(reading='きたくんれんかいいき', aliases='エリア北', note='a, "b"')
        text = self.spots.csv()
        self.assertEqual(self.spots.take(text), 1)
        self.assertEqual(self.spots.csv(), text)
        sheet = '呼称,読み,別の呼び方,位置,メモ\r\n北訓練海域,,,"39.0, 139.2",\r\n南訓練海域,みなみ,,"33.0, 139.2",\r\n'
        self.assertEqual(self.spots.take(sheet.encode('cp932')), 2)
        self.assertEqual([s['lat'] for s in self.spots.all()], [39.0, 33.0])
        with self.assertRaisesRegex(ValueError, '3行目'):
            self.spots.take('呼称,位置\n東海域,"1, 2"\n西海域,不明\n'.encode())
        with self.assertRaisesRegex(ValueError, '3行目'):
            self.spots.take('呼称,位置\n東海域,"1, 2"\n東海域,"1, 3"\n'.encode())
        with self.assertRaises(ValueError):
            self.spots.take('a,b\n1,2\n'.encode())
        self.assertEqual(len(self.spots.all()), 2)

    def test_those_near_the_flight_or_asked_for(self):
        self.add('経路上', '36.05, 140.0')
        self.add('経路の近く', '36.5, 140.15')
        self.add('遠い地点', '36.5, 142.0')
        bundle = {'airports': {'departure': {'lat': 35.0, 'lon': 140.0}, 'arrival': {'lat': 38.0, 'lon': 140.0}}, 'corners': [[35.0, 140.0], [38.0, 140.0]], 'back': None}
        near = spots.of_flight(self.spots.active(), bundle)
        self.assertEqual([s['name'] for s in near], ['経路上', '経路の近く'])
        self.assertLess(near[0]['km'], 1)
        self.assertAlmostEqual(near[1]['km'], 13.4, 0)
        self.assertEqual(spots.of_flight(self.spots.active(), bundle, '遠い地点の天気は?')[0]['name'], '遠い地点')

    def test_the_voice_reads_the_registered_reading(self):
        known = [{'name': '北海', 'reading': 'きたうみ'}, {'name': '北海岸', 'reading': 'きたかいがん'}, {'name': 'P1', 'reading': 'ぴーわん'}, {'name': '南', 'reading': ''}]
        self.assertEqual(spots.read_aloud('北海岸と北海とP1とP12と南', known), 'きたかいがんときたうみとぴーわんとP12と南')
        asked = []
        with tempfile.TemporaryDirectory() as folder:
            for readings in (None, known):
                speech.keeping(Path(folder) / 's', lambda engine, text: asked.append(text) or b'x', readings)('gemini', '北海です')
        self.assertEqual(asked, ['北海です', 'きたうみです'])  # speech kept with an old reading is not used again
