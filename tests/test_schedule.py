"""Planned briefings against a clock that the test moves, without the network."""
import http.client
import copy
import json
import os
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from cavok import charts, collector, documents, latest, schedule, server
from cavok.__main__ import App
from cavok.flight import RequestError, epoch
from tests.samples import PLAN, at, datasets, iso
from tests.test_charts import bundle, offline
from tests.test_documents import NO_KEYS

BRIEF = at(22, 4)  # the flight leaves at 04:50
MORNING = at(22, 0)


class Planned(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (mock.patch.dict(os.environ, {**NO_KEYS, 'CAVOK_DATA': folder.name}), mock.patch('urllib.request.urlopen', side_effect=urllib.error.URLError('offline'))):
            patch.start()
            self.addCleanup(patch.stop)
        charts._cache.clear()
        self.folder, self.changes = Path(folder.name), []
        self.app = App(self.folder)
        for kind, data in datasets().items():
            self.app.store.save(kind, data)
        self.plans = self.again()

    def again(self):
        """The schedule as a restarted server reads it."""
        check = lambda did, document, store: {'at': iso(22, 3, 58), 'changes': self.changes, 'missed': []}
        return schedule.Schedule(self.folder / 'plans.json', self.app.documents, check)

    def add(self, brief=BRIEF, **plan):
        return self.plans.add({**PLAN, **plan, 'brief_at': schedule.iso(brief)}, now=MORNING)['id']

    def one(self, pid):
        return next(p for p in self.plans.list() if p['id'] == pid)

    def finish(self, step='done'):
        """The worker's part, without making a real document."""
        kind, did, _ = self.app.documents.jobs.get_nowait()
        documents.write_json(self.app.documents.root / did / 'document.json', {'made': did})
        self.app.documents.status(did, step=step, **({'took': 60} if step == 'done' else {'error': '中断'}))
        return did

    def test_document_is_started_just_in_time_and_once(self):
        pid = self.add()
        start = epoch(self.one(pid)['starts_at'])
        self.assertTrue(BRIEF - 1800 < start < BRIEF - schedule.MARGIN)
        self.plans.tick(start - 1)
        self.assertIsNone(self.one(pid)['building'])
        self.plans.tick(start)
        self.assertEqual(self.app.documents.status(self.one(pid)['building'])['plan'], pid)
        did = self.finish()
        for later in (20, 40, 300):
            self.plans.tick(start + later)
        self.assertEqual((self.one(pid)['document'], self.one(pid)['building'], self.app.documents.jobs.qsize()), (did, None, 0))
        self.assertEqual(self.one(pid)['news']['changes'], [])

    def test_something_new_before_the_briefing_makes_one_more_document(self):
        pid = self.add()
        self.plans.tick(BRIEF - 400)
        first = self.finish()
        self.changes = [{'major': False}]
        self.plans.tick(BRIEF - 300)
        self.assertIsNone(self.one(pid)['building'])  # a routine report is only shown
        self.changes = [{'major': True}]
        self.plans.plans[pid]['news'] = None
        self.plans.tick(BRIEF - 200)
        self.assertEqual((self.one(pid)['document'], bool(self.one(pid)['building'])), (first, True))  # the first stays readable
        second = self.finish()
        self.plans.tick(BRIEF - 100)
        self.plans.tick(BRIEF - 50)
        self.assertEqual((self.one(pid)['document'], self.one(pid)['building']), (second, None))

    def test_a_plan_leaves_time_for_slower_answers_and_carries_on(self):
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY='k' * 20, OPENAI_API_KEY='k' * 20):
            pid, alone = self.add(), self.add(BRIEF + 2400, ai={'writer': 'claude', 'checker': 'claude'})
            start, need = epoch(self.one(pid)['starts_at']), schedule.NEED['external'][1]
            self.assertEqual((start, epoch(self.one(alone)['starts_at'])), (BRIEF - schedule.MARGIN - need - schedule.SPARE, BRIEF + 2400 - schedule.MARGIN - need))
            self.plans.tick(start)
            self.assertEqual(self.app.documents.status(self.one(pid)['building'])['spare'], BRIEF - schedule.MARGIN - need / 2)
            first = self.finish()
            self.changes = [{'major': True}]
            self.plans.tick(start + 900)
            status = self.app.documents.status(self.one(pid)['building'])
            self.assertEqual((status['since'], 'spare' in status), (first, False))

    def test_the_cheap_plan_starts_early_and_falls_back_to_the_ordinary_time(self):
        with mock.patch.dict(os.environ, ANTHROPIC_API_KEY='k' * 20):
            usual, cheap = self.add(BRIEF + 2400), self.add(cheap=True)
            start = epoch(self.one(cheap)['starts_at'])
            self.plans.tick(start)
            did = self.one(cheap)['building']
            status = self.app.documents.status(did)
            self.assertEqual((status['cheap'], round(status['until'] - start)), ('waiting', schedule.CHEAP_WAIT))
            self.assertIsNone(self.one(usual)['building'])
            with mock.patch.object(self.app.documents, 'hurry') as hurry:
                self.assertEqual(self.plans.act(cheap, 'now', {}, start)['building'], did)
                hurry.assert_called_once_with(did)
            self.finish()
            self.plans.tick(start + 60)
            self.changes = [{'major': True}]
            self.plans.plans[cheap]['news'] = None
            self.plans.tick(start + 120)
            self.assertEqual((self.one(cheap)['document'], self.one(cheap)['building'], len(self.one(cheap)['news']['changes'])), (did, None, 1))  # shown, but not paid for again
            for bad in ({'brief': MORNING + 3600, 'cheap': True}, {'cheap': 'yes'}, {'cheap': True, 'ai': {'writer': 'none'}}):
                with self.assertRaises(RequestError, msg=bad):
                    self.add(**bad)

    def test_one_guide_keeps_a_briefing(self):
        pid = self.add(guide='akane')
        with mock.patch('cavok.guides.secrets.choice', return_value='aoto'):
            drawn = self.add()
        self.assertEqual([self.one(p)['guide'] for p in (pid, drawn)], ['akane', 'aoto'])
        for p in (pid, drawn, drawn):
            self.plans.act(p, 'now', {})
            self.assertEqual(self.app.documents.status(self.one(p)['building'])['guide'], self.one(p)['guide'])
        with self.assertRaises(RequestError):
            self.add(guide='nobody')

    def test_a_video_is_asked_for_with_the_plan(self):
        pid, plain = self.add(video={'voice': 'none', 'length': 'short'}), self.add()
        self.assertEqual(self.one(pid)['wishes']['video'], {'voice': 'none', 'length': 'short'})
        self.assertNotIn('video', self.one(plain)['wishes'])
        self.assertLess(epoch(self.one(pid)['starts_at']), BRIEF - schedule.MARGIN - schedule.VIDEO_NEED)
        self.plans.tick(BRIEF - 700)
        self.assertEqual(self.app.documents.status(self.one(pid)['building'])['film']['length'], 'short')
        with self.assertRaises(RequestError):
            self.add(video={'length': 'long'})

    def test_nothing_is_remade_after_the_briefing(self):
        pid = self.add()
        self.plans.tick(BRIEF - 400)
        self.finish()
        self.changes = [{'major': True}]
        self.plans.tick(BRIEF + 1)
        self.assertIsNone(self.one(pid)['building'])

    def test_briefings_close_together_start_one_after_another(self):
        ids = [self.add(BRIEF + i * 60) for i in range(3)]
        starts = [epoch(self.one(i)['starts_at']) for i in ids]
        need = schedule.NEED['none'][1]
        self.assertTrue(all(b - a >= need for a, b in zip(starts, starts[1:])))

    def test_a_plan_can_be_briefed_at_once_and_still_at_its_time(self):
        pid = self.add()
        building = self.plans.act(pid, 'now', {}, MORNING)['building']
        self.assertEqual(self.plans.act(pid, 'now', {}, MORNING)['building'], building)
        with self.assertRaises(RequestError):
            self.plans.act(pid, 'time', {'brief_at': iso(22, 3)}, MORNING)
        self.finish()
        self.plans.tick(MORNING + 60)
        self.assertEqual((self.one(pid)['document'], self.one(pid)['started']), (building, False))
        self.plans.tick(BRIEF - 350)
        self.assertNotIn(self.one(pid)['building'], (None, building))

    def test_restart_keeps_the_plans_and_makes_the_document_again(self):
        pid = self.add()
        self.plans.tick(BRIEF - 400)
        self.finish('failed')
        self.plans = self.again()
        self.plans.tick(BRIEF - 350)
        self.assertTrue(self.one(pid)['building'])
        for _ in range(3):
            if self.app.documents.jobs.qsize():
                self.finish('failed')
            self.plans.tick(BRIEF - 300)
        self.assertEqual((self.one(pid)['building'], self.one(pid)['error']), (None, '中断'))  # not for ever

    def test_server_that_was_down_over_the_departure_says_so(self):
        pid = self.add()
        self.plans.tick(at(22, 5))
        self.assertIsNone(self.one(pid)['building'])
        self.assertIn('作れませんでした', self.one(pid)['error'])
        self.plans.tick(at(23, 0))
        self.assertEqual(self.plans.list(), [])

    def test_times_that_make_no_sense_are_refused(self):
        for bad in (None, 'x', iso(21, 23), iso(22, 4, 50), iso(22, 7)):
            with self.assertRaises(RequestError, msg=bad):
                self.plans.add({**PLAN, 'brief_at': bad}, now=MORNING)
        with self.assertRaises(RequestError):
            self.plans.add({**PLAN, 'arrival': 'XXXX', 'brief_at': iso(22, 4)}, now=MORNING)
        pid = self.add()
        self.assertEqual(epoch(self.plans.act(pid, 'time', {'brief_at': iso(22, 3)}, MORNING)['brief_at']), at(22, 3))
        self.plans.act(pid, 'delete', {})
        self.assertEqual(self.plans.list(), [])
        with self.assertRaises(RequestError):
            self.plans.act(pid, 'now', {})

    def test_documents_go_before_videos(self):
        jobs = documents.Jobs(maxsize=3)
        for job in (('video', 'a', 1), ('document', 'b', None), ('document', 'c', None)):
            jobs.put_nowait(job)
        self.assertEqual([jobs.get_nowait()[1] for _ in range(3)], ['b', 'c', 'a'])

    def test_data_can_be_read_while_the_ai_still_works(self):
        did, seen = self.app.documents.submit(PLAN)['id'], {}

        def ground(*_):
            seen.update(self.app.documents.read(did))
            return []
        with mock.patch('cavok.analysis.ground', ground):
            self.app.documents.build(did)
        self.assertTrue(seen['early'] and seen['document']['attention'] and seen['document']['result']['headline'])
        done = self.app.documents.read(did)
        self.assertEqual((done['step'], done['early']), ('done', False))
        self.assertIn('took', done)

    def test_plans_over_http(self):
        web = server.serve(self.app, 0)
        cookie = 'cavok=' + self.app.users.setup({'email': 'admin@example.com', 'password': 'a long password'})
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()

        def call(path, body=None):
            link = http.client.HTTPConnection('127.0.0.1', web.server_port, timeout=20)
            self.addCleanup(link.close)
            link.request('GET' if body is None else 'POST', path, body and json.dumps(body) or (None if body is None else '{}'), {'Content-Type': 'application/json', 'Cookie': cookie})
            answer = link.getresponse()
            return answer.status, json.loads(answer.read())
        with mock.patch('time.time', return_value=float(MORNING)):
            code, plan = call('/api/plans', {**PLAN, 'brief_at': iso(22, 4)})
            self.assertEqual(code, 201, plan)
            self.assertEqual(call('/api/plans', PLAN)[0], 400)
            self.assertEqual(call(f"/api/plans/{plan['id']}/time", {'brief_at': iso(22, 3)})[1]['plan']['brief_at'][11:16], '12:00')
            did = call(f"/api/plans/{plan['id']}/now", {})[1]['plan']['building']
            self.assertEqual(call(f'/api/documents/{did}/news')[0], 400)
        self.app.documents.build(did)
        self.app.schedule.tick(MORNING)
        code, news = call(f'/api/documents/{did}/news')
        self.assertEqual((code, news['plan'], news['newer'], news['over']), (200, plan['id'], None, True))
        self.assertEqual(call('/api/plans')[1]['plans'][0]['document'], did)
        self.assertEqual(call(f"/api/plans/{plan['id']}/delete", {})[0], 200)
        self.assertEqual(call('/api/plans')[1]['plans'], [])


