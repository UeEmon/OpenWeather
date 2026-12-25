"""Navigational warnings of the Japan Coast Guard: reading them, and which of them matter for a flight.

They come from the API of 海しる (MDA Situational Indication Linkages) or from a file the operator saved: the same GeoJSON,
or the text of a warning page. They are written for ships, so most of them only count here. Told are those that reach up
into the air (firing, rockets, falling debris), those that matter low over the sea, and volcanoes, when their area lies on
the route or close to it around the time of passing. The text itself is always shown as it is, and what cannot be read is
told as such. Nothing here says whether the airspace is restricted: that is what a NOTAM says.
"""
import datetime as dt
import html
import json
import math
import re
import time
import unicodedata
import urllib.parse

from . import geo, notam, taf

BASE = 'https://api.msil.go.jp/navigational-warnings/v2/MapServer/'
LAYERS = (1, 2, 3)  # points, lines, areas
PAGE, PAGES = 1000, 5
TRIAL = '0e83ad5d93214e04abf37c970c32b641'  # not a secret: the Coast Guard prints it on its portal for trying the API out, and may change it at any time
MARGIN = 3600  # a flight can be early or late
NEAR_NM = 10
LOW_FT = 2000
OLD = 3 * 3600
SITTING = 3600  # files saved within this time belong together
SHOWN = 3
JST = dt.timezone(dt.timedelta(hours=9))
KINDS = r'日本航行警報|NAVTEX航行警報|NAVAREA(?:XI|11)?航行警報|(?:十一|[一二三四五六七八九十])管区地域航行警報'
# What a warning is about, by the words of its name. The first match counts; the rest is for ships only.
GROUPS = (
    ('air', r'射撃|爆撃|ミサイル|ロケット|飛しょう体|飛翔体|宇宙ゴミ|落下物|照明弾|航空機|危険な訓練|GUNNERY|FIRING|BOMBING|MISSILE|ROCKET|SPACE DEBRIS|HAZARDOUS OPERATIONS|EXERCISE'),
    ('volcano', r'火山|噴火|VOLCAN|ERUPTION'),
    ('low', r'捜索|救難|遭難|クレーン|風車|風力|無人機|無人航空機|ドローン|気球|架空線|SEARCH AND RESCUE|UNMANNED|BALLOON|CRANE'),
)
ORDER = {'warning': 0, 'caution': 1, 'unknown': 2}


# ---- reading the text ----
def plain(text):
    """Half-width letters and digits, one kind of dash, no spaces."""
    return ''.join(re.sub('[−‐‑–—―~〜]', '-', unicodedata.normalize('NFKC', text)).split())


def midnight(day, zone):
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=zone).timestamp())


DATE = r'(?:(?:令和)?(\d{1,4})年)?(?:(\d{1,2})月)?(\d{1,2})日'
CLOCK = r'([01]\d|2[0-4])([0-5]\d)(Z?)'
TOKENS = re.compile('|'.join((
    r'(?P<out>\([^()]*除く。?\))', r'(?P<reserve>\(予備)', r'(?P<close>\))',
    rf'(?P<through>{DATE}{CLOCK}-(?!翌日){DATE}{CLOCK})', rf'(?P<date>{DATE})',
    rf'(?P<times>{CLOCK}-(翌日)?{CLOCK}(?!\d))', r'(?P<dash>-)')))


