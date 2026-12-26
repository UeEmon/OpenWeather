"""The operator's own names for places: what a point is called, how the name is read aloud, and where it is.

They live in the reference library as one source, so they are searched, cited and
rested like every other text. The plan screen finds a point by them, the AI uses
them for places near the flight, and the video's voice reads them as registered.
"""
import csv
import io
import json
import re
import unicodedata

from . import geo, routes
from .places import PLACES

SOURCE, TOPIC = 'spots', '地点の呼称'
MAX_SPOTS, MAX_CSV = 1000, 1 << 20
NEAR_KM, SHOWN, SAME_KM = 20, 40, 1.0  # of a flight: how near its line, how many, and when a point is the place itself
COLUMNS = {'name': '呼称', 'reading': '読み', 'aliases': '別の呼び方', 'where': '位置', 'note': 'メモ'}
LENGTHS = {'name': 20, 'reading': 40, 'where': 60, 'note': 300}
KANA = re.compile(r'[ぁ-ゖァ-ヺー・ 　]+')
NUMBER = r'\d+(?:\.\d+)?'


def key(name):
    """One form for every way of typing a name: width, case and spaces do not matter."""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', name)).casefold()


def position(text):
    """(lat, lon, code or None) from an ICAO code, a point of the airways, or a latitude and longitude as people write them; None when unclear."""
    plain = unicodedata.normalize('NFKC', text).strip().upper()
    if plain in PLACES:
        return PLACES[plain]['lat'], PLACES[plain]['lon'], plain
    if plain in routes.POINTS:
        return (*routes.POINTS[plain], plain)
    west, south = bool(re.search('W|西経', plain)), bool(re.search('S|南緯', plain))
    if m := re.fullmatch(rf'[NS]?\s*(\d{{2}})(\d{{2}})(\d{{2}}(?:\.\d+)?)?\s*[NS]?[\s,/]*[EW]?\s*(\d{{3}})(\d{{2}})(\d{{2}}(?:\.\d+)?)?\s*[EW]?', plain):  # 353812N1395030E
        parts = [float(x or 0) for x in m.groups()]
    else:
        found = [float(x) for x in re.findall(rf'(?<![\d.])-?{NUMBER}', plain)]
        if len(found) not in (2, 4, 6):
            return None
        half = len(found) // 2
        parts = [*(found[:half] + [0, 0])[:3], *(found[half:] + [0, 0])[:3]]
    if any(not 0 <= x < 60 for x in (*parts[1:3], *parts[4:6])):
        return None
    lat, lon = ((-1 if part[0] < 0 else 1) * (abs(part[0]) + part[1] / 60 + part[2] / 3600) for part in (parts[:3], parts[3:]))
    lat, lon = -lat if south else lat, -lon if west else lon
    return (round(lat, 5), round(lon, 5), None) if abs(lat) <= 90 and abs(lon) <= 180 else None


def clean(entry):
    """The fields of one entry, or ValueError in words for the screen."""
    if not isinstance(entry, dict) or set(entry) - {'id', *COLUMNS}:
        raise ValueError('呼称の形式が不正です。')
    out = {k: re.sub(r'\s+', ' ', str(entry.get(k) or '')).strip() for k in LENGTHS}
    given = entry.get('aliases') or []
    given = re.split(r'[、,，;；/／\n]', given) if isinstance(given, str) else given
    if not isinstance(given, list):
        raise ValueError('呼称の形式が不正です。')
    out['aliases'] = list({key(a): a for a in (re.sub(r'\s+', ' ', str(x)).strip() for x in given) if a and key(a) != key(out['name'])}.values())
    if not out['name']:
        raise ValueError('呼称を入れてください。')
    for k, limit in LENGTHS.items():
        if len(out[k]) > limit:
            raise ValueError(f'{COLUMNS[k]}は{limit}文字までです。')
    if len(out['aliases']) > 5 or any(len(a) > 20 for a in out['aliases']):
        raise ValueError('別の呼び方は、20文字までのものを5つまで入れられます。')
    if any(len(key(n)) < 2 for n in (out['name'], *out['aliases'])):
        raise ValueError('呼称と別の呼び方は、2文字以上にしてください。')
    if out['reading'] and not KANA.fullmatch(out['reading']):
        raise ValueError('読みは、ひらがなかカタカナで入れてください。')
    at = position(out['where'])
    if not at:
        raise ValueError(f"位置「{out['where']}」を読み取れません。「緯度, 経度」か、空港の4文字コード、航空路の地点名で入れてください。")
    for name in (out['name'], *out['aliases']):  # one name must never mean two places
        code = unicodedata.normalize('NFKC', name).strip().upper()
        official = PLACES.get(code) and (PLACES[code]['lat'], PLACES[code]['lon']) or routes.POINTS.get(code)
        if official and geo.distance_km(official, at[:2]) > SAME_KM:
            raise ValueError(f'「{name}」は、別の場所の正式な名前（{code}）と同じです。')
    return {**out, 'lat': at[0], 'lon': at[1], 'code': at[2]}


