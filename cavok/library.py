"""Reference library: official aviation-weather texts and the rules of aviation, searched to ground the explanations (RAG).

Texts are fetched from the publishers' sites, cut into passages with their page
and heading, and kept only in this server's SQLite file. The search is lexical
(FTS5 with BM25): Japanese is indexed as two-character pieces, English by word
stem. A small glossary adds the English and variant spellings, and the AI adds
its own search words, so no embedding service or key is needed. An article that
a question names by its number is looked up directly.
"""
import contextlib
import hashlib
import html
import json
import logging
import re
import sqlite3
import subprocess
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

from . import laws
from .collector import USER_AGENT
from .places import STATIONS, with_jma
from .store import utc

SOURCES = json.loads((Path(__file__).parent / 'library.json').read_text(encoding='utf-8'))
CLIMATE_URL = 'https://www.jma.go.jp/jma/kishou/know/kouku/2_kannsoku/28_kikohyo/{}.pdf'
CHECK_DAYS, LAW_DAYS, RETRY_HOURS = 30, 7, 6
LIMIT = 128 * 1024 * 1024
SIZE = {'ja': 700, 'en': 1500}
MAX_UPLOADS, MAX_LAWS = 50, 50
RULES = '規則'  # the topic of laws, ordinances and circulars, searched apart from the meteorology
SPOTS = '地点の呼称'  # the operator's own names for places, see spots.py; like the rules, looked up when they are asked for
READINGS = '呼称法'  # how figures and words are read aloud, see readings.py; looked up when a question is about it
TOPICS = (RULES, READINGS, SPOTS, '電文', '航空', '天気図', '気象学', '衛星・レーダー', '用語', '空港の気候', '追加した資料')
CHOICES = [t for t in TOPICS if t not in (READINGS, SPOTS, '空港の気候')]  # what an added document may be filed under
CJK = r'\u3040-\u30ff\u3400-\u9fff\u3005'
RUN = re.compile(f'[{CJK}]+|[a-z0-9]+')
CONTENT = re.compile('[\u3400-\u9fff\u3005]+|[\u30a1-\u30fa\u30fc]+|[a-z0-9]+')
STOP = set('条件 場合 説明 影響 必要 注意 今日 明日 今回 計画 時刻 予定 理由 意味 方法 可能性 可能 確認 質問 状況 情報 気象 天気 予報 航空 飛行 空港 '
           '何 今 便 図 時 中 the a an of to in is are and or for on at with what how why when does do my this that be it'.split())
# Written forms that differ between texts, and the English words of the FAA handbook.
GLOSSARY = {
    '着氷': ['icing', 'structural icing'], '乱気流': ['turbulence', '乱流'], '晴天乱気流': ['clear air turbulence', 'CAT'],
    '山岳波': ['mountain wave'], 'ウインドシアー': ['ウィンドシアー', 'ウインドシア', 'ウィンドシア', 'low-level wind shear'],
    '鉛直シアー': ['鉛直シア', 'vertical wind shear'], 'マイクロバースト': ['microburst', 'ダウンバースト'], 'ダウンバースト': ['downburst', 'microburst'],
    'ガストフロント': ['gust front'], '積乱雲': ['cumulonimbus'], '雷': ['雷雨', 'thunderstorm', 'lightning'], '霧': ['fog'], '放射霧': ['radiation fog'],
    '移流霧': ['advection fog'], '視程': ['visibility'], 'シーリング': ['雲底', 'ceiling'], '雲底': ['cloud base', 'ceiling'], '前線': ['front'],
    '寒冷前線': ['cold front'], '温暖前線': ['warm front'], '閉塞前線': ['occluded front'], 'ジェット気流': ['強風軸', 'jet stream'], '強風軸': ['jet stream'],
    '圏界面': ['tropopause'], '寒冷低気圧': ['寒冷渦', 'cutoff low'], '逆転層': ['temperature inversion'], '火山灰': ['volcanic ash'],
    '台風': ['tropical cyclone'], '雪': ['降雪', 'snow'], '横風': ['crosswind'], '海陸風': ['海風', 'sea breeze'], '過冷却': ['supercooled'],
    '相当温位': ['equivalent potential temperature'], '渦度': ['vorticity'], '不安定': ['instability'], '凍結高度': ['融解層', 'freezing level'],
    'VMC': ['有視界気象状態'], 'IMC': ['計器気象状態'], 'VFR': ['有視界飛行方式'], 'IFR': ['計器飛行方式'], '最低気象条件': ['最低の気象条件'],
    'VV': ['鉛直視程', 'vertical visibility'], '悪天予想図': ['significant weather chart'], '衛星画像': ['satellite imagery'], 'レーダー': ['radar'], '密度高度': ['density altitude'],
}

