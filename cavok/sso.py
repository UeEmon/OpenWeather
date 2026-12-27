"""Single sign-on: who has signed in to Windows (or another Kerberos domain) comes in without a password (users.py uses it on the premises).

The browser sends a ticket that the domain made for this very server (HTTP Negotiate, RFC 4559). It is judged here with the key that the
administrator of the domain wrote into a keytab file, so nothing is asked over the network; whether the person may use CAVOK is then a
question for the directory (directory.py). NTLM, the older way that a browser falls back to, is refused: it proves nothing to this server.
"""
import base64
import binascii
import logging
import os
import re
import struct
import tempfile
import threading
from pathlib import Path

LARGEST = 20000  # bytes of a keytab; one for this use has a few hundred
AES = {17, 18, 19, 20}
_lock = threading.Lock()


class Refused(ValueError):
    """The ticket does not tell who it is. why: in words for the administrator."""

    def __init__(self, why):
        super().__init__('このパソコンのサインインでは、本人を確かめられませんでした。IDとパスワードで入ってください。')
        self.why = why


def file():
    return Path(os.environ.get('CAVOK_DATA', '/data')) / 'settings' / 'sso.keytab'


def entries(raw):
    """[(principal, realm, kind of key)] of a keytab (version 2, the one that ktpass, msktutil and ktutil write)."""
    if raw[:2] != b'\x05\x02':
        raise ValueError('not a keytab')
    found, at = [], 2
    while at + 4 <= len(raw):
        size, = struct.unpack_from('>i', raw, at)
        at += 4
        if size > 0:  # else a hole that a removed key has left
            entry, here = raw[at:at + size], 2
            if len(entry) < size:
                raise ValueError('cut short')
            names = []
            for _ in range(struct.unpack_from('>H', entry)[0] + 1):  # the realm comes first
                length, = struct.unpack_from('>H', entry, here)
                names.append(entry[here + 2:here + 2 + length].decode())
                here += 2 + length
            found.append(('/'.join(names[1:]), names[0], struct.unpack_from('>H', entry, here + 9)[0]))  # after the kind of name, the time and the version
        at += abs(size)
        if size == 0:
            break
    return found


def held():
    """(the name of this server, the realm), or None."""
    try:
        name, realm, _ = entries(file().read_bytes())[0]
        return name, realm
    except FileNotFoundError:
        return None
    except (OSError, ValueError, IndexError, struct.error):
        logging.error('keytab cannot be read')
        return None


def able():
    try:
        import gssapi  # noqa: F401
        return True
    except (ImportError, OSError):  # the library of the system is missing
        return False


def configured():
    return bool(held()) and able()


def status():
    now = held()
    return {'ready': configured(), 'able': able(), 'name': now[0] if now else '', 'realm': now[1] if now else ''}


def save(data):
    """data: {'keytab': base64}; an empty one takes the key away."""
    text = data.get('keytab') if isinstance(data, dict) and len(data) == 1 else None
    if not isinstance(text, str) or len(text) > LARGEST * 4 // 3 + 4:
        raise ValueError('keytabの形式が不正です。')
    with _lock:
        if not text:
            file().unlink(missing_ok=True)
            return status()
        try:
            raw = base64.b64decode(text, validate=True)
            found = entries(raw)
        except (binascii.Error, ValueError, struct.error):
            raise ValueError('keytabのファイルとして読めません。ktpassなどで作ったファイルを選んでください。') from None
        if not found or any(not re.fullmatch(r'HTTP/[^/]+', name) for name, _, _ in found):
            raise ValueError('HTTP/サーバー名 の鍵だけを入れたkeytabを選んでください。ほかの名前の鍵は入れません。')
        if len({realm for _, realm, _ in found}) != 1:
            raise ValueError('1つのドメインの鍵だけを入れたkeytabを選んでください。')
        if not {kind for _, _, kind in found} & AES:
            raise ValueError('AESの鍵がありません。ktpassでは /crypto AES256-SHA1 を付けて作り直してください。')
        target = file()
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(target.parent, 0o700)
        part = target.with_name(target.name + '.tmp')
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as f:
            f.write(raw)
        os.replace(part, target)
    return status()


def principal(token):
    """The full name in the ticket, such as tanaka@EXAMPLE.LOCAL."""
    if token.startswith(b'NTLMSSP'):
        raise Refused('ブラウザがKerberosではなくNTLMを送りました。CAVOKをサーバー名で開いているか（IPアドレスは不可）、サーバー名のSPNが登録されているか、パソコンがドメインに参加しているかを確かめてください。')
    os.environ.setdefault('KRB5RCACHEDIR', tempfile.gettempdir())  # where used tickets are noted, so that none works twice; the rest of the container cannot be written
    import gssapi
    try:
        key = gssapi.Credentials(usage='accept', store={'keytab': str(file())})
        context = gssapi.SecurityContext(creds=key, usage='accept')
        context.step(token)
        if not context.complete or context.mech != gssapi.MechType.kerberos:
            raise Refused('ブラウザがKerberosのチケットを送りませんでした。')
        return str(context.initiator_name)
    except gssapi.exceptions.GSSError as exc:
        logging.warning('ticket refused: %s', str(exc)[:300])
        said = str(exc).lower()
        why = ('サーバーとドメインの時計がずれています。5分以内に合わせてください。' if 'skew' in said or 'not yet valid' in said else
               'チケットの期限が切れています。' if 'expired' in said else
               'チケットを開く鍵がありません。keytabを作ったあとにパスワードが変わったか、SPNが別のアカウントに付いています。keytabを作り直してください。' if 'key' in said or 'decrypt' in said else
               'チケットを受け付けられませんでした。詳しくはサーバーのログを見てください。')
        raise Refused(why) from None


def person(token):
    """The name to look for in the directory. Only this very domain: the same name in a trusted one is somebody else."""
    now, full = held(), principal(token)
    name, _, realm = full.rpartition('@')
    if not now or realm != now[1]:
        raise Refused(f'{full} は、ほかのドメインの人です。')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{1,62}[A-Za-z0-9]', name):  # as users.NUMBER; a service has a slash, a computer a dollar
        raise Refused(f'{full} は、CAVOKで使えない名前です。')
    return name.lower()
