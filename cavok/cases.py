"""Mistakes of the organisation's own AI that a person has confirmed, and how the chart or the data is read rightly.

An administrator writes a case down from a rating, and a case is used only after an administrator has confirmed it against the original.
The cases most like today's flight go to the organisation's own AI as warnings. They quote documents that may not leave the house,
so they have a file of their own, are not in the reference library, and for_ai() gives nothing to any other AI. What an AI says
about its own text never becomes a case by itself.
"""
import contextlib
import json
import re
import sqlite3
from pathlib import Path

from . import inhouse
from .documents import now_jst
from .stages import SEEN

CHARTS = {'': '図ではなく文章・データ', 'surface': '地上天気図', 'satellite': '衛星画像', 'radar': 'レーダー', 'sigwx': '国内悪天予想図', 'low': '下層悪天予想図', 'upper': '高層天気図（解析）',
          'forecast': '数値予報の天気図（予想）', 'section': '断面図', 'elements': '要素別の予想図', 'aerodrome': '空港の時系列予報'}
KINDS = (*SEEN[:-1], '時刻・時間帯', '値・単位', '飛行への影響', SEEN[-1])
WEATHER = ('冬型', '台風', '低気圧', '前線', '高気圧', '等圧線が狭い', '春', '夏', '秋', '冬')
SEASONS = ('冬', '冬', '春', '春', '春', '夏', '夏', '夏', '秋', '秋', '秋', '冬')
STATES = {'waiting': '確認待ち', 'used': '使用中', 'resting': '休止中'}
LENGTHS = {'wrong': ('誤っていた文', 600), 'right': ('正しい読み方', 600), 'basis': ('根拠', 400)}
MOST, PER_CHART, FOR_AI = 500, 2, 3
NARROW_KM = 250
HALF = str.maketrans('０１２３４５６７８９．，：', '0123456789.,:')
# Figures that name a chart or a level, not a value of that day.
KEPT = re.compile(r'(?<!\d)(?:(?:925|850|700|500|300|250|200) ?hPa|0 ?℃)|\d[\d,.:]*')

ABOUT = """過去に間違えた読み方（cases。人が原図で確かめたもの。wrongは誤り、rightは正しい読み方、basisは根拠）。別の日の資料なので、値は「○」で隠してある:
{}
同じ間違いをしないための注意としてだけ使う。casesにある場所・現象・時刻を、今回のものとして書かない。casesに触れた文も書かない。今回の図とデータがcasesと違えば、今回の図とデータに従う。"""


def chart_kind(chart_id):
    """'chart:upper-300/2' -> 'upper'"""
    kind = re.split('[-/]', str(chart_id).removeprefix('chart:'))[0]
    return kind if kind in CHARTS else ''


def weather(document):
    """The sort of weather of a flight, from what the code computed on JMA's surface chart."""
    out = []
    for f in document.get('facts') or []:
        if f.get('id') != 'pressure' or not f.get('available') or not f.get('charts'):
            continue
        chart = f['charts'][0]
        near = ' '.join(s['kind'] for s in chart.get('systems', []) if s.get('why'))
        out += [name for name, words in (('台風', '台風|熱帯低気圧'), ('低気圧', '(?<!熱帯)低気圧'), ('高気圧', '高気圧')) if re.search(words, near)] + (['前線'] if chart.get('fronts') else [])
        tight = [g for g in chart.get('gradient', []) if (g.get('interval_km') or 9999) <= NARROW_KM]
        out += ['等圧線が狭い'] if tight else []
        season = SEASONS[int(document['request']['etd'][5:7]) - 1]
        out += [season] + (['冬型'] if season == '冬' and any(g.get('wind_from') in ('北', '北北西', '北西', '西北西') for g in tight) else [])
    return [w for w in WEATHER if w in out]


def hidden(text):
    """Without the values of that day, which a model would otherwise carry into today's text."""
    return KEPT.sub(lambda m: m[0] if re.search('hPa|℃', m[0]) else '○', text.translate(HALF))


