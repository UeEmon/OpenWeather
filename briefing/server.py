"""Briefing video service: queue -> facts -> AI script -> fact check -> speech -> MP4.

Runs one job at a time so a small VM is not overloaded. Generation costs AI
API fees, so Caddy puts every public route of this service behind the admin
login. /render/* is internal: only the headless browser in this container uses it.
"""
import datetime as dt
import json
import logging
import mimetypes
import os
import queue
import re
import secrets
import shutil
import signal
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import facts
import providers
import scriptgen
import speech

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get('BRIEFING_DATA', '/data/briefings'))
API_BASE = os.environ.get('COLLECTOR_URL', 'http://ocean-data:8080')
CESIUM_DIR = Path(os.environ.get('CESIUM_DIR', '/srv/openweather/vendor/cesium'))
PORT = int(os.environ.get('PORT', '8090'))
FPS = int(os.environ.get('BRIEFING_FPS', '10'))
KEEP = int(os.environ.get('BRIEFING_KEEP', '30'))
QUEUE_MAX = 3
GSI_TILES = os.environ.get('BRIEFING_GSI_TILES', '1') == '1'
JOB_ID = re.compile(r'^[0-9]{8}T[0-9]{6}-[0-9a-f]{6}$')
JST = dt.timezone(dt.timedelta(hours=9))
STEPS = {'queued': '待機中', 'collecting': 'データ収集', 'writing': '原稿作成', 'checking': '事実確認',
         'speaking': '音声合成', 'rendering': '動画描画', 'done': '完了', 'failed': '失敗'}

jobs = queue.Queue(maxsize=QUEUE_MAX)
lock = threading.Lock()


def now_jst():
    return dt.datetime.now(JST)


def ai_options():
    keys = providers.available()
    writer = os.environ.get('BRIEFING_WRITER') or ('claude' if 'claude' in keys else (keys[0] if keys else 'template'))
    others = [k for k in keys if k != writer]
    checker = os.environ.get('BRIEFING_CHECKER') or (others[0] if others else (writer if writer in keys else 'none'))
    return {'writer': {'choices': keys + ['template'], 'default': writer},
            'checker': {'choices': keys + ['none'], 'default': checker},
            'tts': {'choices': ['voicevox'] + keys + ['none'], 'default': os.environ.get('BRIEFING_TTS', 'voicevox')},
            'labels': {**providers.LABELS, 'template': '定型文（AIなし）', 'none': 'なし', 'voicevox': 'VOICEVOX'},
            'models': {k: providers.MODELS[k] for k in keys}}


def validate_ai(data):
    opts = ai_options()
    if data is None:
        data = {}
    if not isinstance(data, dict) or set(data) - {'writer', 'checker', 'tts'}:
        raise facts.RequestError('aiの指定が不正です。')
    chosen = {}
    for role in ('writer', 'checker', 'tts'):
        value = data.get(role) or opts[role]['default']
        if value not in opts[role]['choices']:
            raise facts.RequestError(f'{role}に{value}は使えません（APIキー未設定または未対応）。')
        chosen[role] = value
    return chosen


def job_dir(job_id):
    if not JOB_ID.match(job_id or ''):
        return None
    return DATA / job_id


def read_status(job_id):
    path = job_dir(job_id)
    try:
        return json.loads((path / 'status.json').read_text()) if path else None
    except (OSError, ValueError):
        return None


def write_status(job_id, **changes):
    with lock:
        status = read_status(job_id) or {}
        status.update(changes, updated_at=now_jst().isoformat(timespec='seconds'))
        if 'step' in changes:
            status['step_label'] = STEPS.get(changes['step'], changes['step'])
        tmp = job_dir(job_id) / 'status.tmp'
        tmp.write_text(json.dumps(status, ensure_ascii=False))
        tmp.replace(job_dir(job_id) / 'status.json')
        return status


def list_jobs():
    if not DATA.exists():
        return []
    items = [read_status(p.name) for p in sorted(DATA.iterdir(), reverse=True) if JOB_ID.match(p.name)]
    return [{k: s.get(k) for k in ('id', 'step', 'step_label', 'created_at', 'request', 'ai', 'title', 'error', 'duration')}
            for s in items if s]


