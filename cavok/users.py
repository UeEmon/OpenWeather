"""The people who may use CAVOK: sign-up by mail, passwords, sessions, and what an administrator may change.

Kept in their own SQLite file. Passwords are stored as salted scrypt hashes; sessions and the secrets in mail
links only as hashes, so the file (and its backup) lets nobody in. Sign-up: address, then a link in a mail,
then the password, then (unless switched off) an administrator's approval, because the terms of the weather data do not
allow everybody in. AI keys belong to each person (providers.py).

On the premises (edition.py) there may be no mail: an administrator makes the link on the screen and hands it over. Who gets one needs no
approval, and may be known by a number or a name instead of an address. People can also come in with their staff account (directory.py),
and without typing anything where the computer has signed in to the domain (sso.py).
An administrator switches each of the ways on and off (WAYS).

python -m cavok.users link ADDRESS    a link to set a new password, for when mail does not work
"""
import contextlib
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import unicodedata
from pathlib import Path

from . import OUTSIDE, mail
from .guard import Limits, Puzzle
from . import directory, sso
from .edition import onprem

ROLES = {'admin': '管理者', 'user': '利用者'}
ADDRESS = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
NUMBER = re.compile(r'[a-z0-9][a-z0-9._-]{1,62}[a-z0-9]')  # what a person is known by on the premises
PASSWORD_MIN, PASSWORD_MAX = 10, 200
SESSION_SECONDS, SEEN_SECONDS = 30 * 86400, 3600
WAYS = {'by_link': ('管理者がリンクを手渡す', True), 'by_mail': ('本人が部内メールで登録する', True), 'by_directory': ('職員アカウント（名簿）で入る', False),
        'by_sso': ('パスワードを入れずに入る（SSO）', False), 'sso_auto': ('ログイン画面を開いたら、自動で入る', True)}  # with what holds until somebody switches
LOOK_AGAIN = 3600  # seconds between two looks at who is still in the directory
LINK_SECONDS = {'register': 86400, 'reset': 3600, 'invite': 3 * 86400, 'renew': 86400}  # the last two are handed over by an administrator
_one_hash = threading.Lock()  # each hash takes 16 MB, so a burst of logins must not run side by side


def scrypt(password, salt):
    with _one_hash:
        return hashlib.scrypt(unicodedata.normalize('NFKC', password).encode(), salt=salt, n=2 ** 14, r=8, p=1)


def hashed(password):
    salt = secrets.token_bytes(16)
    return salt + scrypt(password, salt)


def matches(password, stored):
    return hmac.compare_digest(scrypt(password, stored[:16]), stored[16:])


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def text(data, key, most, message):
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value or len(value) > most:
        raise ValueError(message)
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ValueError(message) from None
    return value


def address_of(data, plain=False):
    """plain: a number or a name will do too."""
    wrong = '職員番号などのID（英数字3文字以上）か、メールアドレスを入れてください。' if plain else 'メールアドレスを正しく入れてください。'
    value = unicodedata.normalize('NFKC', text(data, 'email', 254, wrong)).strip().lower()
    if len(value) > 254 or not (ADDRESS.fullmatch(value) or plain and NUMBER.fullmatch(value)) or '..' in value:
        raise ValueError(wrong)
    return value


def password_of(data, key='password'):
    return text(data, key, PASSWORD_MAX, 'パスワードを入れてください。')


def new_password(data, email):
    password = password_of(data)
    if len(password) < PASSWORD_MIN:
        raise ValueError(f'パスワードは{PASSWORD_MIN}文字以上にしてください。')
    if password.lower() in (email, email.split('@')[0]):
        raise ValueError('メールアドレスやIDと同じパスワードは使えません。')
    return password


