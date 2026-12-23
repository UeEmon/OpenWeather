"""The airways of the AIP, from the files or messages that the Japan Civil Aviation Bureau gives out on SWIM.

Two forms hold the same airways: the map data (KML) of the AIP file download service (S2002), which anyone with an
account can save, and the AIXM 5.1.1 data set of the AIP data distribution (M2001 all, P2005 changes), which needs an
approval. Both become the layout of airways.json: names, positions, lowest altitude (MEA) and directions.

AIXM keeps a feature as time slices: a BASELINE is the whole feature from a date on, a PERMDELTA changes some of it.
"""
import datetime as dt
import json
import math
import re
import xml.etree.ElementTree as ET

from . import geo

NEAR_KM, TURN = 0.05, 30  # an end of a segment is a named point; a published track is the direction of the line within this many degrees
CYCLE = dt.timedelta(days=28)
ANCHOR = dt.date(2026, 12, 24)  # the day one AIRAC cycle starts; the others follow every 28 days
KML_KINDS = ('ATS_ROUTES', 'RNAV_ROUTES', 'REP_WPT', 'RADIO_NAVIGATION_AIDS')
KML_NAME = re.compile(rf"({'|'.join(KML_KINDS)})_EFF(\d{{8}}).*\.kml", re.I)
AIRWAY = re.compile(r'[A-Z]\d{1,3}')
LEAST = 0.8  # a new cycle changes a few airways; when more than this is gone, the data was read wrongly or is not complete
LICENCE = ('Free to reuse for any purpose under the terms of the AIS Center (2026-10-22). Changed: only names, positions, MEA and directions, '
           'in another format. Not made by the Government of Japan.')


def feet(mea):
    found = re.fullmatch(r'FL(\d+)|(\d+)FT', mea)
    if not found:
        raise ValueError(f'最低高度を読み取れません（{mea}）。')
    return int(found[1]) * 100 if found[1] else int(found[2])


def track(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    return math.degrees(math.atan2(math.sin(lo2 - lo1) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)))


def fits(a, b, given):
    return abs((track(a, b) - given + 180) % 360 - 180) < TURN


def cycle_of(day):
    """The first day of the AIRAC cycle that holds this day."""
    return ANCHOR + (day - ANCHOR) // CYCLE * CYCLE


def package(start, source, url, points, segments):
    if start != cycle_of(start):
        raise ValueError(f'有効日 {start} は、AIRACの切り替え日ではありません。')
    return {'from': start.isoformat(), 'until': (start + CYCLE).isoformat(), 'source': source, 'url': url, 'licence': LICENCE,
            'points': dict(sorted(points.items())), 'segments': sorted(segments)}


def check(new, old):
    """Refuse data that lost a large part of the airways we know."""
    names = lambda data: {(frozenset(s[:2]), s[2]) for s in data['segments']}
    known = names(old)
    if len(known & names(new)) < LEAST * len(known):
        raise ValueError(f"今の航空路データと大きく違います（区間{len(known)}のうち、一致は{len(known & names(new))}）。ファイルがそろっているか確かめてください。")
    return new


# ---- KML ----
def placemarks(raw):
    """[(the table of the description as a dict, first point, last point)], points as (lat, lon)."""
    root = ET.fromstring(raw)
    space = root.tag.split('}')[0] + '}'
    for mark in root.iter(space + 'Placemark'):
        cells = [c.strip() for c in re.findall(r'<td[^>]*>([^<]*)</td>', mark.findtext(space + 'description'))][1:]  # the first is the heading
        line = [tuple(map(float, t.split(',')[:2]))[::-1] for t in next(mark.iter(space + 'coordinates')).text.split()]
        yield dict(zip(cells[::2], cells[1::2])), line[0], line[-1]


def build(fixes, lines):
    """fixes: [(name, point)], lines: placemarks of the routes. Returns the points in use and [from, to, airway, MEA, one way only]."""
    points, segments = {}, set()

    def name_of(at):
        close = (f for f in fixes if abs(f[1][0] - at[0]) < 0.01)  # about 1 km of latitude, to measure only a few
        far, name, exact = min(((geo.distance_km(at, p), n, p) for n, p in close), default=(math.inf, '', at))
        if far > NEAR_KM:
            raise ValueError(f'名前の分からない地点があります（{at}）。')
        points[name] = [round(v, 5) for v in exact]
        return name

    for row, a, b in lines:
        airway, base, open_ways = row['DESIGNATOR'], feet(row['MEA']), []
        if not AIRWAY.fullmatch(airway):
            raise ValueError(f'航空路の名前を読み取れません（{airway}）。')
        for prefix in ('', 'R_'):  # a direction without a track is not open
            given = row[prefix + 'TRUE_TR'] or row[prefix + 'MAG_TR']
            if given:
                ways = [w for w in ((a, b), (b, a)) if fits(*w, float(given))]
                if len(ways) != 1:
                    raise ValueError(f'{airway}の方位（{given}）が、線の向きと合いません。')
                open_ways += ways
        if not open_ways or len(open_ways) != len(set(open_ways)):
            raise ValueError(f'{airway}の通れる向きを読み取れません。')
        ends = tuple(name_of(p) for p in (open_ways[0] if len(open_ways) == 1 else sorted((a, b))))
        segments.add((*ends, airway, base, len(open_ways) == 1))
    return points, [list(s) for s in segments]


