"""Planned flights with the time of their briefing: each document is made just in time, from the newest weather.

A plan's document is started so that it is ready a few minutes before the briefing.
From then until the briefing, new reports and charts are looked for; the first ones
that matter lead to one more document. After that the screen only tells the reader,
because every document can cost AI calls.
"""
import datetime as dt
import logging
import secrets
import threading
import time
from pathlib import Path

from . import documents, flight, guides, inhouse, latest, providers
from .documents import Busy, read_json, write_json
from .flight import RequestError, epoch
from .taf import JST

MAX_PLANS = 30
AHEAD = dt.timedelta(days=30)
MARGIN = 300  # a document should be ready this long before its briefing
NEED = {'external': (120, 480, 1200), 'none': (60, 120, 600), 'inhouse': (120, 1800, 4 * 3600)}  # seconds to make one: least, with nothing known, most
WATCH = 180  # how often to look for something new between the document and the briefing
KEEP_AFTER = 6 * 3600  # a plan leaves the list this long after the last arrival
TRIES = 3
VIDEO_NEED = 360  # seconds more when the video is to be ready too
SPARE = 600  # seconds more for the AIs that answer more slowly for half the price
CHEAP_WAIT = 3 * 3600  # how long before the ordinary start the AIs are asked for the cheaper answer
CHEAP_LEAST = 2 * 3600  # a briefing sooner than this leaves too little time for it


def iso(t):
    return dt.datetime.fromtimestamp(t, JST).isoformat(timespec='seconds')


def last(req, key):
    """Departure or arrival of the last way."""
    return epoch((req.get('return') or req)[key])


def briefing_time(value, req, now):
    when = flight.parse_time('ブリーフィング', value)
    if when.timestamp() <= now:
        raise RequestError('ブリーフィングの予定時刻が過ぎています。すぐに始めるときは「今すぐ」を選んでください。')
    if when.timestamp() >= epoch(req['etd']):
        raise RequestError('ブリーフィングの予定時刻は、出発予定より前にしてください。')
    if when.timestamp() > now + AHEAD.total_seconds():
        raise RequestError(f'ブリーフィングの予定時刻は、今から{AHEAD.days}日以内にしてください。')
    return when.isoformat(timespec='minutes')


def enough(brief_at, now):
    if epoch(brief_at) < now + CHEAP_LEAST:
        raise RequestError(f'割安プランは、ブリーフィングの{CHEAP_LEAST // 3600}時間以上前に予約するときに選べます。')


