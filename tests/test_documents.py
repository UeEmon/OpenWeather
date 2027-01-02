"""From a plan to a document, a question and the screens, without the network or an AI service."""
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from cavok import analysis, batches, charts, documents, feedback, forecaster, guides, providers, script, server, speech, taf, trial, video
from cavok.__main__ import App
from cavok.places import PLACES
from tests.samples import PLAN, at, datasets, iso, png
from tests.test_charts import bundle, offline
from tests.test_swim import one

NO_KEYS = {k: '' for k in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'OPENAI_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY')}


def written(b, shown, **change):
    """A document text that follows every rule."""
    point = {'number': 1, 'level': 'warning', 'title': '題', 'when': '', 'analysis': '解析', 'impact': '', 'check': '', 'attention_ids': list(range(len(b['attention']))), 'facts': [], 'charts': [], 'docs': []}
    return {'headline': '見出し', 'summary': ['要点'], 'points': [point], 'charts': [{'id': c['id'], 'finding': '見える', 'impact': '影響'} for c in shown if c['available']],
            'airports': [], 'study': study(), 'route': {'explanation': '', 'facts': [], 'charts': [], 'docs': []}, **change}


def study(text='解析', marks=()):
    return {'overview': text, **{k: {'text': text, 'charts': []} for k in analysis.STUDY}, 'marks': list(marks)}