def spans(text, issued):
    """[[from, to, whether it is a reserve day]] in epoch seconds, or None when no period can be read. A time with Z is UTC, one without is JST. An open end is None."""
    body = re.sub(r'\d+-\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?[NSEW]', '@', re.sub(r'(?<=\d)から(?=\d)', '-', plain(text)))
    told = dt.datetime.fromtimestamp(issued, JST).date()
    held = {'month': told.month}

    def day(year, month, number):
        """A year is written only when it changes, so without one the date nearest to the day of issue is meant."""
        month = int(month) if month else held['month']
        if year:
            years = [int(year) + (2018 if int(year) < 100 else 0)]
        else:
            years = [told.year - 1, told.year, told.year + 1]
        found = min((dt.date(y, month, int(number)) for y in years), key=lambda d: abs((d - told).days))
        held['month'] = month
        return found

    def later(found, first):
        """「11月30日-3日」: the end lies in the next month, and so do the days after it."""
        if found < first:
            found = dt.date(found.year + (found.month == 12), found.month % 12 + 1, found.day)
            held['month'] = found.month
        return found

    out, days, dash, timed, reserve, without = [], [], False, False, False, (set(), set())
    try:
        for m in TOKENS.finditer(body):
            kind = m.lastgroup if m.lastgroup in TOKENS.groupindex else next(k for k in TOKENS.groupindex if m[k])
            g = re.fullmatch({'through': rf'{DATE}{CLOCK}-{DATE}{CLOCK}', 'date': DATE, 'times': rf'{CLOCK}-(翌日)?{CLOCK}'}.get(kind, '.*'), m[0], re.S).groups()
            if kind == 'dash':
                dash = bool(days) and not timed
                continue
            if kind == 'reserve':
                reserve, days, timed = True, [], False
            elif kind == 'close':
                reserve = False
            elif kind == 'out':
                # 祝日 cannot be worked out here, so those days stay in.
                without = ({'月火水木金土日'.index(d) for d in re.findall('([月火水木金土日])曜', m[0])}, {int(d) for d in re.findall(r'(\d+)日', m[0])})
            elif kind == 'through':
                first = day(*g[:3])
                last = later(day(*g[6:9]), first)
                zone = dt.timezone.utc if g[5] or g[11] else JST
                out.append([midnight(first, zone) + int(g[3]) * 3600 + int(g[4]) * 60, midnight(last, zone) + int(g[9]) * 3600 + int(g[10]) * 60, reserve])
                days, timed = [], False
            elif kind == 'date':
                if timed:
                    days, timed, without = [], False, (set(), set())
                found = day(*g)
                if dash:
                    last = later(found, days[-1])
                    if (last - days[-1]).days > 400:
                        return None
                    days += [days[-1] + dt.timedelta(days=n) for n in range(1, (last - days[-1]).days + 1)]
                else:
                    days.append(found)
            elif kind == 'times' and days:
                timed, zone = True, dt.timezone.utc if g[2] or g[6] else JST
                start, end = int(g[0]) * 3600 + int(g[1]) * 60, int(g[4]) * 3600 + int(g[5]) * 60
                end += 86400 if g[3] or end <= start else 0
                out += [[midnight(d, zone) + start, midnight(d, zone) + end, reserve] for d in days if d.weekday() not in without[0] and d.day not in without[1]]
            dash = False
    except ValueError:
        return None
    if m := re.search(r'(\d\d)(\d\d)ZTO(\d\d)(\d\d)Z(?:COMMENCING)?DAILY(\d{1,2})([A-Z]{3})TO(\d{1,2})([A-Z]{3})', body):  # NAVAREA XI
        first, last = (dt.date(told.year, notam.MONTHS[m[i + 1]], int(m[i])) for i in (5, 7)) if {m[6], m[8]} <= set(notam.MONTHS) else (told, told)
        last = last if last >= first else last.replace(year=last.year + 1)
        start, end = int(m[1]) * 3600 + int(m[2]) * 60, int(m[3]) * 3600 + int(m[4]) * 60
        out = [[midnight(first + dt.timedelta(days=n), dt.timezone.utc) + t for t in (start, end + (86400 if end <= start else 0))] + [False] for n in range((last - first).days + 1)]
    if out:
        return sorted(out)
    return [[issued, None, False]] if '当分の間' in body else None


def degrees(d, m, s, side):
    value = int(d) + float(m) / 60 + float(s or 0) / 3600
    return -value if side in 'SW' else value


