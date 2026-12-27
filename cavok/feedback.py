"""What people think of the briefings and of CAVOK itself: ratings, faults and wishes, and what became of them.

Kept in its own SQLite file. A rating carries a copy of the words it is about, taken from the document here and not
from the browser, because documents are removed after a while. Nothing here is sent to an AI or changes its answers.
"""
import contextlib
import json
import re
import sqlite3
import time
from pathlib import Path

from .analysis import STUDY
from .guard import Limits
from .guides import GUIDES

VERDICTS = {'good': '役に立った', 'bad': '直してほしい'}
REASONS = {'wrong': '事実と違う', 'unclear': '分かりにくい', 'missing': '足りない', 'needless': '要らない', 'other': 'そのほか'}
KINDS = {'rating': '資料とAIの評価', 'fault': '不具合', 'wish': '改修の要望'}
STATES = {'new': '未対応', 'doing': '対応中', 'done': '対応済み', 'declined': '見送り'}
WRITE = '内容を入れてください。'
COMMENT_MAX, QUOTE_MAX, PER_HOUR, PAGE = 2000, 2000, 120, 100


def words(data, key, most, needed=None):
    value = data.get(key) or ''
    if not isinstance(value, str) or len(value) > most:
        raise ValueError(f'{most:,}文字以内で入れてください。')
    value = value.encode('utf-8', 'ignore').decode().strip()  # half a surrogate pair cannot be stored
    if needed and not value:
        raise ValueError(needed)
    return value


def flight_name(request, airports):
    ends = [airports.get(k, {}).get('name') or request[k] for k in ('departure', 'arrival')]
    _, month, day, hour = re.match(r'(\d+)-(\d+)-(\d+)T(\d+:\d+)', request['etd']).groups()
    return f"{ends[0]}{' ⇄ ' if request.get('return') else ' → '}{ends[1]}　{int(month)}/{int(day)} {hour}"


def part(found, target):
    """(title, words, who made them) of one part of a document as Documents.read gives it, or None when there is no such part."""
    document, (kind, _, name) = found['document'], target.partition('-')
    if not document:
        return None
    if kind == 'answer':
        entry = next((e for e in found['chat'] if e['at'] == name), None)
        return entry and (f"{GUIDES.get(entry.get('who'), 'AI')}の回答「{entry['question']}」", entry['answer'], entry['by'])
    if found['step'] != 'done':  # the explanations are still to come
        return None
    result, by = document['result'], document['result']['by']
    if target == 'overall':
        return '資料全体', '\n'.join([result['headline'], *result['summary']]), by
    if target == 'study' and result.get('study'):
        study = result['study']
        return '地上・上空と悪天の解析', '\n'.join([study['overview'], *(f"{title}: {study[k]['text']}" for k, title in STUDY.items() if k in study)]), by
    if target == 'route' and result['route']:
        return '経路と上空', result['route']['explanation'], by
    if kind == 'point' and re.fullmatch(r'\d{1,2}', name) and int(name) < len(result['points']):
        point = result['points'][int(name)]
        return f"注意点「{point['title']}」", '\n'.join(filter(None, (point[k] for k in ('analysis', 'when', 'impact', 'check')))), by
    if kind == 'airport' and name in document['airports']:
        said = [a['explanation'] for a in result['airports'] if a['role'] == name] + [p['overview'] for p in result.get('places') or [] if p['role'] == name]
        return (f"空港「{document['airports'][name]['name']}」", '\n'.join(said), by) if said else None
    if kind == 'chart':
        read = next((c for c in result['charts'] if c['id'] == name), None)
        title = next((c['name'] for c in document['charts'] if c['id'] == name), name)
        return read and (f'気象図「{title}」', f"{read['finding']}\n{read['impact']}".strip(), by)
    return None


