"""What the AIs cost, without asking one."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cavok import providers, spending
from tests.samples import PLAN, at

AI = {'writer': 'claude', 'checker': 'openai', 'quality': 'standard'}


def call(step='briefing_document', model='claude-opus-5-6', provider='claude', batch=False, **more):
    return {'step': step, 'provider': provider, 'model': model, 'input': 1000000, 'cached': 0, 'written': 0, 'output': 100000, 'batch': batch, **more}


class Money(unittest.TestCase):
    def test_prices(self):
        for wanted, given in ((6, call()), (3, call(batch=True)), (5.06, call(cached=300000, written=200000)), (8, call(model='gpt-5.5-2026-04-23')),
                              (0.015, call(model='gpt-4o-mini-tts', seconds=60)), (None, call(model='something-new')), (None, call(model='another-voice', seconds=60))):
            found = spending.dollars(given, '2026-12-24')
            self.assertEqual(found if found is None else round(found, 6), wanted, given)
        self.assertEqual(spending.dollars(call(model='gemini-3.8-flash'), '2027-01-01'), 2 * spending.dollars(call(model='gemini-3.8-flash'), '2026-12-31'))

    def test_every_default_model_has_a_price(self):
        for ai in ({**AI, 'writer': w, 'checker': c, 'quality': q} for w in providers.KEYS for c in (*providers.KEYS, 'none') for q in providers.QUALITY):
            least, most = spending.guess(ai, PLAN, False)
            self.assertTrue(0 < least <= most, ai)
            for voice in ('gemini', 'openai', 'none'):
                self.assertTrue(spending.guess_film(ai, {'voice': voice, 'length': 'short'})[0] > 0)

    def test_quality_size_and_the_cheap_plan_move_the_estimate(self):
        least = lambda batch=False, body=PLAN, **ai: spending.guess({**AI, **ai}, body, batch)[0]
        self.assertTrue(least(quality='light') < least() < least(quality='high'))
        self.assertTrue(least(checker='none') < least() < least(body={**PLAN, 'return': {}}))
        with mock.patch.dict(providers.CHECK_MODELS, openai='gpt-6.1-sol'):
            dearer = least()
        self.assertTrue(least() < dearer)
        self.assertTrue(0.4 < least(True) / least() < 0.55)


class Book(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = spending.Spending(Path(folder.name) / 'spending.sqlite3')

    def add(self, did, person=1, now=at(22, 4), **more):
        with providers.paid_by(person):
            return self.book.add({'id': did, 'ai': AI, 'request': {**PLAN, 'names': {'departure': '羽田', 'arrival': '秋田'}}}, call(**more), now)

    def test_everybody_sees_their_own_month(self):
        self.assertEqual(self.add('a'), 6)
        self.add('a', step='fact_check', provider='openai', model='unknown')
        self.add('b', batch=True)
        self.add('c', now=at(1, 0) + 40 * 86400)
        self.add('d', person=2)
        found = self.book.book(1, '2026-12')
        self.assertEqual(len(found['months']), 2)
        self.assertEqual((found['total']['usd'], found['total']['calls'], found['total']['unknown']), (9, 3, 1))
        self.assertEqual({d['id'] for d in found['documents']}, {'a', 'b'})
        self.assertIn('briefing_document/claude-opus-5-6/batch', next(d for d in found['documents'] if d['id'] == 'b')['usage'])
        self.assertTrue(found['documents'][0]['flight'].startswith('羽田 → 秋田'))
        self.assertEqual((self.book.book(3)['months'], self.book.book(3)['total']['usd']), ([], 0))

    def test_the_estimate_learns_from_what_was_paid(self):
        first = self.book.estimate(AI, PLAN, 1)
        self.assertEqual(first['from'], 0)
        for did, more in (('a', {}), ('b', {'batch': True}), ('c', {'output': 200000})):
            self.add(did, **more)
        later = self.book.estimate(AI, PLAN, 1)
        self.assertEqual((later['from'], later['normal'], later['cheap']), (3, [round(6 * spending.YEN), round(8 * spending.YEN)], [round(3 * spending.YEN), round(4 * spending.YEN)]))
        self.assertEqual(self.book.estimate(AI, PLAN, 2), first)  # somebody else's
        self.assertEqual(self.book.estimate({**AI, 'quality': 'light'}, PLAN, 1)['from'], 0)
        self.assertEqual(self.book.estimate({**AI, 'writer': 'none'}, PLAN, 1)['normal'], [0, 0])
        with mock.patch.dict(providers.MODELS, claude='something-new'):
            self.assertIsNone(self.book.estimate(AI, PLAN, 2)['normal'])


if __name__ == '__main__':
    unittest.main()