def places(text):
    """[{'shape', 'points'}] from the positions a text names, for a file without geometry."""
    body = plain(text)
    body = re.sub(r'([北南東西])[緯経](\d+)度(\d+(?:\.\d+)?)分(?:(\d+(?:\.\d+)?)秒)?', lambda m: f"{m[2]}-{m[3]}{'-' + m[4] if m[4] else ''}{'NSEW'['北南東西'.index(m[1])]}", body)
    body = re.sub(r'([ホト])(\d+-\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?)(?=\D|$)', lambda m: m[2] + ('N' if m[1] == 'ホ' else 'E'), re.sub(r'(?<=\d)ト', ' ト', body))
    out = []
    for part in re.split(r'\(\d{1,2}\)', body):
        found = [(m[4] in 'NS', degrees(*m.groups())) for m in re.finditer(r'(\d{1,3})-(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?([NSEW])', part)]
        lats, lons = [v for north, v in found if north], [v for north, v in found if not north]
        if not lats or len(lats) != len(lons):
            continue
        if radius := re.search(r'半径(\d+(?:\.\d+)?)海里', part):  # a sector is taken as the whole circle
            out.append({'shape': 'area', 'points': circle(lats[0], lons[0], float(radius[1]))})
        elif re.search('各線', part) and len(lats) == 2:  # two parallels and two meridians
            out.append({'shape': 'area', 'points': [(lats[0], lons[0]), (lats[0], lons[1]), (lats[1], lons[1]), (lats[1], lons[0])]})
        elif len(lats) >= 3 and re.search('囲まれ|BOUNDED', body):
            out.append({'shape': 'area', 'points': list(zip(lats, lons))})
        elif len(lats) >= 2 and re.search('結ぶ|JOINING', body):
            out.append({'shape': 'line', 'points': list(zip(lats, lons))})
        else:
            out += [{'shape': 'point', 'points': [p]} for p in zip(lats, lons)]
    return out


def circle(lat, lon, radius_nm, corners=36):
    turn = [2 * math.pi * n / corners for n in range(corners)]
    return [(lat + radius_nm / 60 * math.cos(a), lon + radius_nm / 60 * math.sin(a) / max(0.05, math.cos(math.radians(lat)))) for a in turn]


def stamp(text, fallback):
    """The time of issue in JST."""
    m = re.search(r'(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日(\d\d)(?:時|(\d\d))', plain(text))
    if not m:
        return fallback
    try:
        found = dt.datetime(int(m[1] or dt.datetime.fromtimestamp(fallback, JST).year), int(m[2]), int(m[3]), int(m[4]), int(m[5] or 0), tzinfo=JST)
    except ValueError:
        return fallback
    if not m[1] and found.timestamp() > fallback + 86400:
        found = found.replace(year=found.year - 1)
    return int(found.timestamp())


def untagged(text):
    return html.unescape(re.sub('<[^>]+>', '', re.sub(r'<(?:br|hr|/p|/div|/tr|/pre|/h\d)\b[^>]*>', '\n', text))).replace('[利用上の制限事項]', '')


def group_of(words):
    words = unicodedata.normalize('NFKC', words).upper()
    return next((g for g, pattern in GROUPS if re.search(pattern, words)), 'sea')


def told(name):
    """('沖縄島東', '爆撃') of 「沖縄島東（ホテル・ホテル）、爆撃（12月分）」."""
    parts = [p for p in re.split('[、,]', re.sub(r'（[^（）]*）|\([^()]*\)', '', re.sub(r'^\d\d-\d{6}\s*', '', name)).strip(' 　★')) if p]
    return ('、'.join(parts[:-1]), parts[-1]) if len(parts) > 1 else ('', parts[0] if parts else '内容')


