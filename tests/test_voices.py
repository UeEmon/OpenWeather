"""Hearing the six before one is chosen."""
import json
import os
from unittest import mock

from cavok import guides, providers, speech, voices
from tests.test_documents import Running


class Voices(Running):
    def setUp(self):
        super().setUp()
        self.asked = []

        def speak(provider, text, guide):
            self.asked.append((provider, guide, text))
            providers.meter()({'step': 'speech', 'provider': provider, 'model': providers.TTS_MODELS[provider], 'input': 100, 'cached': 0, 'written': 0, 'output': 400})
            return b'\0\x20' * speech.RATE
        for patch in (mock.patch.object(providers, 'speak', side_effect=speak), mock.patch.object(speech, 'to_pcm', side_effect=lambda raw: raw), mock.patch.object(providers, 'voiced', return_value=['gemini', 'openai'])):
            patch.start()
            self.addCleanup(patch.stop)

    def told(self, path='/api/voices', body=None):
        code, raw, _ = self.call(path, body)
        return code, json.loads(raw)

    def test_made_once_and_then_heard_by_everybody(self):
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'x' * 12}):
            before = self.told()[1]
            self.assertEqual((before['can'], set(before['voices']), {v['url'] for v in before['voices'].values()}), (True, set(guides.SIX), {None}))
            code, made = self.told('/api/voices/nagisa', {})
            self.assertEqual((code, made['by'], made['text']), (200, 'Gemini', voices.words('nagisa')), made)
            self.assertEqual(self.told('/api/voices/nagisa', {})[1], made)
        self.assertEqual([a[:2] for a in self.asked], [('gemini', 'nagisa')])
        after = self.told()[1]  # and now without a key
        self.assertFalse(after['can'])
        self.assertEqual([k for k, v in after['voices'].items() if v['url']], ['nagisa'])
        code, sound, headers = self.call(made['url'], Range='bytes=0-1')
        self.assertEqual((code, len(sound), headers['Content-Type']), (206, 2, 'audio/mpeg'))
        book = self.told('/api/usage')[1]
        self.assertEqual([(d['id'], d['flight'], d['calls']) for d in book['documents']], [('voice', '担当の自己紹介の声', 1)])
        self.assertGreater(book['total']['usd'], 0)

    def test_without_a_key_or_with_a_failing_service(self):
        code, told = self.told('/api/voices/aoto', {})
        self.assertEqual((code, self.asked), (400, []))
        self.assertIn('キー', told['error'])
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'x' * 12}), mock.patch.object(providers, 'speak', side_effect=providers.ProviderError('混み合っています。')), self.assertLogs(level='ERROR'):
            self.assertEqual(self.told('/api/voices/aoto', {}), (502, {'error': '混み合っています。'}))
            self.assertIsNone(self.told()[1]['voices']['aoto']['url'])

    def test_no_other_ai_stands_in_for_gemini(self):
        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'x' * 12, 'CAVOK_VOICE': 'openai'}):
            self.assertFalse(self.told()[1]['can'])
            self.assertEqual((self.told('/api/voices/aoto', {})[0], self.asked), (400, []))
            with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'x' * 12}):
                self.assertEqual(self.told('/api/voices/aoto', {})[1]['by'], 'Gemini')
        self.assertEqual([a[0] for a in self.asked], ['gemini'])

    def test_an_allowance_pays_when_it_may(self):
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'x' * 12}), mock.patch.object(self.app.documents, 'usual_fund', return_value='donor'):
            self.assertEqual(self.told('/api/voices/asahi', {})[0], 200)
        with self.app.sponsors.connect() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT sponsor, person, did FROM used')], [('donor', 1, 'voice')])
        self.assertGreater(self.told('/api/usage')[1]['total']['fund'], 0)

    def test_another_voice_or_text_is_made_again(self):
        name = voices.file_name('hiyori')
        with mock.patch.dict(guides.VOICES, {'hiyori': {'gemini': 'Puck', 'openai': 'ash'}}):
            self.assertNotEqual(name, voices.file_name('hiyori'))
        with mock.patch.dict(guides.INTRODUCTIONS, {'hiyori': '別の文です。'}):
            self.assertNotEqual(name, voices.file_name('hiyori'))
        self.assertIn('穏やかに晴れた日を表す「ひより」', voices.aloud('hiyori'))

    def test_only_for_those_who_are_in_and_only_these_files(self):
        for who in ('nobody', guides.TRAINEE):  # the trainee's words are not sent out to be read
            self.assertEqual(self.call('/api/voices/' + who, {})[0], 404)
        for name in ('x.mp3', '..%2Fusers.sqlite3', 'a' * 32 + '.mp3'):
            self.assertEqual(self.call('/api/voices/' + name)[0], 404)
        self.cookie = ''
        self.assertEqual((self.call('/api/voices')[0], self.call('/api/voices/aoto', {})[0]), (401, 401))
