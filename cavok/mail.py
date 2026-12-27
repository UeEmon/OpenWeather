"""Mail for sign-up and password reset, over SMTP with TLS.

CAVOK_SMTP_URL   smtp://user:password@host:587 (STARTTLS) or smtps://…:465; user and password URL-encoded
CAVOK_MAIL_FROM  "CAVOK <noreply@example.com>"
CAVOK_URL        https://… the address in the links, fixed here so that a forged Host header cannot change them
"""
import logging
import os
import queue
import smtplib
import ssl
import threading
import time
import urllib.parse
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

_waiting, _start, _last = queue.Queue(maxsize=100), threading.Lock(), {'at': None, 'error': None}
_worker = None


def ready():
    return all(os.environ.get(k) for k in ('CAVOK_SMTP_URL', 'CAVOK_MAIL_FROM', 'CAVOK_URL'))


def status():
    return {'ready': ready(), **_last}


def link(fragment):
    # After #, so the secret never reaches a server log or another site.
    return os.environ.get('CAVOK_URL', 'http://localhost:3000').rstrip('/') + '/login#' + fragment


def deliver(to, subject, body):
    url = urllib.parse.urlsplit(os.environ['CAVOK_SMTP_URL'])
    if url.scheme not in ('smtp', 'smtps') or not url.hostname:
        raise ValueError('CAVOK_SMTP_URL')
    sender = os.environ['CAVOK_MAIL_FROM']
    message = EmailMessage()
    message['From'], message['To'], message['Subject'], message['Date'] = sender, to, subject, formatdate()
    message['Message-ID'] = make_msgid(domain=parseaddr(sender)[1].rpartition('@')[2] or None)
    message['Auto-Submitted'] = 'auto-generated'
    message.set_content(body)
    safe = ssl.create_default_context()
    with (smtplib.SMTP_SSL(url.hostname, url.port or 465, timeout=20, context=safe) if url.scheme == 'smtps' else smtplib.SMTP(url.hostname, url.port or 587, timeout=20)) as smtp:
        if url.scheme == 'smtp':
            smtp.starttls(context=safe)
        if url.username:
            smtp.login(urllib.parse.unquote(url.username), urllib.parse.unquote(url.password or ''))
        smtp.send_message(message)


def _work():
    while True:
        to, subject, body = _waiting.get()
        try:
            deliver(to, subject, body)
            _last.update(at=time.time(), error=None)
        except Exception as exc:  # the address is personal, so only the kind of error is logged
            logging.error('mail failed: %s', type(exc).__name__)
            _last.update(at=time.time(), error=type(exc).__name__)


def send(to, subject, body):
    """In the background: the answer on the screen takes the same time whether a mail goes out or not. Who is known by a number (users.py) gets none."""
    global _worker
    if '@' not in to:
        return
    with _start:
        if _worker is None:
            _worker = threading.Thread(target=_work, daemon=True)
            _worker.start()
    try:
        _waiting.put_nowait((to, subject, body + '\n\n--\nCAVOK 航空気象ブリーフィング\nこのメールは自動で送っています。\n'))
    except queue.Full:
        logging.error('mail failed: queue full')