def prune():
    old = sorted((p for p in DATA.iterdir() if JOB_ID.match(p.name)), reverse=True)[KEEP:]
    for path in old:
        shutil.rmtree(path, ignore_errors=True)


def submit(body):
    ai = validate_ai(body.pop('ai', None) if isinstance(body, dict) else None)
    req = facts.validate_request(body)
    job_id = now_jst().strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(3)
    job_dir(job_id).mkdir(parents=True)
    status = write_status(job_id, id=job_id, step='queued', created_at=now_jst().isoformat(timespec='seconds'), request=req, ai=ai)
    try:
        jobs.put_nowait(job_id)
    except queue.Full:
        shutil.rmtree(job_dir(job_id), ignore_errors=True)
        raise facts.RequestError('生成待ちが混雑しています。しばらくしてから再度お試しください。') from None
    return status


def jst_label(iso):
    return dt.datetime.fromisoformat(iso).astimezone(JST).strftime('%Y/%m/%d %H:%M JST')


def build_timeline(bundle, script, times, duration, credits, ai_written):
    scenes = [{**s, **t} for s, t in zip(script['scenes'], times)]
    return {'title': script['title'], 'airports': bundle['airports'], 'route': bundle['route'], 'corners': bundle['corners'],
            'waypoints': bundle['request']['waypoints'], 'etd': bundle['request'].get('etd'), 'sea': bundle['sea'],
            'sigmets': [{'id': f['id'], 'coords': f['coords']} for f in bundle['facts'] if f['type'] == 'SIGMET' and f.get('coords')],
            'facts': {f['id']: {k: v for k, v in f.items() if k != 'coords'} for f in bundle['facts']},
            'scenes': scenes, 'duration': duration, 'ai_written': ai_written, 'gsi_tiles': GSI_TILES, 'credits': credits,
            'collected_at_jst': jst_label(bundle['collected_at']), 'generated_at_jst': now_jst().strftime('%Y/%m/%d %H:%M JST')}


def credits_for(ai, script_meta):
    writer = script_meta['writer']
    names = [f"原稿: {providers.LABELS.get(writer['provider'], '定型文')}" + (f" ({writer['model']})" if writer.get('model') else '')]
    for check in script_meta['checks'][-1:]:
        names.append(f"事実確認: {providers.LABELS[check['provider']]} ({check['model']})")
    names.append(speech.credit(ai['tts']))
    names.append('気象: NOAA/NWS AWC（原報 気象庁等）・Open-Meteo')
    if GSI_TILES:
        names.append('地図: 国土地理院・Natural Earth')
    return names


def run(job_id):
    from render import render_video
    path = job_dir(job_id)
    status = read_status(job_id)
    req, ai = status['request'], status['ai']
    write_status(job_id, step='collecting')
    bundle = facts.gather(API_BASE, req)
    (path / 'facts.json').write_text(json.dumps(bundle, ensure_ascii=False))
    write_status(job_id, step='writing')
    script, meta = scriptgen.write(bundle, facts.focus_options(bundle), ai['writer'], ai['checker'])
    (path / 'script.json').write_text(json.dumps({'script': script, 'meta': meta}, ensure_ascii=False))
    write_status(job_id, step='speaking', title=script['title'], script=script, ai_meta=meta)
    times, duration = speech.narrate(ai['tts'], script['scenes'], path / 'narration.wav')
    timeline = build_timeline(bundle, script, times, duration, credits_for(ai, meta), meta['writer']['provider'] != 'template')
    (path / 'timeline.json').write_text(json.dumps(timeline, ensure_ascii=False))
    write_status(job_id, step='rendering', duration=round(duration, 1), progress=0)
    render_video(f'http://127.0.0.1:{PORT}', job_id, duration, path / 'narration.wav', path / 'video.part.mp4', FPS,
                 log=lambda n, total: write_status(job_id, progress=round(n / total * 100)))
    (path / 'video.part.mp4').replace(path / 'video.mp4')
    write_status(job_id, step='done', progress=100)


