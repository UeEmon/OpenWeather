"""The spare voice: what it is asked, and when it stands in for the AI services."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from cavok import documents, guides, providers, spending, speech, video, voicevox

WAV = providers.wav_bytes(b'\1\0' * 24000, 24000)
LISTED = [{'title': 'はじめ', 'text': guides.GREETINGS['aoto'] + '風は20ktです。'}, {'title': 'おわり', 'text': '終わります。'}]


class Engine(unittest.TestCase):
    def setUp(self):
        self.asked = asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                asked.append((self.path, json.loads(body or b'null')))
                raw = WAV if self.path.startswith('/synthesis') else b'{"kana": "x"}' if self.path.startswith('/audio_query') else b''
                self.send_response(200 if raw else 204)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass
        web = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        patch = mock.patch.dict(os.environ, CAVOK_VOICEVOX_URL=f'http://127.0.0.1:{web.server_port}')
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_words_go_before_the_text(self):
        self.assertEqual(len(speech.synthesize('voicevox', '着氷に注意。')), 48000)
        self.assertEqual([p.split('?')[0] for p, _ in self.asked], ['/import_user_dict', '/audio_query', '/synthesis'])
        self.assertEqual([w['pronunciation'] for w in self.asked[0][1].values()], ['チャクヒョウ'])
        self.assertIn(f'speaker={voicevox.STYLE}', self.asked[2][0])

    def test_a_long_text_goes_in_pieces(self):
        text = '短い文。' + '、'.join(['とても長い文のひとかたまり'] * 12) + '。終わり'
        parts = voicevox.pieces(text)
        self.assertEqual(''.join(parts), text)
        self.assertEqual((parts[0], parts[-1]), ('短い文。', '終わり'))
        self.assertTrue(len(parts) > 3 and all(len(p) <= voicevox.LONGEST for p in parts))
        self.assertEqual(len(speech.synthesize('voicevox', '一つ。二つ。')), 2 * 48000 + len(voicevox.PAUSE))

    def test_figures_and_times_are_kept_in_one_piece(self):
        self.assertEqual(set(voicevox.words(speech.spoken('17:20から22kt、290度、15度'))), {'ヒトナナフタマル', 'フタジュウニ', 'フタヒャクキュウジュウ'})
        self.assertEqual(voicevox.words(speech.spoken('高さ350m')), {})

    def told(self, voice, fails=()):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.said = said = []

        def synthesize(engine, text, guide):
            said.append((engine, text))
            if engine in fails:
                raise providers.ProviderError('上限です。')
            return b'\1\0' * 24000
        with mock.patch.object(speech, 'synthesize', synthesize):
            return video.told(voice, LISTED, Path(folder.name) / 'a.wav', Path(folder.name) / 'kept', None, 'aoto', lambda *_: None)

    def test_the_voice_that_was_asked_for_reads_alone(self):
        spoke, chapters, _, note = self.told('gemini')
        self.assertEqual((spoke, chapters, note, {e for e, _ in self.said}), ('gemini', LISTED, None, {'gemini'}))

    def test_the_spare_voice_reads_the_whole_video_and_is_nobody_of_the_six(self):
        with self.assertLogs(level='WARNING'):
            spoke, chapters, timeline, note = self.told('gemini', ('gemini',))
        self.assertEqual((spoke, len(timeline)), ('voicevox', 2))
        self.assertEqual([e for e, _ in self.said], ['gemini', 'voicevox', 'voicevox'])
        self.assertEqual(chapters[0]['text'], voicevox.GREETING + '風は20ktです。')
        self.assertIn('Gemini', note)
        self.assertIn('上限です。', note)
        self.assertIn('VOICEVOX:', speech.credit(spoke, 'aoto'))
        self.assertNotIn('あおと', speech.credit(spoke, 'aoto') + chapters[0]['text'])
        self.assertTrue(LISTED[0]['text'].startswith(guides.GREETINGS['aoto']))  # another try has the guide's own words again

    def test_the_trainee_speaks_with_it_under_her_own_name(self):
        listed = [{'title': 'はじめ', 'text': guides.GREETINGS['harune'] + '風は20ktです。'}]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(voicevox, 'speak', return_value=b'') as speak, mock.patch.object(speech, 'to_pcm', return_value=b'\1\0' * 24000):
            spoke, chapters, _, _ = video.told('voicevox', listed, Path(folder) / 'a.wav', Path(folder) / 'kept', None, 'harune', lambda *_: None)
        self.assertEqual((spoke, chapters, speak.call_args.args[1]), ('voicevox', listed, 1.02))
        self.assertIn('担当 はるね', speech.credit(spoke, 'harune'))

    def test_when_nothing_can_speak(self):
        with self.assertLogs(level='WARNING'), self.assertRaisesRegex(providers.ProviderError, '上限'):
            self.told('gemini', ('gemini', 'voicevox'))
        with self.assertLogs(level='WARNING'):
            spoke, chapters, _, note = self.told('voicevox', ('voicevox',))
        self.assertEqual((spoke, chapters), ('none', LISTED))
        self.assertIn('字幕だけ', note)
        with mock.patch.dict(os.environ, CAVOK_VOICEVOX_URL=''), self.assertLogs(level='WARNING'), self.assertRaises(providers.ProviderError):
            self.told('gemini', ('gemini',))
        self.assertEqual(len(self.said), 1)

    def test_it_is_chosen_only_after_the_services_and_costs_nothing(self):
        for speakers, first in (([], 'voicevox'), (['gemini'], 'gemini')):
            with mock.patch.object(providers, 'speakers', return_value=speakers), mock.patch.dict(os.environ, CAVOK_VOICE=''):
                voice = documents.options()['voice']
            self.assertEqual((voice['default'], voice['spare']), (first, voicevox.CREDIT))
        self.assertEqual(spending.guess_film({'writer': 'none', 'checker': 'none'}, {'voice': 'voicevox', 'length': 'short'}), (0, 0))


if __name__ == '__main__':
    unittest.main()
