"""The edition on the premises: the switch between the AIs, the organisation's own server, and people without mail."""
import contextlib
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cavok import documents, edition, forecaster, guides, inhouse, providers, schedule, spending, trial, voicevox
from cavok.flight import RequestError
from tests.fake_ai import FakeAI
from tests.samples import PLAN, at, iso
from tests.test_users import ANN, WORD, Site

SCHEMA = {'type': 'object', 'properties': {'ok': {'type': 'boolean'}, 'note': {'type': 'string'}}, 'required': ['ok', 'note'], 'additionalProperties': False}
PREMISES = {'CAVOK_EDITION': 'onprem', **{name: '' for name in inhouse.FIELDS.values()}, 'CAVOK_WRITER': '', 'CAVOK_CHECKER': '', 'CAVOK_VOICE': '', 'CAVOK_VOICEVOX_URL': ''}


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.fake = Path(folder.name), FakeAI()
        self.addCleanup(self.fake.close)
        self.env(CAVOK_DATA=folder.name, ANTHROPIC_API_KEY='k', OPENAI_API_KEY='k', GEMINI_API_KEY='k', ANTHROPIC_BASE_URL=self.fake.url, OPENAI_BASE_URL=self.fake.url + '/v1',
                 GOOGLE_GEMINI_BASE_URL=self.fake.url, NO_PROXY='127.0.0.1', no_proxy='127.0.0.1', **PREMISES)
        me = providers.paid_by(1)
        me.__enter__()
        self.addCleanup(me.__exit__, None, None, None)

    def env(self, **values):
        patch = mock.patch.dict(os.environ, values)
        patch.start()
        self.addCleanup(patch.stop)

    def turn(self, mode, **more):
        return inhouse.save({'mode': mode, 'url': self.fake.url + '/own/v1/', 'model': 'eyes', **more})


class Switch(Case):
    def test_the_cloud_edition_knows_only_the_companies(self):
        self.turn('both')
        with mock.patch.dict(os.environ, {'CAVOK_EDITION': ''}):
            self.assertEqual((edition.label(), inhouse.mode(), providers.available()), ('Cloud版', 'external', ['claude', 'openai', 'gemini']))
            with self.assertRaises(ValueError):
                inhouse.save({'mode': 'inhouse'})
            with self.assertRaises(providers.ProviderError):
                providers.need('inhouse')
        with mock.patch.dict(os.environ, {'CAVOK_EDITION': 'on-prem'}), self.assertRaises(ValueError):
            edition.name()

    def test_the_premises_begin_closed(self):
        self.assertEqual((edition.label(), inhouse.mode(), providers.available()), ('オンプレ版', 'inhouse', []))
        self.assertEqual(documents.options()['writer']['choices'], ['none'])

    def test_each_side_of_the_switch(self):
        everyone = ['claude', 'openai', 'gemini']
        for mode, there in (('inhouse', ['inhouse']), ('both', [*everyone, 'inhouse']), ('external', everyone)):
            self.turn(mode)
            self.assertEqual(providers.available(), there, mode)

    def test_with_the_own_ai_no_company_is_asked(self):
        self.turn('inhouse')
        self.fake.requests.clear()
        for name in providers.KEYS:
            for call in (lambda: providers.generate_json(name, '', ['x'], SCHEMA), lambda: list(providers.stream_text(name, '', ['x'])), lambda: providers.speak(name, 'x')):
                with self.assertRaisesRegex(providers.ProviderError, '部内の生成AIだけ'):
                    call()
        self.assertEqual((self.fake.requests, providers.speakers()), ([], []))

    def test_a_broken_file_opens_nothing(self):
        self.turn('external')
        inhouse.file().write_text('{')
        self.assertEqual((inhouse.mode(), providers.available()), ('inhouse', []))

    def test_what_is_saved(self):
        told = self.turn('inhouse', key='sk-inside-1234')
        self.assertEqual((told['url'], told['key']), (self.fake.url + '/own/v1', {'set': True, 'hint': '…1234'}))
        self.assertNotIn('inside', json.dumps(told))
        self.assertEqual(inhouse.file().stat().st_mode & 0o777, 0o600)
        inhouse.save({'check_model': 'judge'})
        self.assertEqual((inhouse.settings()['key'], providers.checking('inhouse')), ('sk-inside-1234', {'model': 'judge'}))
        for bad in ({'mode': 'x'}, {'url': 'ftp://x'}, {'url': 'http://a:b@x/v1'}, {'url': 'http://x/v1?a=1'}, {'url': 'http://x:99999/v1'}, {'url': ''}, {'model': ''}, {'effort': 'x'}, {'temperature': '3'}, {'check_temperature': 'x'}, {'limit': '10'}, {'limit': 'many'}, {'other': 'x'}, {'model': 5}, []):
            with self.assertRaises(ValueError, msg=bad):
                inhouse.save(bad)

    def test_the_environment_counts_until_something_is_saved(self):
        self.env(CAVOK_INHOUSE_URL='http://ai:8000/v1', CAVOK_INHOUSE_MODEL='first')
        self.assertEqual((providers.available(), providers.usual('inhouse')), (['inhouse'], 'first'))
        self.turn('inhouse')
        self.assertEqual(providers.usual('inhouse'), 'eyes')


