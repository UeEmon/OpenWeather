"""When a document will be ready, from how long the earlier ones took, and what the screen is told before it is ordered."""
import datetime as dt
import time
import unittest

from cavok import schedule, timing
from cavok.taf import JST
from tests.samples import PLAN, at
from tests.test_users import Site

AI, BARE = {'writer': 'claude', 'checker': 'openai', 'quality': 'standard'}, {'writer': 'none', 'checker': 'none', 'quality': 'standard'}
NOW = at(22, 4)


def made(took=None, ai=AI, step='done', **more):
    return {'id': 'x', 'step': step, 'ai': ai, 'request': PLAN, 'usage': {'briefing_document/m': {}}, **({} if took is None else {'took': took}), **more}


def began(seconds):
    return dt.datetime.fromtimestamp(NOW - seconds, JST).isoformat(timespec='seconds')


class Estimate(unittest.TestCase):
    def ask(self, *done, waiting=(), ai=AI, plan=PLAN, film=None):
        return timing.estimate(list(done), waiting, ai, plan, film, NOW)

    def test_usual_times_until_something_was_measured(self):
        self.assertEqual(self.ask(), {'document': [300, 600], 'video': None, 'wait': [0, 0], 'from': 0})
        self.assertEqual(self.ask(made(400))['from'], 0)  # one alone gives no range
        self.assertEqual(self.ask(ai=BARE)['document'], [60, 180])

    def test_the_same_kind_counts_first(self):
        other = made(900, {**AI, 'quality': 'high'})
        found = self.ask(made(400), other, made(500))
        self.assertEqual((found['document'], found['from']), ([400, 500], 2))
        self.assertEqual(self.ask(made(400), other)['document'], [400, 900])
        self.assertEqual(self.ask(*[made(400)] * 5, made(1200))['document'], [400, 400])  # only the newest

    def test_what_is_no_example_is_left_out(self):
        for odd in (made(9, cheap='done'), made(9, since='y'), made(9, BARE), made(9, usage={}), made(step='failed')):
            self.assertEqual(self.ask(odd, made(400), made(500), odd)['document'], [400, 500])

    def test_the_work_ahead_is_waited_for(self):
        past = made(400), made(500)
        self.assertEqual(self.ask(made(step='queued'), *past)['document'], [800, 1000])
        self.assertEqual(self.ask(made(step='analysing', began_at=began(450)), *past)['document'], [400, 550])
        self.assertEqual(self.ask(made(step='analysing', began_at=began(5000)), *past)['document'], [400, 500])
        self.assertEqual(self.ask(made(step='analysing'), *past, waiting={'x': 1})['wait'], [0, 0])

    def test_videos_come_after_the_documents(self):
        video = lambda step, **more: made(400, video={'step': step, 'length': 'short', **more})
        past, film = [video('done', took=100), video('done', took=200)], {'length': 'short', 'voice': 'none'}
        self.assertEqual(self.ask(*past, film=film)['video'], [500, 600])
        queued = self.ask(video('queued'), *past, film=film)
        self.assertEqual((queued['document'], queued['video']), ([400, 400], [600, 800]))
        self.assertEqual(self.ask(video('encoding', began_at=began(50)), *past, film=film)['document'], [450, 550])
        self.assertEqual(self.ask(film={'length': 'standard'})['video'], [540, 1080])


class Preview(Site):
    def setUp(self):
        super().setUp()
        self.admin = self.start()
        self.call('/api/keys', {'claude': 'sk-ant-own-key-1111'}, self.admin)
        later = lambda hours: dt.datetime.fromtimestamp(time.time() + hours * 3600, JST).isoformat(timespec='minutes')
        self.plan, self.later = {**PLAN, 'etd': later(4), 'eta': later(5)}, later

    def ask(self, **more):
        return self.call('/api/preview', {**self.plan, **more}, self.admin)[:2]

    def test_nothing_is_made(self):
        self.assertEqual(self.call('/api/preview', self.plan)[0], 401)
        code, found = self.ask(video={'length': 'short'})
        self.assertEqual((code, found['time']['document'], found['time']['video']), (200, [300, 600], [480, 960]))
        self.assertTrue(0 < found['normal'][0] <= found['normal'][1])
        self.assertEqual((self.app.documents.list(), self.app.documents.jobs.qsize()), ([], 0))

    def test_what_would_be_refused_is_refused_before_the_question(self):
        for wrong in ({'arrival': 'XXXX'}, {'eta': self.plan['etd']}, {'guide': 'nobody'}, {'brief_at': self.later(5)}, {'brief_at': self.later(1), 'cheap': True}):
            self.assertEqual(self.ask(**wrong)[0], 400, wrong)

    def test_a_planned_one_is_ready_before_its_briefing(self):
        code, found = self.ask(brief_at=self.later(3), cheap=True)
        self.assertEqual((code, found['planned']['late']), (200, False))
        self.assertAlmostEqual(dt.datetime.fromisoformat(found['planned']['by']).timestamp(), dt.datetime.fromisoformat(self.later(3)).timestamp() - schedule.MARGIN, delta=60)
        self.assertTrue(self.ask(brief_at=self.later(0.1))[1]['planned']['late'])
        self.assertEqual(self.app.schedule.list(), [])


if __name__ == '__main__':
    unittest.main()