def words(spot):
    """The entry as a passage of the library."""
    official = PLACES[spot['code']]['name'] + ' ' if spot['code'] in PLACES else ''
    lines = [f"呼称: {spot['name']}", spot['reading'] and f"読み: {spot['reading']}", spot['aliases'] and '別の呼び方: ' + '、'.join(spot['aliases']),
             f"位置: {official}{spot['code'] or ''}（{spot['lat']:.4f}, {spot['lon']:.4f}）" if spot['code'] else f"位置: {spot['lat']:.4f}, {spot['lon']:.4f}", spot['note'] and f"メモ: {spot['note']}"]
    return '\n'.join(x for x in lines if x)


def decode(raw):
    """Excel in Japan saves CSV as UTF-8 with a mark or as Shift_JIS."""
    for encoding in ('utf-8-sig', 'cp932'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise ValueError('CSVの文字を読み取れません。UTF-8かShift_JISで保存してください。')


def entries_of(raw, columns, needs):
    """[('3行目: ', entry)] from a CSV whose first line has these column names, the first of which is what an entry is known by."""
    rows = [r for r in enumerate(csv.reader(io.StringIO(decode(raw))), 1) if any(c.strip() for c in r[1])]
    first, label = next(iter(columns.items()))
    if not rows or [c.strip() for c in rows[0][1]][:1] != [label]:
        raise ValueError('1行目を「' + ','.join(columns.values()) + '」にしてください。')
    names = {text: k for k, text in columns.items()}
    head = [names.get(c.strip()) for c in rows[0][1]]
    if needs not in head:
        raise ValueError(f'「{columns[needs]}」の列がありません。')
    entries, seen = [], {}
    for n, cells in rows[1:]:
        entry = {k: v for k, v in zip(head, cells) if k}
        name = key(entry.get(first, ''))
        if name in seen:
            raise ValueError(f"{n}行目: {seen[name]}行目と同じ{label}です。")
        seen[name] = n
        entries.append((f'{n}行目: ', entry))
    return entries


def csv_of(columns, rows):
    out = io.StringIO()
    csv.writer(out).writerows([list(columns.values()), *rows])
    return out.getvalue().encode('utf-8-sig')


class Spots:
    def __init__(self, library):
        self.library = library
        with library.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS spot(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, data TEXT NOT NULL)')

    @staticmethod
    def _all(db):
        return [{'id': i, **json.loads(data)} for i, data in db.execute('SELECT id, data FROM spot ORDER BY name')]

    def all(self):
        with self.library.connect() as db:
            return self._all(db)

    def active(self):
        """What the screens and the AI may use: nothing while the source is resting."""
        with self.library.connect() as db:
            used = db.execute('SELECT 1 FROM source WHERE id=? AND enabled', (SOURCE,)).fetchone()
            return self._all(db) if used else []

    def _put(self, db, entries):
        """Add or replace entries by id, else by name, and rebuild the passages."""
        held = {s['id']: s for s in self._all(db)}
        for where, entry in entries:
            try:
                spot = clean(entry)
                sid = entry.get('id')
                if sid is None:
                    sid = next((i for i, s in held.items() if key(s['name']) == key(spot['name'])), None)
                elif sid not in held:
                    raise ValueError('この呼称は、もう消されています。')
                mine = {key(n) for n in (spot['name'], *spot['aliases'])}
                for i, s in held.items():
                    if i != sid and (both := mine & {key(n) for n in (s['name'], *s['aliases'])}):
                        said = next(n for n in (spot['name'], *spot['aliases']) if key(n) in both)
                        raise ValueError(f"「{said}」は、「{s['name']}」の呼称か別の呼び方として登録済みです。")
            except ValueError as exc:
                raise ValueError(where + str(exc)) from None
            data = json.dumps(spot, ensure_ascii=False)
            if sid is None:
                if len(held) >= MAX_SPOTS:
                    raise ValueError(f'登録できる呼称は{MAX_SPOTS}件までです。')
                sid = db.execute('INSERT INTO spot(name, data) VALUES (?,?)', (spot['name'], data)).lastrowid
            else:
                db.execute('UPDATE spot SET name=?, data=? WHERE id=?', (spot['name'], data, sid))
            held[sid] = {'id': sid, **spot}
        self._index(db)

    def _index(self, db):
        self.library.fill(db, {'id': SOURCE, 'title': TOPIC, 'publisher': '自分で登録', 'url': None, 'lang': 'ja', 'topic': TOPIC}, 'spots', [(s['name'], words(s)) for s in self._all(db)])

    def save(self, entry):
        """A new entry may not silently take the place of one with the same name."""
        with self.library.connect() as db:
            if isinstance(entry, dict) and entry.get('id') is None and key(str(entry.get('name') or '')) in {key(s['name']) for s in self._all(db)}:
                raise ValueError('同じ呼称が登録済みです。一覧から直してください。')
            self._put(db, [('', entry)])

    def remove(self, sid):
        with self.library.connect() as db:
            db.execute('DELETE FROM spot WHERE id=?', (sid,))
            self._index(db)

    def take(self, raw):
        """Entries from a CSV: all of them, or none and the first line that is wrong. An entry with a known name is replaced."""
        entries = entries_of(raw, COLUMNS, 'where')
        with self.library.connect() as db:
            self._put(db, entries)
        return len(entries)

    def csv(self):
        return csv_of(COLUMNS, ([s['name'], s['reading'], '、'.join(s['aliases']), s['where'], s['note']] for s in self.all()))


def named(spots, text):
    """The entries whose name or other name is in the text."""
    text = key(text)
    return [s for s in spots if any(key(n) in text for n in (s['name'], *s['aliases']))]


def of_flight(spots, bundle, text=''):
    """The entries for places on or near the flight, nearest first, and those the text names."""
    ends = [(a['lat'], a['lon']) for a in bundle['airports'].values()]
    lines = [geo.densify([tuple(p) for p in way['corners']], 20) for way in (bundle, bundle.get('back')) if way]
    legs = [pair for line in lines for pair in zip(line, line[1:])]
    asked, near = {s['id'] for s in named(spots, text)} if text else set(), []
    for s in spots:
        at = s['lat'], s['lon']
        km = min(geo.distance_km(at, p) for p in (*ends, *(p for line in lines for p in line)))
        close = [leg for leg in legs if geo.distance_km(at, leg[0]) <= NEAR_KM + 20] if km <= NEAR_KM + 10 else []
        km = min([km, *(geo.distance_km(at, p) for leg in close for p in geo.densify(leg, 1))])
        if km <= NEAR_KM or s['id'] in asked:
            near.append((s['id'] not in asked, km, {k: s[k] for k in ('name', 'reading', 'aliases', 'lat', 'lon', 'code', 'note')} | {'km': round(km, 1)}))
    return [s for _, _, s in sorted(near, key=lambda x: x[:2])[:SHOWN]]


def read_aloud(text, spots):
    """The text with every registered name written as it is read. The longest name first, so that a name inside another is left alone."""
    readings = {s['name']: s['reading'] for s in spots or [] if s.get('reading')}
    if not readings:
        return text
    edge = lambda n: (r'(?<![A-Za-z0-9])' if re.match(r'[A-Za-z0-9]', n) else '') + re.escape(n) + (r'(?![A-Za-z0-9])' if re.search(r'[A-Za-z0-9]$', n) else '')
    return re.sub('|'.join(edge(n) for n in sorted(readings, key=len, reverse=True)), lambda m: readings[m[0]], text)
