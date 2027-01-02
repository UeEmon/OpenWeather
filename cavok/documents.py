"""Briefing documents: queue, collection, charts, analysis, and the video made from a finished document.

One job at a time, so a small shared VM is not overloaded. Everything about a
document lives in its own folder; the oldest ones are removed.
"""
import contextvars
import datetime as dt
import json
import logging
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import aloft, analysis, batches, charts, collector, detour, flight, guides, hazard, inhouse, mapsvg, point, providers, readings, routes, script, sky, spending, spots, timing, trial, typed, video, voicevox
from .flight import RequestError
from .taf import JST

KEEP = int(os.environ.get('CAVOK_KEEP', '30'))
QUEUE_MAX = 3
FRESH_SECONDS = 120  # nothing older than this goes into a new document when the provider can be reached
DOCUMENT_ID = re.compile(r'^[0-9]{8}T[0-9]{6}-[0-9a-f]{6}$')
FILE_NAME = re.compile(r'^[A-Za-z0-9-]+\.png$')
STEPS = {'queued': '順番待ち', 'collecting': '実況・予報を整理', 'charts': '気象図を取得', 'grounding': '参考資料を検索', 'reading': '図を1枚ずつ読み取り', 'analysing': '図と電文を解析',
         'checking': '別のAIが事実確認', 'revising': '指摘を直す', 'done': '完成', 'failed': '失敗'}
VIDEO_STEPS = {'queued': '順番待ち', 'writing': '原稿を作成', 'speaking': '音声を作成', 'rendering': '図を作成', 'encoding': '動画に仕上げ', 'done': '完成', 'failed': '失敗'}


def now_jst():
    return dt.datetime.now(JST).isoformat(timespec='seconds')


USUAL, ANSWER = 1.2, 0.35  # US dollars: a standard document with a revision, and one question, so that an allowance is not overdrawn


def options():
    """Which AI can do each step with the keys that are set."""
    able = providers.available()
    keys, wished = [k for k in able if k != inhouse.NAME], os.environ.get('CAVOK_WRITER')
    writer = wished if wished and wished != inhouse.NAME else ('claude' if 'claude' in keys else keys[0] if keys else 'none')
    checker = os.environ.get('CAVOK_CHECKER') or next((k for k in keys if k != writer), writer)
    # Both AIs of a document are on one side: what the organisation's own AI writes is not sent out for the check.
    sides = {'external': {'writer': writer, 'checker': checker}, **({'inhouse': {'writer': inhouse.NAME, 'checker': inhouse.NAME}} if inhouse.NAME in able else {})}
    if 'inhouse' in sides and (wished == inhouse.NAME or not keys):
        writer = checker = inhouse.NAME
    speakers = [*providers.speakers(), *([voicevox.NAME] if voicevox.configured() else [])]  # the spare voice comes after every AI service
    pick = lambda value, choices: value if value in choices else choices[0]
    checkers = {k: q['checker'] for k, q in providers.QUALITY.items() if checker != 'openai' and q.get('checker') in keys}
    sides['external'] = {role: pick(value, [*keys, 'none']) for role, value in sides['external'].items()}
    own = voicevox.NAME if voicevox.configured() else 'none'
    return {'writer': {'choices': [*able, 'none'], 'default': pick(writer, [*able, 'none'])},
            'checker': {'choices': [*able, 'none'], 'default': pick(checker, [*able, 'none']), 'of_quality': checkers},
            'mode': inhouse.mode(), 'sides': sides,
            'quality': {'choices': list(providers.QUALITY), 'default': 'standard'}, 'qualities': {k: q['label'] for k, q in providers.QUALITY.items()},
            'voice': {'choices': [*speakers, 'none'], 'default': pick(os.environ.get('CAVOK_VOICE'), [*speakers, 'none']),
                      'inhouse': own,  # for a document that was made inside
                      'spare': voicevox.CREDIT if voicevox.configured() else None,
                      'until': {k: providers.TTS_ENDS.get(providers.TTS_MODELS.get(k)) for k in speakers}},
            'length': {'choices': script.LENGTHS, 'default': 'standard'},
            'cheap': [k for k in keys if providers.batched(k)],  # who has a service for half the price
            'labels': {**providers.LABELS, voicevox.NAME: 'VOICEVOX', 'none': '使わない'}, 'models': {k: providers.usual(k) for k in able}}