class Asking(Case):
    def setUp(self):
        super().setUp()
        self.turn('inhouse')
        self.picture = self.folder / 'a.png'
        self.picture.write_bytes(inhouse.painted((1, 2, 3), 8, 8))

    def test_pictures_the_shape_and_the_tokens(self):
        calls = []
        with providers.metered(calls.append):
            self.assertEqual(providers.generate_json('inhouse', 'system', ['before', self.picture], SCHEMA), ({'ok': True, 'note': 'てすと'}, 'eyes'))
            self.assertEqual(list(providers.stream_text('inhouse', 'system', [self.picture, 'question'])), ['一つ目、', '二つ目。'])
        path, body = self.fake.requests[0]
        self.assertEqual((path, body['model'], body['response_format']['json_schema']['schema']), ('/own/v1/chat/completions', 'eyes', SCHEMA))
        self.assertIn('data:image/png;base64,iVBOR', str(body))
        for refused in ('provider', 'reasoning', 'reasoning_effort', 'cache_control'):
            self.assertNotIn(refused, body)
        self.assertFalse({'max_tokens', 'temperature'} & set(body))
        inhouse.save({'temperature': '1', 'check_temperature': '0.2'})
        for name in ('briefing', 'chart_reading', 'fact_check'):
            providers.generate_json('inhouse', '', ['x'], SCHEMA, name)
        self.assertEqual([r[1]['temperature'] for r in self.fake.requests[-3:]], [1, .2, .2])
        inhouse.save({'temperature': '', 'check_temperature': ''})
        inhouse.save({'effort': 'low', 'limit': '20000'})
        providers.generate_json('inhouse', '', ['x'], SCHEMA)
        self.assertEqual([self.fake.requests[-1][1][k] for k in ('reasoning_effort', 'max_tokens')], ['low', 20000])
        inhouse.save({'check_effort': 'high'})
        providers.generate_json('inhouse', '', ['x'], SCHEMA, 'fact_check')
        self.assertEqual(self.fake.requests[-1][1]['reasoning_effort'], 'high')
        self.assertEqual([(c['provider'], c['input'], c['output'], spending.dollars(c)) for c in calls], [('inhouse', 321, 2, 0)] * 2)

    def test_the_proxy_that_leads_outside_is_not_used(self):
        with mock.patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:9', 'http_proxy': 'http://127.0.0.1:9', 'NO_PROXY': '', 'no_proxy': ''}):
            self.assertTrue(providers.generate_json('inhouse', '', ['x'], SCHEMA)[0]['ok'])

    def test_reasons_for_the_screen(self):
        for code, word in ((400, '受け付け'), (401, 'キー'), (404, '見つかりません')):
            self.fake.failures.append((code, 'secret words of the server'))
            with self.assertRaises(inhouse.Failed) as caught:
                providers.generate_json('inhouse', '', ['x'], SCHEMA)
            self.assertIn(word, providers.explain(caught.exception))
            self.assertNotIn('secret', providers.explain(caught.exception))
        self.fake.ended = 'length'
        self.fake.requests.clear()
        with self.assertRaisesRegex(inhouse.Failed, '上限'):
            providers.generate_json('inhouse', '', ['x'], SCHEMA)
        self.assertEqual(len(self.fake.requests), 2)  # asked once more
        inhouse.save({'url': 'http://127.0.0.1:9/v1'})
        with self.assertRaisesRegex(inhouse.Failed, 'つながりません'):
            providers.generate_json('inhouse', '', ['x'], SCHEMA)

    def test_an_answer_that_goes_in_circles_is_stopped_early(self):
        self.assertTrue(all(inhouse.circles('{"text": "' + s * 900) for s in ('あ', ' ', '\n\t', '予想されています。風が強く、', 'x' * 150 + 'y')))
        long = json.dumps([{'id': f'chart:{n}', 'text': f'{n * 37 % 101}ktの風が吹きます。'} for n in range(200)], ensure_ascii=False)
        self.assertFalse(any(inhouse.circles(long[:n]) for n in range(0, len(long), 50)))
        good = json.dumps({'ok': True, 'note': 'てすと'}, ensure_ascii=False)
        for bad, tries, words in ((2, [None, .3, .6], None), (3, [None, .3, .6], '繰り返して')):
            answers = iter([['{"ok": true, "note": "', *['風が強く、'] * 2000]] * bad + [[good]])

            def chunks(**asked):
                pieces = next(answers)
                seen.append((asked.get('presence_penalty'), taken := []))
                for n, p in enumerate([*pieces, None]):
                    taken.append(n)
                    yield SimpleNamespace(usage=None, choices=[SimpleNamespace(finish_reason=None if p else 'stop', delta=SimpleNamespace(content=p))])
            seen, link = [], mock.MagicMock()
            link.__enter__.return_value.chat.completions.create.side_effect = lambda **asked: contextlib.nullcontext(chunks(**asked))
            with mock.patch.object(inhouse, 'client', return_value=link):
                if words:
                    with self.assertRaisesRegex(inhouse.Failed, words):
                        providers.generate_json('inhouse', '', ['x'], SCHEMA)
                else:
                    self.assertTrue(providers.generate_json('inhouse', '', ['x'], SCHEMA)[0]['ok'])
            self.assertEqual([p for p, _ in seen], tries)
            self.assertLess(len(seen[0][1]), 300)  # of 2,000 pieces

    def test_the_model_is_told_the_names_and_their_order(self):
        # A server may hold the model to a schema it never showed it; the model then writes spaces where it believes the object is complete.
        shape = {'type': 'object', 'properties': {'rows': {'type': 'array', 'items': SCHEMA}, 'kind': {'type': 'string', 'enum': ['a', 'b']}, 'n': {'type': 'integer'}}}
        self.assertEqual(inhouse.outline(shape), '{"rows": [{"ok": true/false, "note": "…"}, …], "kind": "…", "n": 0}')
        providers.generate_json('inhouse', 'rules', ['x'], SCHEMA)
        self.assertRegex(self.fake.requests[-1][1]['messages'][0]['content'], '(?s)^rules.*{"ok": true/false, "note": "…"}$')
        list(providers.stream_text('inhouse', 'rules', ['x']))
        self.assertEqual(self.fake.requests[-1][1]['messages'][0]['content'], 'rules')

    def test_an_answer_of_another_shape_is_refused(self):
        self.assertTrue(inhouse.fits({'ok': True, 'note': ''}, SCHEMA))
        for bad in ({'ok': 1, 'note': ''}, {'ok': True}, {'ok': True, 'note': '', 'more': 1}, [], None):
            self.assertFalse(inhouse.fits(bad, SCHEMA), bad)
        self.assertFalse(inhouse.fits(True, {'type': 'integer'}))
        self.assertFalse(inhouse.fits(['x'], {'type': 'array', 'items': {'type': 'string', 'enum': ['a']}}))

    def test_the_thinking_is_left_out(self):
        for pieces, left in ((['<th', 'ink>a', 'b</thi', 'nk>\n\n答', 'え'], '答え'), (['答え'], '答え'), (['<', 'b'], '<b'), (['<think>never ends'], ''), (['<'], '<')):
            self.assertEqual(''.join(inhouse.thoughtless(iter(pieces))), left, pieces)

    def test_trying_the_server(self):
        """The stand-in answers from what it was really sent."""
        def reply(schema):
            sent = str(self.fake.requests[-1][1])
            if 'first' in schema['properties']:
                import base64
                seen = [base64.b64decode(u) for u in re.findall(r"base64,([^']+)'", sent)]
                known = {inhouse.painted(rgb): name for name, rgb in inhouse.COLOURS.items()}
                return dict(zip(('first', 'second', 'third'), (known[p] for p in seen)))
            signs = re.findall(r'合言葉[ABC]は (\d{4})', sent)
            return dict(zip('abc', signs if whole else ['', *signs[1:]]))
        fake = FakeAI(reply)
        self.addCleanup(fake.close)
        self.fake, whole = fake, True
        self.turn('external', check_model='judge')  # it can be tried before the switch is turned
        told = list(inhouse.attempt(self.folder))
        self.assertEqual([t['ok'] for t in told], [True] * 5, told)
        whole = False
        self.assertIn('コンテキスト長', list(inhouse.attempt(self.folder))[-1]['told'])
        inhouse.save({'model': 'nobody'})
        self.assertIn('eyes', list(inhouse.attempt(self.folder))[-1]['told'])


