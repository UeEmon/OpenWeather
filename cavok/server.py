"""HTTP server: the screens in web/ and their API.

It has no login of its own. The proxy in front asks for a password on every
address, because the reports may not be republished and AI calls cost money.
"""
import json
import logging
import mimetypes
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import documents, forecaster, mapsvg, places, providers, routes, swim
from .library import LIMIT
from .places import KINDS, PLACES, STATIONS

WEB = Path(__file__).resolve().parent.parent / 'web'
JSON_LIMIT = 32768  # two ways of 60 points each
PAGES = {'/': 'index.html', '/settings': 'settings.html', '/library': 'library.html', '/charts': 'charts.html'}
HEADERS = {'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'same-origin',
           'Content-Security-Policy': "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"}


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            path, query = url.path, urllib.parse.parse_qs(url.query)
            if path == '/health':
                return self.json(200, {'status': 'alive'})
            if path == '/api/stations':
                return self.json(200, {'kinds': KINDS, 'places': {c: {k: p[k] for k in ('name', 'kind', 'jma', 'lat', 'lon')} for c, p in PLACES.items()}})
            if path == '/api/place':
                words = (query.get('q') or [''])[0].strip()[:100]
                try:
                    return self.json(200, {'places': places.search(words) if words else []})
                except (OSError, ValueError):
                    return self.json(502, {'error': '住所の検索につながりません。緯度と経度を入れてください。'})
            if path == '/api/airways':
                routes.refresh(app.airways)
                return self.json(200, routes.AIRWAYS)
            if m := re.fullmatch(r'/api/tile/([4-8])/(\d{1,3})/(\d{1,3})', path):
                return self.tile(*map(int, m.groups()))
            if path == '/api/sources':
                return self.json(200, app.store.status())
            if path == '/api/options':
                return self.json(200, documents.options())
            if path == '/api/keys':
                return self.json(200, providers.key_status())
            if path == '/api/library':
                return self.json(200, {'sources': app.library.status()})
            if path == '/api/library/search':
                words = (query.get('q') or [''])[0].strip()[:200]
                return self.json(200, {'found': app.library.search([words], 9, STATIONS) if words else []})
            if path == '/api/atlas':
                return self.json(200, app.atlas.overview())
            if m := re.fullmatch(r'/api/atlas/([^/]+)', path):
                target = app.atlas.file(m[1])
                return self.file(target, 'private, max-age=86400') if target else self.missing()
            if path == '/api/documents':
                return self.json(200, {'documents': app.documents.list()})
            if path == '/api/plans':
                return self.json(200, {'plans': app.schedule.list()})
            if (m := re.fullmatch(r'/api/documents/([^/]+)/news', path)) and app.documents.folder(m[1]):
                try:
                    return self.json(200, app.schedule.news(m[1]))
                except ValueError as exc:
                    return self.json(400, {'error': str(exc)})
            if m := re.fullmatch(r'/api/documents/([^/]+)', path):
                found = app.documents.read(m[1])
                return self.json(200, found) if found else self.missing()
            if m := re.fullmatch(r'/api/documents/([^/]+)/([^/]+)', path):
                target = app.documents.file(m[1], m[2])
                return self.file(target, 'private, max-age=86400' if target.suffix == '.png' else 'no-store') if target else self.missing()
            if path.startswith('/api/'):
                return self.missing()
            name = PAGES.get(path, path[1:])
            target = WEB / name
            if not re.fullmatch(r'[a-z0-9-]+\.[a-z0-9]+', name) or not target.is_file():
                return self.missing()
            return self.file(target, 'no-cache')

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            origin = self.headers.get('Origin')
            if origin and urllib.parse.urlsplit(origin).netloc.lower() != self.headers.get('Host', '').lower():
                return self.json(403, {'error': '別のサイトからの操作は受け付けません。'})
            try:
                if path == '/api/library':
                    return self.upload()
                if path == '/api/swim':
                    return self.swim()
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    return self.json(415, {'error': 'JSONで送ってください。'})
                body = json.loads(self.body(JSON_LIMIT))
                if path == '/api/documents':
                    return self.json(202, app.documents.submit(body))
                if path == '/api/plans':
                    return self.json(201, app.schedule.add(body))
                if m := re.fullmatch(r'/api/plans/([0-9a-f]{12})/(now|time|delete)', path):
                    return self.json(200, {'plan': app.schedule.act(m[1], m[2], body)})
                if path == '/api/routes':
                    routes.refresh(app.airways)
                    return self.json(200, routes.answer(body, app.store.read))
                if path == '/api/keys':
                    status = providers.save_keys(body)
                    logging.info('API keys changed: %s', ', '.join(sorted(body)))
                    return self.json(200, status)
                if m := re.fullmatch(r'/api/sources/([a-z]+)', path):
                    app.store.change(m[1], body)
                    return self.json(200, app.store.status())
                if m := re.fullmatch(r'/api/library/([a-z0-9-]+)/delete', path):
                    app.library.remove(m[1])
                    return self.json(200, {'sources': app.library.status()})
                if (m := re.fullmatch(r'/api/documents/([^/]+)/(ask|video|delete)', path)) and app.documents.folder(m[1]):
                    if m[2] == 'ask':
                        question = body.get('question') if isinstance(body, dict) else None
                        return self.stream(forecaster.answer(app.documents, m[1], question))
                    if m[2] == 'video':
                        return self.json(202, app.documents.submit_video(m[1], body))
                    app.documents.remove(m[1])
                    return self.json(200, {'documents': app.documents.list()})
                return self.missing()
            except ValueError as exc:  # includes RequestError
                message = 'JSONの形式が不正です。' if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)) else str(exc)
                return self.json(400, {'error': message})

        def tile(self, z, x, y):
            """The background map of the plan screen. Only around Japan, so this is not an open relay."""
            south, west, north, east = mapsvg.JAPAN
            if not (mapsvg.x_of(west, z) // 256 <= x <= mapsvg.x_of(east, z) // 256 and mapsvg.y_of(north, z) // 256 <= y <= mapsvg.y_of(south, z) // 256):
                return self.missing()
            try:
                raw = app.atlas.tile(mapsvg.GSI.format(z=z, x=x, y=y))
            except (OSError, ValueError):
                return self.missing()
            self.start(200, 'image/png', 'private, max-age=604800', len(raw))
            self.wfile.write(raw)

        def body(self, limit):
            size = int(self.headers.get('Content-Length') or 0)
            if not 0 < size <= limit:
                self.close_connection = True
                raise ValueError(f'送れる大きさは{limit // 1024:,}KBまでです。')
            return self.rfile.read(size)

        def upload(self):
            name = urllib.parse.unquote(self.headers.get('X-Name', ''))
            app.library.upload(name, self.body(min(LIMIT, 64 * 1024 * 1024)))
            return self.json(201, {'sources': app.library.status()})

        def swim(self):
            """Several files in one body, one after another; X-Files lists [name, size, saved in ms]."""
            try:
                listed = [(str(name), int(size), int(saved) / 1000) for name, size, saved in json.loads(urllib.parse.unquote(self.headers.get('X-Files', '')))]
            except (TypeError, ValueError):
                listed = []
            body, files, start = self.body(min(LIMIT, 64 * 1024 * 1024)), [], 0
            for name, size, saved in listed:
                files.append((name, body[start:start + size], saved))
                start += size
            if not files or any(size <= 0 for _, size, _ in listed) or start != len(body):
                raise ValueError('ファイルの一覧が不正です。')
            return self.json(201, {'told': swim.take(app.store, app.airways, files), 'sources': app.store.status(), 'airways': {k: routes.AIRWAYS[k] for k in ('from', 'until')}})

        def missing(self):
            return self.json(404, {'error': '見つかりません。'})

        def start(self, code, kind, cache, length=None, **more):
            self.send_response(code)
            for key, value in {**HEADERS, 'Content-Type': kind, 'Cache-Control': cache, **({'Content-Length': str(length)} if length is not None else {}), **more}.items():
                self.send_header(key, value)
            self.end_headers()

        def json(self, code, data):
            raw = json.dumps(data, ensure_ascii=False).encode()
            self.start(code, 'application/json; charset=utf-8', 'no-store', len(raw))
            self.wfile.write(raw)

        def stream(self, events):
            """One JSON line per event. A closed screen does not stop the answer: it is kept with the document."""
            self.start(200, 'application/x-ndjson; charset=utf-8', 'no-store')
            here = True
            for event in events:
                if here:
                    try:
                        self.wfile.write(json.dumps(event, ensure_ascii=False).encode() + b'\n')
                        self.wfile.flush()
                    except OSError:
                        here = False

        def file(self, target, cache):
            size, start, more, code = target.stat().st_size, 0, {'Accept-Ranges': 'bytes'}, 200
            end = size - 1
            if (m := re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers.get('Range', ''))) and (m[1] or m[2]):
                start, end = (int(m[1]), min(end, int(m[2] or end))) if m[1] else (max(0, size - int(m[2])), end)
                if start > end:
                    return self.start(416, 'text/plain', 'no-store', 0, **{'Content-Range': f'bytes */{size}'})
                code, more['Content-Range'] = 206, f'bytes {start}-{end}/{size}'
            kind = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
            self.start(code, kind + ('; charset=utf-8' if kind.startswith('text/') else ''), cache, end - start + 1, **more)
            with open(target, 'rb') as f:
                f.seek(start)
                left = end - start + 1
                while left > 0 and (chunk := f.read(min(65536, left))):
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def log_message(self, *args):
            pass

    return Handler


def serve(app, port):
    return ThreadingHTTPServer(('0.0.0.0', port), handler(app))
