"""Part of a donation comes back to the donor as an allowance for AI, paid with the operator's keys.

GitHub reports each sponsorship to the webhook, signed with a secret. What is kept: the donor's GitHub id and login, the
amount and the state; payment details stay with GitHub. An administrator sets the share that comes back. It holds for the
donations made while it is set. Without the secret of the webhook nothing is taken in, and the screens promise nothing.
A user shows that a GitHub account is theirs by a code in its public profile. Amounts are US dollars, as GitHub and the
AI companies count them.

SenroLab, by the same operator, returns a share of the same donations. A donor uses it at one of the two: at SenroLab until
they choose CAVOK here. Each change is told to SenroLab, and the two exchange what was used, so that nobody uses it twice.
"""
import calendar
import contextlib
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .guard import Limits

DAY = 86400
# As at SenroLab, by the same operator: three quarters come back, a month at a time or for 30 days after a single donation.
RATE, ONCE = 75, 30 * DAY
LOGIN = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}')
DELIVERY = re.compile(r'[0-9A-Fa-f-]{8,64}')
MOST_CENTS = 1200000  # GitHub's own limit for one sponsorship; more is a mistake
GOING = ('active', 'pending_cancellation')
BACK = 62 * DAY  # how far back the two sites tell each other what was used: longer than any allowance lasts


class Forged(ValueError):
    """Not signed by GitHub."""


def secret():
    return os.environ.get('CAVOK_SPONSORS_WEBHOOK_SECRET', '').strip()


def partner():
    """(address, secret) for telling SenroLab, or None."""
    url, key = os.environ.get('CAVOK_SENROLAB_URL', '').strip().rstrip('/') or 'https://www.senrolab.com', os.environ.get('CAVOK_SENROLAB_SECRET', '').strip()
    return (url, key) if key and re.fullmatch(r'https://[^\s/]+', url) else None


def ready():
    return bool(secret() and partner())


def tell(message):
    """Tell SenroLab where a donor uses the share. Returns what was used there: [(at, usd)]."""
    url, key = partner()
    raw = json.dumps(message).encode()
    request = urllib.request.Request(url + '/api/sponsors/cavok', raw, {'Content-Type': 'application/json', 'User-Agent': 'CAVOK',
                                                                       'X-Cavok-Signature-256': 'sha256=' + hmac.new(key.encode(), raw, hashlib.sha256).hexdigest()})
    with urllib.request.urlopen(request, timeout=20) as answer:
        found = json.loads(answer.read(1000000))
    return [(dt.datetime.fromisoformat(u['at'].replace('Z', '+00:00')).timestamp(), float(u['usd'])) for u in found['uses']]


def stamp(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def signed(raw, header):
    wanted = 'sha256=' + hmac.new(secret().encode(), raw, hashlib.sha256).hexdigest()
    if not secret() or not hmac.compare_digest(wanted.encode(), (header or '').encode('utf-8', 'replace')):
        raise Forged('署名が一致しません。')


def cycle_at(began, n):
    """The start of month n of a monthly sponsorship: the same day of the month, or its last day."""
    first = dt.datetime.fromtimestamp(began, dt.timezone.utc)
    month = first.month - 1 + n
    year, month = first.year + month // 12, month % 12 + 1
    return first.replace(year=year, month=month, day=min(first.day, calendar.monthrange(year, month)[1])).timestamp()


def moment(text, other):
    try:
        found = dt.datetime.fromisoformat(text.replace('Z', '+00:00'))
        return found.timestamp() if found.tzinfo else other
    except (AttributeError, ValueError):
        return other


def left(grants, uses, now, there=()):
    """(what is left, [(it ends at, how much)]). grants: [(at, expires, usd)], uses: [(at, usd)], there: the same at SenroLab.

    What ends first is used first. A job that cost more than was left is made up for by the next grant, but not one at SenroLab,
    which may know of donations that CAVOK does not.
    """
    lots, debt = [], 0
    for at, _, what, expires, usd in sorted([(at, 0, 'grant', expires, usd) for at, expires, usd in grants] + [(at, 1, 'use', None, usd) for at, usd in uses] + [(at, 1, 'there', None, usd) for at, usd in there], key=lambda e: e[:2]):
        if what == 'grant':
            paid = min(debt, usd)
            debt -= paid
            lots.append([expires, usd - paid])
            continue
        for lot in sorted(lots):  # the same lists, in another order
            if lot[0] > at:
                taken = min(lot[1], usd)
                usd -= taken
                lot[1] -= taken
        debt += usd if what == 'use' else 0
    alive = sorted((expires, usd) for expires, usd in lots if expires > now and usd > 1e-9)
    return sum(usd for _, usd in alive) - debt, alive


def profile(login):
    """The public profile of a GitHub account, without a login of ours."""
    request = urllib.request.Request(f'https://api.github.com/users/{login}', headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'CAVOK'})
    with urllib.request.urlopen(request, timeout=15) as answer:
        return json.loads(answer.read(200000))