def worker(stop):
    while not stop.is_set():
        try:
            job_id = jobs.get(timeout=1)
        except queue.Empty:
            continue
        try:
            run(job_id)
        except (facts.RequestError, scriptgen.ScriptError, providers.ProviderError) as exc:
            write_status(job_id, step='failed', error=str(exc))
        except Exception as exc:  # keep the worker alive; record the reason for the operator
            logging.error('job %s failed\n%s', job_id, traceback.format_exc())
            write_status(job_id, step='failed', error=f'{type(exc).__name__}: {str(exc)[:300]}')
        finally:
            prune()


def recover():
    """Jobs interrupted by a restart are marked failed rather than silently resumed."""
    DATA.mkdir(parents=True, exist_ok=True)
    for item in list_jobs():
        if item['step'] not in ('done', 'failed'):
            write_status(item['id'], step='failed', error='サービス再起動で中断されました。再作成してください。')


def static_file(root, rel):
    target = (root / rel).resolve()
    if root.resolve() not in target.parents or not target.is_file():
        return None
    return target


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == '/health':
            return self.json(200, {'status': 'alive'})
        if path == '/api/v1/briefings':
            return self.json(200, {'jobs': list_jobs()})
        if path == '/api/v1/briefings/options':
            return self.json(200, ai_options())
        m = re.match(r'^/api/v1/briefings/([^/]+)(/video\.mp4)?$', path)
        if m:
            status = read_status(m.group(1))
            if not status:
                return self.json(404, {'error': 'not_found'})
            if not m.group(2):
                return self.json(200, status)
            video = job_dir(m.group(1)) / 'video.mp4'
            return self.file(video, 'video/mp4', download=f"briefing-{m.group(1)}.mp4") if video.exists() else self.json(404, {'error': 'not_ready'})
        m = re.match(r'^/render/jobs/([^/]+)/timeline\.json$', path)
        if m and job_dir(m.group(1)) and (job_dir(m.group(1)) / 'timeline.json').exists():
            return self.file(job_dir(m.group(1)) / 'timeline.json', 'application/json')
        if path.startswith('/render/'):
            target = static_file(HERE / 'render', path[len('/render/'):])
            if target:
                return self.file(target)
        if path.startswith('/vendor/cesium/'):
            target = static_file(CESIUM_DIR, urllib.parse.unquote(path[len('/vendor/cesium/'):]))
            if target:
                return self.file(target)
        return self.json(404, {'error': 'not_found'})

    def do_POST(self):
        if self.path != '/api/v1/briefings':
            return self.json(404, {'error': 'not_found'})
        origin = self.headers.get('Origin')
        if origin and urllib.parse.urlsplit(origin).netloc.lower() != self.headers.get('Host', '').lower():
            return self.json(403, {'error': 'cross_origin_denied'})
        if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            return self.json(415, {'error': 'json_required'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 8192:
                raise facts.RequestError('リクエストが大きすぎます。')
            return self.json(202, submit(json.loads(self.rfile.read(size))))
        except (facts.RequestError, ValueError) as exc:
            return self.json(400, {'error': str(exc)})

    def json(self, code, data):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    def file(self, target, ctype=None, download=None):
        size = target.stat().st_size
        start, end = 0, size - 1
        m = re.match(r'^bytes=(\d*)-(\d*)$', self.headers.get('Range', ''))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start, end = int(m.group(1)), min(size - 1, int(m.group(2) or size - 1))
            else:
                start = max(0, size - int(m.group(2)))
            if start > end:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.end_headers()
                return
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        else:
            self.send_response(200)
        self.send_header('Content-Type', ctype or mimetypes.guess_type(target.name)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(end - start + 1))
        self.send_header('Accept-Ranges', 'bytes')
        if download:
            self.send_header('Content-Disposition', f'inline; filename="{download}"')
        self.end_headers()
        with open(target, 'rb') as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def log_message(self, *args):
        pass


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    recover()
    stop = threading.Event()
    server = ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
    signal.signal(signal.SIGTERM, lambda *_: (stop.set(), threading.Thread(target=server.shutdown, daemon=True).start()))
    threading.Thread(target=worker, args=(stop,), daemon=True).start()
    logging.info('briefing service on %s, AI keys: %s', PORT, providers.available() or 'none')
    server.serve_forever()


if __name__ == '__main__':
    main()
