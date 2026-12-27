"""Staff accounts: who may come in, who is out again, and how the ways in are switched. ldap3's own stand-in answers for the directory."""
import base64
import contextlib
import json
import os
import struct
import time
import unittest
from pathlib import Path
from unittest import mock

import ldap3

from cavok import directory, sso
from tests import test_users
from tests.test_inhouse import PREMISES
from tests.test_users import ADMIN, ANN, MAIL, WORD

BASE, GROUP = 'dc=example,dc=local', 'cn=cavok,dc=example,dc=local'
SET = {'kind': 'ldap', 'url': 'ldaps://names.example.local', 'base': BASE, 'reader': f'cn=reader,{BASE}', 'password': 'reader word', 'group': GROUP}


def keytab(name='HTTP/cavok.example.local', realm='EXAMPLE.LOCAL', kind=18):
    told = lambda text: struct.pack('>H', len(text)) + text.encode()
    entry = struct.pack('>H', name.count('/') + 1) + told(realm) + b''.join(map(told, name.split('/'))) + struct.pack('>IIBHH', 1, 0, 2, kind, 32) + bytes(32)
    return struct.pack('>i', len(entry)) + entry


def packed(*held):
    return {'keytab': base64.b64encode(b'\x05\x02' + b''.join(held)).decode() if held else ''}