class Sponsors:
    def __init__(self, path):
        self.path, self.limits, self.lock = str(path), Limits(), threading.RLock()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS setting(name TEXT PRIMARY KEY, value INTEGER NOT NULL)')
            # first: the first month that may count, because GitHub tells of old sponsorships too when something about them changes
            db.execute('CREATE TABLE IF NOT EXISTS sponsorship(node TEXT PRIMARY KEY, sponsor INTEGER NOT NULL, login TEXT NOT NULL, cents INTEGER NOT NULL, one_time INTEGER NOT NULL, '
                       'state TEXT NOT NULL, created REAL NOT NULL, first INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS event(delivery TEXT PRIMARY KEY, at REAL NOT NULL, action TEXT NOT NULL, node TEXT NOT NULL, cents INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS share(node TEXT NOT NULL, cycle INTEGER NOT NULL, sponsor INTEGER NOT NULL, at REAL NOT NULL, expires REAL NOT NULL, cents INTEGER NOT NULL, '
                       'rate INTEGER NOT NULL, usd REAL NOT NULL, PRIMARY KEY(node, cycle))')
            db.execute('CREATE TABLE IF NOT EXISTS used(id INTEGER PRIMARY KEY, sponsor INTEGER NOT NULL, person INTEGER, did TEXT, at REAL NOT NULL, usd REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS account(person INTEGER PRIMARY KEY, login TEXT NOT NULL, code TEXT NOT NULL, sponsor INTEGER UNIQUE, '
                       "home TEXT NOT NULL DEFAULT 'senrolab')")  # or cavok; leaving: no longer here, but SenroLab may not know yet
            db.execute('CREATE TABLE IF NOT EXISTS there(sponsor INTEGER NOT NULL, at REAL NOT NULL, usd REAL NOT NULL)')

    @contextlib.contextmanager
    def connect(self):
        """One at a time, so that nobody reads between two steps of a change."""
        with self.lock:
            db = sqlite3.connect(self.path, timeout=10)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    yield db
            finally:
                db.close()

    # ---- the share ----
    @staticmethod
    def _rate(db):
        row = db.execute("SELECT value FROM setting WHERE name='rate'").fetchone()
        return row['value'] if row else RATE

    def promised(self):
        """The share to tell people about: 0 until GitHub can report donations."""
        with self.connect() as db:
            return self._rate(db) if ready() else 0

    def set_rate(self, data, now=None):
        rate = data.get('rate') if isinstance(data, dict) and set(data) == {'rate'} else None
        if isinstance(rate, bool) or not isinstance(rate, int) or not 0 <= rate <= 100:
            raise ValueError('還元率は0〜100の整数で入れてください。')
        with self.connect() as db:
            self._settle(db, now or time.time())  # what came before keeps the old share
            db.execute("INSERT INTO setting VALUES ('rate',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (rate,))

    # ---- donations ----
    def take(self, delivery, event, now=None):
        """One signed `sponsorship` event. Returns what became of it."""
        now = now or time.time()
        data = event.get('sponsorship') if isinstance(event, dict) else None
        if not isinstance(data, dict) or not isinstance(event.get('action'), str) or not DELIVERY.fullmatch(delivery or ''):
            return 'ignored'
        action, node, who, tier = event['action'], data.get('node_id'), data.get('sponsor'), data.get('tier')
        who, tier = who if isinstance(who, dict) else {}, tier if isinstance(tier, dict) else {}
        sponsor, login, cents = who.get('id'), who.get('login'), tier.get('monthly_price_in_cents')
        if not isinstance(node, str) or type(sponsor) is not int or not isinstance(login, str) or not LOGIN.fullmatch(login) or type(cents) is not int or not 0 <= cents <= MOST_CENTS:
            return 'ignored'
        one_time, created = bool(tier.get('is_one_time')), min(now, moment(data.get('created_at'), now))
        with self.connect() as db:
            if not db.execute('INSERT OR IGNORE INTO event VALUES (?,?,?,?,?)', (delivery, now, action, node, cents)).rowcount:
                return 'duplicate'
            self._settle(db, now)  # the months before this change count as they were
            old = db.execute('SELECT * FROM sponsorship WHERE node=?', (node,)).fetchone()
            state = {'cancelled': 'cancelled', 'pending_cancellation': 'pending_cancellation'}.get(action, 'active')
            if old and action != 'created' and (old['state'] == 'cancelled' or old['state'] == 'pending_cancellation' and action == 'edited'):
                state = old['state']  # deliveries can come late or out of order
            if old and action == 'created' and created != old['created']:  # the same donor again: the earlier one is over
                kept = f"{node}/{old['created']:.0f}"
                db.execute("UPDATE sponsorship SET node=?, state=CASE one_time WHEN 1 THEN state ELSE 'cancelled' END WHERE node=?", (kept, node))
                db.execute('UPDATE share SET node=? WHERE node=?', (kept, node))
                old = None
            later = lambda: next(n for n in range(10000) if cycle_at(created, n) > now)
            if old:
                db.execute('UPDATE sponsorship SET login=?, cents=?, state=? WHERE node=?', (login, cents, state, node))
                if old['state'] == 'cancelled' and state != 'cancelled' and not one_time:  # not for the months in between
                    db.execute('UPDATE sponsorship SET first=? WHERE node=?', (later(), node))
            else:
                first = 0 if action == 'created' else None if one_time else later()
                db.execute('INSERT INTO sponsorship(node,sponsor,login,cents,one_time,state,created,first) VALUES (?,?,?,?,?,?,?,?)', (node, sponsor, login, cents, one_time, state, created, first))
            self._settle(db, now)
        return action

    def _settle(self, db, now):
        """Give each month of the running sponsorships its share. GitHub does not tell when a month is paid again."""
        rate = self._rate(db)
        for s in db.execute(f"SELECT * FROM sponsorship WHERE first IS NOT NULL AND state IN {GOING}").fetchall():
            done = db.execute('SELECT MAX(cycle) FROM share WHERE node=?', (s['node'],)).fetchone()[0]
            n = s['first'] if done is None else max(s['first'], done + 1)
            while (n == 0 or not s['one_time']) and (at := cycle_at(s['created'], n)) <= now:
                db.execute('INSERT INTO share VALUES (?,?,?,?,?,?,?,?)', (s['node'], n, s['sponsor'], at, at + ONCE if s['one_time'] else cycle_at(s['created'], n + 1), s['cents'], rate, s['cents'] * rate / 10000))
                n += 1

    # ---- the allowance ----
    def _left(self, db, sponsor, now):
        rows = lambda what: [tuple(r) for r in db.execute(what, (sponsor,))]
        return left(rows('SELECT at, expires, usd FROM share WHERE sponsor=? AND usd>0'), rows('SELECT at, usd FROM used WHERE sponsor=?'), now, rows('SELECT at, usd FROM there WHERE sponsor=?'))

    def purse(self, person, now=None):
        """(the GitHub id whose allowance this person may use, US dollars left), or (None, 0)."""
        now = now or time.time()
        with self.connect() as db:
            row = db.execute("SELECT sponsor FROM account WHERE person=? AND sponsor IS NOT NULL AND home='cavok'", (person,)).fetchone()
            if not row:
                return None, 0
            self._settle(db, now)
            usd = self._left(db, row['sponsor'], now)[0]
            return (row['sponsor'], usd) if usd > 0 else (None, 0)

    def use(self, sponsor, person, did, usd, now=None):
        with self.connect() as db:
            db.execute('INSERT INTO used(sponsor,person,did,at,usd) VALUES (?,?,?,?,?)', (sponsor, person, did, now or time.time(), usd))

    # ---- here or at SenroLab ----
    def _linked(self, db, person):
        row = db.execute('SELECT login, sponsor, home FROM account WHERE person=? AND sponsor IS NOT NULL', (person,)).fetchone()
        if not row:
            raise ValueError('先にGitHubアカウントを結び付けてください。')
        if not ready():
            raise ValueError('寄付の還元は、まだ始まっていません。')
        return row

    def _tell(self, row, to, uses, say):
        try:
            return say({'sponsor': row['sponsor'], 'login': row['login'], 'to': to, 'at': stamp(time.time()), 'uses': uses})
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logging.warning('SenroLab was not told of %s: %s', row['sponsor'], type(exc).__name__)
            raise ValueError('SenroLabに伝えられませんでした。時間をおいて、もう一度お試しください。') from None

    def come(self, person, say=tell):
        """Use the share here. SenroLab stops first, so that it is never open at both."""
        with self.connect() as db:
            row = self._linked(db, person)
        if row['home'] == 'cavok':
            return
        there = self._tell(row, 'cavok', [], say)
        with self.connect() as db:
            db.execute('DELETE FROM there WHERE sponsor=?', (row['sponsor'],))
            db.executemany('INSERT INTO there VALUES (?,?,?)', [(row['sponsor'], at, usd) for at, usd in there])
            db.execute("UPDATE account SET home='cavok' WHERE person=? AND sponsor=?", (person, row['sponsor']))

    def leave(self, person):
        """Stop using the share here. `left_for_good` then tells SenroLab."""
        with self.connect() as db:
            if self._linked(db, person)['home'] == 'cavok':
                db.execute("UPDATE account SET home='leaving' WHERE person=?", (person,))

    def left_for_good(self, person, say=tell):
        with self.connect() as db:
            row = self._linked(db, person)
            hours = db.execute('SELECT MAX(at) AS at, SUM(usd) AS usd FROM used WHERE sponsor=? AND at>? GROUP BY CAST(at/3600 AS INTEGER) ORDER BY 1', (row['sponsor'], time.time() - BACK)).fetchall()
        if row['home'] == 'leaving':
            self._tell(row, 'senrolab', [{'at': stamp(u['at']), 'usd': u['usd']} for u in hours], say)
            with self.connect() as db:
                db.execute("UPDATE account SET home='senrolab' WHERE person=? AND home='leaving'", (person,))

    # ---- whose GitHub account ----
    def claim(self, person, data):
        login = data.get('login') if isinstance(data, dict) else None
        login = login.strip().lstrip('@') if isinstance(login, str) else ''
        if not LOGIN.fullmatch(login):
            raise ValueError('GitHubのユーザー名を入れてください。')
        with self.connect() as db:
            if db.execute('SELECT 1 FROM account WHERE person=? AND sponsor IS NOT NULL', (person,)).fetchone():
                raise ValueError('結び付け済みです。変えるときは、先に解除してください。')
            db.execute('INSERT INTO account(person,login,code) VALUES (?,?,?) ON CONFLICT(person) DO UPDATE SET login=excluded.login, code=excluded.code', (person, login, 'cavok-' + secrets.token_hex(6)))

    def prove(self, person, get=profile):
        with self.connect() as db:
            row = db.execute('SELECT login, code FROM account WHERE person=? AND sponsor IS NULL', (person,)).fetchone()
        if not row:
            raise ValueError('先にGitHubのユーザー名を入れてください。')
        self.limits.take([(('prove', person), 10, 3600), (('prove',), 40, 3600)], '確かめた回数が多いため、止めています。1時間ほどあとに、もう一度お試しください。')
        try:
            found = get(row['login'])
        except urllib.error.HTTPError as exc:
            raise ValueError('そのGitHubのユーザー名は見つかりません。' if exc.code == 404 else 'GitHubに確かめられませんでした。時間をおいて、もう一度お試しください。') from None
        except (OSError, ValueError):
            raise ValueError('GitHubに確かめられませんでした。時間をおいて、もう一度お試しください。') from None
        if not isinstance(found, dict) or type(found.get('id')) is not int or row['code'] not in (found.get('bio') or ''):
            raise ValueError('GitHubのプロフィールのBioに、確認の文字が見つかりません。保存してから1分ほど待って、もう一度押してください。')
        with self.connect() as db:
            if db.execute('SELECT 1 FROM account WHERE sponsor=?', (found['id'],)).fetchone():
                raise ValueError('このGitHubアカウントは、ほかの利用者に結び付いています。管理者に連絡してください。')
            if not db.execute('UPDATE account SET sponsor=? WHERE person=? AND code=? AND sponsor IS NULL', (found['id'], person, row['code'])).rowcount:
                raise ValueError('もう一度、最初からお願いします。')
        logging.info('GitHub account linked by %s', person)

    def forget(self, person):
        with self.connect() as db:
            if not db.execute("DELETE FROM account WHERE person=? AND home='senrolab'", (person,)).rowcount and db.execute('SELECT 1 FROM account WHERE person=?', (person,)).fetchone():
                raise ValueError('先に、還元を使う場所をSenroLabに戻してください。')

    # ---- for the screens ----
    def mine(self, person, now=None):
        now = now or time.time()
        with self.connect() as db:
            self._settle(db, now)
            account = db.execute('SELECT login, code, sponsor, home FROM account WHERE person=?', (person,)).fetchone()
            out = {'rate': self._rate(db), 'ready': ready(), 'days': ONCE // DAY, 'account': account and {'login': account['login'], 'code': None if account['sponsor'] else account['code'], 'linked': bool(account['sponsor']), 'home': account['home']}}
            if account and account['sponsor'] and account['home'] == 'cavok':
                usd, lots = self._left(db, account['sponsor'], now)
                out.update(left=max(0, usd), lots=[{'expires': e, 'usd': v} for e, v in lots],
                           donations=[dict(r) for r in db.execute('SELECT at, cents, rate, usd FROM share WHERE sponsor=? ORDER BY at DESC LIMIT 24', (account['sponsor'],))])
            return out

    def overview(self, names, now=None):
        """For administrators: the share, and what it comes to for each donor."""
        now = now or time.time()
        with self.connect() as db:
            self._settle(db, now)
            people = {r['sponsor']: (names.get(r['person']), r['home']) for r in db.execute('SELECT person, sponsor, home FROM account WHERE sponsor IS NOT NULL')}
            donors = {}
            for s in db.execute('SELECT * FROM sponsorship ORDER BY created DESC'):
                donors.setdefault(s['sponsor'], {'login': s['login'], 'person': people.get(s['sponsor'], (None,))[0], 'home': people.get(s['sponsor'], (None, 'senrolab'))[1], 'going': []})['going'].append(
                    {'cents': s['cents'], 'one_time': bool(s['one_time']), 'state': s['state'], 'created': s['created']})
            for sponsor, d in donors.items():
                total = lambda table: db.execute(f'SELECT COALESCE(SUM(usd),0) FROM {table} WHERE sponsor=?', (sponsor,)).fetchone()[0]
                d.update(given=total('share'), used=total('used'), left=max(0, self._left(db, sponsor, now)[0]))
            return {'rate': self._rate(db), 'days': ONCE // DAY, 'ready': ready(), 'donors': list(donors.values())}
