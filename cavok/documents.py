"""Briefing documents: queue, collection, charts, analysis, and the video made from a finished document.

One job at a time, so a small shared VM is not overloaded. Everything about a
document lives in its own folder; the oldest ones are removed.
"""
import datetime as dt
import json
import logging
import os
import queue
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from . import analysis, charts, collector, detour, flight, mapsvg, point, providers, routes, script, spots, video
from .flight import RequestError
from .taf import JST

KEEP = int(os.environ.get('CAVOK_KEEP', '30'))
QUEUE_MAX = 3
FRESH_SECONDS = 120  # nothing older than this goes into a new document when the provider can be reached
DOCUMENT_ID = re.compile(r'^[0-9]{8}T[0-9]{6}-[0-9a-f]{6}$')
FILE_NAME = re.compile(r'^[A-Za-z0-9-]+\.png$')
STEPS = {'queued': '順番待ち', 'collecting': '実況・予報を整理', 'charts': '気象図を取得', 'grounding': '参考資料を検索', 'analysing': '図と電文を解析',
         'checking': '別のAIが事実確認', 'revising': '指摘を直す', 'done': '完成', 'failed': '失敗'}
VIDEO_STEPS = {'queued': '順番待ち', 'writing': '原稿を作成', 'speaking': '音声を作成', 'rendering': '図を作成', 'encoding': '動画に仕上げ', 'done': '完成', 'failed': '失敗'}


def now_jst():
    return dt.datetime.now(JST).isoformat(timespec='seconds')


def options():
    """Which AI can do each step with the keys that are set."""
    keys = providers.available()
    writer = os.environ.get('CAVOK_WRITER') or ('claude' if 'claude' in keys else keys[0] if keys else 'none')
    checker = os.environ.get('CAVOK_CHECKER') or next((k for k in keys if k != writer), writer)
    speakers = [k for k in ('gemini', 'openai') if k in keys]
    pick = lambda value, choices: value if value in choices else choices[0]
    return {'writer': {'choices': [*keys, 'none'], 'default': pick(writer, [*keys, 'none'])},
            'checker': {'choices': [*keys, 'none'], 'default': pick(checker, [*keys, 'none'])},
            'voice': {'choices': [*speakers, 'none'], 'default': pick(os.environ.get('CAVOK_VOICE'), [*speakers, 'none'])},
            'length': {'choices': script.LENGTHS, 'default': 'standard'},
            'labels': {**providers.LABELS, 'none': '使わない'}, 'models': {k: providers.MODELS[k] for k in keys}}


