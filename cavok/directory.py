"""The staff accounts of the organisation: Active Directory, or another directory that speaks LDAP (users.py uses it on the premises).

CAVOK looks a person up with an account of its own that may only read, and then lets the directory judge the password; it keeps neither
password of the person. The way is always encrypted and the server's certificate is checked. An administrator sets it on the settings
screen, and it lives beside the AI keys, readable only by the service user.
"""
import contextlib
import json
import logging
import os
import re
import ssl
import time
import threading
import urllib.parse
from pathlib import Path

KINDS = {'ad': 'Active Directory', 'ldap': 'そのほかのLDAP（OpenLDAPなど）'}
# What a person signs in with, what never changes or comes back for somebody else, and how a group is asked for (AD also looks into groups inside it).
NAMES = {'ad': ('sAMAccountName', 'objectGUID', 'memberOf:1.2.840.113556.1.4.1941:'), 'ldap': ('uid', 'entryUUID', 'memberOf')}
FIELDS = ('kind', 'url', 'base', 'reader', 'password', 'group', 'ca')
SECONDS = 10
DISABLED = 2  # the bit of userAccountControl
_lock = threading.Lock()


class Failed(RuntimeError):
    """The directory could not be asked, in words for the screen. It says nothing about the person."""


def file():
    return Path(os.environ.get('CAVOK_DATA', '/data')) / 'settings' / 'directory.json'


def settings():
    try:
        saved = json.loads(file().read_text(encoding='utf-8'))
        return {k: saved[k] if isinstance(saved.get(k), str) else '' for k in FIELDS}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError):
        logging.error('settings of the directory cannot be read')
    return {**dict.fromkeys(FIELDS, ''), 'kind': 'ad'}


def configured():
    now = settings()
    return bool(now['url'] and now['base'])


def status():
    now = settings()
    return {**now, 'password': bool(now['password']), 'kinds': KINDS, 'ready': configured()}


def save(data):
    """data: the fields as the screen sends them; the password of the reading account stays as it is unless one is sent."""
    if not isinstance(data, dict) or set(data) - set(FIELDS) or any(not isinstance(v, str) or len(v) > (50000 if k == 'ca' else 500) for k, v in data.items()):
        raise ValueError('名簿の設定の形式が不正です。')
    with _lock:
        now = {**settings(), **{k: v if k == 'password' else v.strip() for k, v in data.items()}}
        if now['kind'] not in KINDS:
            raise ValueError('名簿の種類の指定が不正です。')
        try:
            parts = urllib.parse.urlsplit(now['url'])
            good = parts.scheme in ('ldaps', 'ldap') and parts.hostname and parts.port != 0 and parts.path in ('', '/') and not (parts.username or parts.query or parts.fragment)
        except ValueError:
            good = False
        if not good:
            raise ValueError('名簿のサーバーは、ldaps://サーバー名 のように入れてください。')
        for key, name in (('base', '探す場所'), ('group', '使える人のグループ')):
            if (now[key] or key == 'base') and not named(now[key]):
                raise ValueError(f'{name}は、DC=example,DC=local のような名前（DN）で入れてください。')
        if bool(now['reader']) != bool(now['password']):
            raise ValueError('読み取り用のアカウントは、名前とパスワードの両方を入れてください。')
        if now['ca']:
            try:
                ssl.create_default_context(cadata=now['ca'])
            except (ssl.SSLError, ValueError):
                raise ValueError('証明書は、-----BEGIN CERTIFICATE----- から始まる文字（PEM）で貼り付けてください。') from None
        target = file()
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(target.parent, 0o700)
        part = target.with_name(target.name + '.tmp')
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
            json.dump(now, f, ensure_ascii=False)
        os.replace(part, target)
    return status()


def named(dn):
    from ldap3.core.exceptions import LDAPInvalidDnError
    from ldap3.utils.dn import parse_dn
    try:
        return bool(parse_dn(dn))
    except LDAPInvalidDnError:
        return False


