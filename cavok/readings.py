"""The book of readings: how figures, units, abbreviations and names are said in the videos, kept in the reference library (RAG).

readings.json holds the rules in chapters with examples, and speech.py carries them out; the tests read every
example aloud, so that the book and the voice cannot part. The lists of words are the tables of speech.py themselves.
The operator adds words of their own to the book, and the voice reads them so from the next video on.
"""
import json
import re
import unicodedata
from pathlib import Path

from . import speech, spots, voicevox
from .library import READINGS as TOPIC
from .places import NAME_READINGS

SOURCE, TITLE = 'readings', '呼称法（数字・単位・用語の読み方）'
BOOK = json.loads((Path(__file__).parent / 'readings.json').read_text(encoding='utf-8'))
TABLES = {'ABBREVIATIONS': {**dict(speech.ABBREVIATIONS), **speech.SKY}, 'TERMS': dict(speech.TERMS), 'AREAS': dict(speech.AREAS), 'AERODROMES': NAME_READINGS,
          'SPARE': {word: said for word, (said, _) in voicevox.WORDS.items()}}
KINDS = ('電文の略語', '気象の言葉', '地名と空港', 'そのほか')
COLUMNS = {'name': '書き方', 'reading': '読み', 'kind': '分類', 'note': 'メモ'}
LENGTHS = {'name': 30, 'reading': 60, 'kind': 10, 'note': 300}
MAX_WORDS = 1000
# A question about how something is read; not one about how to read a chart or a message.
ASKED = re.compile('呼称|呼び方|言い方|発音|何と(?:読|呼|言|発)|(?<!図の)(?<!報の)(?<!文の)(?<!AFの)(?<!ARの)読み方|(?:どう|どのように)(?:読|呼|言)')


def katakana(text):
    """Between the hiragana of a sentence, a reading in katakana cannot run into its neighbours."""
    return re.sub('[ぁ-ゖ]', lambda m: chr(ord(m[0]) + 0x60), text)


def chapters():
    """[{'title', 'rules': [{'number', 'title', 'text', 'examples': [[written, said]]}]}]"""
    out = []
    for n, chapter in enumerate(BOOK, 1):
        rules = [{'number': f'{n}-{i}', 'title': r['title'], 'text': r['text'], 'examples': [list(x) for x in {**r.get('examples', {}), **r.get('written', {}), **TABLES.get(r.get('words'), {})}.items()]}
                 for i, r in enumerate(chapter['rules'], 1)]
        out.append({'title': f"{n} {chapter['title']}", 'rules': rules})
    return out


def passages(words):
    """The book as [(heading, text)]: the rules, then the operator's own words."""
    out = [(f"{r['number']} {r['title']}", f"{c['title'].split(' ', 1)[1]}: {r['text']}" + ('\n' + '\n'.join(f'{a} → {b}' for a, b in r['examples']) if r['examples'] else ''))
           for c in chapters() for r in c['rules']]
    return out + [(w['name'], '\n'.join(x for x in (f"{w['kind']}（自分で登録した読み）", f"{w['name']} → {w['reading']}", w['note'] and f"メモ: {w['note']}") if x)) for w in words]


