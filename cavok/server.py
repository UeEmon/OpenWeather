"""HTTP server: the screens in web/ and their API.

Everything under /api/ needs a login, because the reports may not be republished
and AI calls cost money. The files in web/ hold no data and are open. /setup makes
the first administrator: a public server keeps that address behind the proxy's password.
"""
import base64
import json
import logging
import mimetypes
import os
import re
import tempfile
import urllib.parse
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import cases, directory, documents, edition, forecaster, guides, inhouse, laws, mail, mapsvg, original, package, places, practice, providers, router, routes, spending, sponsors, sso, swim, typed, users
from .guard import Busy
from .library import CHOICES, LIMIT
from .places import KINDS, PLACES, STATIONS
from .spots import MAX_CSV

WEB = Path(__file__).resolve().parent.parent / 'web'
HOOK_LIMIT = 1024 * 1024
JSON_LIMIT = 32768  # two ways of 60 points each
PAGES = {'/': 'index.html', '/settings': 'settings.html', '/library': 'library.html', '/manage': 'manage.html', '/charts': 'charts.html', '/feedback': 'feedback.html', '/usage': 'usage.html', '/welcome': 'welcome.html', '/login': 'login.html', '/setup': 'login.html'}
ADMIN = re.compile(r'/api/(ai(?:/try)?|directory(?:/try|/sso|/sso/try)?|users|library|sources/.+|users/.+|library/.+|spots(?:/.+)?|readings(?:/.+)?|cases(?:/.+)?|practice(?:/.+)?|measure(?:/.+)?|feedback/.+/state|sponsors/rate)')  # changes that touch everybody
ACCOUNT = ('/setup', '/api/login', '/api/sso', '/api/logout', '/api/password', '/api/register', '/api/reset', '/api/finish')
HEADERS = {'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'same-origin',
           'Content-Security-Policy': "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"}