SELECT = 'SELECT p.rowid, p.sid, p.page, p.heading, p.text, s.title, s.publisher, s.url, s.version FROM passage p JOIN source s ON s.id=p.sid'


def normal(text):
    return unicodedata.normalize('NFKC', text)


def tokens(text):
    """Two-character pieces of Japanese runs and whole Latin words."""
    out = []
    for run in RUN.findall(normal(text).lower()):
        if run[0] >= '\u3040':
            out += [run[i:i + 2] for i in range(len(run) - 1)] or [run]
        else:
            out.append(run)
    return ' '.join(out)


def singles(text):
    return ' '.join(re.findall('[\u3400-\u9fff]', normal(text)))


def expand(queries):
    """The queries plus the glossary's words for every term found in them."""
    joined, extra = normal(' '.join(queries)), []
    for term, words in GLOSSARY.items():
        if any(normal(w).lower() in joined.lower() for w in (term, *(w for w in words if ord(w[0]) >= 0x3040))):
            extra += [term, *words]
    return [*queries, *extra]


def match(queries):
    """An FTS5 expression: any of the content words, each as a phrase."""
    parts = []
    for query in expand(queries):
        for run in CONTENT.findall(normal(query).lower()):
            if run in STOP:
                continue
            if '\u3400' <= run[0] <= '\u9fff' and len(run) == 1:
                parts.append(f'chars:"{run}"')
            elif run[0] >= '\u3040':
                parts.append(f'tokens:"{tokens(run)}"')
                if len(run) > 4 and run[0] >= '\u3400':  # long compounds are often written apart
                    parts += [f'tokens:"{run[i:i + 2]}"' for i in range(0, len(run) - 1, 2) if run[i:i + 2] not in STOP]
            elif len(run) > 1:
                parts.append(f'tokens:"{run}"')
                if m := re.fullmatch(r'([a-z]{2,})\d+', run):  # VV001, BKN008: the group itself is in the texts
                    parts.append(f'tokens:"{m[1]}"')
    return ' OR '.join(dict.fromkeys(parts))


class PageText:
    """Text of one document as (page or None, heading, paragraph text)."""

    @staticmethod
    def html(raw):
        text = raw.decode('utf-8', 'replace')
        main = re.search(r'<main.*?</main>', text, re.S)
        text = main[0] if main else text
        text = re.sub(r'<(script|style|nav)\b.*?</\1>|<ul class="(?:breadcrumb|submenu)">.*?(?=<(?:h1|h2|p|div|table)\b)', '', text, flags=re.S)
        parts = re.split(r'<h[1-4][^>]*>(.*?)</h[1-4]>', text, flags=re.S)
        clean = lambda s: re.sub(r'\n\s*\n+', '\n', re.sub(r'[ \t\u3000]+', ' ', html.unescape(re.sub(r'<[^>]+>', '', re.sub(r'<br\s*/?>|</(?:p|li|tr|div|dt|dd|h\d)>', '\n', s))))).strip()
        out = [(None, '', clean(parts[0]))]
        out += [(None, clean(h).replace('\n', ' '), clean(body)) for h, body in zip(parts[1::2], parts[2::2])]
        return [(p, h, t) for p, h, t in out if t]

    @staticmethod
    def pdf(path, tables=False):
        """tables: keep the column layout and every number, one passage a page."""
        done = subprocess.run(['pdftotext', '-enc', 'UTF-8', *(['-layout'] if tables else []), str(path), '-'], capture_output=True, timeout=300)
        if done.returncode:
            raise ValueError('pdftotext failed')
        out, heading = [], ''
        pages = enumerate(done.stdout.decode('utf-8', 'replace').split('\f'), 1)
        if tables:
            return [(n, '', '\n'.join(normal(x).rstrip() for x in page.split('\n') if x.strip())) for n, page in pages if page.strip()]
        for number, page in pages:
            lines = [re.sub(r'\s+', ' ', normal(line)).strip() for line in page.split('\n')]
            lines = [x for x in lines if x and not re.fullmatch(r'[\d\s.\-–]+|Chapter \d+, .*|\d+-\d+', x)]
            if sum(bool(re.search(r'\.{4,}|…{2,}|・{4,}', x)) for x in lines) > 4:  # contents pages
                continue
            text, first = '', True
            for line in lines:
                if re.match(r'(\d+([.\-]\d+){1,4}|第\d+[章節]|\d+\.)\s*\D', line) and len(line) < 80 and '。' not in line and '、' not in line:
                    if text:
                        out.append((number, heading, text))
                    heading, text, first = line, '', False
                else:
                    joint = '' if text and ord(text[-1]) >= 0x3000 and ord(line[0]) >= 0x3000 else ' '
                    text += (joint if text else '') + line
            if text:
                out.append((number, heading, text))
        return out


