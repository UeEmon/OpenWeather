"""Observed, analysed and forecast weather is told in different ways."""
import unittest

from cavok import analysis, basis, script
from tests.test_charts import bundle
from tests.test_documents import written


def chart(cid):
    return {'id': cid, 'name': cid, 'available': True, 'near': []}


class Basis(unittest.TestCase):
    def test_every_chart_has_its_kind(self):
        kinds = {'chart:surface-now': '実況', 'chart:upper-300/2': '実況', 'chart:upper-850': '実況', 'chart:satellite': '観測', 'chart:radar': '観測', 'chart:spot-stop-1-radar': '観測', 'chart:spot-stop-1-satellite': '観測',
                 'chart:spot-stop-1-surface': '予想', 'chart:spot-stop-1-low-2': '予想', 'chart:surface-forecast-return': '予想', 'chart:sigwx': '予想', 'chart:aerodrome-RJTT': '予想'}
        self.assertEqual({k: basis.of_chart(k) for k in kinds}, kinds)
        self.assertIn('両方', basis.of_chart('chart:discussion'))

    def test_every_report_has_its_kind(self):
        kind = lambda name, raw=None: basis.of_fact({'type': name, 'raw': raw})
        self.assertEqual((kind('METAR'), kind('TAF'), kind('TAF判定'), kind('NOTAM')), ('観測', '予想', '予想', None))
        self.assertEqual((kind('SIGMET', 'SEV TURB OBS AT 0000Z'), kind('SIGMET', 'SEV TURB FCST WI N35'), kind('SIGMET')), ('観測', '予想', None))
        self.assertIn('"basis":"観測"', analysis.data_part({**bundle(), 'distance_nm': 1}, [], []))

    def test_only_facts_stay_in_what_is_said_of_an_analysis(self):
        self.assertEqual(basis.facts_only('日本海に低気圧があります。経路では揺れる可能性があります。寒冷前線を解析しました。'), '日本海に低気圧があります。寒冷前線を解析しました。')
        self.assertEqual(basis.facts_only('この飛行に影響する範囲に、中心はありません。'), 'この飛行に影響する範囲に、中心はありません。')
        self.assertEqual(basis.facts_only('雪でしょう。'), '雪でしょう。')  # rather than nothing

    def test_charts_of_what_was_found_have_no_impact(self):
        made, ids = bundle(), ('chart:surface-now', 'chart:radar', 'chart:sigwx')
        charts = [chart(i) for i in ids]
        result = {**written(made, charts), 'charts': [{'id': i, 'finding': '雨を観測しました。続く見込みです。', 'impact': '揺れるおそれがあります。'} for i in ids]}
        told = {c['id']: (c['finding'], c['impact']) for c in analysis.verify(result, made, charts)['charts']}
        self.assertEqual(told, {'chart:surface-now': ('雨を観測しました。', ''), 'chart:radar': ('雨を観測しました。', ''), 'chart:sigwx': ('雨を観測しました。続く見込みです。', '揺れるおそれがあります。')})

    def test_the_rules_reach_every_ai(self):
        for words in (analysis.SYSTEM, script.SYSTEM):
            self.assertIn(basis.RULES, words)
        self.assertIn('{{名前}}', script.SYSTEM)
        self.assertIn('{"columns": […], "rows": [[…], …]}', analysis.SYSTEM)