def sponsor():
    """The page that takes donations. Empty shows nothing; anything but an https address is left out."""
    url = os.environ.get('CAVOK_SPONSOR_URL', '').strip()
    return url if re.fullmatch(r'https://[^\s/]+(/\S*)?', url) else ''


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            path, query = url.path, urllib.parse.parse_qs(url.query)
            if path == '/health':
                return self.json(200, {'status': 'alive'})
            self.user = app.users.who(self.token())
            if path == '/api/me':
                return self.json(200, {**self.me(), 'mail': app.users.by_mail(), 'directory': app.users.by_directory(), 'sso': app.users.by_sso(), 'sponsor': sponsor(), 'giveback': app.sponsors.promised(), 'edition': {'name': edition.name(), 'label': edition.label()}})
            if path == '/api/puzzle':
                return self.json(200, app.users.puzzle.new())
            if path.startswith('/api/') and not self.user:
                return self.stranger()
            if (path in ('/api/users', '/api/directory', '/api/laws') or re.fullmatch(r'/api/library/(?!search$).+', path)) and self.user['role'] != 'admin':
                return self.refuse()
            if path == '/api/users':
                return self.json(200, app.users.overview())
            if path == '/api/directory':
                return self.json(200, directory.status())
            if path == '/api/ai':
                return self.json(200, inhouse.status() if self.user['role'] == 'admin' else {'mode': inhouse.mode()})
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
            if m := re.fullmatch(r'/api/tile/([4-9]|1[0-4])/(\d{1,5})/(\d{1,5})', path):
                return self.tile(*map(int, m.groups()))
            if path == '/api/sources':
                return self.json(200, app.store.status())
            if path == '/api/tafs':
                return self.json(200, typed.overview(app.store, self.user['id']))
            if path == '/api/options':
                with providers.paid_by(self.user['id'], app.documents.usual_fund(self.user['id'])):
                    return self.json(200, documents.options())
            if path == '/api/voices':
                return self.json(200, app.voices.overview(self.user['id']))
            if m := re.fullmatch(r'/api/voices/([^/]+)', path):
                target = app.voices.file(m[1])
                return self.file(target, 'private, max-age=31536000, immutable') if target else self.missing()
            if path == '/api/sponsors/me':
                return self.json(200, self.allowance())
            if path == '/api/sponsors' and self.user['role'] == 'admin':
                return self.json(200, {**app.sponsors.overview(app.users.names()), 'yen': spending.YEN})
            if path == '/api/keys':
                with providers.paid_by(self.user['id']):
                    return self.json(200, providers.key_status())
            if path == '/api/welcome':
                with providers.paid_by(self.user['id']):
                    return self.json(200, {'mode': inhouse.mode(), 'keys': providers.key_status(), 'speaks': providers.voiced(), 'until': {k: providers.TTS_ENDS.get(m) for k, m in providers.TTS_MODELS.items()}, 'cost': spending.alone()})
            if path == '/api/library':
                return self.json(200, {'sources': app.library.status(), 'topics': CHOICES})
            if path == '/api/laws':
                words = (query.get('q') or [''])[0].strip()[:100]
                try:
                    return self.json(200, {'laws': laws.find(law_title=words) if words else []})
                except (OSError, ValueError, KeyError):
                    return self.json(502, {'error': 'e-Gov法令検索につながりません。時間をおいて、もう一度お試しください。'})
            if path == '/api/spots':
                return self.json(200, {'spots': app.spots.active()})
            if path == '/api/spots/all' and self.user['role'] == 'admin':
                return self.json(200, {'spots': app.spots.all()})
            if path == '/api/spots.csv' and self.user['role'] == 'admin':
                raw = app.spots.csv()
                self.start(200, 'text/csv; charset=utf-8', 'no-store', len(raw), **{'Content-Disposition': 'attachment; filename="cavok-spots.csv"'})
                return self.wfile.write(raw)
            if path == '/api/readings' and self.user['role'] == 'admin':
                return self.json(200, app.readings.overview())
            if path == '/api/readings/try' and self.user['role'] == 'admin':
                return self.json(200, {'read': app.readings.aloud((query.get('q') or [''])[0][:300], app.spots.active())})
            if path == '/api/readings.csv' and self.user['role'] == 'admin':
                raw = app.readings.csv()
                self.start(200, 'text/csv; charset=utf-8', 'no-store', len(raw), **{'Content-Disposition': 'attachment; filename="cavok-readings.csv"'})
                return self.wfile.write(raw)
            if path == '/api/library/search':
                words = (query.get('q') or [''])[0].strip()[:200]
                return self.json(200, {'found': app.library.search([words], 9, STATIONS) if words else []})
            if m := re.fullmatch(r'/api/library/([a-z0-9-]+)', path):
                start = (query.get('start') or ['0'])[0]
                found = app.library.contents(m[1], int(start) if re.fullmatch(r'[0-9]{1,6}', start) else 0)
                return self.json(200, found) if found else self.missing()
            if path == '/api/atlas':
                return self.json(200, app.atlas.overview())
            if m := re.fullmatch(r'/api/atlas/([^/]+)', path):
                target = app.atlas.file(m[1])
                return self.file(target, 'private, max-age=86400') if target else self.missing()
            if path == '/api/cases' and self.user['role'] == 'admin':
                return self.json(200, app.cases.overview())
            if path == '/api/practice' and self.user['role'] == 'admin':
                with providers.paid_by(self.user['id']):
                    return self.json(200, practice.overview(app.documents.list(), {p['id'] for p in app.documents.measure.problems()}))
            if path == '/api/measure' and self.user['role'] == 'admin':
                return self.json(200, app.documents.measure.overview())
            if (m := re.fullmatch(r'/api/documents/([^/]+)/weather', path)) and self.user['role'] == 'admin' and self.mine(m[1]):
                return self.json(200, {'weather': cases.weather((app.documents.read(m[1]) or {}).get('document') or {})})
            if path == '/api/feedback':
                before = (query.get('before') or [''])[0]
                return self.json(200, self.told(int(before) if re.fullmatch(r'\d{1,15}', before) else None))
            if path == '/api/documents':
                return self.json(200, {'documents': self.documents()})
            if path == '/api/usage':  # everybody's own; not even an administrator sees another person's
                return self.json(200, app.documents.book.book(self.user['id'], (query.get('month') or [None])[0]))
            if path == '/api/plans':
                return self.json(200, {'plans': self.plans()})
            if (m := re.fullmatch(r'/api/documents/([^/]+)/news', path)) and self.mine(m[1]):
                try:
                    return self.json(200, app.schedule.news(m[1]))
                except ValueError as exc:
                    return self.json(400, {'error': str(exc)})
            if (m := re.fullmatch(r'/api/documents/([^/]+)/feedback', path)) and self.mine(m[1]):
                return self.json(200, {'rated': app.feedback.rated(self.user['id'], m[1])})
            if m := re.fullmatch(r'/api/documents/([^/]+)', path):
                found = app.documents.read(m[1]) if self.mine(m[1]) else None
                return self.json(200, {**found, 'yen': spending.YEN}) if found else self.missing()
            if m := re.fullmatch(r'/api/documents/([^/]+)/([^/]+)', path):
                target = app.documents.file(m[1], m[2]) if self.mine(m[1]) else None
                more = {'Content-Disposition': f'attachment; filename="cavok-{m[1]}.zip"'} if m[2] == 'package.zip' else {}
                return self.file(target, 'private, max-age=86400' if target.suffix == '.png' else 'no-store', **more) if target else self.missing()
            if path.startswith('/api/'):
                return self.missing()
            name = PAGES.get(path, path[1:])
            target = WEB / name
            if not re.fullmatch(r'[a-z0-9-]+\.[a-z0-9]+', name) or not target.is_file():
                return self.missing()
            if target.suffix == '.html' and not self.user and path not in ('/login', '/setup'):
                to = '/setup' if app.users.empty() else '/login?next=' + urllib.parse.quote(self.path, safe='')
                return self.start(303, 'text/plain', 'no-store', 0, Location=to)
            if path == '/' and self.newcomer():
                return self.start(303, 'text/plain', 'no-store', 0, Location='/welcome')
            return self.file(target, 'no-cache')

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            origin = self.headers.get('Origin')
            if origin and urllib.parse.urlsplit(origin).netloc.lower() != self.headers.get('Host', '').lower():
                return self.json(403, {'error': '別のサイトからの操作は受け付けません。'})
            self.user = app.users.who(self.token())
            try:
                if path == '/api/sponsors/webhook':
                    return self.hook()
                if path in ACCOUNT:
                    return self.account(path)
                if not self.user:
                    return self.stranger()
                if ADMIN.fullmatch(path) and self.user['role'] != 'admin':
                    return self.refuse()
                if path == '/api/library':
                    return self.upload()
                if path == '/api/spots/import':
                    count = app.spots.take(self.body(MAX_CSV))
                    return self.json(200, {'count': count, 'spots': app.spots.all()})
                if path == '/api/readings/import':
                    count = app.readings.take(self.body(MAX_CSV))
                    return self.json(200, {'count': count, **app.readings.overview()})
                if path == '/api/swim':
                    return self.swim()
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    return self.json(415, {'error': 'JSONで送ってください。'})
                pack = re.fullmatch(r'/api/documents/([^/]+)/package', path)
                body = json.loads(self.body(package.HTML_LIMIT if pack else JSON_LIMIT))
                if pack and self.mine(pack[1]):
                    return self.pack(pack[1], body.get('html') if isinstance(body, dict) else None)
                if path == '/api/estimate':
                    return self.json(200, app.documents.preview(body, self.user['id'], strict=False))
                if path == '/api/preview':  # a whole plan, just before it is ordered
                    planned = isinstance(body, dict) and 'brief_at' in body
                    return self.json(200, (app.schedule if planned else app.documents).preview(body, self.user['id']))
                if m := re.fullmatch(r'/api/sponsors/(claim|prove|forget|come|leave)', path):
                    {'claim': lambda: app.sponsors.claim(self.user['id'], body), 'prove': lambda: app.sponsors.prove(self.user['id']), 'forget': lambda: app.sponsors.forget(self.user['id']),
                     'come': lambda: app.sponsors.come(self.user['id']), 'leave': lambda: app.documents.leave(self.user['id'])}[m[1]]()
                    return self.json(200, self.allowance())
                if path == '/api/sponsors/rate':
                    app.sponsors.set_rate(body)
                    logging.info('share for donors changed by %s: %s%%', self.user['id'], body['rate'])
                    return self.json(200, {**app.sponsors.overview(app.users.names()), 'yen': spending.YEN})
                if path == '/api/documents':
                    return self.json(202, app.documents.submit(body, self.user['id']))
                if (m := re.fullmatch(r'/api/documents/([^/]+)/trial', path)) and self.mine(m[1]):
                    if self.user['role'] != 'admin':
                        return self.refuse()
                    return self.json(202, app.documents.submit_trial(m[1], self.user['id']))
                if path == '/api/measure':
                    app.documents.measure.begin(self.user['name'], isinstance(body, dict) and body.get('cases') is True)
                    return self.json(202, app.documents.measure.overview())
                if m := re.fullmatch(r'/api/measure/([0-9a-f]{12})/(stop|delete)', path):
                    app.documents.measure.act(m[1], m[2])
                    return self.json(200, app.documents.measure.overview())
                if m := re.fullmatch(r'/api/measure/problem/([^/]+)(/delete)?', path):
                    if m[2]:
                        app.documents.measure.drop(m[1])
                    elif self.mine(m[1]):
                        app.documents.measure.keep(app.documents.status(m[1]), app.documents.folder(m[1]))
                    else:
                        return self.missing()
                    return self.json(200, app.documents.measure.overview())
                if path == '/api/practice':
                    return self.json(202, app.documents.submit_practice(self.user['id']))
                if (m := re.fullmatch(r'/api/practice/([^/]+)/(review|\d{1,3})', path)) and self.mine(m[1]):
                    if not isinstance(body, dict):
                        raise ValueError('JSONの形式が不正です。')
                    if m[2] == 'review':
                        return self.json(202, app.documents.submit_review(m[1], self.user['id'], body.get('provider')))
                    return self.json(200, app.documents.judge(m[1], int(m[2]), body.get('verdict'), self.user['name']))
                if path == '/api/plans':
                    return self.json(201, app.schedule.add(body, self.user['id']))
                if (m := re.fullmatch(r'/api/plans/([0-9a-f]{12})/(now|time|delete)', path)) and (plan := next((p for p in self.plans() if p['id'] == m[1]), None)):
                    if m[2] != 'delete' and (plan['owner'] or providers.FIRST) != self.user['id']:
                        return self.json(403, {'error': '資料を作るとその人のAIの利用料がかかるため、予定を動かせるのは本人だけです。'})
                    return self.json(200, {'plan': app.schedule.act(m[1], m[2], body)})
                if (path.startswith('/api/feedback') or path.endswith('/feedback')) and not isinstance(body, dict):
                    raise ValueError('JSONの形式が不正です。')
                if path == '/api/feedback':
                    app.feedback.report(self.user['id'], body)
                    return self.json(201, self.told())
                if m := re.fullmatch(r'/api/feedback/(\d{1,15})/(state|delete)', path):
                    app.feedback.handle(int(m[1]), body) if m[2] == 'state' else app.feedback.remove(int(m[1]), self.user)
                    return self.json(200, self.told())
                if (m := re.fullmatch(r'/api/documents/([^/]+)/feedback', path)) and self.mine(m[1]):
                    return self.json(200, {'rated': app.feedback.rate(self.user['id'], app.documents.read(m[1]), body)})
                if (m := re.fullmatch(r'/api/documents/([^/]+)/originals', path)) and self.mine(m[1]):
                    return self.json(200, {'originals': original.mark(app.documents, m[1], self.user['name'], body)})
                if path == '/api/tafs' or re.fullmatch(r'/api/tafs/(check|delete)', path):
                    if not isinstance(body, dict):
                        raise ValueError('JSONの形式が不正です。')
                    station, text = str(body.get('station')), body.get('text')
                    if path.endswith('check'):
                        return self.json(200, typed.shown(typed.read(text, station)))
                    typed.remove(app.store, self.user['id'], station) if path.endswith('delete') else typed.save(app.store, self.user['id'], station, text)
                    return self.json(200, typed.overview(app.store, self.user['id']))
                if path == '/api/routes':
                    routes.refresh(app.airways)
                    return self.json(200, routes.answer(body, app.store.read))
                if path.startswith('/api/directory'):
                    if not edition.onprem():
                        raise ValueError('職員アカウントとの連携は、オンプレ版で使えます。')
                    if path == '/api/directory/sso':
                        told = sso.save(body)
                        logging.info('key for single sign-on changed by %s', self.user['id'])
                        return self.json(200, told)
                    try:
                        if path == '/api/directory/sso/try':
                            if (ticket := self.ticket()) is None:
                                return self.negotiate()
                            try:
                                name = sso.person(ticket)
                            except sso.Refused as exc:
                                return self.json(200, {'ok': False, 'told': exc.why})
                            good, told = directory.attempt(name)
                            return self.json(200, {'ok': good, 'told': told})
                        if path.endswith('try'):
                            good, told = directory.attempt(users.address_of(body, plain=True))
                            return self.json(200, {'ok': good, 'told': told})
                        told = directory.save(body)
                        logging.info('directory changed by %s', self.user['id'])
                        return self.json(200, told)
                    except directory.Failed as exc:
                        return self.json(502, {'error': str(exc)})
                if path == '/api/ai':
                    told = inhouse.save(body)
                    logging.info('AI switched by %s: %s', self.user['id'], told['mode'])
                    return self.json(200, told)
                if path == '/api/ai/try':
                    if not edition.onprem():
                        raise ValueError('部内の生成AIは、オンプレ版で使えます。')
                    with tempfile.TemporaryDirectory() as work:
                        return self.stream(inhouse.attempt(work))
                if path == '/api/users/invite':
                    made = app.users.invite(body)
                    logging.info('invitation made by %s', self.user['id'])
                    return self.json(201, {**made, **app.users.overview()})
                if m := re.fullmatch(r'/api/users/(\d{1,9})/link', path):
                    made = app.users.renew(int(m[1]))
                    logging.info('link for user %s made by %s', m[1], self.user['id'])
                    return self.json(201, {**made, **app.users.overview()})
                if path == '/api/users':
                    app.users.set(body)
                    logging.info('ways in changed by %s: %s', self.user['id'], body)
                    return self.json(200, app.users.overview())
                if m := re.fullmatch(r'/api/users/(\d{1,9})', path):
                    app.users.change(int(m[1]), body, self.user)
                    logging.info('user %s changed by %s: %s', m[1], self.user['id'], body)
                    return self.json(200, app.users.overview())
                if path == '/api/keys':
                    with providers.paid_by(self.user['id']):  # everybody's own; nobody can reach another person's
                        status = providers.save_keys(body)
                    logging.info('API keys changed by %s: %s', self.user['id'], ', '.join(sorted(body)))
                    return self.json(200, status)
                if path in ('/api/keys/try', '/api/router/begin', '/api/router/finish') and not inhouse.allowed('claude'):
                    raise ValueError('いまは部内の生成AIだけを使う設定です。外部の生成AIは登録できません。')
                if path == '/api/keys/try':  # saved only when its company does not refuse it
                    name, key = (body.get(k) if isinstance(body, dict) else None for k in ('provider', 'key'))
                    app.users.limits.take([(('key', self.user['id']), 20, 600)], 'キーを確かめた回数が多いため、止めています。10分ほど待ってから、もう一度お試しください。')
                    if not isinstance(name, str):
                        raise ValueError('AIの指定が不正です。')
                    doubt = providers.try_key(name, key)
                    with providers.paid_by(self.user['id']):
                        status = providers.save_keys({name: key})
                    logging.info('API keys changed by %s: %s', self.user['id'], name)
                    return self.json(200, {'keys': status, 'doubt': doubt})
                if path == '/api/router/begin':
                    scheme = 'https' if self.headers.get('X-Forwarded-Proto') == 'https' else 'http'
                    return self.json(200, {'url': router.begin(self.user['id'], f"{scheme}://{self.headers.get('Host', '')}")})
                if path == '/api/router/finish':
                    key = router.finish(self.user['id'], body.get('code') if isinstance(body, dict) else None)
                    with providers.paid_by(self.user['id']):
                        status = providers.save_keys({router.NAME: key})
                    logging.info('API keys changed by %s: %s', self.user['id'], router.NAME)
                    return self.json(200, {'keys': status, 'unpaid': router.unpaid(key)})
                if (m := re.fullmatch(r'/api/voices/([a-z]+)', path)) and m[1] in guides.SIX:
                    app.users.limits.take([(('voice', self.user['id']), 20, 600)], '声を頼んだ回数が多いため、止めています。10分ほど待ってから、もう一度お試しください。')
                    try:
                        return self.json(200, app.voices.make(self.user['id'], m[1]))
                    except providers.ProviderError as exc:
                        return self.json(502, {'error': str(exc)})
                if path == '/api/welcome':
                    app.users.guided(self.user['id'])
                    return self.json(200, {'guided': True})
                if m := re.fullmatch(r'/api/sources/([a-z]+)', path):
                    app.store.change(m[1], body)
                    return self.json(200, app.store.status())
                if path == '/api/spots':
                    app.spots.save(body)
                    return self.json(200, {'spots': app.spots.all()})
                if m := re.fullmatch(r'/api/spots/(\d{1,9})/delete', path):
                    app.spots.remove(int(m[1]))
                    return self.json(200, {'spots': app.spots.all()})
                if path == '/api/cases':
                    app.cases.save(body, self.user['name'])
                    return self.json(200, app.cases.overview())
                if m := re.fullmatch(r'/api/cases/(\d{1,9})/(use|rest|delete)', path):
                    app.cases.act(int(m[1]), m[2], self.user['name'])
                    logging.info('correction case %s: %s by %s', m[1], m[2], self.user['id'])
                    return self.json(200, app.cases.overview())
                if path == '/api/readings':
                    app.readings.save(body)
                    return self.json(200, app.readings.overview())
                if m := re.fullmatch(r'/api/readings/(\d{1,9})/delete', path):
                    app.readings.remove(int(m[1]))
                    return self.json(200, app.readings.overview())
                if path == '/api/library/again':
                    app.library.again()
                    return self.json(200, {'sources': app.library.status()})
                if path == '/api/library/law':
                    try:
                        app.library.add_law(body.get('id') if isinstance(body, dict) else None)
                    except (OSError, KeyError):
                        return self.json(502, {'error': 'e-Gov法令検索につながりません。時間をおいて、もう一度お試しください。'})
                    return self.json(201, {'sources': app.library.status()})
                if m := re.fullmatch(r'/api/library/([a-z0-9-]+)/(change|again|delete)', path):
                    if m[2] == 'change':
                        app.library.change(m[1], body)
                    else:
                        {'again': app.library.again, 'delete': app.library.remove}[m[2]](m[1])
                    logging.info('library %s: %s by %s', m[1], m[2], self.user['id'])
                    return self.json(200, {'sources': app.library.status()})
                if (m := re.fullmatch(r'/api/documents/([^/]+)/(ask|video|delete)', path)) and self.mine(m[1]):
                    if m[2] == 'ask':
                        question = body.get('question') if isinstance(body, dict) else None
                        with providers.paid_by(self.user['id'], app.documents.answer_fund(self.user['id'])), providers.metered(lambda call: app.documents.used(m[1], call)):  # who asks pays
                            return self.stream(forecaster.answer(app.documents, m[1], question))
                    if m[2] == 'video':
                        return self.json(202, app.documents.submit_video(m[1], body, self.user['id']))
                    app.documents.remove(m[1])
                    return self.json(200, {'documents': self.documents()})
                return self.missing()
            except Busy as exc:
                return self.json(429, {'error': str(exc)})
            except ValueError as exc:  # includes RequestError
                message = 'JSONの形式が不正です。' if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)) else str(exc)
                return self.json(400, {'error': message})

        def hook(self):
            """What GitHub Sponsors reports. No login: the signature shows who sent it."""
            if not sponsors.secret():
                return self.missing()
            raw = self.body(HOOK_LIMIT)
            try:
                sponsors.signed(raw, self.headers.get('X-Hub-Signature-256'))
            except sponsors.Forged as exc:
                return self.json(403, {'error': str(exc)})
            event = json.loads(raw)
            known = self.headers.get('X-GitHub-Event') == 'sponsorship'
            return self.json(200, {'received': app.sponsors.take(self.headers.get('X-GitHub-Delivery'), event) if known else 'ignored'})

        def allowance(self):
            return {**app.sponsors.mine(self.user['id']), 'yen': spending.YEN}

        def token(self):
            try:
                jar = SimpleCookie(self.headers.get('Cookie', ''))
            except CookieError:
                return None
            return jar[self.cookie()].value if self.cookie() in jar else None

        def ticket(self):
            """What the browser proves the sign-in of the computer with, or None."""
            kind, _, value = self.headers.get('Authorization', '').partition(' ')
            if kind.lower() != 'negotiate':
                return None
            try:
                return base64.b64decode(value.strip(), validate=True)
            except ValueError:
                return b''

        def negotiate(self):
            """Asks for the ticket. A browser that has none, or may not send it to this site, stops here."""
            return self.json(401, {'error': 'このブラウザは、パソコンのサインインを送りませんでした。IDとパスワードで入ってください。'}, **{'WWW-Authenticate': 'Negotiate'})

        def cookie(self):
            """__Host-: the browser then takes it only over HTTPS and from this very host, not from a neighbour's name."""
            return '__Host-cavok' if self.headers.get('X-Forwarded-Proto') == 'https' else 'cavok'

        def me(self):
            return {'state': 'ok' if self.user else 'setup' if app.users.empty() else 'login', 'user': self.user}

        def newcomer(self):
            """Somebody without any AI key who has not yet been shown how to get one."""
            with providers.paid_by(self.user['id']):
                return inhouse.allowed('claude') and not providers.available() and app.users.unguided(self.user['id'])

        def stranger(self):
            return self.json(401, {'error': 'ログインしてください。'})

        def refuse(self):
            return self.json(403, {'error': '管理者だけができる操作です。'})

        def account(self, path):
            """Sign-up, login, logout and passwords."""
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                return self.json(415, {'error': 'JSONで送ってください。'})
            body = json.loads(self.body(JSON_LIMIT))
            if not isinstance(body, dict):
                raise ValueError('JSONの形式が不正です。')
            address = self.headers.get('X-Forwarded-For', self.client_address[0]).split(',')[-1].strip()  # what the proxy itself saw
            token = None
            if path in ('/api/register', '/api/reset'):
                app.users.ask(path[5:], body, address)
                return self.json(202, {'sent': True})
            if path == '/setup':
                token = app.users.setup(body)
            elif path == '/api/login':
                token = app.users.login(body, address)
            elif path == '/api/sso':
                if app.users.by_sso() and self.ticket() is None:
                    return self.negotiate()
                token = app.users.single(self.ticket() or b'', address)
            elif path == '/api/finish':
                token, state = app.users.finish(body)
                if not token:
                    return self.json(200, {'state': state})
            elif path == '/api/logout':
                app.users.logout(self.token())
            elif not self.user:
                return self.stranger()
            else:
                token = app.users.change_password(self.user, body, address)
            self.user, name = app.users.who(token), self.cookie()
            secure = '; Secure' if name.startswith('__Host-') else ''
            return self.json(200, self.me(), **{'Set-Cookie': f'{name}={token or ""}; Path=/; HttpOnly; SameSite=Lax; Max-Age={users.SESSION_SECONDS if token else 0}{secure}'})

        def mine(self, did):
            return bool(app.documents.folder(did)) and app.documents.open_to(app.documents.status(did), self.user)

        def signed(self, items):
            """What this person may see; an administrator also sees who made it."""
            names = app.users.names() if self.user['role'] == 'admin' else {}
            owner = lambda i: i.get('owner') or providers.FIRST
            return [{**i, 'by': names.get(owner(i)) if owner(i) != self.user['id'] else None} for i in items if app.documents.open_to(i, self.user)]

        def documents(self):
            return self.signed(app.documents.list())

        def plans(self):
            return self.signed(app.schedule.list())

        def told(self, before=None):
            """Feedback, each with whether its document is still there."""
            listed = app.feedback.list(self.user, app.users.names() if self.user['role'] == 'admin' else {}, before)
            for item in listed['items']:
                item['open_document'] = bool(item['document'] and self.mine(item['document']))
            return listed

        def tile(self, z, x, y):
            """The background map of the plan screen. Only around Japan, so this is not an open relay."""
            south, west, north, east = mapsvg.JAPAN
            if not (mapsvg.x_of(west, z) // 256 <= x <= mapsvg.x_of(east, z) // 256 and mapsvg.y_of(north, z) // 256 <= y <= mapsvg.y_of(south, z) // 256):
                return self.missing()
            try:
                url = mapsvg.GSI.format(z=z, x=x, y=y)
                raw = app.atlas.tile(url) if z <= 8 else app.atlas.get(url)[0]  # the closer ones are too many to keep in memory; the browser keeps them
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

        def pack(self, did, html):
            try:
                return self.json(200, package.make(app.documents, did, html))
            except (OSError, RuntimeError) as exc:
                logging.error('package failed %s: %s', did, exc)
                return self.json(500, {'error': 'ZIPを作れませんでした。時間をおいて、もう一度お試しください。'})

        def upload(self):
            name, topic = (urllib.parse.unquote(self.headers.get(k, '')) for k in ('X-Name', 'X-Topic'))
            app.library.upload(name, self.body(min(LIMIT, 64 * 1024 * 1024)), topic or CHOICES[-1], self.headers.get('X-Replace'))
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

        def json(self, code, data, **more):
            raw = json.dumps(data, ensure_ascii=False).encode()
            self.start(code, 'application/json; charset=utf-8', 'no-store', len(raw), **more)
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

        def file(self, target, cache, **more):
            size, start, more, code = target.stat().st_size, 0, {'Accept-Ranges': 'bytes', **more}, 200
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