class Choices(Case):
    def test_a_document_stays_on_one_side(self):
        self.turn('both')
        self.env(CAVOK_VOICEVOX_URL='http://voicevox')
        choose = lambda **ai: documents.choose(ai, documents.WANTED)
        self.assertEqual(choose(), {'writer': 'claude', 'checker': 'openai', 'quality': 'standard'})
        for quality in providers.QUALITY:
            self.assertEqual(choose(writer='inhouse', quality=quality)['checker'], 'inhouse')
        with self.assertRaisesRegex(RequestError, '外部の生成AIに確認'):
            choose(writer='inhouse', checker='claude')
        body = {**PLAN, 'ai': {'writer': 'inhouse'}, 'video': {'voice': 'gemini'}}
        self.assertEqual(documents.take_wishes(body)[2]['voice'], voicevox.NAME)
        self.assertEqual(documents.take_wishes({**PLAN, 'video': {}})[2]['voice'], 'gemini')
        self.env(CAVOK_WRITER='inhouse')
        self.assertEqual(choose()['checker'], 'inhouse')
        self.assertEqual(choose(writer='claude')['checker'], 'openai')

    def test_after_the_switch_was_turned(self):
        self.turn('inhouse')
        old = {**PLAN, 'ai': {'writer': 'claude', 'checker': 'openai', 'quality': 'high'}, 'video': {'voice': 'gemini', 'length': 'short'}}
        _, ai, film = documents.take_wishes(old)
        self.assertEqual((ai, film), ({'writer': 'inhouse', 'checker': 'inhouse', 'quality': 'high'}, {'voice': 'none', 'length': 'short'}))
        self.turn('external')
        with self.assertRaisesRegex(RequestError, '部内の生成AI'):  # never sent out unasked
            documents.take_wishes({**PLAN, 'ai': {'writer': 'inhouse'}})

    def test_it_costs_nothing(self):
        self.turn('both')
        own = {'writer': 'inhouse', 'checker': 'inhouse', 'quality': 'high'}
        self.assertEqual((spending.guess(own, {}, False), spending.guess_film(own, {'length': 'short', 'voice': 'voicevox'})), ((0, 0), (0, 0)))
        self.assertGreater(spending.guess({**own, 'writer': 'claude'}, {}, False)[0], 0)

    def test_what_was_made_inside_is_compared_inside(self):
        self.turn('both', check_model='judge')
        self.assertEqual([m for _, m in trial.contenders({'result': {'by': {'provider': 'inhouse'}}})], ['eyes', 'judge'])
        self.assertEqual(len(trial.contenders({'result': {'by': {'provider': 'claude'}}})), 5)


