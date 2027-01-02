"""Practice documents: flights that the program makes up, on public data alone, so that an AI of a company may look for the errors of the own AI.

What the organisation's own AI writes about a real flight never leaves the house. Here nothing real is left in it: no person types the
flight, and what is not public (NOTAMs and reports from SWIM, typed forecasts, added documents, names of places, correction cases) is never
read for it. outgoing() looks at all of that once more before anything is sent. What the company's AI says is a hint. Only a person
decides whether it is right, and makes a correction case of it.
"""
import datetime as dt
import random
import re
import tempfile
from pathlib import Path

from . import analysis, cases, inhouse, providers, units
from .flight import RequestError
from .taf import JST

FLIGHTS = (  # from, to, minutes, feet. Levels follow the direction: odd to the east, even to the west.
    ('RJTT', 'RJCC', 90, 37000), ('RJCC', 'RJTT', 95, 36000), ('RJTT', 'RJFF', 115, 36000), ('RJFF', 'RJTT', 95, 37000), ('RJTT', 'ROAH', 165, 38000), ('ROAH', 'RJTT', 140, 39000),
    ('RJBB', 'RJCC', 110, 35000), ('RJGG', 'RJFK', 85, 30000), ('RJFK', 'RJGG', 75, 29000), ('RJTT', 'RJSK', 60, 27000), ('RJTT', 'RJNK', 60, 24000), ('RJNK', 'RJTT', 60, 25000),
    ('RJOO', 'RJFU', 75, 20000), ('RJOO', 'RJSN', 60, 21000), ('RJSS', 'RJOO', 80, 18000), ('RJCC', 'RJCB', 45, 13000), ('RJOT', 'RJFT', 70, 10000), ('RJOA', 'RJFK', 75, 12000))
ROUGH = re.compile(r'TS|CB|SN|FZ|FG|BR|DZ|RA|BLSN|G\d\dKT|\b[01]\d00\b|(?:BKN|OVC|VV)00\d')
BEST_OF = 4  # of the roughest flights, so that not every one is the same
HIDDEN = ('notam', 'navwarn')
# What a practice document may hold. Anything new stays inside until somebody has thought about it.
FACTS = ('METAR', 'TAF', 'TAF判定', 'SIGMET', '航空機からの報告', '上空の予報', '上空の気圧配置の計算', '地上天気図の解析', '衛星・レーダーと経路', '悪天予想図と経路', '空港の下層の計算', '空港の気候')
NOTICES = ('NOTAM', '航行警報')  # only the line that there are none
MOST = 20

SYSTEM = analysis.CHECK_SYSTEM + """

この資料は、公開データと架空の飛行で作った練習用の資料である。部内の生成AIが書いた文章の誤りを見つけ、人が確かめて「訂正事例」にするための指摘を書く。
- 図の読み違いと、説明の筋の誤りを先に挙げる。書き方の好みや、足りない説明への注文は挙げない。確かな誤りがなければ、issuesを空にする。
- quoteには、誤っている文を資料の文章（document）からそのまま写す。1件に1文とする。
- rightには、正しい読み方を、別の日にも使える形で短く書く（どの図のどこを、どの順に見るか）。
- basisには、根拠にした図やデータの名前と、そこに見えるものを書く。図から読み切れないときは、そう書く。
"""
TEXT = {'type': 'string'}
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['issues'], 'properties': {'issues': {'type': 'array', 'items': {
    'type': 'object', 'additionalProperties': False, 'required': ['where', 'chart', 'kind', 'quote', 'problem', 'right', 'basis'],
    'properties': {'where': TEXT, 'chart': {'type': 'string', 'enum': list(cases.CHARTS.values())}, 'kind': {'type': 'string', 'enum': list(cases.KINDS)}, 'quote': TEXT, 'problem': TEXT, 'right': TEXT, 'basis': TEXT}}}}}


def reviewers():
    """The AIs of companies that may be asked now. None while the switch allows the own AI alone."""
    return [k for k in ('openai', 'claude', 'gemini') if inhouse.allowed(inhouse.NAME) and providers.configured(k)]


def usable():
    return providers.configured(inhouse.NAME)


class Public:
    """The store without what is not public."""

    def __init__(self, store):
        self.store = store

    def read(self, kind):
        return None if kind in HIDDEN else self.store.held(kind)  # read() would mix in the reports from SWIM


