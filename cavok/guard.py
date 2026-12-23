"""Keeps bots away from sign-up and password reset, without an outside service.

The browser works on a small puzzle (about a second), each puzzle counts once, a field that people do not
see must stay empty, and the number of mails is limited per sender, per address and in total.
"""
import hashlib
import hmac
import secrets
import threading
import time

BITS = 16          # about 65,000 hashes
YOUNGEST, OLDEST = 2, 600  # seconds between opening the form and sending it


class Busy(ValueError):
    """Too many tries."""


class Limits:
    """Counts per key in a sliding window, in memory."""

    def __init__(self):
        self.seen, self.lock = {}, threading.Lock()

    def take(self, wanted, message):
        """wanted: (key, most, seconds). Counts all of them, or none when one is full."""
        now = time.time()
        with self.lock:
            self.seen = {k: left for k, (seconds, v) in self.seen.items() if (left := (seconds, [t for t in v if t > now - seconds]))[1]}
            if any(len(self.seen.get(key, (0, ()))[1]) >= most for key, most, _ in wanted):
                raise Busy(message)
            for key, _, seconds in wanted:
                self.seen.setdefault(key, (seconds, []))[1].append(now)
        return now

    def give_back(self, wanted, stamp):
        with self.lock:
            for key, *_ in wanted:
                if stamp in self.seen.get(key, (0, ()))[1]:
                    self.seen[key][1].remove(stamp)


class Puzzle:
    def __init__(self):
        self.secret, self.used, self.lock = secrets.token_bytes(32), {}, threading.Lock()

    def sign(self, text):
        return hmac.new(self.secret, text.encode(), 'sha256').hexdigest()

    def new(self):
        text = f'{int(time.time())}.{secrets.token_hex(12)}'
        return {'challenge': f'{text}.{self.sign(text)}', 'bits': BITS, 'wait': YOUNGEST}

    def check(self, data):
        challenge, answer = data.get('challenge'), data.get('answer')
        if data.get('website') or not isinstance(challenge, str) or not isinstance(answer, str) or len(challenge) > 200 or len(answer) > 20:
            raise ValueError('送信を確かめられませんでした。画面を読み込み直してください。')
        text, _, signature = challenge.rpartition('.')
        now = time.time()
        if not hmac.compare_digest(self.sign(text).encode(), signature.encode()) or not YOUNGEST - 1 <= now - int(text.split('.')[0]) <= OLDEST:
            raise ValueError('画面を開いてから時間がたったため、確かめられませんでした。もう一度送ってください。')
        if int.from_bytes(hashlib.sha256(f'{challenge}:{answer}'.encode()).digest(), 'big') >> (256 - BITS):
            raise ValueError('送信を確かめられませんでした。画面を読み込み直してください。')
        with self.lock:
            self.used = {k: t for k, t in self.used.items() if t > now - OLDEST - 10}
            if challenge in self.used:
                raise ValueError('同じ確認は一度しか使えません。もう一度送ってください。')
            self.used[challenge] = now
