"""Sign-up by mail, bots, logins, what an administrator may do, and who sees which document."""
import hashlib
import http.client
import json
import os
import re
import smtplib
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from cavok import documents, guard, mail, providers, server, users
from cavok.__main__ import App
from tests.fake_ai import FakeAI
from tests.samples import PLAN, at, iso

MAIL = {'CAVOK_SMTP_URL': 'smtp://us%40er:p%2Fw@mail.example:587', 'CAVOK_MAIL_FROM': 'CAVOK <noreply@example.com>', 'CAVOK_URL': 'https://cavok.example'}
NO_KEYS = {k: '' for names in providers.KEYS.values() for k in names}
ADMIN, ANN, BOB, WORD = 'admin@example.com', 'ann@example.com', 'bob@example.com', 'a long password'


class Site(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sent = []
        for patch in (mock.patch.dict(os.environ, {**NO_KEYS, **MAIL, 'CAVOK_DATA': folder.name}), mock.patch('cavok.mail.send', side_effect=lambda *m: self.sent.append(m)),
                      mock.patch.object(guard, 'BITS', 4), mock.patch.object(guard, 'YOUNGEST', 0)):
            patch.start()
            self.addCleanup(patch.stop)
        self.app = App(Path(folder.name))
        self.web = server.serve(self.app, 0)
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    def call(self, path, body=None, cookie='', **headers):
        link = http.client.HTTPConnection('127.0.0.1', self.web.server_port, timeout=20)
        self.addCleanup(link.close)
        link.request('GET' if body is None else 'POST', path, None if body is None else json.dumps(body), {'Content-Type': 'application/json', 'Cookie': cookie, **headers})
        answer = link.getresponse()
        raw = answer.read()
        kind = answer.headers['Content-Type'] or ''
        return answer.status, json.loads(raw) if kind.startswith('application/json') else raw, answer.headers

    def session(self, path, body):
        code, data, headers = self.call(path, body)
        self.assertEqual(code, 200, data)
        return headers['Set-Cookie'].split(';')[0]

    def solved(self):
        puzzle = self.call('/api/puzzle')[1]
        n = 0
        while hashlib.sha256(f"{puzzle['challenge']}:{n}".encode()).digest()[0] >> (8 - puzzle['bits']):
            n += 1
        return {'challenge': puzzle['challenge'], 'answer': str(n), 'website': ''}

    def ask(self, kind, email, **headers):
        return self.call('/api/' + kind, {'email': email, **self.solved()}, **headers)[0]

    def secret(self):
        return re.search(r'https://cavok\.example/login#(?:register|reset)=([\w-]+)', self.sent[-1][2])[1]

    def start(self):
        return self.session('/setup', {'email': ADMIN, 'password': WORD})

    def join(self, email, admin):
        """A new person, approved and logged in."""
        self.assertEqual(self.ask('register', email), 202)
        self.assertEqual(self.call('/api/finish', {'token': self.secret(), 'password': WORD})[1], {'state': 'pending'})
        uid = next(u['id'] for u in self.call('/api/users', cookie=admin)[1]['users'] if u['email'] == email)
        self.assertEqual(self.call(f'/api/users/{uid}', {'state': 'active'}, admin)[0], 200)
        return uid, self.session('/api/login', {'email': email, 'password': WORD})


class Entrance(Site):
    def test_nothing_without_a_login(self):
        self.assertEqual(self.call('/')[2]['Location'], '/setup')
        self.start()
        for path in ('/api/documents', '/api/keys', '/api/users', '/api/atlas', '/api/sources', '/api/library', '/api/options', '/api/stations'):
            self.assertEqual(self.call(path)[0], 401, path)
        for path in ('/api/documents', '/api/keys', '/api/swim', '/api/library', '/api/users', '/api/users/1', '/api/routes', '/api/password'):
            self.assertEqual(self.call(path, {})[0], 401, path)
        self.assertEqual(self.call('/document.html?id=1')[2]['Location'], '/login?next=%2Fdocument.html%3Fid%3D1')
        for path in ('/login', '/setup', '/login.js', '/style.css', '/health', '/api/me'):
            self.assertEqual(self.call(path)[0], 200, path)

    def test_sponsor_page_only_when_it_is_a_web_address(self):
        for value, shown in (('', ''), ('https://github.com/sponsors/someone', 'https://github.com/sponsors/someone'), ('javascript:alert(1)', ''), ('http://example.com', '')):
            with mock.patch.dict(os.environ, {'CAVOK_SPONSOR_URL': value}):
                self.assertEqual(self.call('/api/me')[1]['sponsor'], shown, value)

    def test_first_administrator_only_once(self):
        self.assertEqual(self.call('/setup', {'email': ADMIN, 'password': 'short'})[0], 400)
        self.assertEqual(self.ask('register', ANN), 400)  # nobody signs up before there is an administrator
        self.start()
        self.assertEqual(self.call('/setup', {'email': BOB, 'password': WORD})[0], 400)

    def test_cookie_and_logout(self):
        self.start()
        code, _, headers = self.call('/api/login', {'email': 'Admin@Example.com ', 'password': WORD}, **{'X-Forwarded-Proto': 'https'})
        for part in ('__Host-cavok=', 'HttpOnly', 'SameSite=Lax', 'Secure', 'Path=/'):
            self.assertIn(part, headers['Set-Cookie'])
        cookie = self.session('/api/login', {'email': ADMIN, 'password': WORD})
        self.assertEqual(self.call('/api/me', cookie=cookie)[1]['state'], 'ok')
        self.assertEqual(self.call('/api/logout', {}, cookie, Origin='https://evil.example')[0], 403)
        self.call('/api/logout', {}, cookie)
        self.assertEqual(self.call('/api/me', cookie=cookie)[1]['state'], 'login')

    def test_wrong_passwords_are_slowed_down(self):
        self.start()
        tries = [self.call('/api/login', {'email': ADMIN, 'password': 'wrong'}, **{'X-Forwarded-For': '1.1.1.1'})[0] for _ in range(9)]
        self.assertEqual(tries, [400] * 8 + [429])
        self.assertEqual(self.call('/api/login', {'email': ADMIN, 'password': WORD}, **{'X-Forwarded-For': '1.1.1.1'})[0], 429)
        self.assertEqual(self.call('/api/login', {'email': ADMIN, 'password': WORD}, **{'X-Forwarded-For': '2.2.2.2'})[0], 200)  # the owner elsewhere still gets in

    def test_own_password_ends_other_sessions(self):
        first, second = self.start(), self.session('/api/login', {'email': ADMIN, 'password': WORD})
        self.assertEqual(self.call('/api/password', {'current': 'wrong', 'password': 'another password'}, first)[0], 400)
        new = self.call('/api/password', {'current': WORD, 'password': 'another password'}, first)[2]['Set-Cookie'].split(';')[0]
        self.assertEqual([self.call('/api/me', cookie=c)[1]['state'] for c in (first, second, new)], ['login', 'login', 'ok'])


class SignUp(Site):
    def test_bots_are_refused(self):
        self.start()
        good = self.solved()
        wrong = next(str(n) for n in range(999) if hashlib.sha256(f"{good['challenge']}:{n}".encode()).digest()[0] >> 4)  # one in 16 is right by chance
        for bad in ({}, {**good, 'website': 'x'}, {**good, 'answer': wrong}, {**good, 'challenge': '1.aa.bb'}, {**good, 'challenge': 'é'}, {**good, 'challenge': 5}):
            self.assertEqual(self.call('/api/register', {'email': ANN, **bad})[0], 400, bad)
        self.assertEqual(self.call('/api/register', {'email': ANN, **good})[0], 202)
        self.assertEqual(self.call('/api/register', {'email': BOB, **good})[0], 400)  # a puzzle counts once
        with mock.patch('time.time', return_value=9e9):
            self.assertEqual(self.call('/api/register', {'email': BOB, **good})[0], 400)
        with mock.patch.object(guard, 'YOUNGEST', 5):
            self.assertEqual(self.ask('register', BOB), 400)  # faster than a person
        self.assertEqual(len(self.sent), 1)

    def test_mails_are_limited(self):
        self.start()
        self.assertEqual([self.ask('register', ANN, **{'X-Forwarded-For': f'1.1.1.{i}'}) for i in range(4)], [202, 202, 202, 429])
        self.assertEqual([self.ask('register', f'a{i}@example.com', **{'X-Forwarded-For': '2.2.2.2'}) for i in range(6)], [202] * 5 + [429])

    def test_addresses(self):
        for bad in ('x', 'a@b', 'a@b.com\r\nBcc: c@d.com', 'a b@c.com', 'a@-b.com', '', None, 'a..b@c.com', 'a' * 65 + '@b.com'):
            with self.assertRaises(ValueError, msg=bad):
                users.address_of({'email': bad})
        self.assertEqual(users.address_of({'email': ' Ａnn+x@Example.co.jp'}), 'ann+x@example.co.jp')

    def test_the_answer_does_not_tell_who_is_known(self):
        self.start()
        answers = [self.call('/api/' + kind, {'email': e, **self.solved()})[:2] for kind, e in (('register', ANN), ('register', ADMIN), ('reset', BOB))]
        self.assertEqual(answers, [(202, {'sent': True})] * 3)
        self.assertEqual([m[0] for m in self.sent], [ANN, ADMIN])
        self.assertNotIn('#', self.sent[1][2])

    def test_approval_links_and_mails(self):
        admin = self.start()
        self.ask('register', ANN)
        token = self.secret()
        self.assertEqual(self.call('/api/finish', {'token': token, 'password': 'short'})[0], 400)  # the link is still good
        self.assertEqual(self.call('/api/finish', {'token': token, 'password': WORD})[1], {'state': 'pending'})
        self.assertEqual(self.sent[-1][0], ADMIN)
        self.assertIn('https://cavok.example/settings', self.sent[-1][2])
        self.assertEqual(self.call('/api/finish', {'token': token, 'password': WORD})[0], 400)
        self.assertIn('承認', self.call('/api/login', {'email': ANN, 'password': WORD})[1]['error'])
        self.assertEqual(self.call('/api/users/2', {'state': 'refused'}, admin)[0], 200)
        self.assertEqual(len(self.call('/api/users', cookie=admin)[1]['users']), 1)
        self.assertEqual(self.join(ANN, admin)[0], 3)  # a number is never used again

    def test_without_approval_a_person_starts_at_once(self):
        admin = self.start()
        self.assertFalse(self.call('/api/users', {'approval': False}, admin)[1]['approval'])
        self.ask('register', ANN)
        self.assertEqual(self.call('/api/finish', {'token': self.secret(), 'password': WORD})[1]['state'], 'ok')

    def test_reset_by_mail(self):
        admin = self.start()
        uid, ann = self.join(ANN, admin)
        self.ask('reset', ANN)
        old = self.secret()
        with mock.patch('time.time', return_value=__import__('time').time() + 3700):
            self.assertEqual(self.call('/api/finish', {'token': old, 'password': 'another password'})[0], 400)
        self.assertEqual(self.call('/api/finish', {'token': old, 'password': 'another password'})[1]['state'], 'ok')
        self.assertEqual(self.call('/api/me', cookie=ann)[1]['state'], 'login')
        self.ask('reset', ANN)
        self.call(f'/api/users/{uid}', {'state': 'stopped'}, admin)
        self.assertEqual(self.call('/api/finish', {'token': self.secret(), 'password': WORD})[0], 400)  # stopped people stay out

    def test_closed_without_mail(self):
        self.start()
        with mock.patch.dict(os.environ, {'CAVOK_SMTP_URL': ''}):
            self.assertFalse(self.call('/api/me')[1]['mail'])
            self.assertEqual(self.ask('register', ANN), 400)

    def test_mail_goes_out_encrypted(self):
        with mock.patch.object(smtplib, 'SMTP') as smtp:
            mail.deliver(ANN, '題', '本文')
        link = smtp.return_value.__enter__.return_value
        self.assertEqual([c[0] for c in link.method_calls], ['starttls', 'login', 'send_message'])
        link.login.assert_called_once_with('us@er', 'p/w')
        self.assertEqual(link.send_message.call_args[0][0]['To'], ANN)


class Welcome(Site):
    def test_the_guide_comes_first_until_it_is_left(self):
        admin = self.start()
        _, ann = self.join(ANN, admin)
        self.assertIn('案内', self.sent[-1][2])
        for _ in range(2):  # closing the screen half-way does not lose it
            self.assertEqual(self.call('/', cookie=ann)[2]['Location'], '/welcome')
        for path in ('/settings', '/document.html?id=1', '/welcome'):  # nobody is held up on the way elsewhere
            self.assertEqual(self.call(path, cookie=ann)[0], 200, path)
        self.assertEqual(self.call('/api/welcome', {}, ann)[0], 200)
        self.assertEqual(self.call('/', cookie=ann)[0], 200)
        self.assertEqual(self.call('/', cookie=admin)[0], 303)  # everybody's own

    def test_a_tried_key_is_kept(self):
        admin = self.start()
        with mock.patch.object(providers, 'try_key', side_effect=ValueError('違うキー')):
            self.assertEqual(self.call('/api/keys/try', {'provider': 'gemini', 'key': 'AQ.secret-1234'}, admin)[:2], (400, {'error': '違うキー'}))
        self.assertFalse(self.call('/api/welcome', cookie=admin)[1]['keys']['gemini']['set'])
        with mock.patch.object(providers, 'try_key', return_value='確かめられません'):
            code, data, _ = self.call('/api/keys/try', {'provider': 'gemini', 'key': 'AQ.secret-1234'}, admin)
        self.assertEqual((code, data['doubt'], data['keys']['gemini']['hint']), (200, '確かめられません', '…1234'))
        self.assertNotIn('secret', json.dumps(data))
        self.assertEqual(self.call('/', cookie=admin)[0], 200)  # with a key there is nothing to guide to

    def test_openrouter_is_connected_without_pasting(self):
        fake = FakeAI()
        self.addCleanup(fake.close)
        admin = self.start()
        _, ann = self.join(ANN, admin)
        with mock.patch.dict(os.environ, {'OPENROUTER_URL': fake.url, 'NO_PROXY': '127.0.0.1', 'no_proxy': '127.0.0.1'}):
            self.assertEqual(self.call('/api/router/begin', {})[0], 401)
            self.assertEqual(self.call('/api/router/finish', {'code': 'x'}, ann)[0], 400)  # nobody asked
            url = urllib.parse.urlsplit(self.call('/api/router/begin', {}, '__Host-' + ann, **{'X-Forwarded-Proto': 'https', 'Host': 'cavok.example'})[1]['url'])
            asked = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            self.assertEqual((url.path, asked['callback_url'], asked['code_challenge_method']), ('/auth', 'https://cavok.example/welcome', 'S256'))
            fake.challenge = 'of somebody else'
            self.assertEqual(self.call('/api/router/finish', {'code': 'x'}, ann)[0], 400)
            self.assertFalse(self.call('/api/keys', cookie=ann)[1]['openrouter']['set'])
            for unpaid in (True, False):
                asked = urllib.parse.parse_qs(urllib.parse.urlsplit(self.call('/api/router/begin', {}, ann)[1]['url']).query)
                fake.challenge, fake.unpaid = asked['code_challenge'][0], unpaid
                self.assertEqual(self.call('/api/router/finish', {'code': 'x'}, admin)[0], 400)  # only the one who asked
                code, data, _ = self.call('/api/router/finish', {'code': 'x'}, ann)
                self.assertEqual((code, data['unpaid'], data['keys']['openrouter']['hint']), (200, unpaid, '…7777'))
                self.assertNotIn('secret', json.dumps(data))
                self.assertEqual(self.call('/api/router/finish', {'code': 'x'}, ann)[0], 400)  # once
            options = self.call('/api/options', cookie=ann)[1]
            self.assertEqual((options['writer']['default'], options['checker']['default'], options['cheap']), ('claude', 'openai', []))
            self.assertEqual(self.call('/', cookie=ann)[0], 200)
            code, data, _ = self.call('/api/plans', {**PLAN, 'brief_at': PLAN['etd'], 'cheap': True}, ann)
            self.assertEqual((code, 'OpenRouter' in data['error']), (400, True), data)
            self.call('/api/keys', {'openrouter': ''}, ann)
            self.assertEqual(self.call('/', cookie=ann)[0], 303)

    def test_odd_tries(self):
        admin = self.start()
        self.assertEqual(self.call('/api/keys/try', {'provider': 'gemini', 'key': 'x'})[0], 401)
        answers = [self.call('/api/keys/try', bad, admin)[0] for bad in ([], {}, {'provider': ['x'], 'key': 'x' * 20}, {'provider': 'x', 'key': 'x' * 20}, {'provider': 'claude', 'key': 5})]
        self.assertEqual(answers, [400] * 5)
        self.assertEqual([self.call('/api/keys/try', {}, admin)[0] for _ in range(16)][-2:], [400, 429])

    def test_an_older_file_of_users_goes_on(self):
        self.start()
        with self.app.users.connect() as db:
            db.execute('ALTER TABLE user DROP COLUMN guided')
        again = users.Users(self.app.users.path)
        self.assertTrue(again.unguided(1))
        users.Users(self.app.users.path)


class People(Site):
    def test_what_a_user_may_not_do(self):
        admin = self.start()
        _, ann = self.join(ANN, admin)
        for path in ('/api/users', '/api/laws?q=x', '/api/library/law-327ac0000000231'):
            self.assertEqual(self.call(path, cookie=ann)[0], 403, path)
        self.assertEqual(self.call('/api/library/search?q=x', cookie=ann)[0], 200)
        self.assertEqual([self.call(path, cookie=ann)[0] for path in ('/api/spots', '/api/spots/all', '/api/spots.csv', '/api/readings', '/api/readings/try?q=1', '/api/readings.csv')], [200, 404, 404, 404, 404, 404])
        for path in ('/api/readings', '/api/readings/1/delete', '/api/readings/import', '/api/users', '/api/users/1', '/api/library', '/api/library/own-1/delete', '/api/library/own-1/change', '/api/library/law', '/api/library/again', '/api/spots', '/api/spots/import', '/api/spots/1/delete', '/api/sources/metar'):
            self.assertEqual(self.call(path, {}, ann)[0], 403, path)
        self.assertEqual(self.call('/api/swim', {}, ann)[0], 400)  # NOTAMs for the own flight are allowed

    def test_an_administrator_is_always_left(self):
        admin = self.start()
        uid, ann = self.join(ANN, admin)
        for change in ({'state': 'stopped'}, {'role': 'user'}):
            self.assertEqual(self.call('/api/users/1', change, admin)[0], 400)
        for bad in ({}, {'state': 'x'}, {'role': 'x'}, {'state': 'active', 'role': 'admin'}, {'state': 'refused'}, []):
            self.assertEqual(self.call(f'/api/users/{uid}', bad, admin)[0], 400, bad)
        self.assertEqual(self.call(f'/api/users/{uid}', {'role': 'admin'}, admin)[0], 200)
        self.assertEqual(self.call('/api/users/1', {'state': 'stopped'}, ann)[0], 200)
        self.assertEqual(self.call('/api/me', cookie=admin)[1]['state'], 'login')  # at once

    def test_documents_belong_to_who_made_them(self):
        admin = self.start()
        (ann_id, ann), (_, bob) = self.join(ANN, admin), self.join(BOB, admin)
        made = self.call('/api/documents', PLAN, ann)[1]
        did = made['id']
        self.assertEqual(made['owner'], ann_id)
        (self.app.documents.root / did / 'route.png').write_bytes(b'x')
        seen = lambda who: [(d['id'], d['by']) for d in self.call('/api/documents', cookie=who)[1]['documents']]
        self.assertEqual([seen(ann), seen(bob), seen(admin)], [[(did, None)], [], [(did, ANN)]])
        for path in (f'/api/documents/{did}', f'/api/documents/{did}/route.png'):
            self.assertEqual([self.call(path, cookie=c)[0] for c in (ann, bob, admin)], [200, 404, 200], path)
        for what in ('ask', 'video', 'delete'):
            self.assertEqual(self.call(f'/api/documents/{did}/{what}', {}, bob)[0], 404, what)

    def test_plans_belong_to_who_made_them(self):
        admin = self.start()
        (ann_id, ann), (_, bob) = self.join(ANN, admin), self.join(BOB, admin)
        clock = mock.patch('cavok.schedule.time.time', return_value=at(22, 0))
        clock.start()
        self.addCleanup(clock.stop)
        made = self.app.schedule.add({**PLAN, 'brief_at': iso(22, 4)}, ann_id, now=at(22, 0))
        seen = lambda who: [(p['id'], p['by']) for p in self.call('/api/plans', cookie=who)[1]['plans']]
        self.assertEqual([seen(ann), seen(bob), seen(admin)], [[(made['id'], None)], [], [(made['id'], ANN)]])
        for what in ('now', 'time', 'delete'):
            self.assertEqual(self.call(f"/api/plans/{made['id']}/{what}", {}, bob)[0], 404, what)
        did = self.call(f"/api/plans/{made['id']}/now", {}, ann)[1]['plan']['building']
        self.assertEqual(self.app.documents.status(did)['owner'], ann_id)
        self.assertEqual([self.call(f'/api/documents/{did}/news', cookie=c)[0] for c in (ann, bob)], [400, 404])

    def test_each_job_uses_the_keys_of_who_pays(self):
        admin = self.start()
        (ann_id, ann), (bob_id, bob) = self.join(ANN, admin), self.join(BOB, admin)
        self.assertEqual(self.call('/api/keys', {'claude': 'sk-admins-key-1111'}, admin)[0], 200)
        self.assertEqual(self.call('/api/keys', {'gemini': 'sk-anns-key-2222'}, ann)[1]['gemini']['hint'], '…2222')
        have = lambda who: [k for k, v in self.call('/api/keys', cookie=who)[1].items() if v['set']]
        self.assertEqual([have(admin), have(ann), have(bob)], [['claude'], ['gemini'], []])
        self.assertEqual(self.call('/api/options', cookie=bob)[1]['writer']['choices'], ['none'])
        self.assertEqual(self.call('/api/documents', {**PLAN, 'ai': {'writer': 'claude'}}, ann)[0], 400)
        made = self.call('/api/documents', PLAN, ann)[1]
        self.assertEqual(made['ai'], {'writer': 'gemini', 'checker': 'gemini', 'quality': 'standard'})
        self.app.documents.status(made['id'], step='done')
        self.assertEqual(self.call(f"/api/documents/{made['id']}/video", {'voice': 'gemini'}, admin)[0], 400)  # the administrator has no such key
        self.assertEqual(self.call(f"/api/documents/{made['id']}/video", {'voice': 'none'}, admin)[0], 202)
        used, stop = [], threading.Event()
        def job(kind):
            return lambda *_: (used.append((kind, providers.available())), stop.set() if len(used) == 2 else None)
        asked = lambda *_: iter([{'type': 'done', 'keys': providers.available()}])
        with mock.patch.object(self.app.documents, 'build', job('document')), mock.patch.object(self.app.documents, 'film', job('video')):
            self.app.documents.work(stop)
        self.assertEqual(used, [('document', ['gemini']), ('video', ['claude'])])
        with mock.patch('cavok.forecaster.answer', asked):
            self.assertIn(b'claude', self.call(f"/api/documents/{made['id']}/ask", {'question': 'x'}, admin)[1])
        plan = self.app.schedule.add({**PLAN, 'brief_at': iso(22, 4)}, ann_id, now=at(22, 0))
        self.assertEqual(self.app.schedule.plans[plan['id']]['body']['ai']['writer'], 'gemini')
        for what in ('now', 'time'):
            self.assertEqual(self.call(f"/api/plans/{plan['id']}/{what}", {}, admin)[0], 403, what)
        self.assertEqual(self.call(f"/api/plans/{plan['id']}/delete", {}, admin)[0], 200)

    def test_a_stopped_persons_plan_waits(self):
        admin = self.start()
        uid, _ = self.join(ANN, admin)
        self.app.schedule.add({**PLAN, 'brief_at': iso(22, 4)}, uid, now=at(22, 0))
        self.call(f'/api/users/{uid}', {'state': 'stopped'}, admin)
        self.app.schedule.tick(at(22, 4) - 60)
        self.assertEqual(self.app.documents.list(), [])
        self.call(f'/api/users/{uid}', {'state': 'active'}, admin)
        self.app.schedule.tick(at(22, 4) - 60)
        self.assertEqual(len(self.app.documents.list()), 1)

    def test_each_person_keeps_the_newest(self):
        with mock.patch.object(documents, 'KEEP', 1):
            for n, owner in enumerate((1, 1, 2, None)):
                did = f'20261224T00000{n}-aaaaaa'
                (self.app.documents.root / did).mkdir()
                self.app.documents.status(did, id=did, owner=owner, step='done')
            self.app.documents.prune()
        self.assertEqual([d['owner'] for d in self.app.documents.list()], [None, 2, 1])


if __name__ == '__main__':
    unittest.main()