class Premises(Site):
    """The whole server, as people on the premises use it."""

    def setUp(self):
        self.fake = FakeAI()
        self.addCleanup(self.fake.close)
        patch = mock.patch.dict(os.environ, {**PREMISES, 'CAVOK_SMTP_URL': ''})
        super().setUp()
        patch.start()
        self.addCleanup(patch.stop)

    def turn(self, cookie, mode, **more):
        return self.call('/api/ai', {'mode': mode, 'url': self.fake.url + '/own/v1', 'model': 'eyes', **more}, cookie)

    def test_people_come_in_by_a_link_from_the_administrator(self):
        admin = self.session('/setup', {'email': 'Chief-01', 'password': WORD})
        self.assertEqual(self.call('/api/me')[1]['edition'], {'name': 'onprem', 'label': 'オンプレ版'})
        self.assertEqual(self.call('/api/users/invite', {'email': 'ab'}, admin)[0], 400)
        first = self.call('/api/users/invite', {'email': '12345'}, admin)[1]
        code, made, _ = self.call('/api/users/invite', {'email': '12345'}, admin)
        self.assertEqual((code, [i['email'] for i in made['invited']]), (201, ['12345']))
        token = lambda link: re.fullmatch(r'/login#(?:invite|renew)=([\w-]+)', link)[1]
        self.assertEqual(self.call('/api/finish', {'token': token(first['link']), 'password': WORD})[0], 400)  # only the newest works
        code, told, headers = self.call('/api/finish', {'token': token(made['link']), 'password': WORD})
        self.assertEqual((code, told['state'], told['user']['role']), (200, 'ok', 'user'))  # no approval on top of it
        person = headers['Set-Cookie'].split(';')[0]
        self.assertEqual(self.call('/api/finish', {'token': token(made['link']), 'password': WORD})[0], 400)
        self.assertEqual(self.call('/api/users/invite', {'email': '12345'}, admin)[0], 400)
        for path in ('/api/users/invite', '/api/users/2/link', '/api/ai', '/api/ai/try'):
            self.assertEqual(self.call(path, {}, person)[0], 403, path)
        again = self.call('/api/users/2/link', {}, admin)[1]
        self.assertEqual(self.call('/api/finish', {'token': token(again['link']), 'password': 'another password'})[0], 200)
        self.assertEqual(self.call('/api/me', cookie=person)[1]['state'], 'login')
        self.session('/api/login', {'email': '12345', 'password': 'another password'})
        self.call('/api/users/2', {'state': 'stopped'}, admin)
        self.assertEqual(self.call('/api/users/2/link', {}, admin)[0], 400)

    def test_a_link_lasts_three_days(self):
        admin = self.start()
        token = self.call('/api/users/invite', {'email': ANN}, admin)[1]['link'].split('=')[1]
        with mock.patch('time.time', return_value=time.time() + 3 * 86400 + 60):
            self.assertEqual(self.call('/api/finish', {'token': token, 'password': WORD})[0], 400)

    def test_the_cloud_edition_hands_over_nothing(self):
        admin = self.start()
        with mock.patch.dict(os.environ, {'CAVOK_EDITION': 'cloud'}):
            self.assertEqual([self.call(path, {'email': ANN}, admin)[0] for path in ('/api/users/invite', '/api/users/1/link', '/api/ai', '/api/ai/try')], [400] * 4)
            self.assertFalse(self.call('/api/users', cookie=admin)[1]['by_hand'])

    def test_the_switch_on_the_screen(self):
        admin = self.start()
        self.assertEqual(self.call('/', cookie=admin)[0], 200)  # nobody is led to the keys of the companies
        self.assertEqual(self.turn(admin, 'inhouse', key='sk-inside-1234')[0], 200)
        self.assertNotIn(b'inside', json.dumps(self.call('/api/ai', cookie=admin)[1]).encode())
        for path in ('/api/keys/try', '/api/router/begin', '/api/router/finish'):
            self.assertEqual(self.call(path, {}, admin)[0], 400, path)
        lines = self.call('/api/ai/try', {}, admin)[1].decode().splitlines()
        self.assertEqual([json.loads(line)['ok'] for line in lines], [True, False])  # the stand-in sees no colours
        made = self.call('/api/documents', PLAN, admin)[1]
        self.assertEqual(made['ai'], {'writer': 'inhouse', 'checker': 'inhouse', 'quality': 'standard'})
        found = self.call('/api/preview', PLAN, admin)[1]
        self.assertEqual((found['inhouse'], found['normal']), (True, [0, 0]))

    def test_a_question_stays_inside(self):
        admin = self.start()
        self.turn(admin, 'both')
        self.call('/api/keys', {'claude': 'sk-company-1111'}, admin)
        did = self.call('/api/documents', {**PLAN, 'ai': {'writer': 'inhouse'}}, admin)[1]['id']
        document = {'request': PLAN, 'facts': [], 'attention': [], 'airports': {}, 'corners': [[35.5, 139.8], [39.6, 140.2]], 'charts': [], 'result': {'headline': '', 'summary': [], 'points': []}}
        asked = []
        def generate(provider, *_):
            asked.append(provider)
            return {'charts': [], 'queries': [], 'rules': [], 'airports': []}, 'm'
        def stream(provider, *_):
            asked.append(provider)
            yield '答え'
        with mock.patch.object(forecaster, 'picture_catalogue', return_value=[]), mock.patch.object(forecaster.flight, 'gather', side_effect=RequestError('x')), \
                mock.patch.object(forecaster.analysis, 'data_part', return_value=''), providers.paid_by(1):
            forecaster.busy.acquire()
            events = list(forecaster._answer(self.app.documents, self.app.documents.folder(did), document, [], '質問', 'hiyori', generate, stream, None))
        entry = events[-1]['entry']
        self.assertEqual((asked, entry['by']['label'], entry['who']), (['inhouse', 'inhouse'], '部内AI', 'harune'))

    def test_the_trainee_briefs_what_the_own_ai_writes_and_nothing_else(self):
        admin = self.start()
        self.turn(admin, 'both')
        self.call('/api/keys', {'claude': 'sk-company-1111'}, admin)
        own = {'ai': {'writer': 'inhouse'}}
        who = lambda **more: self.call('/api/documents', {**PLAN, **more}, admin)[1]['guide']
        self.assertEqual([who(**own), who(**own, guide='akane'), who(guide='akane')], ['harune', 'harune', 'akane'])
        self.assertIn(guides.assign(False, 'harune'), guides.SIX)
        self.assertEqual(self.call('/api/documents', {**PLAN, **own, 'guide': 'nobody'}, admin)[0], 400)
        plan = self.app.schedule
        with mock.patch('cavok.schedule.time.time', return_value=at(20, 0)):
            ids = [plan.add({**PLAN, 'brief_at': iso(22, 4), **more}, 1, now=at(20, 0))['id'] for more in ({'guide': 'aoto'}, own)]
            seen = lambda: [{p['id']: p['guide'] for p in plan.list()}[i] for i in ids]
            self.assertEqual(seen(), ['aoto', 'harune'])
            self.turn(admin, 'inhouse')
            self.assertEqual(seen(), ['harune'] * 2)
            self.turn(admin, 'external')
            self.assertEqual(seen(), ['aoto', None])

    def test_a_plan_after_the_switch_was_turned(self):
        admin = self.start()
        self.turn(admin, 'both')
        self.call('/api/keys', {'claude': 'sk-company-1111'}, admin)
        plan = self.app.schedule
        clock = mock.patch('cavok.schedule.time.time', return_value=at(20, 0))
        clock.start()
        self.addCleanup(clock.stop)
        add = lambda **more: plan.add({**PLAN, 'brief_at': iso(22, 4), **more}, 1, now=at(20, 0))['id']
        outside, inside = add(cheap=True), add(ai={'writer': 'inhouse'}, video={})
        self.turn(admin, 'inhouse')
        self.assertGreater(plan.starts()[outside], at(22, 4) - schedule.CHEAP_WAIT)  # nothing to wait three hours for
        self.assertEqual([plan.side(plan.plans[i]) for i in (outside, inside)], ['inhouse'] * 2)
        with plan.lock:
            plan.make(plan.plans[outside], until=at(22, 4))
        made = self.app.documents.status(plan.plans[outside]['building'])
        self.assertEqual((made['ai']['writer'], 'cheap' in made), ('inhouse', False))
        self.turn(admin, 'external')
        with plan.lock:
            plan.make(plan.plans[inside])
        self.assertEqual(self.app.documents.status(plan.plans[inside]['building'])['ai']['writer'], 'none')


del Site  # its own tests run in test_users.py
if __name__ == '__main__':
    unittest.main()
