"""What the AIs cost: an estimate before a document is made, and a book of what was really used.

The book has its own SQLite file, because documents are removed after a while. It counts for the person whose keys
paid. The tokens are those the services reported; the money is worked out here from the published prices.
"""
import contextlib
import datetime as dt
import os
import re
import sqlite3
import time
from pathlib import Path

from . import inhouse, providers
from .feedback import flight_name
from .taf import JST

YEN = float(os.environ.get('CAVOK_YEN') or 162)  # for one US dollar
CHECKED = '2026-12-25'  # when the prices below were last looked up
BATCH = 0.5  # all three services
# US dollars for a million tokens: (from which day, input, read again from the cache, stored in the cache, output).
# Gemini's price for what is read again could not be confirmed, so it counts in full.
PRICES = {
    'claude-opus-5-6': [('', 4, 0.2, 5, 20)], 'claude-opus-5-5': [('', 4, 0.2, 5, 20)],
    'claude-opus-5': [('', 5, 0.5, 6.25, 25)], 'claude-opus-4-8': [('', 5, 0.5, 6.25, 25)],
    'claude-sonnet-5-6': [('', 2, 0.1, 2.5, 10)], 'claude-sonnet-5-5': [('', 2, 0.1, 2.5, 10)],
    'gpt-6.1-sol': [('', 2, 0.1, 2.5, 10)], 'gpt-6.1-terra': [('', 1, 0.05, 1.25, 5)], 'gpt-5.5': [('', 5, 0.5, 5, 30)],
    'gemini-3.8-flash': [('', 0.75, 0.75, 0.75, 3.75), ('2027-01-01', 1.5, 1.5, 1.5, 7.5)],
    'gemini-3.8-flash-tts': [('', 0.5, 0.5, 0.5, 9), ('2027-01-01', 1, 1, 1, 18)],
}
SPEECH_MINUTE = {'gpt-4o-mini-tts': 0.015}  # this service does not report tokens


def price(model, day=None):
    day = day or dt.datetime.now(JST).date().isoformat()
    rows = PRICES.get(re.sub(r'-(\d{4}-\d\d-\d\d|\d{8})$', '', model), [])
    return next((r[1:] for r in reversed(rows) if r[0] <= day), None)


def dollars(call, day=None):
    """The cost of one call as providers tells it, or None for a model without a known price."""
    if call.get('usd') is not None:  # told with the answer
        return call['usd']
    if call.get('seconds'):
        rate = SPEECH_MINUTE.get(call['model'])
        return rate and rate * call['seconds'] / 60
    if not (rates := price(call['model'], day)):
        return None
    fresh, again, store, out = rates
    plain = call['input'] - call['cached'] - call['written']
    return (plain * fresh + call['cached'] * again + call['written'] * store + call['output'] * out) / 1e6 * (BATCH if call.get('batch') else 1)


# An estimate from what documents of each kind were measured to send. Text in OpenAI's tokens, the pictures as Claude counts them, and their number.
SENT = {'': (25500, 40800, 21), 'detail': (4800, 2500, 1), 'return': (8000, 14900, 6), 'helicopter': (2500, 0, 2)}
CLAUDE_TEXT, PICTURE = 1.4, {'openai': 2200, 'gemini': 1120}
WRITTEN, PART, CHECKED_TEXT, REPORT = 8500, 1300, 10000, 100
THINKING, CHECK_THINKING = {'high': 15000, 'standard': 8000, 'light': 4500}, 5000


def shape(body):
    return [k for k, on in (('detail', body.get('detail')), ('return', body.get('return') is not None), ('helicopter', body.get('aircraft') == 'helicopter')) if on]


METHOD = '4'  # another number when documents begin to be made in another way, so that older ones no longer count for the estimate


def kind(ai, body):
    return '/'.join([METHOD, ai['writer'], ai['checker'], ai.get('quality') or 'standard', '+'.join(shape(body))])


def kind_of(status):
    """One that only brings an earlier document up to date is no example for the next estimate."""
    return kind(status['ai'], status['request']) + ('/since' if status.get('since') else '')