class Users:
    def __init__(self, path):
        self.path, self.limits, self.puzzle = str(path), Limits(), Puzzle()
        self.nobody = hashed(secrets.token_hex(8))
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            # AUTOINCREMENT: a number is never used again, because documents carry it as their owner.
            db.execute('CREATE TABLE IF NOT EXISTS user(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, role TEXT NOT NULL, '
                       "state TEXT NOT NULL CHECK(state IN ('pending','active','stopped')), password BLOB NOT NULL, created REAL NOT NULL, seen REAL)")
            if 'guided' not in [r['name'] for r in db.execute('PRAGMA table_info(user)')]:  # when the person left the guide to the AI keys
                db.execute('ALTER TABLE user ADD COLUMN guided REAL')
            if 'source' not in [r['name'] for r in db.execute('PRAGMA table_info(user)')]:
                db.execute("ALTER TABLE user ADD COLUMN source TEXT NOT NULL DEFAULT 'password'")  # or 'directory'
                db.execute('ALTER TABLE user ADD COLUMN uid TEXT')  # the directory's lasting number: a name can go to somebody else
                db.execute('ALTER TABLE user ADD COLUMN gone REAL')  # since when the directory no longer lets this person in
            db.execute('CREATE TABLE IF NOT EXISTS session(token BLOB PRIMARY KEY, user INTEGER NOT NULL, seen REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS link(token BLOB PRIMARY KEY, kind TEXT NOT NULL, email TEXT NOT NULL, created REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS setting(name TEXT PRIMARY KEY, value INTEGER NOT NULL)')

    @contextlib.contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    def empty(self):
        with self.connect() as db:
            return not db.execute('SELECT 1 FROM user LIMIT 1').fetchone()

    @staticmethod
    def _session(db, uid):
        token, now = secrets.token_urlsafe(32), time.time()
        db.execute('DELETE FROM session WHERE seen<?', (now - SESSION_SECONDS,))
        db.execute('INSERT INTO session VALUES (?,?,?)', (digest(token), uid, now))
        db.execute('UPDATE user SET seen=? WHERE id=?', (now, uid))
        return token

    @staticmethod
    def _add(db, email, role, state, password, uid=None):
        return db.execute('INSERT INTO user(email,role,state,password,created,source,uid) VALUES (?,?,?,?,?,?,?)',
                          (email, role, state, password, time.time(), 'directory' if uid else 'password', uid)).lastrowid

    # ---- the ways in ----
    @staticmethod
    def _way(db, name):
        """Whether this way is open. The cloud edition has the mail only."""
        if not onprem():
            return name == 'by_mail'
        row = db.execute('SELECT value FROM setting WHERE name=?', (name,)).fetchone()
        return bool(row['value']) if row else WAYS[name][1]

    def way(self, name):
        with self.connect() as db:
            return self._way(db, name)

    def by_mail(self):
        return mail.ready() and self.way('by_mail')

    def by_directory(self):
        return self.way('by_directory') and directory.configured()

    def by_sso(self):
        """'' while it is closed, else how the login screen begins: 'auto' or 'button'. It is a part of the staff accounts."""
        return '' if not (self.way('by_sso') and self.by_directory() and sso.configured()) else 'auto' if self.way('sso_auto') else 'button'

    def _welcome(self, db, user):
        """Whether an active person may work now: one from the directory only while that way is open and the directory still has them."""
        return user['source'] == 'password' or not user['gone'] and self._way(db, 'by_directory')

    def setup(self, data):
        """The first administrator, only while there is nobody. The proxy's password guards this, so no mail is needed."""
        email = address_of(data, onprem())
        password = hashed(new_password(data, email))
        with self.connect(write=True) as db:
            if db.execute('SELECT 1 FROM user LIMIT 1').fetchone():
                raise ValueError('最初の管理者は登録済みです。')
            return self._session(db, self._add(db, email, 'admin', 'active', password))

    # ---- sign-up and reset by mail ----
    def make_link(self, kind, email):
        return mail.link(f'{kind}={self.make_token(kind, email)}')

    def make_token(self, kind, email, alone=False):
        """alone: earlier links for this person stop working."""
        token = secrets.token_urlsafe(32)
        with self.connect() as db:
            if alone:
                db.execute('DELETE FROM link WHERE email=?', (email,))
            for each, seconds in LINK_SECONDS.items():
                db.execute('DELETE FROM link WHERE kind=? AND created<?', (each, time.time() - seconds))
            db.execute('INSERT INTO link VALUES (?,?,?,?)', (digest(token), kind, email, time.time()))
        return token

    # ---- links that an administrator hands over ----
    def invite(self, data):
        """{'link', 'email', 'hours'} for a new person. The screen puts its own address before the link: it is the one that works in this network."""
        self._by_hand()
        if not self.way('by_link'):
            raise ValueError('リンクの手渡しは、いまは使わない設定です。')
        email = address_of(data, plain=True)
        with self.connect() as db:
            if db.execute('SELECT 1 FROM user WHERE email=?', (email,)).fetchone():
                raise ValueError('この人は登録済みです。パスワードを忘れたときは、一覧の「決め直しのリンク」で作ってください。')
        return self._handed('invite', email)

    def renew(self, uid):
        """The same for somebody who has forgotten the password."""
        self._by_hand()
        with self.connect() as db:
            row = db.execute("SELECT email FROM user WHERE id=? AND state='active' AND source='password'", (uid,)).fetchone()
        if not row:
            raise ValueError('CAVOKのパスワードで入る、利用中の人だけ、決め直せます。')
        return self._handed('renew', row['email'])

    @staticmethod
    def _by_hand():
        if not onprem():
            raise ValueError('リンクの手渡しは、オンプレ版で使えます。')

    def _handed(self, kind, email):
        return {'link': f'/login#{kind}={self.make_token(kind, email, alone=True)}', 'email': email, 'hours': LINK_SECONDS[kind] // 3600}

    def ask(self, kind, data, address):
        """Sends a mail. The answer never tells whether the address is known."""
        if self.empty() or not self.by_mail():
            raise ValueError('いまは受け付けていません。管理者に連絡してください。')
        email = address_of(data)
        self.puzzle.check(data)
        self.limits.take([(('mail', address), 5, 3600), (('mail', email), 3, 3600), (('mail', kind), 60, 86400)],
                         '受け付けた回数が多いため、止めています。時間をおいて、もう一度お試しください。')
        with self.connect() as db:
            known = db.execute('SELECT state, source FROM user WHERE email=?', (email,)).fetchone()
        ignore = '\n\n心当たりがないときは、何もせずこのメールを消してください。'
        if kind == 'register' and not known:
            mail.send(email, 'CAVOKの登録の確認', f'CAVOKへの登録を受け付けました。24時間以内に次のリンクを開き、パスワードを決めてください。\n\n{self.make_link(kind, email)}{ignore}')
        elif kind == 'register':
            mail.send(email, 'CAVOKに登録済みです', f'このメールアドレスは登録済みです。次の画面からログインしてください。パスワードを忘れたときは、同じ画面で決め直せます。\n\n{mail.link("").rstrip("#")}{ignore}')
        elif known and known['state'] != 'stopped' and known['source'] == 'password':
            mail.send(email, 'CAVOKのパスワードの決め直し', f'1時間以内に次のリンクを開き、新しいパスワードを決めてください。\n\n{self.make_link(kind, email)}{ignore}')

    def finish(self, data):
        """The password chosen after opening the link: (session or None, state)."""
        token = digest(text(data, 'token', 100, 'リンクが不正です。'))
        gone = 'リンクの期限が切れたか、使用済みです。もう一度、最初からお願いします。'

        def held(db):
            row = db.execute('SELECT kind, email, created FROM link WHERE token=?', (token,)).fetchone()
            if not row or row['created'] < time.time() - LINK_SECONDS[row['kind']]:
                raise ValueError(gone)
            return row
        with self.connect() as db:
            email = held(db)['email']
        password = hashed(new_password(data, email))
        with self.connect(write=True) as db:
            kind = held(db)['kind']  # again, now that nobody else can use it
            db.execute('DELETE FROM link WHERE email=?', (email,))
            user = db.execute('SELECT id, state, source FROM user WHERE email=?', (email,)).fetchone()
            if kind in ('register', 'invite'):
                if user:
                    raise ValueError(gone)
                state = 'pending' if kind == 'register' and self._approval(db) else 'active'
                uid = self._add(db, email, 'user', state, password)
                admins = self._admins(db) if state == 'pending' else []
            else:
                if not user or user['state'] == 'stopped' or user['source'] != 'password':
                    raise ValueError(gone)
                uid, state, admins = user['id'], user['state'], []
                db.execute('UPDATE user SET password=? WHERE id=?', (password, uid))
                db.execute('DELETE FROM session WHERE user=?', (uid,))
            session = self._session(db, uid) if state == 'active' else None
        self._tell(admins, email)
        return session, state

    @staticmethod
    def _tell(admins, email):
        for to in admins if mail.ready() else ():
            mail.send(to, 'CAVOKの利用の承認待ち', f'{email} が登録しました。「設定」画面の「利用者」で、承認するか断るかを選んでください。\n\n{mail.link("").replace("/login#", "/settings")}')

    @staticmethod
    def _admins(db):
        return [r['email'] for r in db.execute("SELECT email FROM user WHERE role='admin' AND state='active' AND email LIKE '%@%'")]

    # ---- login ----
    def _enter(self, email, password, address):
        """The session of somebody with a staff account. The directory judges the password; who comes for the first time gets an entry here."""
        wanted = [(('login', address, email), 8, 900), (('login', address), 40, 900)]
        stamp = self.limits.take(wanted, 'ログインの失敗が続いたため、止めています。15分ほど待ってから、もう一度お試しください。')
        try:
            uid = directory.check(email, password)
        except directory.Failed as exc:
            self.limits.give_back(wanted, stamp)
            raise ValueError(f'{exc}管理者に連絡してください。') from None
        if not uid:
            raise ValueError('IDかパスワードが違うか、このアカウントではCAVOKを使えません。')
        self.limits.give_back(wanted, stamp)
        return self._staff(email, uid)

    def single(self, ticket, address=''):
        """The session of somebody whose computer has signed in to the domain. The ticket says who it is, the directory whether they may come in."""
        if not self.by_sso():
            raise ValueError('パスワードを入れずに入る方法は、いまは使わない設定です。IDとパスワードで入ってください。')
        wanted = [(('sso', address), 60, 900)]
        stamp = self.limits.take(wanted, '失敗が続いたため、止めています。15分ほど待つか、IDとパスワードで入ってください。')
        name = sso.person(ticket)
        try:
            uid = directory.look([name])[name]
        except directory.Failed as exc:
            self.limits.give_back(wanted, stamp)
            raise ValueError(f'{exc}管理者に連絡してください。') from None
        if not uid:
            raise ValueError(f'{name} さんのアカウントでは、CAVOKを使えません。管理者に連絡してください。')
        self.limits.give_back(wanted, stamp)
        return self._staff(name, uid)

    def _staff(self, email, uid):
        """The session of somebody whom the directory has just let in."""
        admins = []
        with self.connect(write=True) as db:
            user = db.execute('SELECT id, state, source, uid FROM user WHERE email=?', (email,)).fetchone()
            if user and user['source'] != 'directory':
                raise ValueError('このIDは、CAVOKのパスワードで登録済みです。そのパスワードで入るか、職員アカウントに変えるよう管理者に頼んでください。')
            if user and user['uid'] not in (None, uid):
                raise ValueError('このIDは、前に別の人が使っていました。管理者に連絡してください。')
            if not user:
                state = 'pending' if self._approval(db) else 'active'
                user = {'id': self._add(db, email, 'user', state, hashed(secrets.token_hex(32)), uid), 'state': state}
                db.execute('DELETE FROM link WHERE email=?', (email,))
                admins = self._admins(db) if state == 'pending' else []
            else:
                db.execute('UPDATE user SET uid=?, gone=NULL WHERE id=?', (uid, user['id']))
            session = self._session(db, user['id']) if user['state'] == 'active' else None
        self._tell(admins, email)
        if not session:
            raise ValueError('管理者の承認を待っています。承認されると、職員アカウントで入れます。' if user['state'] == 'pending' else 'この利用者は停止されています。管理者に連絡してください。')
        return session

    def look_again(self):
        """Who has left the directory is out at once, with the documents still planned. A directory that does not answer changes nothing."""
        with self.connect() as db:
            held = {r['email']: r['uid'] for r in db.execute("SELECT email, uid FROM user WHERE source='directory' AND state!='pending'")} if self._way(db, 'by_directory') else {}
        if not held or not directory.configured():
            return
        found = directory.look(list(held))
        with self.connect(write=True) as db:
            for email, uid in found.items():
                here = uid is not None and held[email] in (None, uid)
                db.execute("UPDATE user SET gone=CASE WHEN ? THEN NULL ELSE COALESCE(gone, ?) END WHERE email=? AND source='directory'", (here, time.time(), email))
                if not here:
                    db.execute('DELETE FROM session WHERE user=(SELECT id FROM user WHERE email=?)', (email,))

    def watch(self, stop):
        while True:
            try:
                self.look_again()
            except directory.Failed as exc:
                logging.warning('the directory was not asked: %s', exc)
            except Exception:
                logging.exception('directory loop')
            if stop.wait(LOOK_AGAIN):
                return

    def _check(self, email, password, stored, address):
        wanted = [(('login', address, email), 8, 900), (('login', address), 40, 900)]
        # Counted before the password is checked, so that parallel guesses cannot slip through.
        stamp = self.limits.take(wanted, 'ログインの失敗が続いたため、止めています。15分ほど待ってから、もう一度お試しください。')
        right = matches(password, stored or self.nobody)  # the same work for an unknown address
        if right and stored:
            self.limits.give_back(wanted, stamp)
            return True
        return False

    def login(self, data, address=''):
        email, password = address_of(data, plain=True), password_of(data)
        with self.connect() as db:
            row = db.execute('SELECT id, state, password, source FROM user WHERE email=?', (email,)).fetchone()
        if row['source'] == 'directory' if row else self.by_directory():
            if not self.by_directory():
                raise ValueError('職員アカウントでのログインは、いまは使わない設定です。管理者に連絡してください。')
            return self._enter(email, password, address)
        if not self._check(email, password, row and row['password'], address):
            raise ValueError(f"{'ID・メールアドレス' if onprem() else 'メールアドレス'}かパスワードが違います。")
        if row['state'] != 'active':
            raise ValueError('管理者の承認を待っています。承認されるとメールが届きます。' if row['state'] == 'pending' else 'この利用者は停止されています。管理者に連絡してください。')
        with self.connect() as db:
            return self._session(db, row['id'])

    def who(self, token):
        if not token:
            return None
        now, key = time.time(), digest(token)
        with self.connect() as db:
            row = db.execute("SELECT u.id, u.email, u.role, u.source, u.gone, s.seen FROM session s JOIN user u ON u.id=s.user WHERE s.token=? AND s.seen>? AND u.state='active'",
                             (key, now - SESSION_SECONDS)).fetchone()
            if row and not self._welcome(db, row):
                return None
            if row and row['seen'] < now - SEEN_SECONDS:
                db.execute('UPDATE session SET seen=? WHERE token=?', (now, key))
                db.execute('UPDATE user SET seen=? WHERE id=?', (now, row['id']))
        return {'id': row['id'], 'name': row['email'], 'role': row['role'], 'source': row['source']} if row else None

    def may(self, uid):
        """Whether work planned by this person goes on. Plans from before there were users have no owner."""
        with self.connect() as db:
            row = db.execute("SELECT source, gone FROM user WHERE id=? AND state='active'", (uid,)).fetchone()
            return uid is None or bool(row and self._welcome(db, row))

    def unguided(self, uid):
        """Whether this person has not yet left the guide to the AI keys (web/welcome.js)."""
        with self.connect() as db:
            return bool(db.execute('SELECT 1 FROM user WHERE id=? AND guided IS NULL', (uid,)).fetchone())

    def guided(self, uid):
        with self.connect() as db:
            db.execute('UPDATE user SET guided=? WHERE id=?', (time.time(), uid))

    def logout(self, token):
        with self.connect() as db:
            db.execute('DELETE FROM session WHERE token=?', (digest(token or ''),))

    def change_password(self, user, data, address=''):
        """The owner's own change. Every other session ends."""
        if user['source'] != 'password':
            raise ValueError('職員アカウントのパスワードは、名簿のほうで変えてください。')
        current, password = password_of(data, 'current'), new_password(data, user['name'])
        with self.connect() as db:
            stored = db.execute('SELECT password FROM user WHERE id=?', (user['id'],)).fetchone()['password']
        if not self._check(user['name'], current, stored, address):
            raise ValueError('今のパスワードが違います。')
        fresh = hashed(password)
        with self.connect(write=True) as db:
            db.execute('UPDATE user SET password=? WHERE id=?', (fresh, user['id']))
            db.execute('DELETE FROM session WHERE user=?', (user['id'],))
            db.execute('DELETE FROM link WHERE email=?', (user['name'],))
            return self._session(db, user['id'])

    # ---- the administrator's part ----
    @staticmethod
    def _approval(db):
        row = db.execute("SELECT value FROM setting WHERE name='approval'").fetchone()
        return bool(row['value']) if row else True

    def names(self):
        with self.connect() as db:
            return {r['id']: r['email'] for r in db.execute('SELECT id, email FROM user')}

    def overview(self):
        with self.connect() as db:
            listed = [dict(r) for r in db.execute("SELECT id, email, role, state, created, seen, source, gone FROM user ORDER BY state='pending' DESC, state='active' DESC, email")]
            return {'users': listed, 'roles': ROLES, 'approval': self._approval(db), 'mail': mail.status(), 'by_hand': onprem(), 'ways': {k: {'label': label, 'on': self._way(db, k)} for k, (label, _) in WAYS.items()} if onprem() else {}, 'directory': directory.configured(), 'sso': sso.status(),
                    'invited': [dict(r) for r in db.execute("SELECT email, created FROM link WHERE kind='invite' AND created>? ORDER BY created", (time.time() - LINK_SECONDS['invite'],))]}

    def change(self, uid, data, by):
        """Approve, stop, resume or give another role; refuse removes somebody who is still waiting."""
        if not isinstance(data, dict) or len(data) != 1 or not (data.get('role') in ROLES or data.get('state') in ('active', 'stopped', 'refused') or onprem() and data.get('source') in ('password', 'directory')):
            raise ValueError('変更の指定が不正です。')
        if uid == by['id']:  # so there is always an administrator left
            raise ValueError('自分の役割の変更と停止は、ほかの管理者が行います。')
        with self.connect(write=True) as db:
            # Two administrators could otherwise stop each other at the same moment.
            if not db.execute("SELECT 1 FROM user WHERE id=? AND state='active' AND role='admin'", (by['id'],)).fetchone():
                raise ValueError('管理者だけができる操作です。')
            row = db.execute('SELECT email, state, role, source FROM user WHERE id=?', (uid,)).fetchone()
            if not row:
                raise ValueError('利用者が見つかりません。')
            others = db.execute("SELECT 1 FROM user WHERE role='admin' AND state='active' AND source='password' AND id!=?", (uid,)).fetchone()
            if (row['role'], row['state'], row['source']) == ('admin', 'active', 'password') and data not in ({'role': 'admin'}, {'state': 'active'}, {'source': 'password'}) and not others:
                raise ValueError('CAVOKのパスワードで入る管理者を、1人は残してください。名簿のサーバーが止まると、誰も設定を直せなくなります。')
            if 'source' in data:
                if data['source'] == 'directory' and not (self._way(db, 'by_directory') and directory.configured()):
                    raise ValueError('先に、職員アカウントで入る方法を使えるようにしてください。')
                if data['source'] != row['source']:  # the old password is worth nothing afterwards; documents and keys stay
                    db.execute('UPDATE user SET source=?, uid=NULL, gone=NULL, password=? WHERE id=?', (data['source'], hashed(secrets.token_hex(32)), uid))
                    db.execute('DELETE FROM session WHERE user=?', (uid,))
                    db.execute('DELETE FROM link WHERE email=?', (row['email'],))
            elif data.get('state') == 'refused':
                if row['state'] != 'pending':
                    raise ValueError('承認待ちの人だけを断れます。')
                db.execute('DELETE FROM user WHERE id=?', (uid,))
                db.execute('DELETE FROM link WHERE email=?', (row['email'],))
            elif 'role' in data:
                if row['state'] != 'active':
                    raise ValueError('利用中の人だけ、役割を変えられます。')
                db.execute('UPDATE user SET role=? WHERE id=?', (data['role'], uid))
            else:
                db.execute('UPDATE user SET state=? WHERE id=?', (data['state'], uid))
                if data['state'] == 'stopped':
                    db.execute('DELETE FROM session WHERE user=?', (uid,))
                    db.execute('DELETE FROM link WHERE email=?', (row['email'],))
        if data.get('state') == 'active' and row['state'] == 'pending' and mail.ready():
            mail.send(row['email'], 'CAVOKを使えるようになりました', f'管理者が利用を承認しました。登録したメールアドレスとパスワードでログインしてください。最初に、AIを使うための設定を案内します。\n\n{OUTSIDE}\n\n{mail.link("").rstrip("#")}')

    def set(self, data):
        """Switch the approval of new people, or one of the ways in."""
        name, value = next(iter(data.items())) if isinstance(data, dict) and len(data) == 1 else (None, None)
        if not isinstance(value, bool) or name != 'approval' and not (onprem() and name in WAYS):
            raise ValueError('変更の指定が不正です。')
        if value and name == 'by_mail' and not mail.ready():
            raise ValueError('メールの送信が未設定です。サーバーの設定（CAVOK_SMTP_URL、CAVOK_MAIL_FROM、CAVOK_URL）を入れてから、使えるようにしてください。')
        if value and name == 'by_directory' and not directory.configured():
            raise ValueError('先に、職員アカウントの名簿の設定を保存してください。')
        if value and name == 'by_sso' and not sso.configured():
            raise ValueError('先に、SSOの鍵（keytab）を入れてください。')
        with self.connect() as db:
            db.execute('INSERT INTO setting VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value', (name, value))


def main(arguments):
    if len(arguments) != 2 or arguments[0] != 'link':
        sys.exit('python -m cavok.users link メールアドレス')
    users, email = Users(Path(os.environ.get('CAVOK_DATA', '/data')) / 'users.sqlite3'), arguments[1].strip().lower()
    if email not in users.names().values():
        sys.exit('そのメールアドレスの利用者はいません。')
    with users.connect() as db:
        if db.execute("SELECT 1 FROM user WHERE email=? AND source='directory'", (email,)).fetchone():
            sys.exit('この人は職員アカウントで入ります。パスワードは名簿のほうで変えてください。')
    print('1時間以内に開いてください:', users.make_link('reset', email))


if __name__ == '__main__':
    main(sys.argv[1:])
