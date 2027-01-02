"""The problems and the counting of errors in what the own AI writes about them."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cavok import analysis, cases, grounding, inhouse, measure, providers, stages, trial
from cavok.documents import write_json
from tests.test_practice import ONPREM, made
from tests.test_users import ANN, Site

DID = '20270102T120000-abcdef'
ROW = {'ok': True, 'cut': ['x'], 'added': [], 'doubts': 1, 'planted': 8, 'found': 6, 'other': 2, 'seconds': 10}


class Running(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        patch = mock.patch.dict(os.environ, {**ONPREM, 'CAVOK_DATA': held.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.folder, self.measure = Path(held.name) / 'document', measure.Measure(Path(held.name) / 'problems')
        self.folder.mkdir()
        document = made()
        document['request'] = {**document['request'], 'names': {'departure': '羽田', 'arrival': '新千歳'}, 'etd': '2027-01-02T12:00+09:00'}
        document['charts'] = [{'id': 'chart:a', 'available': True, 'near': [{'id': 'chart:a/1', 'marked': 'a-near-1-marked.png'}]}]
        write_json(self.folder / 'document.json', document)
        for name in ('a', 'a-near-1', 'a-near-1-marked'):
            (self.folder / f'{name}.png').write_bytes(b'x')
        self.status = {'id': DID, 'practice': True, 'step': 'done'}

    def test_what_is_kept(self):
        self.measure.keep(self.status, self.folder)
        kept = json.loads((self.measure.root / DID / 'document.json').read_text())
        self.assertNotIn('result', kept)
        self.assertEqual(kept['charts'][0]['near'], [{'id': 'chart:a/1'}])  # the lines of an earlier text would give the answer away
        self.assertEqual(sorted(p.name for p in (self.measure.root / DID).glob('*.png')), ['a-near-1.png', 'a.png'])
        self.assertEqual(self.measure.problems()[0]['names']['arrival'], '新千歳')
        for status in (self.status, {**self.status, 'id': '20270102T120001-abcdef', 'practice': False}, {**self.status, 'id': '20270102T120001-abcdef', 'review': {'issues': [{'verdict': 'right'}]}}):
            with self.assertRaises(ValueError):
                self.measure.keep(status, self.folder)

    def test_a_run_from_the_beginning_to_the_end(self):
        with self.assertRaisesRegex(ValueError, '空'):
            self.measure.begin('a@b', False)
        self.assertFalse(self.measure.step())
        self.measure.keep(self.status, self.folder)
        self.measure.keep({**self.status, 'id': '20270102T120001-abcdef'}, self.folder)
        self.measure.begin('a@b', True)
        with self.assertRaises(ValueError):
            self.measure.begin('a@b', True)
        with self.assertRaises(ValueError):
            self.measure.drop(DID)
        asked = mock.Mock()
        with mock.patch.object(measure, 'solve', side_effect=lambda d, f, k, generate: generate('x')):  # a document waits
            self.measure.step(lambda: True, asked)
        asked.assert_not_called()
        self.assertEqual(len(self.measure.going()['todo']), 2)
        with mock.patch.object(measure, 'solve', side_effect=[dict(ROW), RuntimeError('x')]):
            self.measure.step()
            self.measure.step()
        run = self.measure.overview()['runs'][0]
        self.assertEqual((run['state'], run['by'], run['cases'], run['sum']['written'], run['sum']['of'], run['sum']['cut'], run['sum']['found']), ('done', 'a', True, 1, 2, 1, 6))
        self.measure.act(run['id'], 'delete')
        self.assertEqual(self.measure.runs(), [])

    def test_other_settings_end_a_run(self):
        self.measure.keep(self.status, self.folder)
        self.measure.begin('a', False)
        with mock.patch.dict(os.environ, {'CAVOK_INHOUSE_MODEL': 'another'}), mock.patch.object(measure, 'solve') as solve:
            self.measure.step()
            solve.assert_not_called()
        self.assertEqual(self.measure.runs()[0]['state'], 'stopped')

    def test_what_is_counted(self):
        values = {'cut': [{'sentence': '誤り', 'problem': '違う'}], 'added': [{'what': '突風', 'text': 'x'}], 'unsure': []}
        text = {'by': {'values': values}, 'headline': 'x', 'summary': [], 'points': [], 'charts': [{'id': 'chart:a', 'finding': grounding.LACKS, 'impact': ''}], 'airports': [], 'study': {'overview': 'x'}, 'route': {'explanation': 'x'}}
        planted = [{'kind': '風速', 'where': '経路', 'right': 'x', 'wrong': 'x', 'values': ['20', '65']}, {'kind': '気圧', 'where': '経路', 'right': 'x', 'wrong': 'x', 'values': ['1000', '978']}]
        with mock.patch.object(analysis, 'analyse', return_value=(text, [{'issues': [{}]}])), mock.patch.object(trial, 'plant', return_value=({}, planted)), \
                mock.patch.object(analysis, 'drawn_marks', return_value={}), mock.patch.object(measure.grounding, 'issues', return_value=[]), \
                mock.patch.object(stages, 'check', return_value=([{'where': '経路', 'problem': '65ktは20ktの誤り'}, {'where': '経路', 'problem': '別のこと'}], 'm', [])):
            row = measure.solve(made(), None)
        self.assertEqual(row['bare'], ['図の解説 chart:a'])
        self.assertEqual((row['ok'], row['cut'], row['added'], row['doubts'], row['planted'], row['found'], row['other']), (True, ['誤り（違う）'], ['突風'], 1, 2, 1, 1))
        with mock.patch.object(analysis, 'analyse', side_effect=analysis.AnalysisError('だめ')):
            self.assertFalse(measure.solve(made(), None)['ok'])


class English(unittest.TestCase):
    def test_a_sentence_in_the_middle(self):
        self.assertEqual(analysis.english('風が強い。The low moves to the east and the wind is strong. 雨です。'), ['The low moves to the east and the wind is strong.'])
        for fine in ('TAF RJTT 020500Z 0206/0312 34016KT 9999 FEW030 BECMG 0209/0212', 'Open-Meteoの予想です。', ''):
            self.assertEqual(analysis.english(fine), [])


class Asking(Site):
    def test_only_an_administrator_measures(self):
        admin = self.start()
        _, ann = self.join(ANN, admin)
        self.assertEqual((self.call('/api/measure', {}, ann)[0], self.call('/api/measure', cookie=ann)[0]), (403, 404))
        self.assertEqual(self.call('/api/measure', cookie=admin)[1], {'problems': [], 'runs': [], 'usable': False})
        self.assertEqual((self.call('/api/measure', {}, admin)[0], self.call('/api/measure/problem/x', {}, admin)[0], self.call('/api/measure/problem/x/delete', {}, admin)[0]), (400, 404, 400))


del Site


if __name__ == '__main__':
    unittest.main()