class Feedback:
    def __init__(self, path):
        self.path, self.limits = str(path), Limits()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS feedback(id INTEGER PRIMARY KEY AUTOINCREMENT, user INTEGER NOT NULL, kind TEXT NOT NULL, created REAL NOT NULL, '
                       'document TEXT, target TEXT, flight TEXT, title TEXT NOT NULL, quote TEXT NOT NULL, made_by TEXT NOT NULL, verdict TEXT, reasons TEXT NOT NULL, '
                       "comment TEXT NOT NULL, screen TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'new', reply TEXT NOT NULL DEFAULT '', UNIQUE(user, document, target))")

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def count(self, uid):
        self.limits.take([(uid, PER_HOUR, 3600)], '送信が続いたため、止めています。時間をおいて、もう一度お試しください。')

    def rate(self, uid, found, data):
        """One rating per person and part; a new one replaces it, on top of the list. Praise without a word needs no work."""
        target, verdict, reasons = data.get('target'), data.get('verdict'), data.get('reasons') or []
        if not isinstance(target, str) or verdict not in list(VERDICTS) or not isinstance(reasons, list) or any(r not in list(REASONS) for r in reasons):
            raise ValueError('評価の指定が不正です。')
        comment = words(data, 'comment', COMMENT_MAX)
        held = part(found, target)
        if not held:
            raise ValueError('評価する部分が見つかりません。画面を読み込み直してください。')
        title, quote, by = held
        self.count(uid)
        reasons = [r for r in REASONS if r in reasons] if verdict == 'bad' else []
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO feedback(user,kind,created,document,target,flight,title,quote,made_by,verdict,reasons,comment,screen,state) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (uid, 'rating', time.time(), found['id'], target, flight_name(found['document']['request'], found['document']['airports']), title, quote[:QUOTE_MAX],
                        f"{by['label']}（{by['model']}）" if by else '規則', verdict, json.dumps(reasons), comment, '', 'new' if verdict == 'bad' or comment else 'done'))
        return self.rated(uid, found['id'])

    def rated(self, uid, did):
        """This person's own ratings of one document."""
        with self.connect() as db:
            return {r['target']: {'id': r['id'], 'verdict': r['verdict'], 'reasons': json.loads(r['reasons']), 'comment': r['comment']}
                    for r in db.execute('SELECT * FROM feedback WHERE user=? AND document=?', (uid, did))}

    def report(self, uid, data):
        """A fault of CAVOK or a wish for it. The browser adds the screen and its own name, which the form shows."""
        kind = data.get('kind')
        if kind not in ('fault', 'wish'):
            raise ValueError('不具合か改修の要望かを選んでください。')
        title, comment, screen = words(data, 'title', 100, '件名を入れてください。'), words(data, 'comment', COMMENT_MAX, WRITE), words(data, 'screen', 500)
        self.count(uid)
        with self.connect() as db:
            db.execute("INSERT INTO feedback(user,kind,created,title,quote,made_by,reasons,comment,screen) VALUES (?,?,?,?,'','','[]',?,?)", (uid, kind, time.time(), title, comment, screen))

    def list(self, user, names, before=None):
        """The newest first, a page at a time: an administrator sees all, everybody else what they sent."""
        everything = user['role'] == 'admin'
        mine, who = ('1', ()) if everything else ('user=?', (user['id'],))
        with self.connect() as db:
            rows = db.execute(f'SELECT * FROM feedback WHERE {mine} AND id<? ORDER BY id DESC LIMIT ?', (*who, before or 2 ** 62, PAGE + 1)).fetchall()
            counts = db.execute(f'SELECT kind, state, COUNT(*) n FROM feedback WHERE {mine} GROUP BY kind, state', who).fetchall()
        items = [{**dict(r), 'reasons': [REASONS[x] for x in json.loads(r['reasons'])], 'by': names.get(r['user']) if r['user'] != user['id'] else None, 'own': r['user'] == user['id']} for r in rows[:PAGE]]
        return {'items': items, 'more': len(rows) > PAGE, 'open': {k: sum(c['n'] for c in counts if c['kind'] == k and c['state'] in ('new', 'doing')) for k in KINDS},
                'kinds': KINDS, 'states': STATES, 'verdicts': VERDICTS, 'admin': everything}

    def handle(self, fid, data):
        """The administrator's part: how far it is, and a reply that the sender sees."""
        state, reply = data.get('state'), words(data, 'reply', COMMENT_MAX)
        if state not in list(STATES):
            raise ValueError('対応の状況の指定が不正です。')
        with self.connect() as db:
            if not db.execute('UPDATE feedback SET state=?, reply=? WHERE id=?', (state, reply, fid)).rowcount:
                raise ValueError('見つかりません。画面を読み込み直してください。')

    def remove(self, fid, user):
        """Taken back by the sender, or cleared away by an administrator."""
        with self.connect() as db:
            if not db.execute('DELETE FROM feedback WHERE id=? AND (user=? OR ?)', (fid, user['id'], user['role'] == 'admin')).rowcount:
                raise ValueError('見つかりません。画面を読み込み直してください。')
