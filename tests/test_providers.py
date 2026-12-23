import contextvars
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cavok import providers, speech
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
                    self.assertEqual((c['input'], c['cached'], c['written'], c['output']), (321, 20, 300 if name == 'claude' else 0, 2))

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
        data.since -= providers.CACHE_SECONDS  # too late to be read again
        providers.generate_json('claude', 'system', [data], SCHEMA)
        self.assertNotIn('cache_control', str(self.fake.requests[-1][1]))

    def test_gemini_speech(self):
        self.assertEqual(providers.speak('gemini', '羽田は晴れです。'), WAV)
        path, body = self.fake.requests[-1]
        part = body['contents'][0]['parts'][0]
        self.assertIn('/v1beta/', path)
        self.assertEqual(part['text'], '羽田は晴れです。')  # the text is read aloud as it is
        self.assertEqual(part['speechMetadata']['style'], providers.TTS_INSTRUCTIONS)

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
