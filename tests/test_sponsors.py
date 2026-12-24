"""Donations: what GitHub reports, the share that comes back, whose account it is, and what the allowance pays."""
import hashlib
import hmac
import http.client
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cavok import documents, providers, sponsors, spending
from tests.samples import PLAN
from tests.test_users import ANN, BOB, Site

DAY, T0 = 86400, 1798000000  # 2026-12-23
SECRET = {'CAVOK_SPONSORS_WEBHOOK_SECRET': 'shh', 'CAVOK_SENROLAB_SECRET': 'between us'}


def event(action='created', cents=500, once=False, node='S_1', sponsor=77, at=T0, login='octo'):
    created = sponsors.dt.datetime.fromtimestamp(at, sponsors.dt.timezone.utc).isoformat().replace('+00:00', 'Z')
    return {'action': action, 'sponsorship': {'node_id': node, 'created_at': created, 'sponsor': {'login': login, 'id': sponsor}, 'privacy_level': 'private',
                                              'tier': {'monthly_price_in_cents': cents, 'is_one_time': once}}}


class Ledger(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.s, self.n = sponsors.Sponsors(Path(folder.name) / 's.sqlite3'), 0
        self.s.claim(5, {'login': '@octo'})
        self.s.prove(5, lambda login: {'id': 77, 'bio': 'hello ' + self.s.mine(5)['account']['code']})
        patch = mock.patch.dict(os.environ, SECRET)
        patch.start()
        self.addCleanup(patch.stop)
        self.s.come(5, lambda message: [])

    def take(self, now=T0, **how):
        self.n += 1
        return self.s.take(f'{self.n:08d}', event(**how), now)

    def left(self, now):
        return round(self.s.purse(5, now)[1], 4)

    def test_a_single_donation_comes_back_once_and_ends(self):
        self.assertEqual(self.take(once=True), 'created')
        self.assertEqual(self.s.take('00000001', event(once=True), T0), 'duplicate')
        self.assertEqual([self.left(T0 + d * DAY) for d in (0, 29, 30, 60)], [3.75, 3.75, 0, 0])
        self.s.use(77, 5, 'd', 1, T0 + DAY)
        self.assertEqual(self.left(T0 + 2 * DAY), 2.75)

    def test_every_month_until_it_is_cancelled(self):
        self.take()
        self.assertEqual([self.left(T0 + d * DAY) for d in (0, 30, 31)], [3.75, 3.75, 3.75])  # a new month, not added up
        self.take(T0 + 40 * DAY, action='pending_cancellation')
        self.take(T0 + 41 * DAY, action='edited')
        self.take(T0 + 62 * DAY - 60, action='cancelled')
        self.assertEqual(self.left(T0 + 63 * DAY), 0)
        self.take(T0 + 63 * DAY, action='edited')
        self.assertEqual(self.left(T0 + 64 * DAY), 0)
        self.take(T0 + 100 * DAY, at=T0 + 100 * DAY)  # comes back later: not for the months in between
        self.assertEqual((self.left(T0 + 100 * DAY), len(self.s.mine(5, T0 + 100 * DAY)['donations'])), (3.75, 3))

    def test_the_share_counts_from_the_next_donation(self):
        self.take()
        self.s.set_rate({'rate': 20}, T0 + DAY)
        self.assertEqual([self.left(T0 + d * DAY) for d in (2, 32)], [3.75, 1])
        self.s.set_rate({'rate': 0}, T0 + 33 * DAY)
        self.assertEqual([self.left(T0 + d * DAY) for d in (33, 63)], [1, 0])
        for wrong in ({'rate': 101}, {'rate': -1}, {'rate': 7.5}, {'rate': True}, {'rate': '5'}, {}, None):
            with self.assertRaises(ValueError):
                self.s.set_rate(wrong)

    def test_an_old_sponsorship_counts_from_its_next_month(self):
        self.take(T0 + 10 * DAY, action='tier_changed', cents=1000)
        self.take(T0 + 10 * DAY, action='edited', once=True, node='S_2')
        self.assertEqual([self.left(T0 + d * DAY) for d in (10, 32)], [0, 7.5])

    def test_what_ends_first_is_used_first_and_too_much_is_made_up_for(self):
        grants = [(0, 30, 5), (10, 50, 5)]
        self.assertEqual(sponsors.left(grants, [(12, 6)], 20), (4, [(50, 4)]))
        self.assertEqual(sponsors.left(grants, [(12, 6)], 40), (4, [(50, 4)]))
        self.assertEqual(sponsors.left(grants, [(5, 6)], 20)[0], 4)

    def test_nonsense_is_left_out(self):
        for wrong in ({}, [], None, {'action': 'created'}, {'action': 'created', 'sponsorship': {}}, event(cents=-1), event(cents=True), event(login='a b'), event(sponsor='7')):
            self.assertEqual(self.s.take('abcdef01', wrong, T0), 'ignored', wrong)

    def test_an_account_belongs_to_one_person(self):
        self.s.claim(6, {'login': 'octo'})
        code = self.s.mine(6)['account']['code']
        with self.assertRaisesRegex(ValueError, 'Bio'):
            self.s.prove(6, lambda login: {'id': 77, 'bio': None})
        with self.assertRaisesRegex(ValueError, 'ほかの利用者'):
            self.s.prove(6, lambda login: {'id': 77, 'bio': code})
        self.take(once=True)
        self.s.use(77, 5, 'd', 2, T0)
        with self.assertRaisesRegex(ValueError, 'SenroLab'):
            self.s.forget(5)  # SenroLab would not know that it may give the share again
        self.s.leave(5)
        self.s.left_for_good(5, lambda message: [])
        self.s.forget(5)
        self.assertEqual(self.s.purse(5, T0), (None, 0))
        self.s.prove(6, lambda login: {'id': 77, 'bio': code})
        self.assertEqual(self.s.purse(6, T0), (None, 0))
        self.s.come(6, lambda message: [])
        self.assertEqual(self.s.purse(6, T0), (77, 1.75))  # what was used stays used
        for wrong in ('../x', 'a--b', '', None, 'x' * 40):
            with self.assertRaises(ValueError):
                self.s.claim(8, {'login': wrong})


    def test_the_share_is_used_here_or_at_senrolab(self):
        now = sponsors.time.time()
        self.take(now, once=True, at=now - 5 * DAY)
        self.s.use(77, 5, 'd', 0.5, now - 10)
        self.s.use(77, 5, 'd', 0.25, now - 100 * DAY)  # too old to tell, but more than there was: still owed here
        told = []

        def fails(message):
            raise OSError
        self.s.leave(5)
        self.assertEqual(self.s.purse(5), (None, 0))  # stops here before SenroLab starts
        with self.assertRaisesRegex(ValueError, '伝えられません'):
            self.s.left_for_good(5, fails)
        self.assertEqual(self.s.mine(5)['account']['home'], 'leaving')
        self.s.left_for_good(5, told.append)
        self.assertEqual((told[0]['to'], told[0]['sponsor'], [u['usd'] for u in told[0]['uses']]), ('senrolab', 77, [0.5]))
        with self.assertRaisesRegex(ValueError, '伝えられません'):
            self.s.come(5, fails)
        self.assertEqual(self.s.purse(5), (None, 0))
        for _ in range(2):  # what SenroLab tells replaces what it told before
            self.s.come(5, lambda message: told.append(message) or [(now - DAY, 1), (now - 20 * DAY, 9)])  # 9: for a donation unknown here
            self.assertEqual(round(self.s.purse(5)[1], 2), 2)
            self.s.leave(5)
            self.s.left_for_good(5, lambda message: [])
        with mock.patch.dict(os.environ, {'CAVOK_SENROLAB_SECRET': ''}), self.assertRaisesRegex(ValueError, 'まだ'):
            self.s.come(5, told.append)

    def test_senrolab_is_told_with_a_signature(self):
        sent = []

        class Answer(io.BytesIO):
            pass
        with mock.patch('urllib.request.urlopen', lambda request, timeout: sent.append(request) or Answer(b'{"uses": [{"at": "2026-12-23T00:00:00.000Z", "usd": 1.5}]}')):
            self.assertEqual(sponsors.tell({'to': 'cavok'}), [(1797984000, 1.5)])
        self.assertEqual(sent[0].full_url, 'https://www.senrolab.com/api/sponsors/cavok')
        self.assertEqual(sent[0].get_header('X-cavok-signature-256'), 'sha256=' + hmac.new(b'between us', sent[0].data, hashlib.sha256).hexdigest())
        for wrong in ('http://www.senrolab.com', 'https://a b', 'file:///etc'):
            with mock.patch.dict(os.environ, {'CAVOK_SENROLAB_URL': wrong}):
                self.assertIsNone(sponsors.partner())


class Screens(Site):
    def post(self, body, signature=None, **headers):
        raw = json.dumps(body).encode()
        link = http.client.HTTPConnection('127.0.0.1', self.web.server_port, timeout=20)
        self.addCleanup(link.close)
        link.request('POST', '/api/sponsors/webhook', raw, {'Content-Type': 'application/json', 'X-GitHub-Event': 'sponsorship', 'X-GitHub-Delivery': 'abcdef01',
                                                          'X-Hub-Signature-256': signature or 'sha256=' + hmac.new(b'shh', raw, hashlib.sha256).hexdigest(), **headers})
        answer = link.getresponse()
        return answer.status, json.loads(answer.read())

    def donor(self, usd):
        """Ann without keys of her own, the operator with one, and this much to use."""
        admin = self.start()
        uid, ann = self.join(ANN, admin)
        self.call('/api/keys', {'claude': 'sk-operators-key-1111'}, admin)
        self.app.sponsors.claim(uid, {'login': 'octo'})
        self.app.sponsors.prove(uid, lambda login: {'id': 77, 'bio': self.app.sponsors.mine(uid)['account']['code']})
        with mock.patch.dict(os.environ, SECRET):
            self.app.sponsors.come(uid, lambda message: [])
        now = spending.time.time()
        self.app.sponsors.take('abcdef99', event(cents=round(usd / 0.75 * 100), once=True, at=now - 60), now)
        return admin, uid, ann

    def test_only_github_reports_donations(self):
        self.start()
        self.assertEqual(self.post(event())[0], 404)  # no secret set
        self.assertEqual(self.call('/api/me')[1]['giveback'], 0)
        with mock.patch.dict(os.environ, SECRET):
            self.assertEqual(self.call('/api/me')[1]['giveback'], 75)
            self.assertEqual(self.post(event(), 'sha256=0')[0], 403)
            self.assertEqual(self.post(event(), **{'X-GitHub-Event': 'ping'}), (200, {'received': 'ignored'}))
            self.assertEqual(self.post(event()), (200, {'received': 'created'}))

    def test_only_an_administrator_sets_the_share_and_sees_the_donors(self):
        admin, _, ann = self.donor(5)
        self.assertEqual([self.call('/api/sponsors', cookie=ann)[0], self.call('/api/sponsors/rate', {'rate': 100}, ann)[0], self.call('/api/sponsors/me')[0]], [404, 403, 401])
        seen = self.call('/api/sponsors/rate', {'rate': 40}, admin)[1]
        self.assertEqual((seen['rate'], seen['donors'][0]['login'], seen['donors'][0]['person']), (40, 'octo', ANN))
        own = self.call('/api/sponsors/me', cookie=ann)[1]
        self.assertEqual((own['rate'], round(own['left'], 2), own['account']['linked']), (40, 5, True))

    def test_the_allowance_pays_with_the_operators_key(self):
        admin, uid, ann = self.donor(5)
        self.assertEqual(self.call('/api/options', cookie=ann)[1]['writer']['choices'], ['claude', 'none'])
        self.assertFalse(self.call('/api/keys', cookie=ann)[1]['claude']['set'])  # hers are still none
        guess = self.call('/api/estimate', dict(PLAN), ann)[1]
        self.assertTrue(guess['fund']['pays'])
        made = self.call('/api/documents', PLAN, ann)[1]
        self.assertEqual((made['ai']['writer'], made['fund']['sponsor']), ('claude', 77))
        self.assertLess(self.app.documents.allowance(uid)[1], 5 - made['fund']['usd'] + 0.01)  # kept for this one
        call = {'step': 'briefing_document', 'provider': 'claude', 'model': 'claude-opus-5-6', 'input': 250000, 'cached': 0, 'written': 0, 'output': 0, 'batch': False}
        with providers.paid_by(uid, 77):
            self.assertEqual(providers.api_key('claude'), 'sk-operators-key-1111')
            with self.assertRaises(ValueError):
                providers.save_keys({'claude': 'sk-not-hers-to-set-1'})
            self.app.documents.used(made['id'], call)
        self.app.documents.status(made['id'], step='done')
        self.assertEqual(round(self.app.documents.allowance(uid)[1], 2), 4)
        self.assertEqual([self.call('/api/usage', cookie=c)[1]['total']['fund'] for c in (ann, admin)], [1, 0])
        self.assertEqual(self.app.documents.wishes({**PLAN, 'ai': {'writer': 'none'}}, uid)[3], None)

    def test_no_way_back_while_the_allowance_pays_for_work(self):
        _, uid, ann = self.donor(5)
        made = self.call('/api/documents', PLAN, ann)[1]
        with mock.patch.dict(os.environ, SECRET), mock.patch.object(sponsors.Sponsors, 'left_for_good') as told:
            self.assertEqual(self.call('/api/sponsors/leave', {}, ann)[0], 400)
            told.assert_not_called()
            self.app.documents.status(made['id'], step='done')
            self.assertEqual(self.call('/api/sponsors/leave', {}, ann)[1]['account']['home'], 'leaving')
            told.assert_called_once()

    def test_too_little_is_said_before_anything_is_made(self):
        admin, uid, ann = self.donor(0.3)
        code, said, _ = self.call('/api/documents', PLAN, ann)
        self.assertEqual((code, '利用枠が足りません' in said['error']), (400, True))
        self.assertFalse(self.call('/api/estimate', dict(PLAN), ann)[1]['fund']['pays'])
        self.assertEqual(self.app.documents.answer_fund(uid), None)
        self.call('/api/keys', {'claude': 'sk-anns-own-key-2222'}, ann)
        self.assertNotIn('fund', self.call('/api/documents', PLAN, ann)[1])  # then her own key pays

    def test_a_video_is_paid_by_who_asks(self):
        _, uid, ann = self.donor(5)
        did = self.call('/api/documents', PLAN, ann)[1]['id']
        self.app.documents.jobs.get_nowait()
        documents.write_json(self.app.documents.root / did / 'document.json', {'facts': []})
        self.app.documents.status(did, step='done')
        video = self.app.documents.submit_video(did, {'voice': 'none', 'length': 'short'}, uid)['video']
        self.assertEqual(video['fund']['sponsor'], 77)
        self.assertEqual(self.app.documents.jobs.get_nowait()[2][2], video['fund'])