def choose(data, roles, inside=False):
    """inside: for a document that the organisation's own AI wrote, so nothing may go out.

    A plan or an older document can ask for an AI of a company after the switch was turned to the own one: then the own one does it. The
    other way round it is refused, because the person may have chosen the own one to keep the flight inside.
    """
    known = options()
    if data is not None and (not isinstance(data, dict) or set(data) - set(roles)):
        raise RequestError('AIの指定が不正です。')
    closed = inside or known['mode'] == 'inhouse'
    data = {k: v for k, v in (data or {}).items() if v and not (closed and v in providers.KEYS)}
    chosen = {}
    for role in roles:
        usual = known[role]['default']
        if role == 'voice' and inside:
            usual = known[role]['inhouse']
        if role == 'checker' and chosen.get('writer', 'none') != 'none':
            usual = known['sides'][inhouse.side(chosen['writer'])]['checker']
        value = data.get(role) or usual
        if value not in known[role]['choices']:
            if value == inhouse.NAME:
                raise RequestError('部内の生成AIは、いまの設定では使えません。管理者が設定画面で変えられます。')
            raise RequestError(f"{known['labels'].get(value, value)}は使えません。設定画面でAPIキーを入れてください。")
        chosen[role] = value
    if chosen.get('writer') == inhouse.NAME and chosen['checker'] in providers.KEYS:
        raise RequestError('部内の生成AIで作る資料は、外部の生成AIに確認させられません。')
    if 'checker' in chosen and not data.get('checker') and chosen['writer'] != inhouse.NAME:  # nobody checks their own text while there is another
        cheaper = known['checker']['of_quality'].get(chosen['quality'])
        chosen['checker'] = cheaper if cheaper and cheaper != chosen['writer'] else chosen['checker']
    return chosen


WANTED = ('writer', 'checker', 'quality')


def take_wishes(body):
    """Split what the screen sent into the flight plan, the AIs and the video ({'voice', 'length'}, or None for none). Call it inside providers.paid_by."""
    if not isinstance(body, dict):
        raise RequestError('飛行計画の形式が不正です。')
    plan = dict(body)
    ai, film = choose(plan.pop('ai', None), WANTED), plan.pop('video', None)
    return plan, ai, None if film is None else choose_film(film, ai)


def take_guide(body):
    """Split what the screen sent into the rest and who briefs, or None when that was left open."""
    if not isinstance(body, dict):
        raise RequestError('飛行計画の形式が不正です。')
    body = dict(body)
    wanted = body.pop('guide', None) or None
    try:
        return body, guides.known(wanted)
    except ValueError as exc:
        raise RequestError(str(exc)) from None


def choose_film(data, ai=None):
    """ai: the AIs of the document that the video is about."""
    data = dict(data) if isinstance(data, dict) else data
    length = (data.pop('length', None) if isinstance(data, dict) else None) or 'standard'
    if length not in script.LENGTHS:
        raise RequestError('動画の長さの指定が不正です。')
    if isinstance(data, dict):
        data.pop('speaker', None)  # planned while the voice was still a choice
    return {'voice': choose(data, ('voice',), inside=(ai or {}).get('writer') == inhouse.NAME)['voice'], 'length': length}


def write_json(path, data):
    part = path.with_suffix('.part')
    part.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    part.replace(path)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


class Busy(RequestError):
    """The queue is full; the same request can work a little later."""


class Jobs(queue.Queue):
    """Documents go before videos: a briefing has a time to keep."""

    def _get(self):
        job = next((j for j in self.queue if j[0] == 'document'), self.queue[0])
        self.queue.remove(job)
        return job


