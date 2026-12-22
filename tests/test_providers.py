import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cavok import providers
from tests.fake_ai import FakeAI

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


if __name__ == '__main__':
    unittest.main()