@contextlib.contextmanager
def link(now, who='', password=''):
    """A connection signed in as this one, or None when the directory does not accept the password."""
    import ldap3
    from ldap3.core.exceptions import LDAPException
    parts, connection = urllib.parse.urlsplit(now['url']), None
    safe = parts.scheme == 'ldaps'
    try:
        server = ldap3.Server(parts.hostname, parts.port or (636 if safe else 389), use_ssl=safe, connect_timeout=SECONDS, get_info=ldap3.NONE,
                              tls=ldap3.Tls(validate=ssl.CERT_REQUIRED, ca_certs_data=now['ca'] or None, sni=parts.hostname))
        # No referrals: they would carry the password to another server.
        connection = ldap3.Connection(server, who or None, password or None, authentication=ldap3.SIMPLE if who else ldap3.ANONYMOUS, receive_timeout=SECONDS, auto_referrals=False, read_only=True)
        connection.open()
        if not safe:
            connection.start_tls()
        accepted = connection.bind()
        if not accepted and connection.result['description'] != 'invalidCredentials':
            raise Failed(f"名簿のサーバーが受け付けませんでした（{connection.result['description']}）。")
        yield connection if accepted else None
    except (LDAPException, OSError, ssl.SSLError) as exc:
        logging.warning('directory: %s %s', type(exc).__name__, str(exc)[:200])
        why = '証明書を確かめられません。部内の認証局の証明書が要ることがあります。' if 'certificate' in str(exc).lower() else 'サーバーが動いているかと、アドレスを確かめてください。'
        raise Failed(f'名簿のサーバーにつながりません。{why}') from exc
    finally:
        if connection:
            with contextlib.suppress(Exception):
                connection.unbind()


@contextlib.contextmanager
def reading(now):
    with link(now, now['reader'], now['password']) as connection:
        if not connection:
            raise Failed('読み取り用のアカウントを、名簿が受け付けませんでした。名前とパスワードを確かめてください。')
        yield connection


def find(connection, now, name, grouped=True):
    """{'dn', 'uid'} of the person who may come in under this name, or None. grouped=False: whether or not in the group."""
    from ldap3.utils.conv import escape_filter_chars as plain
    login, lasting, member = NAMES[now['kind']]
    asked = f'({login}={plain(name)})' + (f"({member}={plain(now['group'])})" if now['group'] and grouped else '')
    if now['kind'] == 'ad':
        asked += '(objectCategory=person)(objectClass=user)'
    done = connection.search(now['base'], f'(&{asked})', attributes=[login, lasting, 'userAccountControl', 'accountExpires', 'nsAccountLock'])
    if not done and connection.result['description'] not in ('success', 'noSuchObject'):
        raise Failed(f"名簿で探せませんでした（{connection.result['description']}）。")
    if connection.result['description'] == 'noSuchObject':
        raise Failed('名簿に「探す場所」がありません。設定を確かめてください。')
    found = [e for e in connection.response or [] if e['type'] == 'searchResEntry']
    if len(found) != 1:  # nobody, or a name that does not tell who
        return None
    held = {k.lower(): v for k, v in found[0]['raw_attributes'].items()}
    first = lambda key: (held.get(key.lower()) or [b''])[0]
    number = lambda key: int(first(key)) if re.fullmatch(rb'-?\d{1,20}', first(key)) else 0
    ends = number('accountExpires')  # in 100 ns since 1601; 0 and the greatest number mean never
    if number('userAccountControl') & DISABLED or first('nsAccountLock').lower() == b'true' or 0 < ends < 2 ** 63 - 1 and ends / 1e7 - 11644473600 < time.time():
        return None
    if not first(lasting):
        raise Failed(f'名簿が {lasting} を見せないため、人を確かめられません。読み取り用のアカウントの権限を確かめてください。')
    return {'dn': found[0]['dn'], 'uid': first(lasting).hex()}


def check(name, password):
    """The lasting number of the person when the name and the password are right, else None."""
    if not password:  # a directory takes a name without a password for a visit without a name, and says yes
        return None
    now = settings()
    with reading(now) as connection:
        person = find(connection, now, name)
    if not person:
        return None
    with link(now, person['dn'], password) as own:
        return person['uid'] if own else None


def look(names):
    """{name: lasting number, or None for who is gone, disabled or out of the group}."""
    now = settings()
    with reading(now) as connection:
        return {name: (find(connection, now, name) or {}).get('uid') for name in names}


def attempt(name):
    """In words, whether the settings work and what they say about this name. No password is needed."""
    now = settings()
    if not configured():
        raise ValueError('先に、名簿の設定を保存してください。')
    with reading(now) as connection:
        if find(connection, now, name):
            return True, f'つながりました。{name} さんは、職員アカウントで入れます。'
        if now['group'] and find(connection, now, name, grouped=False):
            return False, f'つながりました。{name} さんは名簿にいますが、使える人のグループに入っていません。'
    return False, f'つながりました。{name} さんは、名簿にいないか、止められています。'