class Analysis(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / 'a.png').write_bytes(png())
        self.bundle = bundle()
        for i, p in enumerate(self.bundle['attention']):
            p['level'] = 'warning' if i == 0 else p['level']
        self.charts = [{'id': 'chart:a', 'name': '図', 'available': True, 'file': 'a.png', 'valid_jst': None, 'issued_jst': 'x', 'gap_hours': None, 'what': '', 'how': ''}]

    def test_rules_refuse_gaps_and_strange_airports(self):
        good = written(self.bundle, self.charts)
        self.assertTrue(analysis.verify(good, self.bundle, self.charts))
        self.assertEqual(analysis.verify({**good, 'headline': '最大風速25m/s'}, self.bundle, self.charts)['headline'], '最大風速49kt')
        for change in ({'headline': ' '}, {'charts': []}, {'study': study(' ')}, {'points': [{**good['points'][0], 'attention_ids': []}]}, {'summary': ['RJOOへ向かいます']}):
            with self.assertRaises(analysis.AnalysisError, msg=change):
                analysis.verify({**good, **change}, self.bundle, self.charts)

    def run_with(self, issues):
        calls, issues = [], iter(issues)

        def generate(provider, system, parts, schema, *rest):
            calls.append((provider, parts))
            return ({'issues': next(issues)} if provider == 'gemini' else written(self.bundle, self.charts)), 'model-' + provider
        return (*analysis.analyse('claude', 'gemini', self.bundle, self.charts, [], self.folder, generate=generate), calls)

    def test_second_ai_finds_a_problem_and_the_text_is_written_again(self):
        problem = [{'where': '見出し', 'problem': '時刻が違う'}]
        result, checks, calls = self.run_with([problem, []])
        self.assertEqual([c['ok'] for c in checks], [False, True])
        self.assertIn('時刻が違う', calls[2][1][-1])
        self.assertIn(self.folder / 'a.png', calls[0][1])
        self.assertEqual(result['by']['model'], 'model-claude')
        self.assertFalse(self.run_with([problem, problem])[1][-1]['ok'])  # doubts that remain are kept for the reader

    def test_text_that_breaks_the_rules_twice_is_not_used(self):
        with self.assertRaises(analysis.AnalysisError):
            analysis.analyse('claude', None, self.bundle, self.charts, [], self.folder, generate=lambda *a: (written(self.bundle, [], study=study(' ')), 'm'))


    def test_the_quality_decides_the_model_the_effort_and_the_revisions(self):
        doubt = [{'where': '見出し', 'problem': 'x'}]
        for quality, writes, more in (('light', 2, {'model': providers.QUALITY['light']['models']['claude']}), ('standard', 2, {}), ('high', 3, {'effort': 'high'})):
            seen = []

            def generate(provider, *rest, **how):
                seen.append((provider, how))
                return ({'issues': doubt} if provider == 'gemini' else written(self.bundle, self.charts)), 'm'
            analysis.analyse('claude', 'gemini', self.bundle, self.charts, [], self.folder, generate=generate, quality=quality)
            self.assertEqual([how for p, how in seen if p == 'claude'], [more] * writes)
            self.assertTrue(all(how == {} for p, how in seen if p == 'gemini'))  # the check is never made with less thought
        self.assertEqual(providers.writing('openai', 'light'), {'effort': 'low'})

    def test_chatgpt_checks_with_its_own_model_for_it(self):
        seen = []

        def generate(provider, *rest, **how):
            seen.append((provider, how))
            return ({'issues': []} if provider == 'openai' else written(self.bundle, self.charts)), 'm'
        analysis.analyse('claude', 'openai', self.bundle, self.charts, [], self.folder, generate=generate)
        self.assertEqual(seen, [('claude', {}), ('openai', {'model': providers.CHECK_MODELS['openai']})])

    def test_chatgpt_checks_every_quality_and_gemini_the_light_one_without_it(self):
        def checker(keys, **ai):
            with mock.patch.object(providers, 'available', return_value=keys), mock.patch.dict(os.environ, NO_KEYS):
                return documents.choose(ai, documents.WANTED)['checker']
        everyone = ['claude', 'openai', 'gemini']
        self.assertEqual([checker(everyone, quality=q) for q in ('light', 'standard', 'high')], ['openai'] * 3)
        self.assertEqual(checker(everyone, quality='light', checker='gemini'), 'gemini')
        self.assertEqual(checker(['claude', 'gemini'], quality='light'), 'gemini')
        self.assertEqual(checker(everyone, quality='light', writer='gemini'), 'openai')
        self.assertEqual(checker(['claude', 'openai'], quality='light'), 'openai')

    def test_only_the_named_parts_are_written_again(self):
        first = written(self.bundle, self.charts, summary=['一', '二'])
        first['points'].append({**first['points'][0], 'number': 2, 'level': 'info', 'title': '二つ目', 'attention_ids': []})
        empty = {**{k: '' for k in ('title', 'when', 'analysis', 'impact', 'check')}, 'attention_ids': [], 'facts': [], 'charts': [], 'docs': []}
        change = {'headline': '', 'summary': [], 'points': [{**empty, 'number': 1, 'level': 'warning', 'analysis': '直した解析'}], 'charts': [], 'airports': [], 'study': study(''),
                  'route': {'explanation': '', 'facts': [], 'charts': [], 'docs': []}}
        joined = analysis.merge(first, change)
        self.assertEqual(joined, {**first, 'points': [{**first['points'][0], 'analysis': '直した解析'}, first['points'][1]]})
        gone = analysis.merge(first, {**change, 'points': [{**empty, 'number': 2, 'level': 'info'}]})
        self.assertEqual([p['title'] for p in gone['points']], ['題'])
        added = analysis.merge(first, {**change, 'points': [{**empty, 'number': 3, 'level': 'warning', 'title': '新しい'}]})
        self.assertEqual([(p['number'], p['title']) for p in added['points']], [(1, '題'), (2, '新しい'), (3, '二つ目')])

    def test_only_what_is_new_is_written_again(self):
        chart = lambda name, issued: {**self.charts[0], 'id': 'chart:' + name, 'issued': issued, 'valid': 9, 'near': [{'id': f'chart:{name}/0', 'name': 'x', 'file': 'a.png'}]}
        shown = [chart('a', 1), chart('b', 1), chart('c', 1)]
        mark = lambda n, name: {'number': n, 'chart': f'chart:{name}/0', 'kind': 'cold', 'points': [{'lat': 40, 'lon': 135}], 'label': '寒気', 'basis': 'x'}
        old = {**written(self.bundle, shown, study=study('解析', [mark(1, 'a'), mark(2, 'b')])), 'by': {'label': 'Claude'}}
        before = {**self.bundle, 'charts': shown, 'result': old, 'checks': [{'ok': True}]}
        now = {**self.bundle, 'attention': [{**self.bundle['attention'][0], 'title': '新しい', 'level': 'warning'}, *self.bundle['attention']],
               'facts': [{**self.bundle['facts'][0], 'raw': '新しい電文'}, *self.bundle['facts'][1:]]}
        later = [chart('a', 1), chart('b', 2), chart('c', 1)]
        previous, news = analysis.carried(before, now, later, [])
        self.assertEqual((news['changed_facts'], news['changed_charts'], news['new_attention']), ([self.bundle['facts'][0]['id']], ['chart:b'], [0]))
        self.assertEqual(([m['number'] for m in previous['study']['marks']], [c['id'] for c in previous['charts']], previous['points'][0]['attention_ids'][0]), ([1], ['chart:a', 'chart:c'], 1))
        self.assertEqual(old['points'][0]['attention_ids'][0], 0)  # the document itself is left alone
        calls = []

        def generate(provider, system, parts, *rest, **how):
            calls.append(parts)
            empty = {'headline': '', 'summary': [], 'airports': [], 'study': study(''), 'route': {'explanation': '', 'facts': [], 'charts': [], 'docs': []}}
            point = {'number': 1, 'level': 'warning', **{k: '' for k in ('title', 'when', 'analysis', 'impact', 'check')}, 'attention_ids': [0, 1], 'facts': [], 'charts': [], 'docs': []}
            return ({'issues': []} if provider == 'gemini' else {**empty, 'points': [point | {'title': '直した'}], 'charts': [{'id': 'chart:b', 'finding': '新しい図', 'impact': '影響'}]}), 'm'
        with mock.patch.object(analysis, 'drawn_marks', return_value={}), mock.patch.object(analysis.aloft, 'usable', lambda marks, charts: marks):
            result, checks = analysis.analyse('claude', 'gemini', now, later, [], self.folder, generate=generate, before=(previous, news))
        self.assertEqual((result['headline'], {c['id']: c['finding'] for c in result['charts']}), ('見出し', {'chart:a': '見える', 'chart:c': '見える', 'chart:b': '新しい図'}))
        pictures = [sum(isinstance(p, Path) for p in parts) for parts in calls]
        self.assertEqual((pictures, checks[0]['ok']), ([2, 6], True))  # the check sees all of them
        self.assertIn('changed_charts', calls[0][-1])
        for change in ({'checks': [{'ok': False}]}, {'result': {**old, 'by': None}}, {'charts': [chart(n, 0) for n in 'abc']}):
            self.assertIsNone(analysis.carried({**before, **change}, now, later, []))

    def test_the_models_for_the_check_are_compared_on_known_errors(self):
        result = written(self.bundle, self.charts, study=study('09:00に東へ進む 風120kt', [{'number': 3, 'chart': 'chart:a/0', 'kind': 'trough', 'points': [{'lat': 40, 'lon': 130}], 'label': '谷', 'basis': 'x'}]))
        result['charts'][0]['finding'] = '寒気は-36℃'
        document = {**self.bundle, 'charts': self.charts, 'library': [], 'result': {**result, 'by': {}}}
        wrong, planted = trial.plant(document['result'])
        self.assertEqual([e['kind'] for e in planted], ['時刻', '風速', '気温', '動く向き', '時刻', '風速', '動く向き', '図の印'])
        self.assertEqual((wrong['charts'][0]['finding'], wrong['study']['marks'][0]['points'][0]['lon'], result['study']['marks'][0]['points'][0]['lon']), ('寒気は-53℃', 135, 130))

        def generate(provider, system, parts, schema, name, model):
            self.assertEqual(provider, 'gemini' if 'gemini' in model else 'openai')
            self.assertIn('-53℃', parts[-1])
            return {'issues': [{'where': '図 chart:a', 'problem': '-53℃は-36℃の誤り'}] + ([{'where': 'study.marks 印3', 'problem': '谷がずれている'}, {'where': 'x', 'problem': '文が長い'}] if 'sol' in model else [])}, model
        for keys, names in ((('openai',), ['gpt-6.1-sol', 'gpt-6.1-terra']), (('gemini', 'openai'), [providers.MODELS['gemini'], 'gpt-6.1-sol', 'gpt-6.1-terra'])):
            with mock.patch.object(providers, 'configured', lambda name: name in keys):
                found = trial.run(document, self.folder, generate=generate)['models']
            self.assertEqual([(m['model'], sum(m['found']), m['other']) for m in found], [(n, 2, 1) if 'sol' in n else (n, 1, 0) for n in names])

    def test_a_revision_that_breaks_the_rules_leaves_the_first_text(self):
        texts, doubts = iter([written(self.bundle, self.charts), written(self.bundle, self.charts, headline='RJOOへ')]), [{'where': '見出し', 'problem': '時刻が違う'}]
        generate = lambda provider, *rest: (({'issues': doubts} if provider == 'gemini' else next(texts)), 'm')
        with self.assertLogs(level='WARNING'):
            result, checks = analysis.analyse('claude', 'gemini', self.bundle, self.charts, [], self.folder, generate=generate)
        self.assertEqual((result['headline'], [c['issues'] for c in checks]), ('見出し', [doubts]))

    def test_every_broken_rule_is_named_at_once(self):
        with self.assertRaises(analysis.AnalysisError) as caught:
            analysis.verify(written(self.bundle, [], headline='RJOOへ', summary=['气象']), self.bundle, self.charts)
        self.assertEqual(len(caught.exception.found), 3)

    def test_what_both_ais_get_again_is_marked_only_when_there_is_a_checker(self):
        marked = lambda parts: [isinstance(p, providers.Repeated) for p in parts]
        _, _, calls = self.run_with([[{'where': '見出し', 'problem': 'x'}], []])
        self.assertEqual([marked(parts)[-2:] for _, parts in calls], [[True, False]] * 4)
        self.assertEqual(calls[0][1][:-1], calls[2][1][:-1])  # the revision begins as the first draft did
        alone = []
        analysis.analyse('claude', None, self.bundle, self.charts, [], self.folder, generate=lambda p, s, parts, *r: (alone.append(parts), (written(self.bundle, self.charts), 'm'))[1])
        self.assertFalse(any(marked(alone[0])))

    def test_tables_hold_every_value(self):
        rows = [{'a': i, 'b': None if i else 'x'} for i in range(3)]
        made = analysis.table({'levels': rows})['levels']
        self.assertEqual([dict(zip(made['columns'], row)) for row in made['rows']], rows)
        for uneven in (rows[:2], [*rows, {'a': 9}], [*rows, {'a': 9, 'b': [1]}], [1, 2, 3], []):  # nothing to gain, or not the same fields
            self.assertEqual(analysis.table(uneven), uneven)