def choose(data, roles):
    known = options()
    if data is not None and (not isinstance(data, dict) or set(data) - set(roles)):
        raise RequestError('AIの指定が不正です。')
    chosen = {}
    for role in roles:
        value = (data or {}).get(role) or known[role]['default']
        if value not in known[role]['choices']:
            raise RequestError(f"{known['labels'].get(value, value)}は使えません。設定画面でAPIキーを入れてください。")
        chosen[role] = value
    return chosen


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
    def __init__(self, root, store, library, names=None):
        self.root, self.store, self.library, self.spots = Path(root), store, library, names or spots.Spots(library)
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs, self.lock = Jobs(maxsize=QUEUE_MAX), threading.Lock()
        for item in self.list():  # a restart ends running jobs; say so instead of waiting forever
            if item['step'] not in ('done', 'failed'):
                self.status(item['id'], step='failed', error='サーバーの再起動で中断しました。もう一度作成してください。')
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
                    status['label'] = STEPS[changes['step']]
                write_json(path, status)
            return status

    def used(self, did, call):
        """Add what one AI call used to the document's record: {'step/model': {calls, input, cached, written, output}}."""
        with self.lock:
            path = self.root / did / 'status.json'
            status = read_json(path)
            if not status:
                return  # deleted in the meantime
            total = status.setdefault('usage', {}).setdefault(f"{call['step']}/{call['model']}", {'calls': 0})
            total['calls'] += 1
            for k in ('input', 'cached', 'written', 'output'):
                total[k] = total.get(k, 0) + call[k]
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

    def read(self, did):
        folder = self.folder(did)
        if not folder:
            return None
        return {**self.status(did), 'document': read_json(folder / 'document.json'), 'chat': read_json(folder / 'chat.json') or []}

    def file(self, did, name):
        folder = self.folder(did)
        path = folder / name if folder and (name == 'video.mp4' or FILE_NAME.match(name)) else None
        return path if path and path.is_file() else None

    def enqueue(self, job):
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            raise Busy('作成待ちが混んでいます。少し待ってから、もう一度お試しください。') from None

    def submit(self, body, owner=None, plan=None):
        """owner: whose document it is, and whose AI keys it uses. plan: the id of the planned flight it is made for."""
        body = dict(body) if isinstance(body, dict) else body
        with providers.paid_by(owner):
            ai = choose(body.pop('ai', None) if isinstance(body, dict) else None, ('writer', 'checker'))
        req = flight.validate(body)
        did = dt.datetime.now(JST).strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(3)
        (self.root / did).mkdir()
        status = self.status(did, id=did, owner=owner, step='queued', created_at=now_jst(), request=req, ai=ai,
                             **({'plan': plan} if plan else {}))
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
        body = dict(body) if isinstance(body, dict) else body
        length = (body.pop('length', None) if isinstance(body, dict) else None) or 'standard'
        if length not in script.LENGTHS:
            raise RequestError('動画の長さの指定が不正です。')
        with providers.paid_by(by):
            voice = choose(body, ('voice',))['voice']
        self.enqueue(('video', did, (voice, length, by)))
        return self.status(did, video={'step': 'queued', 'label': VIDEO_STEPS['queued'], 'voice': voice})

    def remove(self, did):
        status = self.status(did)
        if status['step'] not in ('done', 'failed') or (status.get('video') or {}).get('step') not in (None, 'done', 'failed'):
            raise RequestError('作成中の資料は消せません。')
        shutil.rmtree(self.root / did)

    def build(self, did):
        folder, status, began = self.root / did, self.status(did), time.time()
        self.status(did, step='collecting')
        collector.freshen(self.store, FRESH_SECONDS)
        charts.forget(FRESH_SECONDS)
        notams, forecasts = self.store.read('notam'), (self.store.read('taf') or {}).get('forecasts') or {}
        bundle = flight.gather(self.store.read, status['request'])
        routes.refresh(self.root.parent / 'airways')
        for ending, words, way in flight.ways(status['request']):
            (bundle['back'] if ending else bundle)['detour'] = found = detour.find(bundle, way, self.store.read, ending=ending)
            if found:
                bundle['facts'].append(detour.fact(found, ending, words))
                bundle['attention'] = sorted([detour.point(found, ending, words), *bundle['attention']], key=lambda p: flight.ORDER[p['level']])
        self.status(did, step='charts', progress=[0, 0])
        planned = charts.plan(bundle, time.time())
        found = charts.collect(planned, bundle, folder, progress=lambda n, total: self.status(did, progress=[n, total]))
        read = point.facts(bundle, found)
        bundle['attention'], bundle['facts'] = point.points(bundle, read, found), bundle['facts'] + read
        bundle['spots'] = spots.of_flight(self.spots.active(), bundle)
        svg, used = mapsvg.route_map(bundle, 1200, 900, [('image/png', mapsvg.GSI)], lambda url: charts.http_get(url)[0], (4, 10), offers=detour.lines(bundle))
        mapsvg.to_png(svg, folder / 'route.png')

        def keep(passages, result, checks, notices):
            write_json(folder / 'document.json', {
                **bundle, 'charts': found, 'route_map': {'file': 'route.png', 'credit': '背景：国土地理院 淡色地図' if used else ''},
                'library': passages, 'result': result or analysis.without_ai(bundle, found), 'checks': checks, 'notices': notices,
                'notam_at': notams and notams['fetched_at'], 'tafs': {f['station']: forecasts[f['station']] for f in bundle['facts'] if f['type'] == 'TAF' and f['station'] in forecasts}, 'groups': charts.GROUPS, 'levels': charts.LEVELS, 'created_at': now_jst()})

        keep([], None, [], [])  # everything but the explanations can be briefed from now on
        self.status(did, step='grounding', progress=None, early=True)
        self.library.climate([a['icao'] for a in bundle['airports'].values()])
        bundle['facts'] += analysis.climatology(self.library, bundle)
        passages = analysis.ground(self.library, bundle, found)
        writer, checker, notices = status['ai']['writer'], status['ai']['checker'], []
        result, checks = None, []
        if writer != 'none':
            try:
                result, checks = analysis.analyse(writer, None if checker == 'none' else checker, bundle, found, passages, folder, lambda step: self.status(did, step=step))
            except Exception as exc:  # the collected data is still worth showing without the AI's text
                logging.exception('analysis failed %s', did)
                reason = str(exc) if isinstance(exc, analysis.AnalysisError) else providers.explain(exc) or type(exc).__name__
                notices.append(f'AIによる解説を作れませんでした（{reason[:200]}）。収集したデータ、図、規則による注意点だけの資料です。')
        else:
            notices.append('AIを使わずに作った資料です。注意点は規則で見つけたもので、図の解説は一般的な読み方です。')
        keep(passages, result, checks, notices)
        self.status(did, step='done', early=False, finished_at=now_jst(), took=round(time.time() - began))

    def film(self, did, wanted):
        voice, length, _ = wanted
        update = lambda step, **more: self.status(did, video={'step': step, 'label': VIDEO_STEPS[step], 'voice': voice, **more})
        folder, ai = self.root / did, self.status(did)['ai']
        usable = lambda name: name if name in providers.available() else 'none'
        document = read_json(folder / 'document.json')
        document['spots'] = spots.of_flight(self.spots.active(), document)  # a reading put right since then counts
        made = video.make(document, folder, voice, length, usable(ai['writer']), usable(ai['checker']),
                          lambda step, *done: update(step, progress=list(done) or None))
        update('done', created_at=now_jst(), **made)

    def prune(self):
        """Each person keeps the newest ones, so nobody's work pushes out somebody else's."""
        kept = {}
        for item in self.list():
            kept[item.get('owner')] = count = kept.get(item.get('owner'), 0) + 1
            if count > KEEP:
                shutil.rmtree(self.root / item['id'], ignore_errors=True)

    def work(self, stop):
        while not stop.is_set():
            try:
                kind, did, wanted = self.jobs.get(timeout=1)
            except queue.Empty:
                continue
            try:
                with providers.paid_by(self.status(did).get('owner') if kind == 'document' else wanted[2]), providers.metered(lambda call: self.used(did, call)):
                    self.build(did) if kind == 'document' else self.film(did, wanted)
            except Exception as exc:  # keep the worker alive and tell the operator
                logging.exception('job failed %s %s', kind, did)
                reason = str(exc)[:300] if isinstance(exc, (RequestError, video.FilmError)) else providers.explain(exc) or f'処理中にエラーが起きました（{type(exc).__name__}）。'
                if kind == 'document':
                    self.status(did, step='failed', error=reason)
                else:
                    self.status(did, video={'step': 'failed', 'label': VIDEO_STEPS['failed'], 'error': reason})
            finally:
                self.prune()