def passages(sections, lang, whole=False, join=True):
    """Join and cut the sections into passages of a similar size, never across pages. whole: one section, one passage.
    join=False keeps every section apart, however short: an article of a law is cited by its number."""
    if whole:
        return [list(s) for s in sections]
    size, out = SIZE[lang], []
    for page, heading, text in sections:
        if join and out and out[-1][0] == page and len(out[-1][2]) + len(text) < size:
            out[-1][2] += f'\n{heading}\n{text}' if heading != out[-1][1] else '\n' + text
            continue
        while len(text) > size * 1.4:
            cut = max(text.rfind(mark, size // 2, size) for mark in ('。', '. ', '\n')) + 1 or size
            out.append([page, heading, text[:cut].strip()])
            text = text[cut:]
        out.append([page, heading, text.strip()])
    return [p for p in out if len(p[2]) >= (40 if join else 1)]


def download(url, target, modified=None):
    """Stream a file to target. Returns its Last-Modified text, or False when it has not changed."""
    headers = {'User-Agent': USER_AGENT, **({'If-Modified-Since': modified} if modified else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response, open(target, 'wb') as out:
            size = 0
            while block := response.read(1 << 20):
                size += len(block)
                if size > LIMIT:
                    raise ValueError('file too large')
                out.write(block)
            return response.headers.get('Last-Modified') or ''
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return False
        raise


class Library:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS source(id TEXT PRIMARY KEY, title TEXT, publisher TEXT, url TEXT, lang TEXT, topic TEXT, origin TEXT, '
                       'modified TEXT, digest TEXT, fetched REAL, next REAL NOT NULL DEFAULT 0, error TEXT, passages INTEGER NOT NULL DEFAULT 0)')
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS passage USING fts5(tokens, chars, sid UNINDEXED, lang UNINDEXED, page UNINDEXED, "
                       "heading UNINDEXED, text UNINDEXED, tokenize='porter unicode61 remove_diacritics 0')")
            held = {r[1] for r in db.execute('PRAGMA table_info(source)')}
            for name, kind in (('enabled', 'INTEGER NOT NULL DEFAULT 1'), ('version', 'TEXT')):
                if name not in held:
                    db.execute(f'ALTER TABLE source ADD COLUMN {name} {kind}')
            for s in SOURCES:
                self._register(db, s, 'builtin')
            known = [s['id'] for s in SOURCES]
            for (gone,) in db.execute(f"SELECT id FROM source WHERE origin='builtin' AND id NOT IN ({','.join('?' * len(known))})", known).fetchall():
                self._drop(db, gone)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _register(db, s, origin):
        db.execute('INSERT INTO source(id,title,publisher,url,lang,topic,origin) VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title, '
                   'publisher=excluded.publisher, lang=excluded.lang, topic=excluded.topic, url=excluded.url, '
                   'next=CASE WHEN source.url IS excluded.url THEN source.next ELSE 0 END, modified=CASE WHEN source.url IS excluded.url THEN source.modified END',
                   (s['id'], s['title'], s['publisher'], s['url'], s['lang'], s['topic'], origin))

    @staticmethod
    def _drop(db, sid):
        db.execute('DELETE FROM passage WHERE sid=?', (sid,))
        db.execute('DELETE FROM source WHERE id=?', (sid,))

    def index(self, sid, path, modified='', now=None):
        """Replace the passages of one source with the text of a fetched file."""
        now = time.time() if now is None else now
        with open(path, 'rb') as f:
            digest = hashlib.file_digest(f, 'sha256').hexdigest()
            f.seek(0)
            is_pdf = f.read(5) == b'%PDF-'
        with self.connect() as db:
            title, lang, before, url = db.execute('SELECT title, lang, digest, url FROM source WHERE id=?', (sid,)).fetchone()
        law, version = laws.is_law(url), None
        done = 'modified=?, digest=?, fetched=?, next=?, error=NULL'
        values = [modified, digest, now, now + (LAW_DAYS if law else CHECK_DAYS) * 86400]
        if digest != before:
            table = sid.startswith('climate-')
            if law:
                version, sections = laws.read(Path(path).read_bytes())
            else:
                sections = PageText.pdf(path, table) if is_pdf else PageText.html(Path(path).read_bytes())
            found = passages(sections, lang, table, join=not law)
            if not found:
                raise ValueError('no text')
            with self.connect() as db:
                db.execute('DELETE FROM passage WHERE sid=?', (sid,))
                db.executemany('INSERT INTO passage(tokens,chars,sid,lang,page,heading,text) VALUES (?,?,?,?,?,?,?)',
                               [(tokens(f'{title} {h} {h} {t}'), singles(f'{title} {h} {t}'), sid, lang, p, h, t) for p, h, t in found])
                done, values = done + ', passages=?, version=?', [*values, len(found), version]
                db.execute(f'UPDATE source SET {done} WHERE id=?', (*values, sid))
            return
        with self.connect() as db:
            db.execute(f'UPDATE source SET {done} WHERE id=?', (*values, sid))

    def refresh(self, sid, get=download):
        """Fetch one source if it changed. A failure keeps the passages already held."""
        with self.connect() as db:
            url, modified, held = db.execute('SELECT url, modified, passages FROM source WHERE id=?', (sid,)).fetchone()
        try:
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / 'file'
                stamp = get(laws.address(url) if laws.is_law(url) else url, target, modified if held else None)
                if stamp is False:
                    with self.connect() as db:
                        db.execute('UPDATE source SET next=?, error=NULL WHERE id=?', (time.time() + CHECK_DAYS * 86400, sid))
                else:
                    self.index(sid, target, stamp)
            return True
        except Exception as exc:  # one failing source must not stop the others
            code = getattr(exc, 'code', None)
            error = type(exc).__name__ + (f' {code}' if code else '')
            logging.warning('library source failed id=%s error=%s', sid, error)
            with self.connect() as db:
                db.execute('UPDATE source SET error=?, next=? WHERE id=?', (error, time.time() + RETRY_HOURS * 3600, sid))
            return False

    def due(self, now=None):
        with self.connect() as db:
            return [r[0] for r in db.execute("SELECT id FROM source WHERE url IS NOT NULL AND enabled AND next<=? ORDER BY origin, rowid", (time.time() if now is None else now,))]

    def loop(self, stop, get=download):
        while not stop.is_set():
            try:
                for sid in self.due():
                    if stop.is_set():
                        return
                    self.refresh(sid, get)
                    stop.wait(2)  # one file at a time, with a pause for the publishers' servers
            except Exception:
                logging.exception('library loop')
            stop.wait(5)  # an administrator's "fetch now" is a due time, so it is seen here

    def climate(self, codes, get=download):
        """Load JMA's aeronautical climatology of these airports on first use."""
        for code in set(codes) & set(with_jma('climate')):
            sid = 'climate-' + code
            with self.connect() as db:
                row = db.execute('SELECT next FROM source WHERE id=?', (sid,)).fetchone()
                if not row:
                    self._register(db, {'id': sid, 'title': f'航空気候情報 {STATIONS[code]}空港（{code}）', 'publisher': '気象庁', 'url': CLIMATE_URL.format(code),
                                        'lang': 'ja', 'topic': '空港の気候'}, 'climate')
            if not row or row[0] <= time.time():
                self.refresh(sid, get)

    def fill(self, db, source, origin, entries):
        """Replace a source that is kept here, not fetched, by [(heading, text)]. Without entries the source goes."""
        sid = source['id']
        if not entries:
            return self._drop(db, sid)
        self._register(db, source, origin)
        if db.execute('SELECT heading, text FROM passage WHERE sid=? ORDER BY rowid', (sid,)).fetchall() == [tuple(e) for e in entries]:
            return  # as it is
        db.execute('DELETE FROM passage WHERE sid=?', (sid,))
        db.executemany('INSERT INTO passage(tokens,chars,sid,lang,page,heading,text) VALUES (?,?,?,?,NULL,?,?)',
                       [(tokens(f'{h} {h} {t}'), singles(f'{h} {t}'), sid, source['lang'], h, t) for h, t in entries])
        db.execute('UPDATE source SET fetched=?, passages=? WHERE id=?', (time.time(), len(entries), sid))

    @staticmethod
    def label(name, topic):
        title = re.sub(r'\s+', ' ', str(name)).strip()[:100]
        if not title:
            raise ValueError('資料の名前を入れてください。')
        if topic not in CHOICES:
            raise ValueError('資料の分類が不正です。')
        return title

    def upload(self, name, raw, topic='追加した資料', replace=None):
        """Add the operator's own PDF or UTF-8 text, or put it in the place of an older one. Only its text is kept."""
        title = self.label(name, topic)
        if not raw.startswith(b'%PDF-'):
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                raise ValueError('PDFか、UTF-8のテキストを選んでください。') from None
            raw = html.escape(text, quote=False).encode()
        sid = 'own-' + hashlib.sha256(raw).hexdigest()[:12]
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'file'
            target.write_bytes(raw)
            try:
                found = PageText.pdf(target) if raw.startswith(b'%PDF-') else PageText.html(raw)
            except ValueError:
                raise ValueError('PDFを読み取れませんでした。') from None
            text = ''.join(t for _, _, t in found)
            if len(text) < 40:
                raise ValueError('文字を読み取れませんでした。画像だけのPDFは使えません。')
            lang = 'ja' if len(re.findall(f'[{CJK}]', text)) > len(text) * 0.1 else 'en'
            with self.connect() as db:
                if db.execute("SELECT COUNT(*) FROM source WHERE origin='own' AND id NOT IN (?,?)", (sid, replace)).fetchone()[0] >= MAX_UPLOADS:
                    raise ValueError(f'追加できる資料は{MAX_UPLOADS}件までです。')
                if replace and not db.execute("SELECT 1 FROM source WHERE id=? AND origin='own'", (replace,)).fetchone():
                    raise ValueError('差し替える資料が見つかりません。')
                self._register(db, {'id': sid, 'title': title, 'publisher': '自分で追加', 'url': None, 'lang': lang, 'topic': topic}, 'own')
            self.index(sid, target)
        if replace and replace != sid:
            self.remove(replace)
        return sid

    def add_law(self, law_id, find=laws.find):
        """Add a law or ordinance by its e-Gov id. Its text is fetched by the loop."""
        if not laws.LAW_ID.fullmatch(str(law_id)):
            raise ValueError('法令の指定が不正です。')
        url = laws.PAGE + law_id
        with self.connect() as db:
            if db.execute('SELECT 1 FROM source WHERE url=?', (url,)).fetchone():
                raise ValueError('この法令は、もう入っています。')
            if db.execute("SELECT COUNT(*) FROM source WHERE origin='law'").fetchone()[0] >= MAX_LAWS:
                raise ValueError(f'追加できる法令は{MAX_LAWS}件までです。')
        law = next((x for x in find(law_id=law_id) if x['id'] == law_id), None)
        if not law:
            raise ValueError('この法令は見つかりませんでした。')
        with self.connect() as db:
            self._register(db, {'id': 'law-' + law_id.lower(), 'title': law['title'], 'publisher': 'e-Gov法令検索', 'url': url, 'lang': 'ja', 'topic': RULES}, 'law')

    def remove(self, sid):
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM source WHERE id=? AND origin IN ('own','law')", (sid,)).fetchone():
                raise ValueError('消せるのは、自分で追加した資料だけです。')
            self._drop(db, sid)

    def change(self, sid, body):
        """Use or rest a source, or rename and refile one the operator added."""
        if not isinstance(body, dict) or not body or set(body) - {'enabled', 'title', 'topic'}:
            raise ValueError('変更の内容が不正です。')
        with self.connect() as db:
            row = db.execute('SELECT title, topic, origin FROM source WHERE id=?', (sid,)).fetchone()
            if not row:
                raise ValueError('資料が見つかりません。')
            if 'enabled' in body:
                if not isinstance(body['enabled'], bool):
                    raise ValueError('変更の内容が不正です。')
                db.execute('UPDATE source SET enabled=? WHERE id=?', (body['enabled'], sid))
            if 'title' in body or 'topic' in body:
                if row[2] != 'own':
                    raise ValueError('名前と分類を変えられるのは、自分で追加したファイルだけです。')
                topic = body.get('topic', row[1])
                title = self.label(body.get('title', row[0]), topic)
                db.execute('UPDATE source SET title=?, topic=? WHERE id=?', (title, topic, sid))
                for rowid, heading, text in db.execute('SELECT rowid, heading, text FROM passage WHERE sid=?', (sid,)).fetchall():  # the title is searched too
                    db.execute('UPDATE passage SET tokens=?, chars=? WHERE rowid=?', (tokens(f'{title} {heading} {heading} {text}'), singles(f'{title} {heading} {text}'), rowid))

    def again(self, sid=None):
        """Have the loop fetch one source now, or every source that failed."""
        with self.connect() as db:
            if sid is None:
                db.execute('UPDATE source SET next=0 WHERE url IS NOT NULL AND enabled AND error IS NOT NULL')
            elif not db.execute('UPDATE source SET next=0 WHERE id=? AND url IS NOT NULL AND enabled', (sid,)).rowcount:
                raise ValueError('この資料は、取り直せません。')

    def status(self, now=None):
        now = time.time() if now is None else now
        with self.connect() as db:
            rows = db.execute('SELECT id,title,publisher,url,lang,topic,origin,fetched,error,passages,enabled,version,next FROM source ORDER BY origin, rowid').fetchall()
        keys = ('id', 'title', 'publisher', 'url', 'lang', 'topic', 'origin', 'fetched_at', 'error', 'passages', 'enabled', 'version', 'next_at')
        order = {t: i for i, t in enumerate(TOPICS)}
        out = [{**dict(zip(keys, r)), 'fetched_at': utc(r[7]), 'enabled': bool(r[10]), 'next_at': utc(r[12]) if r[3] and r[12] else None,
                'waiting': bool(r[3] and r[10] and r[12] <= now)} for r in rows]
        return sorted(out, key=lambda s: order.get(s['topic'], len(order)))

    def contents(self, sid, start=0, count=40):
        """The passages of one source in order, to see what was really read from it."""
        with self.connect() as db:
            source = db.execute('SELECT title, passages FROM source WHERE id=?', (sid,)).fetchone()
            if not source:
                return None
            rows = db.execute(f'{SELECT} WHERE p.sid=? ORDER BY p.rowid LIMIT ? OFFSET ?', (sid, count, start)).fetchall()
        return {'title': source[0], 'total': source[1], 'start': start, 'passages': [excerpt(*r) for r in rows]}

    def named(self, db, text, limit):
        """The articles that one question names, from the law it names (or from every law)."""
        text, wanted = normal(text), []
        held = db.execute('SELECT id, title FROM source WHERE enabled AND url LIKE ? ORDER BY origin, rowid', (laws.PAGE + '%',)).fetchall()
        names = {title: [sid] for sid, title in held}
        for short in ('施行規則', '施行令'):
            names[short] = [sid for sid, title in held if title.endswith(short)]
        said = [(m.start(), m.end(), names[m[0]]) for m in re.finditer('|'.join(map(re.escape, sorted(names, key=len, reverse=True))), text)]
        for at, heading in laws.articles(text):
            wanted.append((heading, next((sids for start, end, sids in reversed(said) if end <= at), [sid for sid, _ in held])))  # the law named last before it
        out = []
        for heading, sids in wanted:
            for sid in sids:
                out += db.execute(f'{SELECT} WHERE p.sid=? AND (p.heading=? OR p.heading LIKE ?) ORDER BY p.rowid LIMIT 3', (sid, heading, heading + '（%')).fetchall()
        return out[:limit]

    def articles(self, references):
        """The text of articles given by law and number, and nothing else."""
        with self.connect() as db:
            return [excerpt(*r) for q in references for r in self.named(db, q, 3)]

    def inside(self, passages):
        """Those of the passages that somebody here has added, or whose source is gone. They may be texts that are not public."""
        with self.connect() as db:
            public = {r[0] for r in db.execute("SELECT id FROM source WHERE origin IN ('builtin','climate','law') AND topic NOT IN (?,?)", (SPOTS, READINGS))}
        return [p for p in passages if p['source'] not in public]

    def headed(self, sid, headings):
        """The passages of one source under these headings."""
        with self.connect() as db:
            return [excerpt(*r) for h in headings for r in db.execute(f'{SELECT} WHERE p.sid=? AND s.enabled AND p.heading=? LIMIT 1', (sid, h)).fetchall()]

    def search(self, queries, limit=6, airports=(), rules=None, topic=None):
        """The best passages, Japanese and English ranked apart because their scores do not compare.

        Climatology is only searched for the given airports. rules: True for the rules only, False for the texts on weather and aviation without the rules, the names of places and the readings.
        topic: this topic only.
        """
        queries = [str(q)[:200] for q in queries][:12]
        expression = match(queries)
        if not expression:
            return []
        allowed = ['climate-' + c for c in airports]
        found, which = {}, {None: '', True: f"AND s.topic='{RULES}'", False: f"AND s.topic NOT IN ('{RULES}','{SPOTS}','{READINGS}')"}[rules]
        which = f"AND s.topic='{topic}'" if topic else which
        with self.connect() as db:
            named = [] if rules is False or topic else list({r[0]: r for q in queries for r in self.named(db, q, limit)}.values())[:limit]
            first = {r[0] for r in named}
            for lang, share in (('ja', limit - limit // 3), ('en', limit // 3)):
                rows = db.execute(
                    f"{SELECT} WHERE passage MATCH ? AND s.enabled {which} AND p.lang=? AND (s.origin<>'climate' OR p.sid IN ({','.join('?' * len(allowed))})) ORDER BY bm25(passage) LIMIT 40",
                    (expression, lang, *allowed)).fetchall()
                chosen, per = [], {}
                for r in rows:
                    if r[0] not in first and per.get(r[1], 0) < (limit if topic else 2):  # no single book fills the list
                        per[r[1]] = per.get(r[1], 0) + 1
                        chosen.append(r)
                found[lang] = chosen
        limit -= len(named)
        ja, en = found['ja'], found['en']
        take = min(len(en), max(limit // 3, limit - len(ja)))
        return [excerpt(*r) for r in named + ja[:limit - take] + en[:take]]

    def climate_month(self, code, month):
        """JMA's table of how often low visibility or cloud occurs at this airport in this month, by hour (UTC)."""
        with self.connect() as db:
            rows = db.execute(f'{SELECT} WHERE p.sid=? AND s.enabled ORDER BY p.rowid LIMIT 40', ('climate-' + code,)).fetchall()
        for r in rows:
            if 'モデルA' in r[4] and re.search(rf'月\s*:\s*{month}月', r[4]):
                return excerpt(*r)
        return None


def excerpt(rowid, sid, page, heading, text, title, publisher, url, version):
    if laws.is_law(url):  # a law has no pages: the place is its article on the e-Gov page
        url, page = f'{url}#{page}' if page else url, None
    return {'id': f'doc:{rowid}', 'source': sid, 'title': title, 'publisher': publisher, 'version': version, 'page': page, 'heading': heading, 'text': text,
            'url': f'{url}#page={page}' if url and page else url}
