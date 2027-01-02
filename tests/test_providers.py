import contextvars
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cavok import batches, guides, providers, router, speech
from tests.fake_ai import WAV, FakeAI

SCHEMA = {'type': 'object', 'properties': {'ok': {'type': 'boolean'}, 'note': {'type': 'string'}}, 'required': ['ok', 'note'], 'additionalProperties': False}
SDKS = all(importlib.util.find_spec(m) for m in ('anthropic', 'openai', 'google'))


class Keys(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, {'CAVOK_DATA': folder.name, 'ANTHROPIC_API_KEY': '', 'ANTHROPIC_AUTH_TOKEN': '', 'OPENAI_API_KEY': 'environment-key', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''})
        patch.start()
        self.addCleanup(patch.stop)
        self.folder = Path(folder.name)
        me = providers.paid_by(1)
        me.__enter__()
        self.addCleanup(me.__exit__, None, None, None)

    def test_everybody_has_their_own_keys(self):
        providers.save_keys({'claude': 'sk-first-1111'})
        with providers.paid_by(2):
            self.assertEqual(providers.available(), [])  # neither the first administrator's nor the environment's
            providers.save_keys({'claude': 'sk-second-2222'})
            self.assertEqual(providers.api_key('claude'), 'sk-second-2222')
        with providers.paid_by(3):
            self.assertEqual(providers.available(), [])
        with providers.paid_by(None):  # work from before there were users
            self.assertEqual(providers.api_key('claude'), 'sk-first-1111')
        self.assertEqual(providers.api_key('claude'), 'sk-first-1111')
        self.assertEqual((self.folder / 'settings/keys-2.json').stat().st_mode & 0o777, 0o600)

    def test_work_for_nobody_gets_no_key(self):
        with mock.patch.object(providers, '_person', contextvars.ContextVar('nobody', default=None)):
            self.assertEqual(providers.available(), [])
            with self.assertRaises(ValueError):
                providers.save_keys({'claude': 'sk-secret-1234'})

    def test_saved_key_is_private_and_never_returned(self):
        status = providers.save_keys({'claude': 'sk-secret-1234'})
        self.assertEqual(status['claude']['hint'], '…1234')
        self.assertNotIn('sk-secret', str(status))
        self.assertEqual((self.folder / 'settings/keys.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(providers.available(), ['claude', 'openai'])
        providers.save_keys({'claude': ''})
        self.assertEqual(providers.available(), ['openai'])

    def test_bad_keys_are_refused(self):
        for bad in ({}, {'other': 'x' * 20}, {'claude': 'short'}, {'claude': 'has space in it'}, []):
            with self.assertRaises(ValueError):
                providers.save_keys(bad)

    def test_missing_key(self):
        with self.assertRaises(providers.ProviderError):
            providers.generate_json('claude', '', ['x'], SCHEMA)
        with self.assertRaises(providers.ProviderError):
            list(providers.stream_text('unknown', '', ['x']))


@unittest.skipUnless(SDKS, 'AI SDKs are not installed')
class Requests(unittest.TestCase):
    """The real SDKs against a local stand-in: request shape, structured output and streaming."""

    def setUp(self):
        self.fake = FakeAI()
        me = providers.paid_by(1)
        me.__enter__()
        self.addCleanup(me.__exit__, None, None, None)
        self.addCleanup(self.fake.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.picture = Path(folder.name) / 'a.png'
        self.picture.write_bytes(b'\x89PNG picture')
        patch = mock.patch.dict(os.environ, {'CAVOK_DATA': folder.name, 'ANTHROPIC_API_KEY': 'k', 'OPENAI_API_KEY': 'k', 'GEMINI_API_KEY': 'k', 'ANTHROPIC_BASE_URL': self.fake.url,
                                             'OPENAI_BASE_URL': self.fake.url + '/v1', 'GOOGLE_GEMINI_BASE_URL': self.fake.url, 'NO_PROXY': '127.0.0.1', 'no_proxy': '127.0.0.1'})
        patch.start()
        self.addCleanup(patch.stop)

    def test_every_provider_reads_pictures_and_returns_json(self):
        for name in providers.KEYS:
            with self.subTest(name):
                answer, model = providers.generate_json(name, 'system', ['before', self.picture, 'after'], SCHEMA)
                self.assertEqual(answer, {'ok': True, 'note': 'てすと'})
                self.assertEqual(model, providers.MODELS[name])
                self.assertIn('iVBOR', str(self.fake.requests[-1][1]))

    def test_every_provider_streams(self):
        for name in providers.KEYS:
            with self.subTest(name):
                self.assertEqual(list(providers.stream_text(name, 'system', [self.picture, 'question'])), ['一つ目、', '二つ目。'])

    def test_the_tokens_used_are_told(self):
        for name in providers.KEYS:
            with self.subTest(name):
                calls = []
                with providers.metered(calls.append):
                    providers.generate_json(name, 'system', ['x'], SCHEMA, 'fact_check')
                    list(providers.stream_text(name, 'system', ['x']))
                self.assertEqual([c['step'] for c in calls], ['fact_check', 'answer'])
                for c in calls:
                    self.assertEqual((c['input'], c['cached'], c['written'], c['output']), (321, 20, {'claude': 300, 'openai': 40}.get(name, 0), 2))

    def test_a_beginning_that_is_sent_again_is_marked(self):
        data = providers.Repeated('data')
        providers.generate_json('claude', 'system', [self.picture, data, 'task'], SCHEMA, model='another')
        body = self.fake.requests[-1][1]
        self.assertEqual([p.get('cache_control') for p in body['messages'][0]['content']], [None, {'type': 'ephemeral'}, None])
        self.assertEqual(body['model'], 'another')
        keys = []
        for task in ('one', 'two'):
            providers.generate_json('openai', 'system', [self.picture, data, task], SCHEMA)
            keys.append(self.fake.requests[-1][1]['prompt_cache_key'])
        self.assertEqual(*keys)
        body = self.fake.requests[-1][1]
        self.assertEqual([p.get('prompt_cache_breakpoint') for p in body['input'][0]['content']], [None, {'mode': 'explicit'}, None])
        self.assertEqual(body['prompt_cache_options'], {'mode': 'explicit'})
        providers.generate_json('openai', 'system', ['task'], SCHEMA)  # nothing marked, nothing stored
        self.assertEqual((self.fake.requests[-1][1]['prompt_cache_options'], 'breakpoint' in str(self.fake.requests[-1][1]['input'])), ({'mode': 'explicit'}, False))
        providers.generate_json('openai', 'system', [data, 'task'], SCHEMA, model='gpt-5.5')  # it knows neither
        self.assertNotIn('prompt_cache_options', self.fake.requests[-1][1])
        self.assertNotIn('breakpoint', str(self.fake.requests[-1][1]['input']))
        data.since -= providers.CACHE_SECONDS  # too late to be read again
        providers.generate_json('claude', 'system', [data], SCHEMA)
        self.assertNotIn('cache_control', str(self.fake.requests[-1][1]))

    def test_the_batch_services_give_the_same_answer(self):
        for name in providers.KEYS:
            with self.subTest(name), mock.patch.object(batches, 'LOOK', 0.01):
                calls, patience = [], batches.Patience(time.time() + 20)
                with providers.metered(calls.append), providers.patient(patience):
                    answer, model = providers.generate_json(name, 'the system text', [self.picture, providers.Repeated('data'), 'task'], SCHEMA, effort='low')
                self.assertEqual((answer, model), ({'ok': True, 'note': 'てすと'}, providers.MODELS[name]))
                self.assertEqual([(c['batch'], c['input'], c['output']) for c in calls], [(True, 321, 2)])
                self.assertTrue(patience.answered)
                sent = str(self.fake.batched[name])
                for wanted in ('the system text', 'iVBOR', 'data', 'low'):
                    self.assertIn(wanted, sent.lower() if wanted == 'low' else sent)
                for refused in ('fallbacks', 'betas', 'cache_control', 'stream'):
                    self.assertNotIn(refused, sent)
        self.assertEqual(sorted(self.fake.deleted), ['file-in', 'file-out'])

    def test_a_batch_that_is_late_is_cancelled(self):
        self.fake.stuck = True
        for name in providers.KEYS:
            with self.subTest(name), mock.patch.object(batches, 'LOOK', 0.01):
                patience = batches.Patience(time.time() + 0.3)
                with providers.patient(patience), self.assertRaises(batches.Late):
                    providers.generate_json(name, 'system', ['x'], SCHEMA)
                self.assertIn('ancel', self.fake.requests[-1][0])
                patience = batches.Patience(time.time() + 0.3)
                patience.answered = True  # an earlier step was answered: go on in the ordinary way
                with providers.patient(patience):
                    self.assertEqual(providers.generate_json(name, 'system', ['x'], SCHEMA)[0]['ok'], True)
                    before = len(self.fake.requests)
                    providers.generate_json(name, 'system', ['x'], SCHEMA)
                    self.assertEqual(len(self.fake.requests), before + 1)  # no second wait

    def test_only_a_passing_fault_is_looked_at_again(self):
        import anthropic
        import httpx2 as httpx
        for exc, wanted in ((ConnectionError(), True), (httpx.ReadTimeout('x'), True), (AttributeError(), False), (RuntimeError('batch failed'), False)):
            self.assertEqual(batches.passing(exc), wanted, exc)
        for code, wanted in ((500, True), (429, True), (401, False), (404, False)):
            answer = httpx.Response(code, request=httpx.Request('GET', 'http://x'))
            self.assertEqual(batches.passing(anthropic.APIStatusError('x', response=answer, body=None)), wanted)

    def test_a_batch_that_fails_is_asked_in_the_ordinary_way(self):
        for name in providers.KEYS:
            with mock.patch.object(batches, name, side_effect=ValueError('x')), providers.patient(batches.Patience(time.time() + 20)), self.assertLogs(level='WARNING'):
                self.assertTrue(providers.generate_json(name, 'system', ['x'], SCHEMA)[0]['ok'])

    def test_gemini_speech(self):
        self.assertEqual(providers.speak('gemini', '羽田は晴れです。', 'nagisa'), WAV)
        path, body = self.fake.requests[-1]
        part = body['contents'][0]['parts'][0]
        self.assertIn('/v1beta/', path)
        self.assertEqual(part['text'], '羽田は晴れです。')  # the text is read aloud as it is
        self.assertEqual(part['speechMetadata']['style'], providers.TTS_INSTRUCTIONS.format(manner=guides.MANNERS['nagisa']))
        self.assertEqual(body['generationConfig']['seed'], providers.TTS_SEED)  # the voice must not change from one request to the next
        self.assertEqual(len({guides.VOICES[who]['gemini'] for who in guides.SIX}), len(guides.SIX))

    def test_the_voice_is_told_every_time_digit_by_digit(self):
        text = 'フタヒトマルマルからフタヒトゴマル、フタヒトマルマル'
        providers.speak('gemini', text)
        part = self.fake.requests[-1][1]['contents'][0]['parts'][0]
        self.assertEqual(part['text'], text)
        self.assertIn('「フタヒトマルマル」は21:00で、「フタ・ヒト・マル・マル」', part['speechMetadata']['style'])
        self.assertEqual(providers.clocks(text).count('21:00'), 1)
        self.assertIn('は21:50で、「フタ・ヒト・ゴ・マル」', providers.clocks(text))
        self.assertEqual(providers.clocks('ブロークンゼロゼロハチ、フタジュウノット、キュウハチナナロク'), '')

    def test_the_chosen_voice_speaks(self):
        for name, voice in (('gemini', 'Laomedeia'), ('openai', 'nova')):
            providers.speak(name, 'あ', 'akane')
            sent = str(self.fake.requests[-1][1])
            self.assertIn(f"'{voice}'", sent)
            self.assertIn(guides.MANNERS['akane'], sent)
        with mock.patch.object(speech, 'synthesize', side_effect=lambda engine, text, guide: guide.encode()):
            folder = self.picture.parent / 'voices'
            self.assertEqual([speech.keeping(folder, guide=g)('gemini', '一') for g in ('akane', 'aoto', 'akane')], [b'akane', b'aoto', b'akane'])

    def test_a_voice_that_is_no_longer_served_is_not_offered(self):
        with mock.patch.object(providers, 'api_key', return_value='k'), mock.patch.dict(providers.TTS_MODELS, openai='gpt-4o-mini-tts'):
            self.assertEqual([providers.speakers(day) for day in ('2027-01-05', '2027-01-06')], [['gemini', 'openai'], ['gemini']])

    def test_slower_answers_for_half_the_price(self):
        said, calls = [], []

        def slow(provider, request, flex=None):
            said.append(flex)
            if flex and len(said) == 1:
                raise RuntimeError('busy')
            return usual(provider, request, flex)
        usual, spare = providers.call_now, providers.Spare(time.time() + 300)
        with mock.patch.object(providers, 'call_now', slow), providers.unhurried(spare), providers.metered(calls.append):
            with self.assertLogs(level='WARNING'):
                providers.generate_json('openai', 'system', ['x'], SCHEMA)  # refused, then in the ordinary way
            providers.generate_json('openai', 'system', ['x'], SCHEMA)
            self.assertEqual(self.fake.requests[-1][1]['service_tier'], 'flex')
            providers.generate_json('gemini', 'system', ['x'], SCHEMA)
            self.assertEqual(self.fake.requests[-1][1]['serviceTier'], 'flex')
            providers.generate_json('claude', 'system', ['x'], SCHEMA)
            spare.until = time.time() + 5
            providers.generate_json('openai', 'system', ['x'], SCHEMA)
        self.assertEqual([bool(f) for f in said], [True, False, True, True, False, False])
        self.assertEqual([c['batch'] for c in calls], [False, True, True, False, False])
        self.assertEqual(spare.waited, 0)

    def test_speech_waits_for_the_limit_per_minute(self):
        self.fake.failures = [(429, 'GenerateRequestsPerMinutePerProjectPerModel')] * 2
        with mock.patch.object(providers, 'RETRY_SECONDS', 0.01):
            self.assertEqual(providers.speak('gemini', 'あ'), WAV)

    def test_reasons_are_told_without_the_services_words(self):
        for code, message, expected in ((400, 'API_KEY_INVALID secret', 'APIキーが正しくありません'), (404, 'secret', 'モデルが見つかりません'), (403, 'secret', '使えません'), (400, 'secret', '修正が必要')):
            self.fake.failures = [(code, message)]
            with self.assertRaises(Exception) as caught:
                providers.speak('gemini', 'あ')
            told = providers.explain(caught.exception)
            self.assertIn(expected, told)
            self.assertNotIn('secret', told)
        self.assertIsNone(providers.explain(KeyError('x')))

    def test_openrouter_reaches_all_three(self):
        calls = []
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': '', 'OPENAI_API_KEY': '', 'GEMINI_API_KEY': '', 'OPENROUTER_URL': self.fake.url}):
            self.assertEqual(providers.available(), [])
            providers.save_keys({'openrouter': 'sk-or-v1-secret-1'})
            self.assertEqual((providers.available(), providers.speakers('2026-12-01')), (['claude', 'openai', 'gemini'], ['gemini']))
            for name, model in (('claude', 'anthropic/claude-opus-5.6'), ('openai', 'openai/gpt-6.1-sol'), ('gemini', 'google/gemini-3.8-flash')):
                self.fake.requests.clear()
                with providers.metered(calls.append), providers.patient(batches.Patience(time.time() + 99)):  # no batch on this way
                    found, used = providers.generate_json(name, 'system', [self.picture, providers.Repeated('data'), 'x'], SCHEMA)
                    self.assertEqual((found, used), ({'ok': True, 'note': 'てすと'}, providers.MODELS[name]))
                    self.assertEqual(''.join(providers.stream_text(name, 'system', ['x'])), '一つ目、二つ目。')
                (path, body), (_, talk) = self.fake.requests
                self.assertEqual((path, body['model'], body['provider']), ('/api/v1/chat/completions', model, {'data_collection': 'deny', 'require_parameters': True}))
                self.assertEqual(body['response_format']['json_schema']['schema'], SCHEMA)
                picture, data, last = body['messages'][1]['content']
                self.assertTrue(picture['image_url']['url'].startswith('data:image/png;base64,'))
                self.assertEqual(('cache_control' in data, 'cache_control' in last), (True, False))
                self.assertEqual(talk['provider']['data_collection'], 'deny')
            self.assertEqual({k: calls[0][k] for k in ('model', 'input', 'cached', 'written', 'output', 'usd', 'batch')},
                             {'model': 'claude-opus-5-6', 'input': 321, 'cached': 20, 'written': 40, 'output': 2, 'usd': 0.0123, 'batch': False})
            with providers.metered(calls.append):
                self.assertEqual(providers.speak('gemini', 'あ'), WAV)
            self.assertEqual((self.fake.requests[-1][1]['model'], self.fake.requests[-1][1]['voice'], calls[-1]['output']), ('google/gemini-3.8-flash-tts', 'Zephyr', 25))
            calls.clear()
            for name, tiers in (('claude', [None]), ('openai', ['flex']), ('gemini', ['flex'])):  # half the price where there is time
                self.fake.requests.clear()
                with providers.metered(calls.append), providers.unhurried(providers.Spare(time.time() + 999)):
                    providers.generate_json(name, 'system', ['x'], SCHEMA)
                self.assertEqual([b.get('service_tier') for _, b in self.fake.requests], tiers)
            self.assertEqual([c['batch'] for c in calls], [False, True, True])
            self.fake.requests.clear()
            self.fake.failures = [(429, 'busy')]  # then the ordinary service, without asking the slow one again
            with providers.unhurried(providers.Spare(time.time() + 999)):
                providers.generate_json('openai', 'system', ['x'], SCHEMA)
            self.assertEqual([b.get('service_tier') for _, b in self.fake.requests], ['flex', None])
            providers.save_keys({'openai': 'sk-own-key-1'})  # the own key goes first
            self.assertEqual((providers.routed('openai'), providers.routed('claude')), (False, True))

    def test_openrouter_tells_why(self):
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': '', 'OPENROUTER_URL': self.fake.url}):
            providers.save_keys({'openrouter': 'sk-or-v1-secret-1'})
            for code, expected in ((401, 'つなぎ直して'), (402, '残高'), (404, '条件に合うAI'), (400, '修正が必要')):
                self.fake.failures = [(code, 'secret')]
                with self.assertRaises(router.Failed) as caught:
                    providers.generate_json('claude', '', ['x'], SCHEMA)
                self.assertIn(expected, providers.explain(caught.exception))
                self.assertNotIn('secret', providers.explain(caught.exception))
            for ended, expected in (('length', '上限'), ('content_filter', '辞退'), (None, '完了')):
                self.fake.ended = ended
                with self.assertRaisesRegex(providers.ProviderError, expected):
                    providers.generate_json('claude', '', ['x'], SCHEMA)
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': '', 'OPENROUTER_URL': 'http://127.0.0.1:9'}), mock.patch.object(router, 'client', lambda key, flex: __import__('openai').OpenAI(api_key=key, base_url='http://127.0.0.1:9', max_retries=0)):
            with self.assertRaises(router.Failed) as caught:
                providers.generate_json('claude', '', ['x'], SCHEMA)
            self.assertIn('つながりませんでした', providers.explain(caught.exception))

    def test_a_key_is_tried_before_it_is_kept(self):
        good = {'claude': 'sk-ant-secret-1', 'openai': 'sk-proj-secret-1', 'gemini': 'AQ.secret-12345'}
        for name, key in good.items():
            self.fake.requests.clear()
            self.assertIsNone(providers.try_key(name, f' {key} '))
            self.assertIn(providers.MODELS[name], self.fake.requests[0][0])
            for code, message in ((401, 'secret'), (400, 'API_KEY_INVALID secret')):
                self.fake.failures = [(code, message)]
                with self.assertRaises(ValueError) as caught:
                    providers.try_key(name, key)
                self.assertNotIn('secret', str(caught.exception))
            for code in (403, 404, 429, 500):  # not the key's fault for certain
                self.fake.failures = [(code, 'secret')]
                told = providers.try_key(name, key)
                self.assertIn(providers.LABELS[name], told)
                self.assertNotIn('secret', told)

    def test_a_key_of_another_company_is_not_sent(self):
        for name, key, whose in (('openai', 'sk-or-v1-secret-1', 'OpenRouter'), ('openai', 'sk-ant-secret-1', 'Claude'), ('claude', 'sk-proj-secret-1', 'ChatGPT'), ('claude', 'AIzaSecret123', 'Gemini')):
            with self.assertRaisesRegex(ValueError, whose):
                providers.try_key(name, key)
        for name, key in (('claude', 'has space in it'), ('claude', None), ('other', 'x' * 20)):
            with self.assertRaises(ValueError):
                providers.try_key(name, key)
        self.assertEqual(self.fake.requests, [])

    def test_finished_speech_is_kept_for_another_try(self):
        asked = []

        def synth(engine, text):
            asked.append(text)
            if len(asked) == 2:
                raise providers.ProviderError('limit')
            return b'\0\0' * 100
        folder = self.picture.parent / 'speech'
        speak = speech.keeping(folder, synth)
        speak('gemini', '一')
        with self.assertRaises(providers.ProviderError):
            speak('gemini', '二')
        self.assertEqual([len(speak('gemini', t)) for t in '一二'], [200, 200])
        self.assertEqual(asked, ['一', '二', '二'])


if __name__ == '__main__':
    unittest.main()