def warning(head, body, name, areas, now):
    """One warning from its head (kind, number, time of issue) and its text."""
    head = '/'.join(plain(line) for line in head.splitlines())
    kind = re.search(KINDS, head)
    number = re.match(r'\s*(\d\d)-(\d{6})', name) or re.search(r'(?:航行警報):?(?:番号)?(\d\d-\d{1,5}|\d{1,4})', head)
    if not kind or not number:
        return None
    issued = stamp(head.split(kind[0], 1)[1] + '/' + plain(body)[:40], now)
    if number.re.groups == 2:  # 03-260452 is number 452 of the year 26 in the third region
        number = f'{number[2][:2]}-{int(number[2][2:])}'
    else:
        number = number[1]
    kind = re.sub('NAVAREA(?:XI|11)', 'NAVAREA', kind[0])
    place, what = told(name)
    text = '\n'.join(line.strip(' 　') for line in body.strip().splitlines()).strip()
    group = group_of(name)
    return {'number': f'{kind} {number}', 'kind': kind, 'place': place, 'what': what, 'group': group, 'issued': issued,
            'spans': spans(text, issued) if group in ('air', 'low') else None, 'areas': areas, 'text': text, 'raw': f'{kind} {number}\n{text}'}


def join(found):
    """One warning can come as several features, one for each of its areas."""
    out = {}
    for w in found:
        held = out.setdefault(w['number'], {**w, 'areas': []})
        held['areas'] += [a for a in w['areas'] if a not in held['areas']]
    return list(out.values())


def from_features(data, now):
    """(warnings, how many could not be read) of the GeoJSON of the API."""
    if not isinstance(data, dict) or not isinstance(data.get('features'), list):
        raise ValueError('unexpected answer of the navigational warnings')
    found, unread = [], 0
    for f in data['features']:
        try:
            said = f['properties']
            head, _, body = str(said['description']).partition('<hr')
            shape = f.get('geometry') or {}
            w = warning(untagged(head), untagged('<hr' + body), str(said['name']), shapes(shape), now)
        except (KeyError, TypeError, ValueError, IndexError):
            w = None
        if w:
            found.append(w)
        else:
            unread += 1
    return found, unread


def shapes(g):
    """The areas of a GeoJSON geometry as (lat, lon)."""
    line = lambda points: [(float(p[1]), float(p[0])) for p in points]
    ring = lambda points: line(points)[:-1] if points[0] == points[-1] else line(points)
    kind, c = g.get('type'), g.get('coordinates')
    many = {'Point': lambda: [('point', line([c]))], 'MultiPoint': lambda: [('point', line([p])) for p in c], 'LineString': lambda: [('line', line(c))],
            'MultiLineString': lambda: [('line', line(p)) for p in c], 'Polygon': lambda: [('area', ring(c[0]))], 'MultiPolygon': lambda: [('area', ring(p[0])) for p in c]}
    return [{'shape': shape, 'points': points} for shape, points in many[kind]()] if kind in many else []


def from_text(text, now):
    """Warnings of a saved page or of copied text. Each begins with its kind and number."""
    text = untagged(text) if re.search(r'<\w+[^>]*>', text) else text
    starts = [m.start() for m in re.finditer(rf'^.*?(?:{KINDS})[\s　]*[:：]?[\s　]*(?:番号)?[\s　]*[\d０-９]', text, re.M) if not re.search('削除|関連|によれば', text[m.start():].split('\n', 1)[0])]
    found, unread = [], 0
    for start, end in zip(starts, [*starts[1:], len(text)]):
        lines = [line for line in text[start:end].strip().splitlines() if line.strip()]
        cut = 1 + sum(1 for _ in [line for line in lines[1:3] if re.match(r'\s*(発表日時|20\d\d年)', line)])
        head, body = '\n'.join(lines[:cut]), '\n'.join(lines[cut:])
        name = re.split(r'(?:\d{1,4}年)?\d{1,2}月\d{1,2}日|当分の間|\d{1,3}-\d+|。|\(1\)', plain(body))[0].strip('、,★')
        if group_of(name) == 'sea':  # the kind can stand after the period
            kind = next((m[0] for _, pattern in GROUPS if (m := re.search(pattern, plain(head + body).upper()))), None)
            name = f'{name}、{kind}' if kind else name
        w = warning(head, body, name[:80], places(body), now)
        if w and body:
            found.append(w)
        else:
            unread += 1
    return found, unread