def clean(data):
    if not isinstance(data, dict):
        raise ValueError('訂正事例の形式が不正です。')
    out = {'chart': data.get('chart', ''), 'kind': data.get('kind'), 'weather': data.get('weather', [])}
    if not isinstance(out['chart'], str) or out['chart'] not in CHARTS or out['kind'] not in KINDS or not isinstance(out['weather'], list) or any(w not in WEATHER for w in out['weather']):
        raise ValueError('図、種類、天気の型の指定が不正です。')
    out['weather'] = [w for w in WEATHER if w in out['weather']]
    for key, (name, most) in LENGTHS.items():
        value = data.get(key)
        value = value.encode('utf-8', 'ignore').decode().strip() if isinstance(value, str) else ''
        if not value:
            raise ValueError(f'{name}を入れてください。')
        if len(value) > most:
            raise ValueError(f'{name}は{most}文字までです。')
        out[key] = value
    return out


class Cases:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute("CREATE TABLE IF NOT EXISTS correction(id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT NOT NULL DEFAULT 'waiting', data TEXT NOT NULL, "
                       'made_by TEXT NOT NULL, made_at TEXT NOT NULL, confirmed_by TEXT, confirmed_at TEXT)')

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def all(self):
        with self.connect() as db:
            return [{**{k: r[k] for k in r.keys() if k != 'data'}, **json.loads(r['data'])} for r in db.execute('SELECT * FROM correction ORDER BY id DESC')]

    def overview(self):
        return {'cases': self.all(), 'charts': CHARTS, 'kinds': KINDS, 'weather': WEATHER, 'states': STATES, 'usable': inhouse.allowed(inhouse.NAME)}

    def save(self, data, name):
        """A new case, or other words for one. Either way somebody has to confirm it before it is used."""
        case, cid, who = clean(data), data.get('id'), re.sub('@.*', '', name)
        with self.connect() as db:
            if cid is None:
                if db.execute('SELECT COUNT(*) FROM correction').fetchone()[0] >= MOST:
                    raise ValueError(f'登録できる訂正事例は{MOST}件までです。')
                db.execute('INSERT INTO correction(data, made_by, made_at) VALUES (?,?,?)', (json.dumps(case, ensure_ascii=False), who, now_jst()))
            elif not isinstance(cid, int) or not db.execute("UPDATE correction SET data=?, state='waiting', confirmed_by=NULL, confirmed_at=NULL WHERE id=?", (json.dumps(case, ensure_ascii=False), cid)).rowcount:
                raise ValueError('この訂正事例は、もう消されています。')

    def act(self, cid, what, name):
        """use: confirmed against the original by this person; rest: no longer given to the AI; delete."""
        with self.connect() as db:
            done = (db.execute('DELETE FROM correction WHERE id=?', (cid,)) if what == 'delete' else db.execute("UPDATE correction SET state='resting' WHERE id=? AND state='used'", (cid,)) if what == 'rest' else
                    db.execute("UPDATE correction SET state='used', confirmed_by=?, confirmed_at=? WHERE id=?", (re.sub('@.*', '', name), now_jst(), cid)))
            if not done.rowcount:
                raise ValueError('見つかりません。画面を読み込み直してください。')

    def for_ai(self, provider, document, charts):
        """The cases most like this flight, the nearest first, for the organisation's own AI alone."""
        if provider != inhouse.NAME:
            return []
        today, shown, per, out = set(weather(document)), {chart_kind(c['id']) for c in charts if c['available']} | {''}, {}, []
        alike = lambda c: len(today & set(c['weather']))
        for c in sorted((c for c in self.all() if c['state'] == 'used' and c['chart'] in shown and (alike(c) or not c['weather'])), key=alike, reverse=True):
            if per.setdefault(c['chart'], 0) < PER_CHART:
                per[c['chart']] += 1
                out.append({'id': c['id'], 'chart': CHARTS[c['chart']], 'chart_kind': c['chart'], 'kind': c['kind'], **{k: hidden(c[k]) for k in LENGTHS}})
        return out


def told(cases):
    """The words with which cases go to the AI, or nothing."""
    return '\n\n' + ABOUT.format(json.dumps([{k: c[k] for k in ('chart', 'kind', *LENGTHS)} for c in cases[:FOR_AI]], ensure_ascii=False)) if cases else ''