class Running(unittest.TestCase):
    """The whole app behind its server, without the network."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (mock.patch.dict(os.environ, {**NO_KEYS, 'CAVOK_DATA': folder.name}), mock.patch('urllib.request.urlopen', side_effect=urllib.error.URLError('offline')), mock.patch('cavok.upper.PAUSE', 0)):
            patch.start()
            self.addCleanup(patch.stop)
        charts._cache.clear()
        self.app = App(Path(folder.name))
        for kind, data in datasets().items():
            self.app.store.save(kind, data)
        self.web = server.serve(self.app, 0)
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.cookie = 'cavok=' + self.app.users.setup({'email': 'admin@example.com', 'password': 'a long password'})

    def call(self, path, body=None, **headers):
        link = http.client.HTTPConnection('127.0.0.1', self.web.server_port, timeout=20)
        self.addCleanup(link.close)
        raw = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        link.request('GET' if body is None else 'POST', path, raw, {'Content-Type': 'application/json', 'Cookie': self.cookie, **headers})
        answer = link.getresponse()
        return answer.status, answer.read(), answer.headers

    def made(self):
        code, raw, _ = self.call('/api/documents', PLAN)
        self.assertEqual(code, 202, raw)
        did = json.loads(raw)['id']
        self.app.documents.build(did)
        return did


class EndToEnd(Running):
    def test_route_candidates_and_map_background(self):
        with mock.patch('cavok.collector.download', side_effect=OSError):
            code, raw, _ = self.call('/api/routes', PLAN)
        self.assertEqual((code, json.loads(raw)['routes'][-1]['direct']), (200, True))
        self.assertEqual(self.call('/api/routes', {**PLAN, 'section': [0, 9]})[0], 400)
        self.assertIn('RJTT', json.loads(self.call('/api/stations')[1])['places'])
        self.assertIn('segments', json.loads(self.call('/api/airways')[1]))
        with mock.patch.object(self.app.atlas, 'tile', return_value=png()) as tile:
            self.assertEqual([self.call('/api/tile/' + t)[0] for t in ('6/56/25', '6/0/0', '15/29107/12919')], [200, 404, 404])
            tile.assert_called_once()
            with mock.patch.object(self.app.atlas, 'get', return_value=(png(), '')) as get:  # close to the ground: passed on, not kept in memory
                self.assertEqual([self.call('/api/tile/' + t)[0] for t in ('9/454/201', '14/14553/6459', '14/0/0')], [200, 200, 404])
                self.assertEqual(get.call_count, 2)
            tile.assert_called_once()

    def test_files_from_swim_reach_the_document(self):
        body = one(start=at(22, 0), end=at(23, 0)).encode()
        files = lambda *listed: {'X-Files': urllib.parse.quote(json.dumps(listed)), 'Content-Type': 'application/octet-stream'}
        with mock.patch('time.time', return_value=at(22, 4)):
            code, raw, _ = self.call('/api/swim', body, **files(['ノータム.xml', len(body), at(22, 4) * 1000]))
            self.assertEqual(code, 201, raw)
            self.assertIn('NOTAM', json.loads(raw)['told'][0])
            for bad in ([], [['a.xml', 5, 0]], ['x'], [['a.xml', -1, 0]]):
                self.assertEqual(self.call('/api/swim', body, **files(*bad))[0], 400, bad)
            did = self.made()
        document = json.loads(self.call(f'/api/documents/{did}')[1])['document']
        self.assertEqual([n['number'] for n in document['notams']], ['H1103/26'])
        self.assertEqual(document['attention'][0]['title'], '滑走路の閉鎖のNOTAM')

    def test_bad_weather_puts_other_routes_in_the_document(self):
        ring = [{'lat': a, 'lon': o} for a, o in ((37.3, 139.7), (37.3, 140.3), (37.7, 140.3), (37.7, 139.7))]
        sigmet = {'firId': 'RJJJ', 'seriesId': '1', 'rawSigmet': 'RJJJ SIGMET 1', 'hazard': 'TURB', 'base': 20000, 'top': 25000, 'coords': ring, 'validFromIso': iso(22, 4), 'validToIso': iso(22, 8)}
        self.app.store.save('sigmet', {'sigmets': [sigmet]})
        did = self.made()
        document = json.loads(self.call(f'/api/documents/{did}')[1])['document']
        self.assertIn('SIGMET', document['detour']['reasons'][0])
        self.assertIn('route', {r['kind'] for r in document['detour']['routes']})  # drawn on the map as well
        self.assertIn('detour', {f['id'] for f in document['facts']})
        self.assertEqual(self.call(f'/api/documents/{did}/route.png')[0], 200)
        script.chapters({**document, 'voice_credit': '', 'script_credit': ''}, 'short')

    def test_document_without_network_or_ai_says_what_is_missing(self):
        did = self.made()
        found = json.loads(self.call(f'/api/documents/{did}')[1])
        document = found['document']
        self.assertEqual(found['step'], 'done')
        self.assertIsNone(document['result']['by'])
        self.assertTrue(document['notices'])
        self.assertTrue(all(c['note'] for c in document['charts'] if not c['available']))
        self.assertEqual(self.call(f'/api/documents/{did}/route.png')[0], 200)
        for bad in ('status.json', 'chat.json', '..%2Fx.png', 'none.png'):
            self.assertEqual(self.call(f'/api/documents/{did}/{bad}')[0], 404)
        self.assertEqual(self.call(f'/api/documents/{did}/delete', {})[0], 200)
        self.assertEqual(self.call(f'/api/documents/{did}')[0], 404)

    def waiting(self, analyse, **more):
        """Build a document that waits for the cheaper answer, with analyse in the place of the AIs."""
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY='k' * 20), mock.patch.object(analysis, 'analyse', analyse):
            did = self.app.documents.submit({**PLAN, 'ai': {'writer': 'claude'}, **more}, until=time.time() + 60)['id']
            self.app.documents.jobs.get_nowait()
            thread = self.app.documents.build(did)
            self.assertTrue(self.app.documents.status(did)['early'])
            return did, thread

    def test_a_cheap_document_waits_without_holding_up_the_others(self):
        go, seen = threading.Event(), []

        def analyse(writer, checker, bundle, shown, *rest, **more):
            rest[2]('analysing')
            seen.append(providers._patience.get().open())
            go.wait(10)
            return {**written(bundle, shown), 'by': None}, []
        did, thread = self.waiting(analyse, video={'voice': 'none', 'length': 'short'})
        while not seen:
            time.sleep(0.01)
        self.assertIn('割安', self.app.documents.status(did)['label'])
        self.app.documents.hurry(did)
        self.assertFalse(self.app.documents.waiting[did].open())
        go.set()
        thread.join(10)
        status = self.app.documents.status(did)
        self.assertEqual((status['step'], status['cheap'], status['label'], status['video']['step']), ('done', 'done', '完成', 'queued'))
        self.assertEqual(self.app.documents.jobs.get_nowait()[:2], ('video', did))
        self.assertEqual(self.app.documents.waiting, {})

    def test_a_cheap_document_that_is_late_begins_again(self):
        did, thread = self.waiting(mock.Mock(side_effect=batches.Late()))
        thread.join(10)
        self.assertEqual((self.app.documents.status(did)['step'], self.app.documents.status(did)['cheap']), ('queued', 'late'))
        self.assertEqual(self.app.documents.jobs.get_nowait()[:2], ('document', did))
        with mock.patch.object(analysis, 'analyse', side_effect=analysis.AnalysisError('x')):
            self.assertIsNone(self.app.documents.build(did))  # no second wait
        self.assertEqual(self.app.documents.status(did)['step'], 'done')

    def test_estimate_and_book_over_the_web(self):
        code, raw, _ = self.call('/api/estimate', {'ai': {'writer': 'none'}, 'aircraft': 'airplane', 'video': {'voice': 'none'}})
        self.assertEqual((code, json.loads(raw)['normal'], json.loads(raw)['video']), (200, [0, 0], [0, 0]))
        self.assertEqual(self.call('/api/estimate', {'ai': {'quality': 'best'}})[0], 400)
        did = self.made()
        with providers.paid_by(json.loads(self.call('/api/me')[1])['user']['id']):
            for batch in (True, False):
                self.app.documents.used(did, {'step': 'fact_check', 'provider': 'claude', 'model': 'claude-opus-5-6', 'input': 1000000, 'cached': 0, 'written': 0, 'output': 0, 'batch': batch})
        self.assertEqual({k: v['usd'] for k, v in json.loads(self.call(f'/api/documents/{did}')[1])['usage'].items()}, {'fact_check/claude-opus-5-6/batch': 2, 'fact_check/claude-opus-5-6': 4})
        self.assertEqual(json.loads(self.call('/api/usage')[1])['total']['usd'], 6)
        self.assertEqual(self.call('/usage')[0], 200)

    def test_round_trip_with_stops_from_plan_to_video(self):
        import xml.etree.ElementTree as ET
        sea = {'lat': 38, 'lon': 142.5, 'name': '監視点', 'hold_min': 30}
        plan = {**PLAN, 'waypoints': [sea, {'place': 'RJSN', 'hold_min': 20}], 'eta': iso(22, 8), 'return': {'etd': iso(22, 9), 'eta': iso(22, 11), 'waypoints': [sea]}}
        code, raw, _ = self.call('/api/documents', {**plan, 'waypoints': [sea, {**sea, 'place': 'RJSN'}]})
        self.assertEqual(code, 202, raw)
        did = json.loads(raw)['id']
        self.app.documents.build(did)
        folder = self.app.documents.root / did
        document = documents.read_json(folder / 'document.json')
        self.assertEqual(list(document['airports']), ['departure', 'stop1', 'stop2', 'arrival', 'return_departure', 'return_stop1', 'return_arrival'])
        json.loads(analysis.data_part(document, [], document['charts']))
        document.update(voice_credit='', script_credit='')
        for length in script.LENGTHS:
            listed = script.chapters(document, length)
            self.assertEqual(len({c['id'] for c in listed}), len(listed))
            self.assertEqual(sum(c['kind'] == 'route' for c in listed), 2)
            self.assertIn('復路は', ''.join(listed[0]['plain']))
            for c in listed:
                self.assertTrue(all(script.TOKEN.fullmatch('{{' + k + '}}') for k in script.tokenised(c)[2]))
            for i in range(len(listed)):
                ET.fromstring(video.slide(document, listed, i, folder))

    def test_question_without_a_key_still_shows_passages(self):
        did = self.made()
        code, raw, _ = self.call(f'/api/documents/{did}/ask', {'question': 'レーダーの降水の強さは?'})
        events = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual((code, events[-1]['type']), (200, 'done'))
        self.assertIn('APIキーがない', events[-1]['entry']['answer'])
        self.assertEqual(len(json.loads(self.call(f'/api/documents/{did}')[1])['chat']), 1)
        self.assertEqual(self.call(f'/api/documents/{did}/ask', {'question': ' '})[0], 400)

    def test_forecaster_shows_charts_and_new_reports_before_it_explains(self):
        did, sent = self.made(), {}
        new = datasets()['metar']
        new['latest']['RJSK']['rawOb'] = 'METAR RJSK 220430Z 13006KT 0800 FG'
        self.app.store.save('metar', new)

        def stream(provider, system, parts):
            sent['parts'] = parts
            yield '風は10m'
            yield '/s、雷は [chart:aerodrome-RJSK] '
            raise RuntimeError('cut')
        choice = {'charts': ['chart:aerodrome-RJSK', 'chart:none'], 'queries': ['雷'], 'airports': ['RJSS', 'RJTT']}
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'x'}), providers.paid_by(1):
            events = list(forecaster.answer(self.app.documents, did, '雷は?', lambda *a: (choice, 'm'), stream, lambda url: (png(), 1766360000)))
        order = [e['type'] for e in events if e['type'] != 'step']
        self.assertEqual(order, ['changes', 'charts', 'docs', 'text', 'text', 'error', 'done'])
        entry = events[-1]['entry']
        self.assertEqual({c['id'] for c in entry['charts']}, {'chart:aerodrome-RJSK', 'chart:aerodrome-RJSS'})
        self.assertEqual(entry['changes'][0]['id'], 'metar:RJSK')
        self.assertTrue(entry['answer'].startswith('風は19kt') and entry['error'])  # what arrived is kept
        self.assertTrue(any(isinstance(p, Path) for p in sent['parts']))
        self.assertTrue(forecaster.busy.acquire(blocking=False))
        forecaster.busy.release()

    def test_who_briefs_is_chosen_or_drawn_and_answers(self):
        self.assertEqual(self.call('/api/documents', {**PLAN, 'guide': 'nobody'})[0], 400)
        with mock.patch('cavok.guides.secrets.choice', return_value='aoto') as draw:
            anyone, same = self.made(), json.loads(self.call('/api/documents', {**PLAN, 'guide': 'nagisa'})[1])['id']
            draw.assert_called_once()
        self.app.documents.build(same)
        self.assertEqual([self.app.documents.status(d)['guide'] for d in (anyone, same)], ['aoto', 'nagisa'])
        self.assertEqual(self.app.documents.submit(PLAN, since=same)['guide'], 'nagisa')  # brought up to date by the same one
        sent = []

        def stream(provider, system, parts):
            sent.append(parts[-1])
            yield '答え'
        ask = lambda did: list(forecaster.answer(self.app.documents, did, '霧は?', lambda *a: ({'charts': [], 'queries': [], 'rules': [], 'airports': []}, 'm'), stream, lambda url: (png(), 1766360000)))[-1]['entry']
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'x'}), providers.paid_by(1):
            entries = [ask(anyone), ask(same)]
        self.assertEqual([e['who'] for e in entries], ['aoto', 'nagisa'])
        self.assertIn('「なぎさ」', sent[1])
        self.assertEqual(sent[0].replace('あおと', 'なぎさ').replace(guides.STYLES['aoto'], guides.STYLES['nagisa']), sent[1])  # nothing but the name and the way of speaking differs
        self.assertIn(guides.STYLES['nagisa'], sent[1])
        self.assertEqual(feedback.part(self.app.documents.read(same), 'answer-' + entries[1]['at'])[0], 'なぎさの回答「霧は?」')

    def test_a_document_from_before_the_guides_gets_one_for_good(self):
        did = self.made()
        path = self.app.documents.root / did / 'status.json'
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text(encoding='utf-8')).items() if k != 'guide'}), encoding='utf-8')
        again = lambda: documents.Documents(self.app.documents.root, self.app.store, self.app.library).status(did)['guide']
        given = again()
        self.assertIn(given, guides.GUIDES)
        self.assertEqual({again() for _ in range(5)}, {given})

    def test_every_guide_has_a_name_and_a_picture_on_the_screen(self):
        screen = (server.WEB / 'guides.js').read_text(encoding='utf-8')
        for key, name in guides.GUIDES.items():
            self.assertIn(f"{key}: {{name: '{name}'", screen)
            code, raw, headers = self.call(f'/{key}.jpg')
            self.assertEqual((code, headers['Content-Type'].split(';')[0]), (200, 'image/jpeg'))
            self.assertTrue(raw)
        for engine in providers.TTS_MODELS:  # six different voices
            self.assertEqual(len({guides.VOICES[key][engine] for key in guides.GUIDES}), len(guides.GUIDES))

    def test_forecaster_looks_up_rules_only_when_they_are_needed(self):
        did = self.made()
        self.app.library.upload('運航規程', '霧のときの着陸は、滑走路視距離を確かめてから行う。'.encode() * 5, '規則')
        ask = lambda rules: list(forecaster.answer(self.app.documents, did, '霧は?', lambda *a: ({'charts': [], 'queries': ['霧'], 'rules': rules, 'airports': []}, 'm'), lambda *a: iter(['答え']), lambda url: (png(), 1766360000)))
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'x'}), providers.paid_by(1):
            titles = [[d['title'] for d in ask(rules)[-1]['entry']['docs']] for rules in ([], ['着陸 滑走路視距離'])]
        self.assertEqual(titles, [[], ['運航規程']])

    def test_own_names_of_places_reach_the_document_the_forecaster_and_the_voice(self):
        place = PLACES['RJSK']
        code, raw, _ = self.call('/api/spots', {'name': '北基地', 'reading': 'きたきち', 'aliases': 'ベース北', 'where': f"{place['lat']}, {place['lon']}", 'note': '集合場所'})
        self.assertEqual(code, 200, raw)
        self.assertEqual(self.call('/api/spots', {'name': '北基地', 'where': '1, 2'})[0], 400)
        self.assertIn('北基地', self.call('/api/spots.csv')[1].decode('utf-8-sig'))
        code, raw, _ = self.call('/api/spots/import', '呼称,位置\n遠い島,"24.0, 125.0"\n'.encode(), **{'Content-Type': 'text/csv'})
        self.assertEqual((code, json.loads(raw)['count']), (200, 1))
        did, sent = self.made(), {}
        self.assertEqual([s['name'] for s in json.loads(self.call(f'/api/documents/{did}')[1])['document']['spots']], ['北基地'])

        def stream(provider, system, parts):
            sent['text'] = ' '.join(p for p in parts if isinstance(p, str))
            yield '答え'
        choice = {'charts': [], 'queries': ['霧'], 'rules': [], 'airports': []}
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'x'}), providers.paid_by(1):
            entry = list(forecaster.answer(self.app.documents, did, 'ベース北の霧は?', lambda *a: (choice, 'm'), stream, lambda url: (png(), 1766360000)))[-1]['entry']
        self.assertEqual([(d['title'], d['heading']) for d in entry['docs']], [('地点の呼称', '北基地')])
        self.assertIn('"name":"北基地"', sent['text'])
        self.assertNotIn('遠い島', sent['text'])
        for s in json.loads(self.call('/api/spots')[1])['spots']:
            self.assertEqual(self.call(f"/api/spots/{s['id']}/delete", {})[0], 200)
        with mock.patch.object(video, 'make', side_effect=lambda document, *a: {'spots': document['spots']}):  # as registered now, not as it was
            self.app.documents.film(did, ({'voice': 'none', 'length': 'short'}, 1, None))
        self.assertEqual(self.app.documents.status(did)['video']['spots'], [])

    def test_the_readings_reach_the_forecaster_and_the_voice(self):
        did, choice = self.made(), {'charts': [], 'queries': [], 'rules': [], 'airports': []}
        ask = lambda question: list(forecaster.answer(self.app.documents, did, question, lambda *a: (choice, 'm'), lambda *a: iter(['答え']), lambda url: (png(), 1766360000)))[-1]['entry']['docs']
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'x'}), providers.paid_by(1):
            self.assertIn('4-1 風向', [d['heading'] for d in ask('風向は何と読みますか?')])
            self.assertEqual([d for d in ask('風向はどう変わりますか?') if d['source'] == 'readings'], [])
        code, raw, _ = self.call('/api/readings', {'name': '下層', 'reading': 'したそう', 'kind': '気象の言葉'})
        self.assertEqual((code, json.loads(raw)['words'][0]['name']), (200, '下層'), raw)
        self.assertEqual(json.loads(self.call('/api/readings/try?q=' + urllib.parse.quote('下層と最下層'))[1])['read'], 'シタソウとサイカソウ')
        self.assertIn('下層,したそう', self.call('/api/readings.csv')[1].decode('utf-8-sig'))
        with mock.patch.object(video, 'make', side_effect=lambda document, *a: {'said': document['readings']}):
            self.app.documents.film(did, ({'voice': 'none', 'length': 'short'}, 1, None))
        self.assertIn({'name': '下層', 'reading': 'シタソウ'}, self.app.documents.status(did)['video']['said'])

    def test_restart_ends_a_running_job(self):
        did = json.loads(self.call('/api/documents', PLAN)[1])['id']
        again = documents.Documents(self.app.documents.root, self.app.store, self.app.library)
        self.assertEqual(again.read(did)['step'], 'failed')

    def test_requests_from_other_sites_and_odd_paths(self):
        self.assertEqual(self.call('/api/documents', PLAN, Origin='https://evil.example')[0], 403)
        self.assertEqual(self.call('/api/documents', b'{')[0], 400)
        self.assertEqual(self.call('/api/documents', PLAN, **{'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.call('/api/documents', {**PLAN, 'ai': {'writer': 'claude'}})[0], 400)
        for path in ('/../cavok/server.py', '/%2e%2e/requirements.txt', '/api/none', '/.env'):
            self.assertEqual(self.call(path)[0], 404, path)
        self.app.users.guided(1)  # the first screen leads to the guide to the AI keys before that
        for path in ('/', '/settings', '/library', '/manage', '/document.html', '/document.js', '/guide.json', '/health'):
            code, _, headers = self.call(path)
            self.assertEqual(code, 200, path)
            self.assertIn("default-src 'self'", headers['Content-Security-Policy'])

    def test_own_document_upload(self):
        code, raw, _ = self.call('/api/library', '最低気象条件は社内規程で決める。'.encode() * 5, **{'X-Name': '%E8%A6%8F%E7%A8%8B', 'Content-Type': 'text/plain'})
        self.assertEqual(code, 201, raw)
        own = next(s for s in json.loads(raw)['sources'] if s['origin'] == 'own')
        self.assertEqual((own['title'], own['topic']), ('規程', '追加した資料'))
        path = f"/api/library/{own['id']}"
        self.assertIn('社内規程', json.loads(self.call(path)[1])['passages'][0]['text'])
        changed = json.loads(self.call(path + '/change', {'topic': '規則', 'enabled': False})[1])['sources']
        self.assertEqual([(s['topic'], s['enabled']) for s in changed if s['id'] == own['id']], [('規則', False)])
        self.assertEqual(self.call(path + '/again', {})[0], 400)  # there is nowhere to fetch it from
        self.assertEqual(self.call('/api/library/none')[0], 404)
        with mock.patch('cavok.laws.urllib.request.urlopen', side_effect=urllib.error.URLError('x')):
            self.assertEqual(self.call('/api/laws?q=%E9%9B%BB%E6%B3%A2')[0], 502)
            self.assertEqual(self.call('/api/library/law', {'id': '325AC0000000131'})[0], 502)
        self.assertEqual(self.call(f"/api/library/{own['id']}/delete", {})[0], 200)

    def test_video_file_supports_ranges(self):
        did = self.made()
        (self.app.documents.root / did / 'video.mp4').write_bytes(b'0123456789')
        code, raw, headers = self.call(f'/api/documents/{did}/video.mp4', Range='bytes=2-4')
        self.assertEqual((code, raw, headers['Content-Range']), (206, b'234', 'bytes 2-4/10'))
        self.assertEqual(self.call(f'/api/documents/{did}/video.mp4', Range='bytes=-3')[1], b'789')
        self.assertEqual(self.call(f'/api/documents/{did}/video.mp4', Range='bytes=20-')[0], 416)

    def test_a_trial_is_asked_for_by_an_administrator(self):
        did = self.made()
        self.app.documents.build(self.app.documents.jobs.get_nowait()[1])
        self.assertEqual(self.call(f'/api/documents/{did}/trial', {})[0], 400)  # no AI wrote it
        path = self.app.documents.root / did / 'document.json'
        document = documents.read_json(path)
        documents.write_json(path, {**document, 'result': {**written(document, document['charts']), 'by': {'label': 'Claude'}}})
        self.assertEqual(self.call(f'/api/documents/{did}/trial', {})[0], 400)  # no key
        with mock.patch.object(providers, 'configured', return_value=True):
            self.assertEqual(self.call(f'/api/documents/{did}/trial', {})[0], 202)
        self.assertEqual(self.call(f'/api/documents/{did}/delete', {})[0], 400)
        with mock.patch.object(trial, 'run', return_value={'planted': [], 'models': []}):
            self.app.documents.trial(did)
        self.assertEqual(self.app.documents.status(did)['trial']['step'], 'done')

    def test_the_video_has_the_voice_of_who_briefs(self):
        did = json.loads(self.call('/api/documents', {**PLAN, 'guide': 'asahi'})[1])['id']
        self.app.documents.build(self.app.documents.jobs.get_nowait()[1])
        with mock.patch.object(providers, 'api_key', return_value='k'), mock.patch.object(providers, 'speakers', return_value=['gemini']):
            self.assertEqual(json.loads(self.call('/api/options')[1])['voice']['default'], 'gemini')
            self.assertEqual(self.call(f'/api/documents/{did}/video', {'voice': 'openai'})[0], 400)
            self.assertEqual(documents.choose_film({'voice': 'gemini', 'speaker': 'Kore'}), {'voice': 'gemini', 'length': 'standard'})  # planned while it was a choice
            self.assertEqual(self.call(f'/api/documents/{did}/video', {'length': 'short'})[0], 202)
            with mock.patch.object(video, 'make', return_value={}) as make:
                self.app.documents.film(*self.app.documents.jobs.get_nowait()[1:])
        self.assertEqual((make.call_args[0][2], make.call_args[0][-1]), ('gemini', 'asahi'))
        spoken = []
        with mock.patch.object(speech, 'synthesize', side_effect=lambda engine, text, guide: spoken.append(guide) or bytes(48000)), mock.patch.object(speech.providers, 'available', return_value=['gemini']):
            document, folder = documents.read_json(self.app.documents.folder(did) / 'document.json'), self.app.documents.folder(did)
            video.make(document, folder, 'gemini', 'short', guide='asahi')
        self.assertEqual(set(spoken), {'asahi'})

    def test_a_video_is_made_checked_and_described(self):
        did = self.made()
        self.assertEqual(self.call(f'/api/documents/{did}/video', {'voice': 'none', 'length': 'long'})[0], 400)
        code, raw, _ = self.call(f'/api/documents/{did}/video', {'voice': 'none', 'length': 'short'})
        self.assertLess(code, 300, raw)
        self.assertEqual(self.app.documents.jobs.get_nowait()[0], 'document')
        self.app.documents.film(*self.app.documents.jobs.get_nowait()[1:])
        status = self.app.documents.status(did)['video']
        self.assertEqual((status['step'], status['length']), ('done', 'short'))
        folder = self.app.documents.root / did
        self.assertEqual(status['chapters'][0]['start'], 0)
        self.assertEqual(status['script_by'], 'データから規則で作成')
        self.assertGreater((folder / 'video.mp4').stat().st_size, 10000)
        left = {p.name for p in folder.iterdir()}
        self.assertFalse([n for n in left if n.startswith(('slide', 'captions', 'narration', 'speech', 'video.part'))], left)

    def test_no_video_from_a_document_with_the_american_categories(self):
        did = self.made()
        path = self.app.documents.root / did / 'document.json'
        document = documents.read_json(path)
        for f in document['facts']:
            if 'worst_at_time' in f:
                del f['worst_at_time']['severity']
        documents.write_json(path, document)
        code, raw, _ = self.call(f'/api/documents/{did}/video', {'voice': 'none', 'length': 'short'})
        self.assertEqual((code, '作り直して' in raw.decode()), (400, True))

    def test_the_charts_that_are_told_together_are_shown_together(self):
        did = self.made()
        document = documents.read_json(self.app.documents.root / did / 'document.json')
        low = lambda area: [{'kind': '低気圧', 'area': area, 'pressure_hpa': 996, 'km': 300, 'moving': None, 'speed_kt': None}]
        document['facts'] = [f for f in document['facts'] if f['id'] != 'pressure'] + [{'id': 'pressure', 'type': '', 'available': True, 'charts': [
            {'time_jst': '12/22 06:00 JST', 'forecast': False, 'systems': low('日本海中部')}, {'time_jst': '12/22 21:00 JST', 'forecast': True, 'systems': low('三陸沖')}]}]
        picture = lambda cid, when: {'id': cid, 'name': '地上天気図', 'file': 'x.png', 'available': True, 'valid_jst': when, 'issued_jst': None, 'what': '高・低気圧と前線', 'credit': ''}
        now, ahead = picture('chart:surface-now', '12/22 06:00 JST'), picture('chart:surface-forecast', '12/22 21:00 JST')
        rest = [c for c in document['charts'] if not c['id'].startswith(('chart:surface', 'chart:satellite', 'chart:radar'))]
        for length in script.LENGTHS:
            with self.subTest(length=length):
                sky = [picture('chart:radar', '12/22 09:00 JST'), picture('chart:satellite', '12/22 09:00 JST')]
                listed = {c['id']: c for c in script.chapters({**document, 'charts': [now, ahead, *sky, *rest]}, length)}
                self.assertEqual([c['id'] for c in listed['weather']['charts']], ['chart:surface-now', 'chart:surface-forecast'])
                self.assertEqual([c['id'] for c in listed['sky']['charts']], ['chart:satellite', 'chart:radar'])
                self.assertRegex(''.join(listed['weather']['plain']), '日本海中部.*三陸沖')
                self.assertLessEqual(sum(c['seconds'] for c in listed.values()), 120 if length == 'short' else 300)

    def test_every_slide_is_valid_svg(self):
        import xml.etree.ElementTree as ET
        did = self.made()
        folder = self.app.documents.root / did
        document = {**documents.read_json(folder / 'document.json'), 'voice_credit': '', 'script_credit': ''}
        for length in script.LENGTHS:
            listed = script.chapters(document, length)
            self.assertEqual((listed[0]['kind'], listed[-1]['kind']), ('overview', 'summary'))
            for i in range(len(listed)):
                ET.fromstring(video.slide(document, listed, i, folder))


class Labels(unittest.TestCase):
    def test_ten_kilometres_or_more(self):
        self.assertEqual(taf.describe({'visibility': {'miles': 6, 'metres': 10000, 'or_more': True}}, False), '視程10km以上')