def from_kml(files):
    """files: {name: bytes} with the four files of one cycle."""
    found = {}
    for name, raw in files.items():
        if m := KML_NAME.search(name):
            found.setdefault(m[2], {})[m[1].upper()] = raw
    if len(found) != 1:
        raise ValueError('航空路のKMLは、同じ有効日の4つを一度に選んでください。')
    (day, parts), = found.items()
    if missing := [k for k in KML_KINDS if k not in parts]:
        raise ValueError('航空路のKMLが足りません: ' + '、'.join(missing))
    fixes = [(row.get('NAME_CODE') or row['ID'], at) for kind in KML_KINDS[2:] for row, at, _ in placemarks(parts[kind])]
    points, segments = build(fixes, [line for kind in KML_KINDS[:2] for line in placemarks(parts[kind])])
    return package(dt.datetime.strptime(day, '%Y%m%d').date(), '国土交通省航空局 AIP関連データ（KML）、SWIM AIPファイルダウンロードサービス',
                   'https://top.swim.mlit.go.jp/swim/servicedetails/reference/S2002', points, segments)


# ---- AIXM ----
FEATURES = ('DesignatedPoint', 'Navaid', 'Route', 'RouteSegment')
HREF = '{http://www.w3.org/1999/xlink}href'
local = lambda node: node.tag.rsplit('}', 1)[-1]


def child(node, *path):
    for name in path:
        node = next((c for c in node if local(c) == name), None) if node is not None else None
    return node


def words(node, *path):
    found = child(node, *path)
    return (found.text or '').strip() if found is not None else ''


def uuid(href):
    return (href or '').rsplit(':', 1)[-1].lower()


def position(node):
    pos = next((p for p in node.iter() if local(p) == 'pos'), None)
    if pos is None:
        return None
    a, b = map(float, pos.text.split()[:2])
    crs = next((p.get('srsName') for p in node.iter() if p.get('srsName')), '')
    return [b, a] if 'CRS84' in crs else [a, b]  # EPSG:4326 is latitude first


def properties(kind, piece):
    """Only the properties this slice states, because a PERMDELTA leaves out what it does not change."""
    out = {}
    if kind in ('DesignatedPoint', 'Navaid'):
        if name := words(piece, 'designator'):
            out['name'] = name
        where = child(piece, 'location')
        if where is not None and (at := position(where)):
            out['at'] = at
    elif kind == 'Route':
        for key in ('designatorPrefix', 'designatorSecondLetter', 'designatorNumber'):
            if child(piece, key) is not None:
                out[key] = words(piece, key)
    else:
        for key in ('start', 'end'):
            if (end := child(piece, key)) is not None:
                out[key] = next((uuid(n.get(HREF)) for n in end.iter() if local(n).startswith('pointChoice_') and n.get(HREF)), '')
        if (route := child(piece, 'routeFormed')) is not None:
            out['route'] = uuid(route.get(HREF))
        if (mea := child(piece, 'minimumEnrouteAltitude')) is not None:
            text, unit = (mea.text or '').strip(), mea.get('uom', 'FT')
            out['mea'] = int(text) * 100 if unit == 'FL' else round(float(text)) if unit == 'FT' and text else None
        for key in ('trueTrack', 'magneticTrack', 'reverseTrueTrack', 'reverseMagneticTrack'):
            if child(piece, key) is not None:
                out[key] = float(words(piece, key) or 'nan')
        ways = {(n.text or '').strip() for n in piece.iter() if local(n) == 'direction'}
        if ways:
            out['ways'] = sorted(ways)
    return out