class Staff(test_users.Site):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {**PREMISES, 'CAVOK_SMTP_URL': ''})
        super().setUp()
        patch.start()
        self.addCleanup(patch.stop)
        self.down = False
        self.people = {f'cn=reader,{BASE}': {'userPassword': 'reader word', 'sn': 'r', 'objectClass': 'person'}}
        for name, group in (('tanaka', GROUP), ('suzuki', f'cn=others,{BASE}')):
            self.hire(name, group)
        link = mock.patch.object(directory, 'link', self.link)
        link.start()
        self.addCleanup(link.stop)
        self.admin = self.start()

    def hire(self, name, group=GROUP, uid=None):
        self.people[f'uid={name},{BASE}'] = {'uid': name, 'userPassword': name + ' word', 'memberOf': group, 'entryUUID': uid or f'number-{name}', 'sn': name, 'objectClass': 'person'}

    @contextlib.contextmanager
    def link(self, now, who='', password=''):
        if self.down:
            raise directory.Failed('名簿のサーバーにつながりません。')
        connection = ldap3.Connection(ldap3.Server('x', get_info=ldap3.NONE), who, password, client_strategy=ldap3.MOCK_SYNC)
        for dn, held in self.people.items():
            connection.strategy.add_entry(dn, dict(held))
        yield connection if connection.bind() else None

    def open(self, approval=False):
        self.assertEqual(self.call('/api/directory', SET, self.admin)[0], 200)
        self.assertEqual(self.call('/api/users', {'by_directory': True}, self.admin)[0], 200)
        self.assertEqual(self.call('/api/users', {'approval': approval}, self.admin)[0], 200)

    def enter(self, name='tanaka', word=None):
        return self.call('/api/login', {'email': name, 'password': word or name + ' word'})

    def uid(self, name):
        return next(u['id'] for u in self.call('/api/users', cookie=self.admin)[1]['users'] if u['email'] == name)

    def test_a_staff_account_is_enough(self):
        self.assertEqual(self.enter()[0], 400)
        self.open()
        self.assertTrue(self.call('/api/me')[1]['directory'])
        code, told, headers = self.enter('Tanaka', 'tanaka word')
        self.assertEqual((code, told['user']['name'], told['user']['source'], told['user']['role']), (200, 'tanaka', 'directory', 'user'))
        cookie = headers['Set-Cookie'].split(';')[0]
        for name, word in (('tanaka', 'wrong'), ('suzuki', 'suzuki word'), ('nobody', 'x'), ('tan*', 'tanaka word')):
            self.assertEqual(self.enter(name, word)[0], 400, name)
        self.assertEqual(self.call('/api/password', {'current': 'tanaka word', 'password': 'another password'}, cookie)[0], 400)
        self.assertEqual(self.call(f"/api/users/{self.uid('tanaka')}/link", {}, self.admin)[0], 400)
        self.assertNotIn(b'tanaka word', Path(self.app.users.path).read_bytes())
        self.assertEqual(self.call('/api/me', cookie=self.session('/api/login', {'email': ADMIN, 'password': WORD}))[1]['state'], 'ok')

    def test_approval_counts_here_too(self):
        self.open(approval=True)
        self.assertIn('承認', self.enter()[1]['error'])
        self.call(f"/api/users/{self.uid('tanaka')}", {'state': 'active'}, self.admin)
        self.assertEqual(self.enter()[0], 200)
        self.call(f"/api/users/{self.uid('tanaka')}", {'state': 'stopped'}, self.admin)
        self.assertIn('停止', self.enter()[1]['error'])

    def test_who_leaves_the_directory_is_out(self):
        self.open()
        cookie, uid = self.enter()[2]['Set-Cookie'].split(';')[0], self.uid('tanaka')
        state = lambda: (self.call('/api/me', cookie=cookie)[1]['state'], self.app.users.may(uid))
        self.down = True
        with self.assertRaises(directory.Failed):
            self.app.users.look_again()
        self.assertEqual(state(), ('ok', True))  # a server that is down puts nobody out
        self.assertIn('つながりません', self.enter()[1]['error'])
        self.down = False
        held = self.people.pop(f'uid=tanaka,{BASE}')
        self.app.users.look_again()
        self.assertEqual(state(), ('login', False))
        self.people[f'uid=tanaka,{BASE}'] = held
        self.app.users.look_again()
        self.assertTrue(self.app.users.may(uid))
        self.hire('tanaka', uid='somebody else')  # the number went to a new person, who must not see the old documents
        self.assertIn('別の人', self.enter()[1]['error'])
        self.app.users.look_again()
        self.assertFalse(self.app.users.may(uid))

    def test_switching_it_off_ends_it_at_once(self):
        self.open()
        cookie = self.enter()[2]['Set-Cookie'].split(';')[0]
        self.call('/api/users', {'by_directory': False}, self.admin)
        self.assertEqual((self.call('/api/me', cookie=cookie)[1]['state'], self.app.users.may(self.uid('tanaka')), self.enter()[0]), ('login', False, 400))
        self.assertEqual(self.call('/api/me', cookie=self.admin)[1]['state'], 'ok')

    def test_a_person_moves_from_one_way_to_the_other(self):
        self.open()
        token = self.call('/api/users/invite', {'email': 'tanaka'}, self.admin)[1]['link'].split('=')[1]
        self.call('/api/finish', {'token': token, 'password': WORD})
        uid = self.uid('tanaka')
        self.assertEqual((self.enter()[0], self.enter('tanaka', WORD)[0]), (400, 200))  # the directory does not open an account of CAVOK's own
        self.assertEqual(self.call(f'/api/users/{uid}', {'source': 'directory'}, self.admin)[0], 200)
        self.assertEqual((self.enter()[0], self.enter('tanaka', WORD)[0], self.uid('tanaka')), (200, 400, uid))
        self.call(f'/api/users/{uid}', {'source': 'password'}, self.admin)
        self.assertEqual((self.enter()[0], self.call(f'/api/users/{uid}/link', {}, self.admin)[0]), (400, 201))

    def test_an_administrator_with_a_password_is_left(self):
        self.open()
        boss = self.enter()[2]['Set-Cookie'].split(';')[0]
        self.call(f"/api/users/{self.uid('tanaka')}", {'role': 'admin'}, self.admin)
        for change in ({'state': 'stopped'}, {'role': 'user'}, {'source': 'directory'}):
            self.assertIn('1人は残して', self.call('/api/users/1', change, boss)[1]['error'], change)

    def test_the_ways_are_switched(self):
        self.assertEqual({k: w['on'] for k, w in self.call('/api/users', cookie=self.admin)[1]['ways'].items()}, {'by_link': True, 'by_mail': True, 'by_directory': False, 'by_sso': False, 'sso_auto': True})
        self.assertEqual([self.call('/api/users', {k: True}, self.admin)[0] for k in ('by_mail', 'by_directory', 'by_air')], [400] * 3)  # neither is set up
        self.call('/api/users', {'by_link': False}, self.admin)
        self.assertEqual(self.call('/api/users/invite', {'email': ANN}, self.admin)[0], 400)
        with mock.patch.dict(os.environ, MAIL):
            self.assertEqual(self.ask('register', ANN), 202)
            self.call('/api/users', {'by_mail': False}, self.admin)
            self.assertEqual((self.ask('register', ANN), self.call('/api/me')[1]['mail']), (400, False))
            with mock.patch.dict(os.environ, {'CAVOK_EDITION': 'cloud'}):  # which has the mail only
                self.assertEqual((self.call('/api/me')[1]['mail'], self.call('/api/users', cookie=self.admin)[1]['ways']), (True, {}))
                self.assertEqual([self.call(path, SET, self.admin)[0] for path in ('/api/users', '/api/directory', '/api/directory/try')], [400] * 3)

    def test_the_settings(self):
        told = self.call('/api/directory', SET, self.admin)[1]
        self.assertNotIn('reader word', json.dumps(told))
        self.assertEqual(directory.file().stat().st_mode & 0o777, 0o600)
        for bad in ({'url': 'http://x'}, {'url': 'ldap://a:b@x'}, {'base': ''}, {'base': 'x'}, {'group': 'x'}, {'kind': 'x'}, {'reader': ''}, {'ca': 'x'}, {'other': 'x'}):
            self.assertEqual(self.call('/api/directory', bad, self.admin)[0], 400, bad)
        attempt = lambda name: self.call('/api/directory/try', {'email': name}, self.admin)[1]
        self.assertEqual([attempt(n)['ok'] for n in ('tanaka', 'suzuki', 'nobody')], [True, False, False])
        self.assertIn('グループ', attempt('suzuki')['told'])
        self.down = True
        self.assertEqual(self.call('/api/directory/try', {'email': 'tanaka'}, self.admin)[0], 502)

    def test_accounts_that_are_closed(self):
        self.call('/api/directory', SET, self.admin)
        person, ticks = self.people[f'uid=tanaka,{BASE}'], lambda t: str(int((t + 11644473600) * 1e7))
        for more, there in (({'userAccountControl': '512'}, True), ({'userAccountControl': '514'}, False), ({'accountExpires': ticks(time.time() - 60)}, False),
                            ({'accountExpires': ticks(time.time() + 600)}, True), ({'accountExpires': str(2 ** 63 - 1)}, True), ({'accountExpires': '0'}, True), ({'nsAccountLock': 'TRUE'}, False)):
            with mock.patch.dict(person, more):
                self.assertEqual(directory.look(['tanaka'])['tanaka'] is not None, there, more)
        self.assertIsNone(directory.check('tanaka', ''))

    def test_only_an_administrator(self):
        self.open()
        person = self.enter()[2]['Set-Cookie'].split(';')[0]
        self.assertEqual([self.call('/api/directory', cookie=person)[0], self.call('/api/directory', SET, person)[0], self.call('/api/directory/try', {}, person)[0]], [403] * 3)

    def single(self, who='tanaka@EXAMPLE.LOCAL', cookie='', path='/api/sso'):
        """who: what the ticket says; the judging of a real one is the library's part."""
        with mock.patch.object(sso, 'principal', lambda token: who):
            return self.call(path, {}, cookie, Authorization='Negotiate ' + base64.b64encode(b'ticket').decode())

    def open_single(self, **more):
        able = mock.patch.object(sso, 'able', lambda: True)
        able.start()
        self.addCleanup(able.stop)
        self.open(**more)
        self.assertEqual(self.call('/api/users', {'by_sso': True}, self.admin)[0], 400)  # no key yet
        self.assertEqual(self.call('/api/directory/sso', packed(keytab()), self.admin)[1]['realm'], 'EXAMPLE.LOCAL')
        self.assertEqual((self.call('/api/me')[1]['sso'], self.single()[0]), ('', 400))
        self.assertEqual(self.call('/api/users', {'by_sso': True}, self.admin)[0], 200)

    def test_the_sign_in_of_the_computer_is_enough(self):
        self.open_single()
        self.assertEqual(self.call('/api/me')[1]['sso'], 'auto')
        code, _, headers = self.call('/api/sso', {})
        self.assertEqual((code, headers['WWW-Authenticate']), (401, 'Negotiate'))
        code, told, headers = self.single('Tanaka@EXAMPLE.LOCAL')
        self.assertEqual((code, told['user']['name'], told['user']['source'], told['user']['role']), (200, 'tanaka', 'directory', 'user'))
        self.assertEqual((self.enter()[0], self.enter()[1]['user']['id']), (200, told['user']['id']))  # the same person either way
        cookie = headers['Set-Cookie'].split(';')[0]
        self.call('/api/users', {'sso_auto': False}, self.admin)
        self.assertEqual(self.call('/api/me')[1]['sso'], 'button')
        self.call('/api/users', {'by_directory': False}, self.admin)
        self.assertEqual((self.call('/api/me')[1]['sso'], self.single()[0], self.call('/api/me', cookie=cookie)[1]['state']), ('', 400, 'login'))

    def test_a_ticket_alone_does_not_open_the_door(self):
        self.open_single()
        for who in ('suzuki@EXAMPLE.LOCAL', 'nobody@EXAMPLE.LOCAL', 'tanaka@OTHER.LOCAL', 'tanaka@example.local', 'tanaka', 'HTTP/tanaka@EXAMPLE.LOCAL', 'tanaka$@EXAMPLE.LOCAL', '*@EXAMPLE.LOCAL', 'tanaka\\@OTHER.LOCAL@EXAMPLE.LOCAL'):
            self.assertEqual(self.single(who)[0], 400, who)
        for value in ('Negotiate ' + base64.b64encode(b'NTLMSSP\0').decode(), 'Negotiate ?'):
            self.assertEqual(self.call('/api/sso', {}, Authorization=value)[0], 400, value)
        self.assertEqual(self.call('/api/sso', {}, Authorization='Basic eDp4')[0], 401)
        self.down = True
        self.assertIn('つながりません', self.single()[1]['error'])
        self.down = False
        token = self.call('/api/users/invite', {'email': 'tanaka'}, self.admin)[1]['link'].split('=')[1]
        self.call('/api/finish', {'token': token, 'password': WORD})
        self.assertIn('登録済み', self.single()[1]['error'])  # an account of CAVOK's own under the same name

    def test_single_sign_on_waits_for_approval_and_stops(self):
        self.open_single(approval=True)
        self.assertIn('承認', self.single()[1]['error'])
        self.call(f"/api/users/{self.uid('tanaka')}", {'state': 'active'}, self.admin)
        self.assertEqual(self.single()[0], 200)
        self.hire('tanaka', uid='somebody else')
        self.assertIn('別の人', self.single()[1]['error'])

    def test_the_key_for_single_sign_on(self):
        for bad in (packed(keytab('host/cavok.example.local')), packed(keytab(), keytab('cavok$')), packed(keytab(), keytab(realm='OTHER.LOCAL')), packed(keytab(kind=23)), packed(keytab()[:-9]), {'keytab': '?'}, {'keytab': 'AAAA'}, {}):
            self.assertEqual(self.call('/api/directory/sso', bad, self.admin)[0], 400, bad)
        self.assertFalse(sso.file().exists())
        self.open_single()
        self.assertEqual(sso.file().stat().st_mode & 0o777, 0o600)
        attempt = lambda who: self.single(who, self.admin, '/api/directory/sso/try')[1]
        self.assertEqual([attempt(who)['ok'] for who in ('tanaka@EXAMPLE.LOCAL', 'suzuki@EXAMPLE.LOCAL', 'tanaka@OTHER.LOCAL')], [True, False, False])
        person = self.single()[2]['Set-Cookie'].split(';')[0]
        self.assertEqual([self.call(path, packed(), person)[0] for path in ('/api/directory/sso', '/api/directory/sso/try')], [403] * 2)
        self.assertEqual((self.call('/api/directory/sso', packed(), self.admin)[1]['name'], self.call('/api/me')[1]['sso']), ('', ''))


if __name__ == '__main__':
    unittest.main()
