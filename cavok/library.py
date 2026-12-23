"""Reference library: official aviation-weather texts, searched to ground the explanations (RAG).

Texts are fetched from the publishers' sites, cut into passages with their page
and heading, and kept only in this server's SQLite file. The search is lexical
(FTS5 with BM25): Japanese is indexed as two-character pieces, English by word
stem. A small glossary adds the English and variant spellings, and the AI adds
its own search words, so no embedding service or key is needed.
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

from .collector import USER_AGENT
from .places import STATIONS, with_jma
from .store import utc

SOURCES = json.loads((Path(__file__).parent / 'library.json').read_text(encoding='utf-8'))
CLIMATE_URL = 'https://www.jma.go.jp/jma/kishou/know/kouku/2_kannsoku/28_kikohyo/{}.pdf'
CHECK_DAYS, RETRY_HOURS = 30, 6
LIMIT = 128 * 1024 * 1024
SIZE = {'ja': 700, 'en': 1500}
MAX_UPLOADS = 50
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
    'VV': ['鉛直視程', 'vertical visibility'], '悪天予想図': ['significant weather chart'], '衛星画像': ['satellite imagery'], 'レーダー': ['radar'], '密度高度': ['density altitude'],
}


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


def passages(sections, lang, whole=False):
    """Join and cut the sections into passages of a similar size, never across pages. whole: one section, one passage."""
    if whole:
        return [list(s) for s in sections]
    size, out = SIZE[lang], []
    for page, heading, text in sections:
        if out and out[-1][0] == page and len(out[-1][2]) + len(text) < size:
            out[-1][2] += f'\n{heading}\n{text}' if heading != out[-1][1] else '\n' + text
            continue
        while len(text) > size * 1.4:
            cut = max(text.rfind(mark, size // 2, size) for mark in ('。', '. ', '\n')) + 1 or size
            out.append([page, heading, text[:cut].strip()])
            text = text[cut:]
        out.append([page, heading, text.strip()])
    return [p for p in out if len(p[2]) >= 40]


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
            title, lang, before = db.execute('SELECT title, lang, digest FROM source WHERE id=?', (sid,)).fetchone()
        done = 'modified=?, digest=?, fetched=?, next=?, error=NULL'
        values = [modified, digest, now, now + CHECK_DAYS * 86400]
        if digest != before:
            table = sid.startswith('climate-')
            found = passages(PageText.pdf(path, table) if is_pdf else PageText.html(Path(path).read_bytes()), lang, table)
            if not found:
                raise ValueError('no text')
            with self.connect() as db:
                db.execute('DELETE FROM passage WHERE sid=?', (sid,))
                db.executemany('INSERT INTO passage(tokens,chars,sid,lang,page,heading,text) VALUES (?,?,?,?,?,?,?)',
                               [(tokens(f'{title} {h} {h} {t}'), singles(f'{title} {h} {t}'), sid, lang, p, h, t) for p, h, t in found])
                done, values = done + ', passages=?', [*values, len(found)]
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
                stamp = get(url, target, modified if held else None)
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
            return [r[0] for r in db.execute("SELECT id FROM source WHERE url IS NOT NULL AND next<=? ORDER BY origin, rowid", (time.time() if now is None else now,))]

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
            stop.wait(600)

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

    def upload(self, name, raw):
        """Add the operator's own PDF or UTF-8 text. Only its text is kept."""
        title = re.sub(r'\s+', ' ', str(name)).strip()[:100]
        if not title:
            raise ValueError('資料の名前を入れてください。')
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
                if db.execute("SELECT COUNT(*) FROM source WHERE origin='own' AND id<>?", (sid,)).fetchone()[0] >= MAX_UPLOADS:
                    raise ValueError(f'追加できる資料は{MAX_UPLOADS}件までです。')
                self._register(db, {'id': sid, 'title': title, 'publisher': '自分で追加', 'url': None, 'lang': lang, 'topic': '追加した資料'}, 'own')
            self.index(sid, target)
        return sid

    def remove(self, sid):
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM source WHERE id=? AND origin='own'", (sid,)).fetchone():
                raise ValueError('消せるのは、自分で追加した資料だけです。')
            self._drop(db, sid)

    def status(self):
        with self.connect() as db:
            rows = db.execute('SELECT id,title,publisher,url,lang,topic,origin,fetched,error,passages FROM source ORDER BY origin, rowid').fetchall()
        keys = ('id', 'title', 'publisher', 'url', 'lang', 'topic', 'origin', 'fetched_at', 'error', 'passages')
        return [{**dict(zip(keys, r)), 'fetched_at': utc(r[7])} for r in rows]

    def search(self, queries, limit=6, airports=()):
        """The best passages, Japanese and English ranked apart because their scores do not compare.

        Climatology is only searched for the given airports.
        """
        expression = match([str(q)[:200] for q in queries][:12])
        if not expression:
            return []
        allowed = ['climate-' + c for c in airports]
        found = {}
        with self.connect() as db:
            for lang, share in (('ja', limit - limit // 3), ('en', limit // 3)):
                rows = db.execute(
                    'SELECT p.rowid, p.sid, p.page, p.heading, p.text, s.title, s.publisher, s.url FROM passage p JOIN source s ON s.id=p.sid '
                    f"WHERE passage MATCH ? AND p.lang=? AND (s.origin<>'climate' OR p.sid IN ({','.join('?' * len(allowed))})) ORDER BY bm25(passage) LIMIT 40",
                    (expression, lang, *allowed)).fetchall()
                chosen, per = [], {}
                for r in rows:
                    if per.get(r[1], 0) < 2:  # no single book fills the list
                        per[r[1]] = per.get(r[1], 0) + 1
                        chosen.append(r)
                found[lang] = chosen
        ja, en = found['ja'], found['en']
        take = min(len(en), max(limit // 3, limit - len(ja)))
        return [excerpt(*r) for r in ja[:limit - take] + en[:take]]

    def climate_month(self, code, month):
        """JMA's table of how often low visibility or cloud occurs at this airport in this month, by hour (UTC)."""
        with self.connect() as db:
            rows = db.execute('SELECT p.rowid, p.sid, p.page, p.heading, p.text, s.title, s.publisher, s.url FROM passage p JOIN source s ON s.id=p.sid '
                              'WHERE p.sid=? ORDER BY p.rowid LIMIT 40', ('climate-' + code,)).fetchall()
        for r in rows:
            if 'モデルA' in r[4] and re.search(rf'月\s*:\s*{month}月', r[4]):
                return excerpt(*r)
        return None


def excerpt(rowid, sid, page, heading, text, title, publisher, url):
    return {'id': f'doc:{rowid}', 'source': sid, 'title': title, 'publisher': publisher, 'page': page, 'heading': heading, 'text': text,
            'url': f'{url}#page={page}' if url and page else url}