class Documents:
    def __init__(self, root, store, library, names=None, book=None, sponsors=None, said=None, cases=None):
        self.sponsors, self.purse = sponsors, threading.RLock()
        self.book = book or spending.Spending(Path(root).parent / 'spending.sqlite3')
        self.waiting = {}  # {document id: batches.Patience} of those that wait for a cheaper answer
        self.cases = cases
        from .measure import Measure  # here, because it builds on this module
        self.measure = Measure(Path(root).parent / 'problems', cases)
        self.root, self.store, self.library, self.spots = Path(root), store, library, names or spots.Spots(library)
        self.readings = said or readings.Readings(library)
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs, self.lock = Jobs(maxsize=QUEUE_MAX), threading.Lock()
        for item in self.list():  # a restart ends running jobs; say so instead of waiting forever
            if item.get('guide') not in guides.GUIDES:  # from before every document had one
                self.status(item['id'], guide=guides.assign(item['ai']['writer'] == inhouse.NAME))
            if item['step'] not in ('done', 'failed'):
                self.status(item['id'], step='failed', error='サーバーの再起動で中断しました。もう一度作成してください。')
            for kind in ('trial', 'review'):
                if (item.get(kind) or {}).get('step') == 'running':
                    self.status(item['id'], **{kind: {'step': 'failed', 'error': 'サーバーの再起動で中断しました。'}})
            if (item.get('video') or {}).get('step') not in (None, 'done', 'failed'):
                self.status(item['id'], video={'step': 'failed', 'label': VIDEO_STEPS['failed'], 'error': 'サーバーの再起動で中断しました。'})

    def folder(self, did):
        path = self.root / did if DOCUMENT_ID.match(did or '') else None
        return path if path and path.is_dir() else None

    def status(self, did, **changes):
        with self.lock:
            path = self.root / did / 'status.json'
            status = read_json(path) or {}
            if changes:
                status.update(changes)
                if 'step' in changes:
                    status['label'] = STEPS[changes['step']] + ('（割安の処理を待っています）' if status.get('cheap') == 'waiting' and changes['step'] in ('analysing', 'checking', 'revising') else '')
                write_json(path, status)
            return status

    def used(self, did, call):
        """Enter one AI call into the book of who pays, and add it to the document's record: {'step/model': {calls, input, cached, written, output, usd...}}."""
        with self.lock:
            path = self.root / did / 'status.json'
            status = read_json(path)
            if not status:
                return  # deleted in the meantime
            fund = providers.fund()
            usd = self.book.add(status, {**call, 'fund': bool(fund)})
            if fund and usd:
                self.sponsors.use(fund, providers.payer(), did, usd)
            spending.count(status.setdefault('usage', {}).setdefault(spending.name(call), dict(spending.EMPTY)), {**call, 'usd': usd, 'fund': bool(fund)})
            write_json(path, status)
        logging.info('AI used %s %s', did, json.dumps(call))

    def list(self):
        """The newest first."""
        found = (read_json(p / 'status.json') for p in sorted(self.root.iterdir(), reverse=True) if DOCUMENT_ID.match(p.name))
        return [s for s in found if s]

    @staticmethod
    def open_to(status, user):
        """A document or a plan belongs to who made it. Administrators see all, also those from before there were users."""
        return user['role'] == 'admin' or status.get('owner') == user['id']

    def seen_by(self, did):
        """The store with the forecasts that the owner of this document typed."""
        return typed.Own(self.store, self.status(did).get('owner') or providers.FIRST)

    def read(self, did):
        from . import original  # here, because it builds on this module
        folder = self.folder(did)
        if not folder:
            return None
        return {**self.status(did), 'document': read_json(folder / 'document.json'), 'chat': read_json(folder / 'chat.json') or [], 'originals': original.overview(folder)}

    def file(self, did, name):
        folder = self.folder(did)
        path = folder / name if folder and (name in ('video.mp4', 'package.zip') or FILE_NAME.match(name)) else None
        return path if path and path.is_file() else None

    def enqueue(self, job):
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            raise Busy('作成待ちが混んでいます。少し待ってから、もう一度お試しください。') from None

    # ---- the allowance for a donation ----
    def allowance(self, person):
        """(the donor whose allowance this person may use, US dollars that no work under way may still need)."""
        sponsor, free = self.sponsors.purse(person or providers.FIRST) if self.sponsors else (None, 0)
        if not sponsor:
            return None, 0
        return sponsor, max(0, free - self.held(sponsor))

    def held(self, sponsor):
        """US dollars that the work under way may still need."""
        parts = [p for s in self.list() for p in (s, s.get('video') or {}) if p.get('step') not in (None, 'done', 'failed') and p.get('fund')]
        return sum(p['fund']['usd'] for p in parts if p['fund']['sponsor'] == sponsor)

    def leave(self, person):
        """The donor uses the share at SenroLab again, once nothing here still draws on it."""
        with self.purse:
            sponsor = self.sponsors.purse(person)[0]
            if sponsor and self.held(sponsor):
                raise ValueError('利用枠で作っている資料か動画があります。でき上がってから、もう一度お試しください。')
            self.sponsors.leave(person)
        self.sponsors.left_for_good(person)

    def usual_fund(self, person):
        """The allowance, when it is enough for a usual document or the person has no keys. For the choices on the screen."""
        sponsor, free = self.allowance(person)
        with providers.paid_by(person):
            return sponsor if free >= USUAL or free > 0 and not set(providers.available()) & set(providers.KEYS) else None

    def answer_fund(self, person):
        sponsor, free = self.allowance(person)
        return sponsor if free >= ANSWER else None

    def wishes(self, body, owner, strict=True):
        """take_wishes with the AIs that the allowance or else the person's own keys offer: (plan, ai, film, fund, free).

        fund: {'sponsor', 'usd'} when the allowance covers the most it may cost, else None. Not strict: an answer also when nothing can pay.
        """
        sponsor, free = self.allowance(owner)
        funded = short = None
        if sponsor:
            try:
                with providers.paid_by(owner, sponsor):
                    funded = take_wishes(body)
                most = self.book.most(funded[1], funded[0], owner or providers.FIRST, funded[2])
                if most and most <= free:
                    return *funded, {'sponsor': sponsor, 'usd': most}, free
                short = most
            except RequestError:
                pass  # the operator does not have this AI; the person may
        try:
            with providers.paid_by(owner):
                own = take_wishes(body)
            if short and own[1]['writer'] == 'none' != funded[1]['writer']:  # nobody asked for a document without AI
                raise RequestError('AIのAPIキーがありません。')
            return *own, None, free
        except RequestError:
            if not short:
                raise
            if not strict:
                return *funded, None, free
            raise RequestError(f'寄付の利用枠が足りません（使える残り 約{free * spending.YEN:.0f}円、必要な額 最大で約{short * spending.YEN:.0f}円）。質を「節約」にするか、設定画面で自分のAPIキーを入れてください。') from None

    def preview(self, body, owner, strict=True):
        """What the document for this body will cost and when it can be ready, without making it. strict: refuse what submit would refuse."""
        body, _ = take_guide(body)
        plan, ai, film, fund, free = self.wishes(body, owner, strict)
        if strict:
            flight.validate(plan)
        with providers.paid_by(owner, fund and fund['sponsor']):
            guessed = self.book.estimate(ai, plan, owner, film)
        return {**guessed, 'fund': {'left': round(free * spending.YEN), 'pays': bool(fund)} if free else None,
                'time': timing.estimate(self.list(), self.waiting, ai, plan, film)}

    def submit(self, body, owner=None, plan=None, until=None, spare=None, since=None, practice=False):
        """owner: whose document it is, and whose AI keys it uses. plan: the id of the planned flight it is made for.

        until: epoch seconds up to which the AIs may take their time for half the price (batches).
        spare: the same for an answer at once that is only slower (flex). since: id of the document that this one brings up to date.
        practice: a flight that the program made up, see practice.py. Nothing that a person sends can set it.
        """
        with self.purse:  # two at once must not count on the same money
            return self._submit(body, owner, plan, until, spare, since, practice)

    def _submit(self, body, owner, plan, until, spare, since, practice):
        body, guide = take_guide(body)
        if plan and (body.get('ai') or {}).get('writer') == inhouse.NAME and not inhouse.allowed(inhouse.NAME):  # the charts and the rules can still be briefed from, and nothing goes out
            body = {**body, 'ai': {'writer': 'none', 'checker': 'none'}, **({'video': {'length': body['video'].get('length'), 'voice': voicevox.NAME if voicevox.configured() else 'none'}} if body.get('video') else {})}
        body, ai, film, fund, _ = self.wishes(body, owner)
        req = flight.validate(body)
        guide = guides.assign(inhouse.inside(ai['writer']), guide, since and self.status(since).get('guide'))
        did = dt.datetime.now(JST).strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(3)
        (self.root / did).mkdir()
        status = self.status(did, id=did, owner=owner, step='queued', created_at=now_jst(), request=req, ai=ai, guide=guide,
                             **({'fund': fund} if fund else {}), **({'plan': plan} if plan else {}), **({'film': film} if film else {}), **({'cheap': 'waiting', 'until': until} if until and inhouse.side(ai['writer']) == 'external' else {}),
                             **({'spare': spare} if spare else {}), **({'since': since} if since else {}), **({'practice': True} if practice else {}))
        try:
            self.enqueue(('document', did, None))
        except RequestError:
            shutil.rmtree(self.root / did)
            raise
        return status

    def submit_video(self, did, body, by=None):
        """by: who asked for it, and pays for it."""
        status = self.status(did)
        if status['step'] != 'done':
            raise RequestError('資料が完成してから、動画を作れます。')
        if (status.get('video') or {}).get('step') not in (None, 'done', 'failed'):
            raise RequestError('この資料の動画は、いま作成しています。')
        facts = (read_json(self.folder(did) / 'document.json') or {}).get('facts', [])
        if any('worst_at_time' in f and 'severity' not in f['worst_at_time'] for f in facts):
            raise RequestError('この資料は、気象状態をVMC・IMCに直す前のものです。資料を作り直してから、動画を作ってください。')
        with self.purse:
            wanted, fund = self.film_wishes(status['ai'], body, by)
            self.enqueue(('video', did, (wanted, by, fund)))
            return self.status(did, video={'step': 'queued', 'label': VIDEO_STEPS['queued'], **wanted, **({'fund': fund} if fund else {})})

    def film_wishes(self, ai, body, by):
        sponsor, free = self.allowance(by)
        if sponsor:
            try:
                with providers.paid_by(by, sponsor):
                    wanted = choose_film(body, ai)
                most = (spending.guess_film(ai, wanted) or (0, 0))[1]
                if 0 < most <= free:
                    return wanted, {'sponsor': sponsor, 'usd': most}
            except RequestError:
                pass
        with providers.paid_by(by):
            return choose_film(body, ai), None

    def remove(self, did):
        status = self.status(did)
        if status['step'] not in ('done', 'failed') or any((status.get(k) or {}).get('step') == 'running' for k in ('trial', 'review')) or (status.get('video') or {}).get('step') not in (None, 'done', 'failed'):
            raise RequestError('作成中の資料は消せません。')
        shutil.rmtree(self.root / did)

    def build(self, did):
        from . import practice  # here, because it builds on this module
        folder, status, began = self.root / did, self.status(did), time.time()
        self.status(did, step='collecting', began_at=now_jst())
        collector.freshen(self.store, FRESH_SECONDS)
        charts.forget(FRESH_SECONDS)
        made_up = status.get('practice') is True
        read = (practice.Public(self.store) if made_up else self.seen_by(did)).read
        notams, warned, forecasts = read('notam'), read('navwarn'), (read('taf') or {}).get('forecasts') or {}
        bundle = flight.gather(read, status['request'])
        routes.refresh(self.root.parent / 'airways')
        for ending, words, way in () if made_up else flight.ways(bundle['request']):  # the airways come from SWIM
            (bundle['back'] if ending else bundle)['detour'] = found = detour.find(bundle, way, read, ending=ending)
            if found:
                bundle['facts'].append(detour.fact(found, ending, words))
                bundle['attention'] = sorted([detour.point(found, ending, words), *bundle['attention']], key=lambda p: flight.ORDER[p['level']])
        self.status(did, step='charts', progress=[0, 0])
        planned = charts.plan(bundle, time.time())
        found = charts.collect(planned, bundle, folder, progress=lambda n, total: self.status(did, progress=[n, total]))
        points, areas = point.facts(bundle, found), hazard.fact(bundle, found)
        bundle['attention'], bundle['facts'] = point.points(bundle, points, found), bundle['facts'] + points + [f for f in (sky.fact(bundle, found), areas) if f]
        bundle['attention'] = sorted([*bundle['attention'], *hazard.points(areas)], key=lambda p: flight.ORDER[p['level']])
        bundle['spots'] = [] if made_up else spots.of_flight(self.spots.active(), bundle)
        if made_up:
            bundle = practice.without(bundle)
        svg, used = mapsvg.route_map(bundle, 1200, 900, [('image/png', mapsvg.GSI)], lambda url: charts.http_get(url)[0], (4, 10), offers=detour.lines(bundle), warnings=bundle['navwarns'])
        mapsvg.to_png(svg, folder / 'route.png')

        def keep(passages, result, checks, notices):
            try:  # another name for another picture, because browsers keep them
                drawn = aloft.draw(found, bundle['facts'], result['study']['marks'] if result else [], folder, ending='marked' if result else 'computed', routes=aloft.ways(bundle))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                logging.warning('marks not drawn %s: %s', did, exc)
                drawn = {}
            for near in (n for c in found for n in c.get('near') or []):
                near['marked'] = drawn.get(near['id'])
            write_json(folder / 'document.json', {
                **bundle, **({'practice': True} if made_up else {}), 'charts': found, 'route_map': {'file': 'route.png', 'credit': '背景：国土地理院 淡色地図' if used else ''},
                'library': passages, 'result': result or analysis.without_ai(bundle, found), 'checks': checks, 'notices': notices,
                'notam_at': notams and notams['fetched_at'], 'navwarn_at': warned and warned['fetched_at'], 'tafs': {f['station']: forecasts[f['station']] for f in bundle['facts'] if f['type'] == 'TAF' and f['station'] in forecasts}, 'groups': charts.GROUPS, 'levels': charts.LEVELS, 'created_at': now_jst()})

        keep([], None, [], [])  # everything but the explanations can be briefed from now on
        self.status(did, step='grounding', progress=None, early=True)
        self.library.climate([a['icao'] for a in bundle['airports'].values()])
        bundle['facts'] += analysis.climatology(self.library, bundle)
        passages = analysis.ground(self.library, bundle, found)
        if made_up:
            inside = self.library.inside(passages)
            passages = [p for p in passages if p not in inside]
        explain = lambda: self.explain(did, status, bundle, found, passages, keep, began)
        if status.get('cheap') != 'waiting':
            return explain()
        # The wait can take hours and needs no computing, so it must not hold up the other documents.
        self.waiting[did] = patience = batches.Patience(self.status(did)['until'])
        if not patience.open():  # cut short while the data was collected
            self.waiting.pop(did)
            self.status(did, cheap='late')
            return explain()

        def wait():
            try:
                with providers.patient(patience):
                    explain()
            except batches.Late:  # begin again with the newest data and without waiting
                self.status(did, cheap='late', step='queued')
                self.jobs.put(('document', did, None))
            except Exception as exc:
                self.failed('document', did, exc)
            finally:
                self.waiting.pop(did, None)
        thread = threading.Thread(target=contextvars.copy_context().run, args=(wait,), daemon=True)
        thread.start()
        return thread

    def hurry(self, did):
        """Stop waiting for the cheaper answer."""
        if patience := self.waiting.get(did):
            patience.hurry.set()
        elif self.status(did).get('cheap') == 'waiting':
            self.status(did, until=0)

    def explain(self, did, status, bundle, found, passages, keep, began):
        """The part of build that the AIs do."""
        folder, writer, checker, notices = self.root / did, status['ai']['writer'], status['ai']['checker'], []
        quality = status['ai'].get('quality') or 'standard'
        result, checks, before, spare = None, [], None, providers.Spare(status.get('spare'))
        if status.get('since') and writer != 'none':
            before = self.earlier(status, bundle, found, passages)
            if not before:
                self.status(did, since=None)  # written in full, and counted as such
        if writer != 'none':
            try:
                with providers.unhurried(spare):
                    result, checks = analysis.analyse(writer, None if checker == 'none' else checker, bundle, found, passages, folder, lambda step: self.status(did, step=step), quality=quality, before=before, cases=[] if status.get('practice') else self.cases.for_ai(writer, bundle, found) if self.cases else [])
                if before:
                    notices.append('前の資料のあとに変わったデータと図に合わせて、関係する所だけを書き直しました。ほかの文章は前の資料と同じです。')
            except batches.Late:
                raise
            except Exception as exc:  # the collected data is still worth showing without the AI's text
                logging.exception('analysis failed %s', did)
                reason = str(exc) if isinstance(exc, analysis.AnalysisError) else providers.explain(exc) or type(exc).__name__
                notices.append(f'AIによる解説を作れませんでした（{reason[:200]}）。収集したデータ、図、規則による注意点だけの資料です。')
        else:
            notices.append('AIを使わずに作った資料です。注意点は規則で見つけたもので、図の解説は一般的な読み方です。')
        keep(passages, result, checks, notices)
        self.status(did, step='done', early=False, finished_at=now_jst(), took=round(time.time() - began - spare.waited), **({'cheap': 'done'} if status.get('cheap') == 'waiting' else {}))
        if status.get('film'):
            try:
                self.submit_video(did, status['film'], status.get('owner'))
            except RequestError as exc:  # the document is there; the video can be asked for on its screen
                self.status(did, video={'step': 'failed', 'label': VIDEO_STEPS['failed'], 'error': str(exc)})

    def earlier(self, status, bundle, found, passages):
        """The text of the document that this one follows, when it can be brought up to date."""
        folder = self.folder(status['since'])
        old, before = self.status(status['since']) if folder else {}, read_json(folder / 'document.json') if folder else None
        if not before or (old.get('request'), old.get('ai')) != (status['request'], status['ai']):
            return None
        try:
            return analysis.carried(before, bundle, found, passages)
        except (KeyError, TypeError, AttributeError) as exc:  # a document from before some part was added
            logging.warning('document %s not carried on: %s', status['since'], type(exc).__name__)

    # ---- practice ----
    def submit_practice(self, by):
        """A document on a flight that the program makes up, written by the organisation's own AI."""
        from . import practice
        if not practice.usable():
            raise RequestError('練習用の資料は、部内の生成AIを使うときに作れます。')
        before = [tuple(s['request'][k] for k in ('departure', 'arrival')) for s in self.list() if s.get('practice')][:len(practice.FLIGHTS) // 2]
        return self.submit({**practice.plan(self.store, before), 'ai': {'writer': inhouse.NAME, 'checker': inhouse.NAME}}, by, practice=True)

    def submit_review(self, did, by, provider):
        """Let the AI of a company look for the errors in a practice document. by: who asked for it, and pays for it."""
        from . import practice
        status, document = self.status(did), read_json(self.folder(did) / 'document.json')
        if status['step'] != 'done' or not document or not document['result'].get('by'):
            raise RequestError('AIの解説ができてから、指摘を頼めます。')
        if (status.get('review') or {}).get('step') == 'running':
            raise RequestError('いま調べています。')
        practice.outgoing(status, document, self.library)
        with providers.paid_by(by):
            if provider not in practice.reviewers():
                raise RequestError('この生成AIは使えません。設定画面で、切り替えとAPIキーを確かめてください。')
        self.enqueue(('review', did, (provider, by, None)))
        return self.status(did, review={'step': 'running', 'label': providers.LABELS[provider]})

    def review(self, did, wanted):
        from . import practice
        folder = self.root / did
        found = practice.run(wanted[0], self.status(did), read_json(folder / 'document.json'), folder, self.library)
        self.status(did, review={'step': 'done', 'at': now_jst(), **found})

    def judge(self, did, number, verdict, name):
        """A person says whether an objection is right. None takes it back."""
        if verdict not in ('right', 'wrong', None):
            raise RequestError('判定の指定が不正です。')
        review = self.status(did).get('review') or {}
        if review.get('step') != 'done' or not 0 <= number < len(review['issues']):
            raise RequestError('この指摘は見つかりません。画面を読み込み直してください。')
        issue = {k: v for k, v in review['issues'][number].items() if k not in ('verdict', 'by', 'judged_at')}
        review['issues'][number] = {**issue, **({'verdict': verdict, 'by': re.sub('@.*', '', name), 'judged_at': now_jst()} if verdict else {})}
        return self.status(did, review=review)

    def submit_trial(self, did, by):
        """Compare the models for the check on this document. by: who asked for it, and pays for it."""
        document = (self.read(did) or {}).get('document') or {}
        if self.status(did)['step'] != 'done' or not (document.get('result') or {}).get('by') or 'study' not in document['result']:
            raise RequestError('AIが解説を書いた資料で比べられます。')
        if (self.status(did).get('trial') or {}).get('step') == 'running':
            raise RequestError('いま比べています。')
        with providers.paid_by(by):
            if not trial.contenders(document):
                raise RequestError('比べられるAIがありません。設定画面でAIの接続を確かめてください。')
        self.enqueue(('trial', did, (None, by, None)))
        return self.status(did, trial={'step': 'running'})

    def trial(self, did):
        folder = self.root / did
        self.status(did, trial={'step': 'done', 'at': now_jst(), **trial.run(read_json(folder / 'document.json'), folder)})

    def film(self, did, wanted):
        (wanted, _, fund), began, began_at = wanted, time.time(), now_jst()  # and who pays
        update = lambda step, **more: self.status(did, video={'step': step, 'label': VIDEO_STEPS[step], 'began_at': began_at, **wanted, **({'fund': fund} if fund else {}), **more})
        folder, ai = self.root / did, self.status(did)['ai']
        usable = lambda name: name if name in providers.available() else 'none'
        document = read_json(folder / 'document.json')
        document['spots'] = spots.of_flight(self.spots.active(), document)  # a reading put right since then counts
        document['readings'] = self.readings.active()
        made = video.make(document, folder, wanted['voice'], wanted['length'], usable(ai['writer']), usable(ai['checker']),
                          lambda step, *done: update(step, progress=list(done) or None), self.status(did)['guide'])
        update('done', created_at=now_jst(), took=round(time.time() - began), **made)

    def prune(self):
        """Each person keeps the newest ones, so nobody's work pushes out somebody else's."""
        kept = {}
        for item in self.list():
            kept[item.get('owner')] = count = kept.get(item.get('owner'), 0) + 1
            if count > KEEP and item['step'] in ('done', 'failed'):
                shutil.rmtree(self.root / item['id'], ignore_errors=True)

    def work(self, stop):
        while not stop.is_set():
            try:
                kind, did, wanted = self.jobs.get(timeout=1)
            except queue.Empty:
                try:
                    self.measure.step(lambda: stop.is_set() or not self.jobs.empty())
                except Exception:
                    logging.exception('measuring failed')
                continue
            try:
                status = self.status(did)
                who, fund = (status.get('owner'), status.get('fund')) if kind == 'document' else wanted[1:]
                with providers.paid_by(who, fund and fund['sponsor']), providers.metered(lambda call: self.used(did, call)):
                    {'document': lambda: self.build(did), 'video': lambda: self.film(did, wanted), 'trial': lambda: self.trial(did), 'review': lambda: self.review(did, wanted)}[kind]()
            except Exception as exc:  # keep the worker alive and tell the operator
                self.failed(kind, did, exc)
            finally:
                self.prune()

    def failed(self, kind, did, exc):
        logging.error('job failed %s %s', kind, did, exc_info=exc)
        reason = str(exc)[:300] if isinstance(exc, (RequestError, video.FilmError)) else providers.explain(exc) or f'処理中にエラーが起きました（{type(exc).__name__}）。'
        if kind == 'document':
            self.status(did, step='failed', error=reason)
        elif kind in ('trial', 'review'):
            self.status(did, **{kind: {'step': 'failed', 'error': reason}})
        else:
            self.status(did, video={'step': 'failed', 'label': VIDEO_STEPS['failed'], 'error': reason})