def plan(store, flown=(), now=None, pick=random):
    """A made-up flight, rather where the weather is bad: there is more to get wrong. flown: (from, to) of those made before."""
    forecasts = (Public(store).read('taf') or {}).get('forecasts') or {}
    rough = lambda f: sum(len(set(ROUGH.findall(forecasts.get(code, {}).get('rawTAF') or ''))) for code in f[:2])
    left = [f for f in FLIGHTS if f[:2] not in set(flown)] or list(FLIGHTS)
    start, end, minutes, feet = pick.choice(sorted(left, key=rough, reverse=True)[:BEST_OF])
    began = (now or dt.datetime.now(JST)).replace(minute=0, second=0, microsecond=0) + dt.timedelta(minutes=10 * pick.randrange(12, 25))
    told = lambda t: t.strftime('%Y-%m-%dT%H:%M')
    return {'departure': start, 'arrival': end, 'etd': told(began), 'eta': told(began + dt.timedelta(minutes=minutes)), 'altitude_ft': feet, 'waypoints': []}


def without(bundle):
    """The notices that were not read on purpose are told as such, and are no points to attend to."""
    gone = {f['id'] for f in bundle['facts'] if f['type'] in NOTICES}
    return {**bundle, 'facts': [{**f, 'note': f"練習用の資料では、{f['type']}を使いません。解説にも書きません。"} if f['id'] in gone else f for f in bundle['facts']], 'attention': [p for p in bundle['attention'] if not p['refs'] or not set(p['refs']) <= gone]}


def outgoing(status, document, library):
    """Raises unless this is a practice document with nothing in it that has to stay inside."""
    def refuse(what):
        raise RequestError(f'外部の生成AIに送れません（{what}）。')
    if status.get('practice') is not True or document.get('practice') is not True:
        refuse('練習用の資料ではありません')
    request = document['request']
    if not any((request['departure'], request['arrival'], request.get('altitude_ft')) == (a, b, feet) for a, b, _, feet in FLIGHTS) or request.get('waypoints') or request.get('sites') or request.get('return') or document.get('back'):
        refuse('プログラムが作った飛行ではありません')
    if document.get('notams') or document.get('navwarns') or document.get('spots') or document.get('detour'):
        refuse('公開データでないものが入っています')
    if strange := {f['type'] for f in document['facts'] if f['type'] not in FACTS and not (f['type'] in NOTICES and not f.get('available') and not f.get('raw'))}:
        refuse('送ってよいと決めていないデータ: ' + '、'.join(sorted(strange)))
    if library.inside(document['library']):
        refuse('追加した資料の文章が入っています')


def run(provider, status, document, folder, library, generate=providers.generate_json):
    """{'label', 'model', 'issues'}: what this AI objects to, each with the sentence it means."""
    outgoing(status, document, library)
    result = {k: v for k, v in document['result'].items() if k != 'by'}
    with tempfile.TemporaryDirectory() as work:
        parts = analysis.parts_to_check(document, document['charts'], document['library'], result, folder, Path(work))
        found, model = generate(provider, SYSTEM, parts, SCHEMA, 'practice_review')
    whole, kinds = re.sub(r'\s', '', ''.join(texts(result))), {name: key for key, name in cases.CHARTS.items()}
    issues = [{**{k: units.in_knots(i[k].strip()) if k != 'quote' else i[k].strip() for k in ('where', 'kind', 'quote', 'problem', 'right', 'basis')}, 'chart': kinds.get(i['chart'], ''),
               'quoted': re.sub(r'\s', '', i['quote']) in whole} for i in found['issues'] if i['problem'].strip()][:MOST]
    return {'label': providers.LABELS[provider], 'model': model, 'issues': issues}


def texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for v in value.values() if isinstance(value, dict) else value:
            yield from texts(v)


def overview(documents, problems=()):
    """For the administrator's screen. problems: the ids of those kept for measuring. Call it inside providers.paid_by."""
    made = [{'id': s['id'], 'request': s['request'], 'step': s['step'], 'problem': s['id'] in problems, 'label': s.get('label'), 'review': (s.get('review') or {}).get('step'),
             'issues': [i.get('verdict') for i in (s.get('review') or {}).get('issues', [])]} for s in documents if s.get('practice')]
    return {'usable': usable(), 'reviewers': [{'name': k, 'label': providers.LABELS[k], 'model': providers.MODELS[k]} for k in reviewers()], 'documents': made}