class Newer(unittest.TestCase):
    def document(self, shown=()):
        return {**bundle(), 'charts': list(shown), 'notam_at': None}

    def test_reports_that_replaced_those_of_the_document(self):
        data, document = datasets(), self.document()
        self.assertEqual(latest.reports(document, data.get), [])
        data['metar']['latest']['RJSK'].update(rawOb='METAR RJSK 220430Z 13006KT 9999')
        self.assertEqual([(c['name'], c['major']) for c in latest.reports(document, data.get)], [('METAR RJSK', False)])
        data['metar']['latest']['RJSK'].update(visib=1.86)
        data['taf'] = {'forecasts': {'RJSK': {**data['taf']['forecasts']['RJSK'], 'rawTAF': 'TAF AMD RJSK'}}}
        data['notam'] = {'fetched_at': iso(22, 4), 'notams': []}
        found = latest.reports(document, data.get)
        self.assertEqual({c['type']: c['major'] for c in found}, {'METAR': True, 'TAF': True, 'NOTAM': False})  # nothing is known of the old forecast; no NOTAM of this flight before or after

    def test_a_forecast_that_says_the_same_for_this_flight_is_no_reason_to_write_again(self):
        old = datasets()['taf']['forecasts']['RJSK']
        document = {**self.document(), 'tafs': {'RJSK': old}}
        self.assertEqual(latest.times_at(document, 'RJSK'), {at(22, 6)})

        def major(change):
            data, new = datasets(), {**copy.deepcopy(old), 'rawTAF': 'TAF AMD RJSK'}
            for f in new['fcsts']:
                change(f)
            data['taf'] = {'forecasts': {'RJSK': new}}
            found, = latest.reports(document, data.get)
            self.assertEqual('note' in found, not found['major'])
            return found['major']

        def wind(**values):
            return lambda f: f.update(values) if f.get('wspd') is not None else None
        self.assertFalse(major(lambda f: None))
        self.assertFalse(major(lambda f: f.update(wspd=f['wspd'] + 3) if f.get('wspd') is not None else None))
        self.assertFalse(major(lambda f: f.update(visib=0.5) if f['timeFrom'] >= at(22, 20) else None))  # long after the arrival
        self.assertTrue(major(wind(wspd=30)))
        self.assertTrue(major(lambda f: f.update(visib=0.5) if f.get('visib') is not None else None))
        self.assertFalse(latest.same_weather(old, old, set()))

    def test_a_sigmet_and_a_notam_count_when_they_touch_the_flight(self):
        document, data = {**self.document(), 'notam_at': 'x', 'notams': []}, datasets()

        def major(**change):
            box = [{'lat': 35, 'lon': 139}, {'lat': 35, 'lon': 142}, {'lat': 41, 'lon': 142}, {'lat': 41, 'lon': 139}]
            data['sigmet'] = {'sigmets': [{'rawSigmet': 'RJJJ SIGMET 1', 'coords': box, 'validFromIso': iso(22, 4), 'validToIso': iso(22, 8), 'firId': 'RJJJ', 'hazard': 'TURB', 'base': 20000, 'top': 30000, **change}]}
            found, = latest.reports(document, data.get)
            return found['major']
        self.assertTrue(major())
        self.assertFalse(major(base=32000, top=40000))
        self.assertFalse(major(validFromIso=iso(22, 10), validToIso=iso(22, 14)))
        listed = {'number': 'H1103/26', 'code': 'QMRLC', 'raw': 'RWY CLSD'}
        for before, now, wanted in (([], [listed], True), ([listed], [listed], False), ([listed], [{**listed, 'raw': 'RWY OPEN'}], True)):
            with mock.patch('cavok.notam.brief', return_value=(now, [], [])):
                self.assertEqual(latest.notams_differ({**document, 'notams': before}, {}), wanted)

    def test_a_chart_with_a_later_issue(self):
        now = at(22, 4)
        chart = next(c for c in charts.plan(bundle(), now, offline) if c['id'] == 'chart:sigwx')
        held = {'id': chart['id'], 'name': chart['name'], 'available': True, 'issued': at(21, 18)}
        ask = lambda changed: lambda url: changed
        found = lambda changed: [c['id'] for c in latest.newer_charts(self.document([held]), now, offline, ask(changed))]
        self.assertEqual(found(at(21, 18)), [])
        self.assertEqual(found(at(22, 0)), ['chart:sigwx'])
        self.assertEqual([c['id'] for c in latest.newer_charts(self.document([{k: v for k, v in held.items() if k != 'issued'}]), now, offline, ask(now))], [])  # an older document

    def test_only_old_data_is_asked_for_and_a_failure_is_waited_out(self):
        with tempfile.TemporaryDirectory() as folder:
            store = App(Path(folder)).store
            store.save('metar', {}, now=1000)
            store.save('taf', {}, now=1290)
            store.fail('sigmet', 'x', now=1290)
            self.assertEqual(set(store.older(120, now=1300)), {'metar', 'aireport', 'navwarn'})
            with mock.patch('cavok.collector.collect') as collect:
                collector.freshen(store, 120)
                self.assertEqual({c.args[1] for c in collect.call_args_list}, {'metar', 'taf', 'sigmet', 'aireport', 'navwarn'})