class Schedule:
    def __init__(self, path, made, check=latest.check, may=lambda owner: True):
        """made: the Documents. check(did, document, store): what is new since a document. may(owner): False while that person is stopped."""
        self.path, self.documents, self.check = Path(path), made, check
        self.may = may
        self.lock = threading.RLock()
        self.plans = read_json(self.path) or {}

    def save(self):
        write_json(self.path, self.plans)

    def get(self, pid):
        if pid not in self.plans:
            raise RequestError('この飛行予定はもうありません。')
        return self.plans[pid]

    def accept(self, body, owner, now):
        """What the screen sent, checked: (plan, ai, guide, film, request, cheap, brief_at)."""
        if not isinstance(body, dict):
            raise RequestError('飛行計画の形式が不正です。')
        body = dict(body)
        wanted, cheap = body.pop('brief_at', None), body.pop('cheap', False)
        body, guide = documents.take_guide(body)
        plan, ai, film, fund, _ = self.documents.wishes(body, owner)  # what pays is settled again when the document is made
        req = flight.validate(plan)
        if not isinstance(cheap, bool) or cheap and ai['writer'] == 'none':
            raise RequestError('割安プランは、AIで解説を作るときに選べます。')
        with providers.paid_by(owner, fund and fund['sponsor']):
            if cheap and ai['writer'] == inhouse.NAME:
                raise RequestError('割安プランは、外部の生成AIで作るときに選べます。')
            if cheap and not providers.batched(ai['writer']):
                raise RequestError('割安プランは、AIの会社のキーを直接登録したときに選べます。OpenRouterでは使えません。')
        brief_at = briefing_time(wanted, req, now)
        if cheap:
            enough(brief_at, now)
        return plan, ai, guide, film, req, cheap, brief_at

    def preview(self, body, owner=None, now=None):
        """Documents.preview for a planned flight, with when its document should be ready: {'by', 'late': it may come after the briefing}."""
        now = now or time.time()
        *_, brief_at = self.accept(body, owner, now)
        found = self.documents.preview({k: v for k, v in body.items() if k not in ('brief_at', 'cheap')}, owner)
        most = (found['time']['video'] or found['time']['document'])[1]
        return {**found, 'planned': {'by': iso(max(epoch(brief_at) - MARGIN, now + most)), 'late': now + most > epoch(brief_at)}}

    def add(self, body, owner=None, now=None):
        now = now or time.time()
        plan, ai, guide, film, req, cheap, brief_at = self.accept(body, owner, now)
        with self.lock:
            if sum(p.get('owner') == owner for p in self.plans.values()) >= MAX_PLANS:
                raise RequestError(f'飛行予定は1人{MAX_PLANS}件までです。終わったものを消してください。')
            pid = secrets.token_hex(6)
            self.plans[pid] = {'id': pid, 'body': {**plan, 'ai': ai, 'guide': guides.assign(inhouse.inside(ai['writer']), guide), **({'video': film} if film else {})}, 'cheap': cheap, 'request': req, 'brief_at': brief_at, 'created_at': iso(now),
                               **({} if owner is None else {'owner': owner}), **self.blank()}
            self.save()
            return self.view(self.plans[pid], self.starts())

    @staticmethod
    def blank():
        """started: a document for this briefing time was asked for. building, document: ids of the one under way and the newest finished one."""
        return {'started': False, 'building': None, 'document': None, 'again': False, 'tries': 0, 'news': None, 'error': None}

    def act(self, pid, what, body, now=None):
        now = now or time.time()
        with self.lock:
            plan = self.get(pid)
            if what == 'delete':
                del self.plans[pid]
            elif what == 'time':
                if plan['building']:
                    raise RequestError('資料を作成しています。終わってから時刻を変えてください。')
                brief_at = briefing_time(body.get('brief_at') if isinstance(body, dict) else None, plan['request'], now)
                if plan.get('cheap'):
                    enough(brief_at, now)
                plan['brief_at'] = brief_at
                plan.update(self.blank(), document=plan['document'])
            elif plan['building']:
                self.documents.hurry(plan['building'])
            else:  # now; a second tap gives the one under way
                due = self.starts().get(pid, float('inf')) <= now
                self.make(plan)
                plan['started'] = plan['started'] or due  # early in the day, the one for the briefing time is still made
            self.save()
            return None if what == 'delete' else self.view(plan, self.starts())

    def make(self, plan, until=None, spare=None, since=None):
        """until, spare: how long the document may wait for the cheaper answer. since: the document to bring up to date."""
        plan['building'] = self.documents.submit(plan['body'], plan.get('owner'), plan['id'], until, spare, since)['id']
        plan['error'] = None

    @staticmethod
    def side(plan):
        """none, inhouse or external: who will write it, as the switch stands now (documents.choose)."""
        writer = plan['body']['ai']['writer']
        if writer == inhouse.NAME and not inhouse.allowed(writer):
            return 'none'
        return inhouse.NAME if writer != 'none' and not inhouse.allowed(writer) else inhouse.side(writer)

    @staticmethod
    def guide(plan):
        """Who will brief, as the switch stands now (documents._submit), or None while that is still to be drawn."""
        who = plan['body'].get('guide')
        return guides.TRAINEE if inhouse.inside(plan['body']['ai']['writer']) else who if who in guides.SIX else None

    def cheap(self, plan):
        """Whether it still waits for the companies' cheaper service: the switch may have been turned since it was planned."""
        return plan.get('cheap') and self.side(plan) == 'external'

    @staticmethod
    def need(made, side):
        """Seconds one document takes: the slowest of the last five of this side."""
        least, usual, most = NEED[side]
        took = [d['took'] for d in made if d.get('took') is not None and inhouse.side(d['ai']['writer']) == side and not d.get('cheap')][:5]
        return min(most, max([least, *took])) if took else usual

    def spares(self, plan):
        """Can one of its AIs answer more slowly for half the price?"""
        ai = plan['body']['ai']
        with providers.paid_by(plan.get('owner')):
            return not plan.get('cheap') and self.side(plan) == 'external' and any(k in providers.FLEX for k in (ai['writer'], ai['checker']))

    def starts(self):
        """{plan id: when its document has to be started}. One is made at a time, so briefings close together start earlier."""
        waiting = [p for p in self.plans.values() if not p['started'] or p['building'] in self.documents.waiting]  # one that waits for a cheaper answer may still need its turn
        made = self.documents.list() if waiting else []
        needs, out, free = {side: self.need(made, side) for side in NEED}, {}, float('inf')
        for plan in sorted(waiting, key=lambda p: epoch(p['brief_at']), reverse=True):
            free = out[plan['id']] = min(epoch(plan['brief_at']) - MARGIN, free) - needs[self.side(plan)] - (VIDEO_NEED if plan['body'].get('video') else 0) - (SPARE if self.spares(plan) else 0)
        return {pid: t - CHEAP_WAIT if self.cheap(self.plans[pid]) else t for pid, t in out.items()}

    def view(self, plan, starts):
        """The plan for the screen, with the state of its document."""
        status = self.documents.status(plan['building']) if plan['building'] else {}
        return {**{k: plan.get(k) for k in ('id', 'request', 'brief_at', 'started', 'building', 'document', 'news', 'error', 'owner', 'cheap')},
                'wishes': {k: plan['body'][k] for k in ('ai', 'video') if k in plan['body']}, 'guide': self.guide(plan),
                'starts_at': iso(starts[plan['id']]) if plan['id'] in starts else None,
                'making': {k: status.get(k) for k in ('step', 'label', 'progress', 'early', 'cheap')} if status else None}

    def list(self):
        with self.lock:
            starts = self.starts()
            return [self.view(p, starts) for p in sorted(self.plans.values(), key=lambda p: p['brief_at'])]

    def news(self, did):
        """For the screen of a document: what came after it, and whether its plan has a newer one."""
        found = self.documents.read(did)
        if not found or not found['document']:
            raise RequestError('資料が完成してから確かめられます。')
        with self.lock:
            plan = self.plans.get(found.get('plan')) or {}
            newer = {'plan': plan.get('id'), 'newer': plan.get('document') if (plan.get('document') or '') > did else None,
                     'building': plan.get('building') if (plan.get('building') or '') > did else None}
        if time.time() > last(found['request'], 'eta'):
            return {**newer, 'over': True, 'at': None, 'changes': [], 'missed': []}
        return {**newer, 'over': False, **self.check(did, found['document'], self.documents.seen_by(did))}

    # the clock

    def tick(self, now=None):
        now = now or time.time()
        with self.lock:
            before = [dict(p) for p in self.plans.values()]
            self.plans = {k: p for k, p in self.plans.items() if now < last(p['request'], 'eta') + KEEP_AFTER}
            for plan in self.plans.values():
                self.settle(plan)
            starts = self.starts()
            for plan in sorted(self.plans.values(), key=lambda p: p['brief_at']):
                if plan['id'] in starts and not plan['building'] and starts[plan['id']] <= now and self.may(plan.get('owner')):
                    # half of the usual time is left for the check, a revision and one more check at the ordinary speed
                    self.begin(plan, now, starts[plan['id']] + CHEAP_WAIT if self.cheap(plan) else None,
                               starts[plan['id']] + SPARE + self.need(self.documents.list(), 'external') / 2 if self.spares(plan) else None)
            if before != list(self.plans.values()):
                self.save()
            watched = [(p['id'], p['document'], p['brief_at']) for p in self.plans.values() if self.may(p.get('owner')) and self.watching(p, now)]
        for pid, did, brief_at in watched:  # outside the lock: this asks the network
            document = (self.documents.read(did) or {}).get('document')
            if not document:
                continue
            news = self.check(did, document, self.documents.seen_by(did))
            with self.lock:
                plan = self.plans.get(pid)
                if not plan or (plan['document'], plan['brief_at'], plan['building']) != (did, brief_at, None):
                    continue  # changed on the screen in the meantime
                plan['news'] = news
                if not plan['again'] and not self.cheap(plan) and any(c['major'] for c in news['changes']):
                    try:
                        self.make(plan, since=did)
                        plan['again'] = True
                    except Busy:
                        pass  # the next look tries again
                    except RequestError as exc:
                        plan.update(again=True, error=str(exc))
                self.save()

    def settle(self, plan):
        """Take over the result of the document under way."""
        if plan['document'] and not self.documents.folder(plan['document']):
            plan.update(document=None, news=None)  # deleted on the screen, or the oldest of too many
        if not plan['building']:
            return
        status = self.documents.status(plan['building']) if self.documents.folder(plan['building']) else {'step': 'failed', 'error': '資料が見つかりません。'}
        if status.get('step') == 'done':
            plan.update(document=plan['building'], building=None, tries=0, news=None, error=None)
        elif status.get('step') == 'failed':
            plan.update(building=None, error=status.get('error'))
            if plan['started'] and not plan['again'] and plan['tries'] < TRIES - 1:
                plan.update(started=False, tries=plan['tries'] + 1)  # a restart or a short fault: try again

    def begin(self, plan, now, until=None, spare=None):
        if now >= last(plan['request'], 'etd'):
            plan.update(started=True, error='予定の時刻に資料を作れませんでした。サーバーが止まっていた可能性があります。')
            return
        try:
            self.make(plan, until if until and until > now else None, spare)
            plan['started'] = True
        except Busy:
            pass  # the next tick tries again
        except RequestError as exc:  # such as a key that was taken away
            plan.update(started=True, error=str(exc))

    def watching(self, plan, now):
        if plan['building'] or not plan['document'] or not plan['started'] or now > epoch(plan['brief_at']):
            return False
        return not plan['news'] or now - epoch(plan['news']['at']) >= WATCH

    def loop(self, stop):
        while not stop.wait(5):
            try:
                self.tick()
            except Exception:
                logging.exception('schedule loop')