def guess(ai, body, batch, flex=False):
    """flex: with the slower service where there is one. (US dollars without a revision, with as many as the quality allows), or None for a model without a known price."""
    writer, checker, quality = ai['writer'], ai['checker'], ai.get('quality') or 'standard'
    if writer == inhouse.NAME:  # and so is the checker
        return 0, 0
    parts = ['', *shape(body)]
    rows = [SENT[k] for k in parts]
    text, pixels, pictures = (sum(r[i] for r in rows) for i in range(3))
    kept = checker != 'none' and not batch  # the beginning is marked to be read again

    def call(provider, model, more, out, thinking, cached=False, written=False):
        if provider == inhouse.NAME:
            return 0
        size = CLAUDE_TEXT if provider == 'claude' else 1
        common = text * size + (pixels if provider == 'claude' else pictures * PICTURE[provider])
        return dollars({'model': model, 'input': common + more * size, 'cached': common if cached else 0, 'written': common if written else 0,
                        'output': out * size + thinking, 'batch': batch or flex and provider in providers.FLEX})
    how, checks = providers.writing(writer, quality), checker != 'none' and (providers.checking(checker).get('model') or providers.usual(checker))
    model, thinking = how.get('model') or providers.usual(writer), THINKING['standard' if 'model' in how else quality]
    check = lambda again: call(checker, checks, CHECKED_TEXT, REPORT, CHECK_THINKING, cached=again and kept, written=not again and kept and checker != 'gemini') if checker != 'none' else 0
    first = [call(writer, model, 0, WRITTEN, thinking, written=kept and writer != 'gemini'), check(False)]
    again = [call(writer, model, WRITTEN, PART, thinking / 2, cached=kept), check(True)] if checker != 'none' else [0]
    if None in first:
        return None
    return sum(first), sum(first) + sum(again) * providers.QUALITY[quality].get('revisions', 1)


def alone():
    """{AI: yen, from and to, for the text of one usual document when only this AI is used; through OpenRouter two are}, None without a known price."""
    costs = {k: guess({'writer': k, 'checker': k}, {}, False) for k in providers.KEYS}
    costs[providers.router.NAME] = guess({'writer': 'claude', 'checker': 'openai'}, {}, False)  # the usual pair
    return {k: cost and [usd * YEN for usd in cost] for k, cost in costs.items()}


FILM = {'short': (3000, 640, 120), 'standard': (6000, 1550, 280)}  # text sent, text written, seconds of speech
FILM_THINKING, SPEECH_TOKENS = 2500, 25  # a second


def guess_film(ai, film):
    """The same for a video: with the first script accepted, and with a second one."""
    text, out, seconds = FILM[film['length']]
    writer, checker = ai['writer'], ai['checker']

    def call(provider, model, more, written):
        if provider == inhouse.NAME:
            return 0
        size = CLAUDE_TEXT if provider == 'claude' else 1
        return dollars({'model': model, 'input': (text + more) * size, 'cached': 0, 'written': 0, 'output': written * size + FILM_THINKING})
    speech = 0
    if film['voice'] in providers.TTS_MODELS:  # the spare voice costs nothing
        model = providers.TTS_MODELS[film['voice']]
        speech = dollars({'model': model, 'seconds': seconds} if film['voice'] == 'openai' else {'model': model, 'input': 1000, 'cached': 0, 'written': 0, 'output': seconds * SPEECH_TOKENS})
    if writer == 'none':
        return None if speech is None else (speech, speech)
    usual = providers.usual(writer)
    first = [call(writer, providers.SCRIPT_MODELS.get(writer, usual) if checker != 'none' else usual, 0, out)]
    check = call(checker, providers.checking(checker).get('model') or providers.usual(checker), 0, REPORT) if checker != 'none' else 0
    again = [call(writer, usual, out, out), check]
    if speech is None or None in [*first, *again]:
        return None
    return sum(first) + check + speech, sum(first) + check + speech + sum(again)