# ---- taking in ----
def decoded(raw):
    """A saved page or text, or None when it is something else."""
    for code in ('utf-8-sig', 'cp932', 'euc_jp'):
        try:
            text = raw.decode(code)
        except UnicodeDecodeError:
            continue
        if re.search(KINDS, unicodedata.normalize('NFKC', text)):
            return text
    return None


def query(layer, offset=0):
    return f'{BASE}{layer}/query?' + urllib.parse.urlencode({'f': 'geojson', 'where': '1=1', 'returnGeometry': 'true', 'outFields': '*', **({'resultOffset': offset} if offset else {})})


def fetch(get, now):
    """All warnings in force from the API. get: address -> bytes."""
    found, unread = [], 0
    for layer in LAYERS:
        for page in range(PAGES):
            data = json.loads(get(query(layer, page * PAGE)))
            some, bad = from_features(data, now)
            found, unread = found + some, unread + bad
            if not (data.get('exceededTransferLimit') or (data.get('properties') or {}).get('exceededTransferLimit')):
                break
        else:
            raise ValueError('too many navigational warnings')
    if not found:
        raise ValueError('no navigational warning')  # there are always some, so an empty answer is a fault
    return {'warnings': [{**w, 'saved': now} for w in join(found)], 'unread': unread, 'by': 'api'}


def keep(store, found, unread, saved):
    """Take in what files held."""
    old = store.read('navwarn') or {}
    if saved < max((w['saved'] for w in old.get('warnings', [])), default=0) - SITTING:
        raise ValueError('今ある航行警報より前に保存したファイルです。新しく保存してください。')
    held = [w for w in old.get('warnings', []) if old.get('by') == 'file' and w['saved'] > saved - SITTING]
    new = join([{**w, 'saved': saved} for w in found])
    numbers = {w['number'] for w in new}
    out = [w for w in held if w['number'] not in numbers] + new
    store.save('navwarn', {'warnings': out, 'unread': unread, 'by': 'file'}, now=saved)
    return out


# ---- choosing for a flight ----
def flat(origin, points):
    """Points in NM east and north of an origin. Good enough within some hundred NM."""
    shrink = math.cos(math.radians(origin[0])) * 60
    return [(((lon - origin[1] + 540) % 360 - 180) * shrink, (lat - origin[0]) * 60) for lat, lon in points]