def feature(node):
    """(uuid, {'kind', 'slices': [[first day, last day or None, BASELINE first, sequence, correction, properties]]}) or None."""
    kind = local(node)
    if kind not in FEATURES:
        return None
    slices = []
    for slot in (c for c in node if local(c) == 'timeSlice'):
        piece = child(slot, kind + 'TimeSlice')
        if piece is None or (meaning := words(piece, 'interpretation')) not in ('BASELINE', 'PERMDELTA'):
            continue
        life = words(piece, 'featureLifetime', 'TimePeriod', 'endPosition')
        begin = words(piece, 'validTime', 'TimePeriod', 'beginPosition') or words(piece, 'validTime', 'TimeInstant', 'timePosition')
        end = words(piece, 'validTime', 'TimePeriod', 'endPosition') if meaning == 'BASELINE' else ''
        slices.append([begin, min(filter(None, (life, end)), default=None), meaning == 'PERMDELTA', int(words(piece, 'sequenceNumber') or 0),
                       int(words(piece, 'correctionNumber') or 0), properties(kind, piece)])
    name = words(node, 'identifier') or node.get('{http://www.opengis.net/gml/3.2}id', '').split('.')[-1]
    return uuid(name), {'kind': kind, 'slices': slices}


def state(item, moment):
    """The feature as it is at this time (ISO text, UTC), or None when it does not exist."""
    out, alive = {}, False
    for begin, end, _, _, _, values in sorted(item['slices'], key=lambda s: (s[0], *s[2:5])):
        if begin > moment:
            continue
        alive = end is None or end > moment
        out.update(values)
    return out if alive else None


def from_aixm(features, start):
    """features: {uuid: feature}. The airways on the first day of a cycle. Noon, because a change can be written as 00:00 in UTC or in Japan."""
    moment = start.isoformat() + 'T12:00:00Z'
    now = {k: (f['kind'], s) for k, f in features.items() if (s := state(f, moment)) is not None}
    points, segments = {}, set()
    for kind, s in now.values():
        if kind != 'RouteSegment':
            continue
        route = now.get(s.get('route'), (None, {}))[1]
        airway = ''.join(route.get(k, '') for k in ('designatorPrefix', 'designatorSecondLetter', 'designatorNumber'))
        if 'OTHER:' in airway or not AIRWAY.fullmatch(airway):
            continue  # direct routes and OTRs have numbers made for the data only, not for a flight plan
        ends = [now.get(s.get(k), (None, {}))[1] for k in ('start', 'end')]
        if not all(e.get('name') and e.get('at') for e in ends) or s.get('mea') is None:
            raise ValueError(f'{airway}の区間に、地点か最低高度がありません。')
        (a, b), given = ends, lambda *keys: any(s.get(k) == s.get(k) and s.get(k) is not None for k in keys)  # nan is a track that is stated as unknown
        ways = set(s.get('ways') or [w for w, keys in (('FORWARD', ('trueTrack', 'magneticTrack')), ('BACKWARD', ('reverseTrueTrack', 'reverseMagneticTrack'))) if given(*keys)])
        if not ways or ways - {'FORWARD', 'BACKWARD', 'BOTH'}:
            raise ValueError(f"{airway}（{a['name']}〜{b['name']}）の通れる向きを読み取れません。")
        one = len(ways) == 1 and 'BOTH' not in ways
        pair = (b, a) if one and 'BACKWARD' in ways else (a, b) if one else sorted((a, b), key=lambda e: e['name'])
        for end in pair:
            points[end['name']] = [round(v, 5) for v in end['at']]
        segments.add((pair[0]['name'], pair[1]['name'], airway, s['mea'], one))
    return package(start, '国土交通省航空局 AIPデータセット（AIXM 5.1.1）、SWIM AIPデータ配信サービス', 'https://top.swim.mlit.go.jp/swim/servicedetails/reference/M2001',
                   points, [list(s) for s in segments])


def covered(features, today):
    """The cycles this data can answer for: the present one, and the next one when a change for it is already here."""
    now = cycle_of(today)
    following = now + CYCLE
    days = {(following - dt.timedelta(days=1)).isoformat(), following.isoformat()}  # midnight in Japan is the day before in UTC
    return [now] + ([following] if any(s[0][:10] in days for f in features.values() for s in f['slices']) else [])


def text(data):
    """One point or segment a line, so that a new cycle shows as a readable change."""
    rows = lambda items: ',\n'.join(items)
    head = {k: v for k, v in data.items() if k not in ('points', 'segments')}
    return (json.dumps(head, ensure_ascii=False, indent=1)[:-2] + ',\n "points": {\n' + rows(f'{json.dumps(k)}: {json.dumps(v)}' for k, v in data['points'].items())
            + '},\n "segments": [\n' + rows(json.dumps(s) for s in data['segments']) + ']}\n')