class Spending:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS call(id INTEGER PRIMARY KEY, at REAL, month TEXT, person INTEGER, did TEXT, flight TEXT, kind TEXT, step TEXT, provider TEXT, '
                       'model TEXT, batch INTEGER, input INTEGER, cached INTEGER, written INTEGER, output INTEGER, seconds REAL, usd REAL)')
            db.execute('CREATE INDEX IF NOT EXISTS call_person ON call(person, month)')
            if 'fund' not in [r['name'] for r in db.execute('PRAGMA table_info(call)')]:
                db.execute('ALTER TABLE call ADD COLUMN fund INTEGER NOT NULL DEFAULT 0')  # 1: paid from the allowance for a donation

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, status, call, now=None):
        """One call for the document with this status. Returns its cost in US dollars."""
        req = status['request']
        return self.enter(status['id'], flight_name(req, {k: {'name': v} for k, v in (req.get('names') or {}).items()}), kind_of(status), call, now)

    def enter(self, did, title, sort, call, now=None):
        """One call under this id and title, also one that belongs to no document (voices.py)."""
        now = now or time.time()
        day = dt.datetime.fromtimestamp(now, JST).date().isoformat()
        usd = dollars(call, day)
        with self.connect() as db:
            db.execute('INSERT INTO call(at,month,person,did,flight,kind,step,provider,model,batch,input,cached,written,output,seconds,usd,fund) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (now, day[:7], providers.payer(), did, title, sort,
                        call['step'], call['provider'], call['model'], bool(call.get('batch')), call['input'], call['cached'], call['written'], call['output'], call.get('seconds'), usd, bool(call.get('fund'))))
        return usd

    def past(self, person, wanted):
        """What this person's last documents of the same kind cost at ordinary prices."""
        with self.connect() as db:
            rows = db.execute("SELECT SUM(usd / CASE batch WHEN 1 THEN ? ELSE 1 END) AS usd, COUNT(*) - COUNT(usd) AS unknown FROM call WHERE person=? AND kind=? AND step IN ('briefing_document','fact_check') "
                              "GROUP BY did HAVING SUM(step='briefing_document') > 0 ORDER BY did DESC LIMIT 10", (BATCH, person, wanted)).fetchall()
        return [r['usd'] for r in rows if r['usd'] and not r['unknown']]

    def estimate(self, ai, body, person, film=None):
        """For the screen, in yen: {'normal': [least, most], 'cheap': [...], 'spare': [...] (planned, with the slower service), 'video': [...], 'from': how many past documents it rests on}. None where no price is known."""
        told = lambda pair: pair and [round(v * YEN) for v in pair]
        out = {'yen': YEN, 'checked': CHECKED, 'from': 0, 'inhouse': ai['writer'] == inhouse.NAME, 'normal': [0, 0], 'cheap': [0, 0], 'spare': [0, 0], 'video': told(guess_film(ai, film)) if film else [0, 0]}
        if ai['writer'] in ('none', inhouse.NAME):
            return out
        past = self.past(person, kind(ai, body))
        if len(past) >= 3:
            normal, cheap = (min(past), max(past)), (min(past) * BATCH, max(past) * BATCH)
            out['from'] = len(past)
        else:
            normal, cheap = guess(ai, body, False), guess(ai, body, True)
        usual, slower = guess(ai, body, False), guess(ai, body, False, True)
        spare = normal and usual and slower and [n * s / u for n, s, u in zip(normal, slower, usual)]
        return {**out, 'normal': told(normal), 'cheap': told(cheap), 'spare': told(spare)}

    def most(self, ai, body, person, film=None):
        """The most that this may cost in US dollars, or None when no price is known."""
        found = self.estimate(ai, body, person, film)
        return (found['normal'][1] + found['video'][1]) / YEN if found['normal'] and found['video'] else None

    def book(self, person, month=None):
        """One month of a person's calls, by document and by company."""
        with self.connect() as db:
            months = [r[0] for r in db.execute('SELECT DISTINCT month FROM call WHERE person=? ORDER BY month DESC', (person,))]
            month = month if month in months else months[0] if months else None
            rows = [dict(r) for r in db.execute('SELECT * FROM call WHERE person=? AND month=? ORDER BY id', (person, month))]
        documents, companies = {}, {}
        for r in rows:
            entry = documents.setdefault(r['did'], {'id': r['did'], 'flight': r['flight'], 'at': r['at'], **EMPTY, 'usage': {}})
            company = companies.setdefault(r['provider'], {'label': providers.LABELS[r['provider']], **EMPTY})
            for total in (entry, company):
                count(total, r)
            count(entry['usage'].setdefault(name(r), dict(EMPTY)), r)
        total = dict(EMPTY)
        for r in rows:
            count(total, r)
        return {'yen': YEN, 'checked': CHECKED, 'months': months, 'month': month, 'total': total, 'companies': list(companies.values()),
                'documents': sorted(documents.values(), key=lambda d: d['at'], reverse=True)}


EMPTY = {'calls': 0, 'input': 0, 'cached': 0, 'written': 0, 'output': 0, 'seconds': 0, 'usd': 0, 'fund': 0, 'unknown': 0}


def name(call):
    return f"{call['step']}/{call['model']}" + ('/batch' if call.get('batch') else '')


def count(total, call):
    """Add one call, whose 'usd' may be None, to a total that began as EMPTY."""
    total['calls'] += 1
    for k in ('input', 'cached', 'written', 'output', 'seconds', 'usd'):
        total[k] += call.get(k) or 0
    total['fund'] = total.get('fund', 0) + (call.get('usd') or 0 if call.get('fund') else 0)  # records from before have no such part
    total['unknown'] += call.get('usd') is None