def apart(point, area):
    """How far a point is from a warning's area in NM; 0 inside."""
    xy = flat(point, area['points'])
    if area['shape'] == 'area' and len(xy) >= 3 and geo.inside((0, 0), [(y, x) for x, y in xy]):
        return 0
    if len(xy) == 1:
        return math.hypot(*xy[0])
    best = math.inf
    for (ax, ay), (bx, by) in zip(xy, xy[1:] + (xy[:1] if area['shape'] == 'area' else [])):
        dx, dy = bx - ax, by - ay
        f = max(0, min(1, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0
        best = min(best, math.hypot(ax + f * dx, ay + f * dy))
    return best


def round_of(area):
    """(middle, radius in NM) of a circle around an area."""
    first = area['points'][0]
    xy = flat(first, area['points'])
    x, y = ((min(v) + max(v)) / 2 for v in zip(*xy))
    middle = (first[0] + y / 60, first[1] + x / 60 / max(0.05, math.cos(math.radians(first[0]))))
    return middle, max(geo.distance_km(middle, p) for p in area['points']) / geo.KM_PER_NM


def passing(w, leg):
    """[(distance in NM, time, low)] of the moments of a leg near a warning."""
    out = []
    for area in w['areas']:
        middle, radius = round_of(area)
        reach = radius * 1.05 + NEAR_NM + leg['step_nm']
        out += [(d, t, low) for p, t, low in leg['samples'] if geo.distance_km(middle, p) / geo.KM_PER_NM <= reach and (d := apart(p, area)) <= NEAR_NM]
    return out


def use(w, leg):
    """How a warning touches a leg: {'words', 'level', 'from', 'to', 'at', 'reserve', 'sure', 'distance_nm'}, or None."""
    near = passing(w, leg)
    if w['group'] == 'low':
        near = [n for n in near if n[2]]
    if not near:
        return None
    crossed = [t for d, t, _ in near if d == 0]
    base = {'words': leg['words'], 'at': [int(min(t for _, t, _ in near)), int(max(t for _, t, _ in near))], 'distance_nm': round(min(d for d, _, _ in near), 1)}
    if w['group'] == 'volcano':
        return {**base, 'level': 'caution', 'from': w['issued'], 'to': None, 'reserve': False, 'sure': True}
    if w['spans'] is None:
        return {**base, 'level': 'unknown', 'from': None, 'to': None, 'reserve': False, 'sure': False}
    meets = lambda s, times: s[0] < max(times) + MARGIN and (s[1] is None or s[1] > min(times) - MARGIN)
    held = [s for s in w['spans'] if meets(s, base['at'])]
    if not held:
        return None
    sure = [s for s in held if crossed and not s[2] and meets(s, crossed)]
    start, end, reserve = (sure or sorted(held, key=lambda s: s[2]))[0]
    return {**base, 'level': 'warning' if sure and w['group'] == 'air' else 'caution', 'from': start, 'to': end, 'reserve': reserve, 'sure': True}


def beside(w, notams, u):
    """Numbers of the NOTAMs on firing, launches or reserved airspace whose area and period meet this one."""
    out = []
    for n in notams:
        if not re.match('Q[RW]', n['code']) or not n['centre'] or n['radius_nm'] is None or n['radius_nm'] > 200:
            continue
        if u['to'] is not None and n['from'] >= u['to'] or u['from'] is not None and n['to'] is not None and n['to'] <= u['from']:
            continue
        if any(geo.distance_km(n['centre'], middle) / geo.KM_PER_NM <= n['radius_nm'] + radius for middle, radius in map(round_of, w['areas'])):
            out.append(n['number'])
    return out


def period(u):
    if u['from'] is None:
        return '期間を読み取れません'
    if u['to'] is None:
        return '期間の終わりの指定なし'
    return f"{'予備日 ' if u['reserve'] else ''}{taf.label(u['from'])}〜{taf.label(u['to'])}"


def lies(u):
    return u['words'] + ('が区域を通る' if u['distance_nm'] == 0 else f"から約{max(1, round(u['distance_nm']))}NM")


def same(a, b):
    """The same event in two series, such as 日本航行警報 and NAVTEX."""
    if a['kind'] == b['kind'] or a['group'] != b['group'] or not (a['uses'][0]['from'] == b['uses'][0]['from'] or 'NAVAREA航行警報' in (a['kind'], b['kind'])):
        return False
    (m, r), (n, s) = round_of(a['areas'][0]), round_of(b['areas'][0])
    return geo.distance_km(m, n) / geo.KM_PER_NM <= 3 and abs(r - s) <= 3


def brief(data, legs, notams=None, now=None):
    """legs: [{'words', 'samples': [(point, time, low)], 'step_nm'}]. notams: those held, or None. Returns (warnings for this flight, facts, attention points)."""
    status = {'id': 'navwarn', 'type': '航行警報', 'raw': None}
    if data is None:
        return [], [{**status, 'available': False, 'note': '航行警報を取り込んでいません。海上保安庁の航行警報を必ず確認してください。'}], []
    now, found, others = now or time.time(), [], 0
    for w in data['warnings']:
        if w['group'] == 'sea':
            others += any(passing(w, leg) for leg in legs)
        elif uses := sorted((u for u in (use(w, leg) for leg in legs) if u), key=lambda u: (ORDER[u['level']], u['at'])):
            found.append({'id': 'navwarn:' + re.sub(r'\W+', '-', w['number']), **{k: w[k] for k in ('number', 'kind', 'place', 'what', 'group', 'issued', 'areas', 'raw')},
                          'level': uses[0]['level'], 'uses': [{**u, 'period': period(u), 'lies': lies(u)} for u in uses],
                          'notams': None if notams is None or w['group'] != 'air' else beside(w, notams, uses[0])})
    unplaced = [w['number'] for w in data['warnings'] if w['group'] == 'air' and not w['areas']]
    rank = lambda w: next(i for i, k in enumerate(('日本', '管区', 'NAVTEX', 'NAVAREA')) if k in w['kind'])
    single = []
    for w in sorted(found, key=lambda w: (rank(w), w['number'])):
        twin = next((s for s in single if same(s, w)), None)
        if twin:
            twin['also'].append(w['number'])
        else:
            single.append({**w, 'also': []})
    found = sorted(single, key=lambda w: (ORDER[w['level']], w['uses'][0]['distance_nm'], w['number']))
    saved = min((w['saved'] for w in data['warnings']), default=taf.epoch_of(data['fetched_at']))
    old = now - saved > OLD
    how = '海しるAPIから受け取った' if data.get('by') == 'api' else '保存したファイルの'
    note = (f"{taf.label(saved)}に{how}もののうち、この飛行の経路と時間にかかるものが{len(found)}件あります。"
            + (f'ほかに、船だけにかかわる種類（浅瀬や標識など）が、経路の{NEAR_NM}NM以内に{others}件あります。' if others else '')
            + 'それより後の発表は含みません。空域の制限は、航空局のNOTAMで確かめてください。')
    facts, points = [{**status, 'available': True, 'note': note, 'stale': old}], []
    add = lambda level, title, detail, refs, rule: points.append({'level': level, 'place': '航行警報', 'title': title, 'detail': detail, 'refs': refs, 'rule': rule})
    if old:
        add('unknown', '航行警報が古くなっています', f'{taf.label(saved)}のものです。海上保安庁の画面で最新のものを確かめてください。', ['navwarn'], '受け取りから3時間')
    if data.get('unread') or unplaced:
        add('unknown', f"場所か番号を読み取れない航行警報が{(data.get('unread') or 0) + len(unplaced)}件", '・'.join(unplaced[:5]) or '海上保安庁の画面で確かめてください。', ['navwarn'], 'データなし')
    for level in ORDER:
        items = [w for w in found if w['level'] == level]
        if not items:
            continue
        kinds = list(dict.fromkeys(w['what'] for w in items))
        detail = [f"{w['place'] or w['number']}の{w['what']}（{w['number']}、{'、'.join(u['period'] + ' ' + u['lies'] for u in w['uses'])}）{matched(w)}" for w in items[:SHOWN]]
        add(level, '・'.join(kinds[:2]) + ('など' if len(kinds) > 2 else '') + 'の航行警報' + (f'が{len(items)}件' if len(items) > 1 else ''),
            ' / '.join(detail) + (f' / ほか{len(items) - SHOWN}件' if len(items) > SHOWN else ''), [w['id'] for w in items[:SHOWN]], '航行警報の種類・区域・期間')
        facts += [{'id': w['id'], 'type': '航行警報', 'available': True, 'raw': w['raw'], 'valid': w['uses'][0]['period'], 'number': w['number']} for w in items[:SHOWN]]
    return found, facts, points


def matched(w):
    if w['notams'] is None:
        return ''
    return f"区域と期間が重なるNOTAM: {'・'.join(w['notams'][:3])}" if w['notams'] else '取り込んだNOTAMには見当たりません。航空局の情報で確かめてください'