def clean(entry):
    """The fields of one entry, or ValueError in words for the screen."""
    if not isinstance(entry, dict) or set(entry) - {'id', *COLUMNS}:
        raise ValueError('読みの形式が不正です。')
    out = {k: re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', str(entry.get(k) or '')) if k == 'name' else str(entry.get(k) or '')).strip() for k in LENGTHS}
    out['kind'] = out['kind'] or KINDS[-1]
    for k, limit in LENGTHS.items():
        if len(out[k]) > limit:
            raise ValueError(f'{COLUMNS[k]}は{limit}文字までです。')
    if len(out['name']) < 2:
        raise ValueError('書き方は、2文字以上で入れてください。1文字では、ほかの言葉の中まで変わります。')
    if not re.search(r'[^\d.,:/\s-]', out['name']):
        raise ValueError('数字だけの書き方は登録できません。数字は、呼称法の決まりのとおりに読みます。')
    if re.fullmatch('[ぁ-ゖー]+', out['name']) and len(out['name']) < 4:
        raise ValueError('ひらがなだけの短い書き方は登録できません。ほかの言葉の中まで変わります。')
    if not spots.KANA.fullmatch(out['reading']):
        raise ValueError('読みは、ひらがなかカタカナで入れてください。')
    if out['kind'] not in KINDS:
        raise ValueError('分類は、' + '、'.join(KINDS) + 'のどれかにしてください。')
    return out


class Readings:
    def __init__(self, library):
        self.library = library
        with library.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS reading(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, data TEXT NOT NULL)')
            self._index(db)  # a new version of the program may bring a new book

    @staticmethod
    def _all(db):
        return [{'id': i, **json.loads(data)} for i, data in db.execute('SELECT id, data FROM reading ORDER BY name')]

    def _index(self, db):
        self.library.fill(db, {'id': SOURCE, 'title': TITLE, 'publisher': 'CAVOK', 'url': None, 'lang': 'ja', 'topic': TOPIC}, 'readings', passages(self._all(db)))

    def all(self):
        with self.library.connect() as db:
            return self._all(db)

    def active(self):
        """[{'name', 'reading'}] for the voice; no words while the source is resting.

        A word of the tables that has an own word inside it is listed too, so that 最下層 stays whole when 下層 is registered.
        """
        with self.library.connect() as db:
            used = db.execute('SELECT 1 FROM source WHERE id=? AND enabled', (SOURCE,)).fetchone()
            own = {w['name']: katakana(w['reading']) for w in self._all(db)} if used else {}
        longer = {k: v for kind, table in TABLES.items() if kind != 'SPARE' for k, v in table.items() if k not in own and any(name in k for name in own)}
        return [{'name': k, 'reading': v} for k, v in {**longer, **own}.items()]

    def overview(self):
        return {'chapters': chapters(), 'words': self.all(), 'kinds': KINDS}

    def aloud(self, text, places=()):
        """The text as the voice gets it."""
        return speech.spoken(spots.read_aloud(text, [*self.active(), *places]))

    def _put(self, db, entries):
        """Add or replace entries by id, else by name, and rebuild the passages."""
        held = {w['id']: w['name'] for w in self._all(db)}
        for where, entry in entries:
            try:
                word, wid = clean(entry), entry.get('id')
                same = next((i for i, name in held.items() if name == word['name']), None)
                if wid is None:
                    wid = same
                elif wid not in held:
                    raise ValueError('この読みは、もう消されています。')
                elif same not in (None, wid):
                    raise ValueError(f"「{word['name']}」は、登録済みです。")
            except ValueError as exc:
                raise ValueError(where + str(exc)) from None
            data = json.dumps(word, ensure_ascii=False)
            if wid is None:
                if len(held) >= MAX_WORDS:
                    raise ValueError(f'登録できる読みは{MAX_WORDS}件までです。')
                wid = db.execute('INSERT INTO reading(name, data) VALUES (?,?)', (word['name'], data)).lastrowid
            else:
                db.execute('UPDATE reading SET name=?, data=? WHERE id=?', (word['name'], data, wid))
            held[wid] = word['name']
        self._index(db)

    def save(self, entry):
        with self.library.connect() as db:
            if isinstance(entry, dict) and entry.get('id') is None and clean(entry)['name'] in {w['name'] for w in self._all(db)}:
                raise ValueError('同じ書き方が登録済みです。一覧から直してください。')
            self._put(db, [('', entry)])

    def remove(self, wid):
        with self.library.connect() as db:
            db.execute('DELETE FROM reading WHERE id=?', (wid,))
            self._index(db)

    def take(self, raw):
        """Entries from a CSV: all of them, or none and the first line that is wrong. A known way of writing is replaced."""
        entries = spots.entries_of(raw, COLUMNS, 'reading')
        with self.library.connect() as db:
            self._put(db, entries)
        return len(entries)

    def csv(self):
        return spots.csv_of(COLUMNS, ([w[k] for k in COLUMNS] for w in self.all()))
