"""Make cavok/airways.json from the map data of the AIP (KML) that the Japan Civil Aviation Bureau gives out on SWIM.

    python tools/build_airways.py <folder with the KML files> 20261224

Sign in to https://top.swim.mlit.go.jp/swim/ and open the AIP file download service (S2002, free, no review). The files
are in "3_AIP(Shapefile, KML)" under the effective date: ATS_ROUTES, RNAV_ROUTES, REP_WPT and RADIO_NAVIGATION_AIDS.
A new set comes every 28 days, about two weeks before it takes effect.
"""
import datetime
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cavok import geo  # noqa: E402

NEAR_KM, TURN = 0.05, 30  # an end of a segment is a named point; a published track is the direction of the line within this many degrees
CYCLE = datetime.timedelta(days=28)


def placemarks(path):
    """[(the table of the description as a dict, first point, last point)], points as (lat, lon)."""
    root = ET.parse(path).getroot()
    space = root.tag.split('}')[0] + '}'
    for mark in root.iter(space + 'Placemark'):
        cells = [c.strip() for c in re.findall(r'<td[^>]*>([^<]*)</td>', mark.findtext(space + 'description'))][1:]  # the first is the heading
        line = [tuple(map(float, t.split(',')[:2]))[::-1] for t in next(mark.iter(space + 'coordinates')).text.split()]
        yield dict(zip(cells[::2], cells[1::2])), line[0], line[-1]


def feet(mea):
    found = re.fullmatch(r'FL(\d+)|(\d+)FT', mea)
    if not found:
        raise ValueError(f'unknown MEA {mea!r}')
    return int(found[1]) * 100 if found[1] else int(found[2])


def track(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    return math.degrees(math.atan2(math.sin(lo2 - lo1) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)))


def build(fixes, lines):
    """fixes: [(name, point)], lines: placemarks of the routes. Returns the points in use and [from, to, airway, MEA, one way only]."""
    points, segments = {}, set()

    def name_of(at):
        far, name, exact = min((geo.distance_km(at, p), n, p) for n, p in fixes)
        if far > NEAR_KM:
            raise ValueError(f'no named point at {at}')
        points[name] = [round(v, 5) for v in exact]
        return name

    for row, a, b in lines:
        airway, base, open_ways = row['DESIGNATOR'], feet(row['MEA']), []
        if not re.fullmatch(r'[A-Z]\d{1,3}', airway):
            raise ValueError(f'unknown airway {airway!r}')
        for prefix in ('', 'R_'):  # a direction without a track is not open
            given = row[prefix + 'TRUE_TR'] or row[prefix + 'MAG_TR']
            if given:
                ways = [w for w in ((a, b), (b, a)) if abs((track(*w) - float(given) + 180) % 360 - 180) < TURN]
                if len(ways) != 1:
                    raise ValueError(f'{airway}: track {given} does not fit the line')
                open_ways += ways
        if not open_ways or len(open_ways) != len(set(open_ways)):
            raise ValueError(f'{airway}: no clear direction')
        ends = tuple(name_of(p) for p in (open_ways[0] if len(open_ways) == 1 else sorted((a, b))))
        segments.add((*ends, airway, base, len(open_ways) == 1))
    return points, sorted(segments)


if __name__ == '__main__':
    folder, day = Path(sys.argv[1]), sys.argv[2]
    read = lambda kind: placemarks(folder / f'{kind}_EFF{day}.kml')
    fixes = [(row.get('NAME_CODE') or row['ID'], at) for kind in ('REP_WPT', 'RADIO_NAVIGATION_AIDS') for row, at, _ in read(kind)]
    points, segments = build(fixes, [line for kind in ('ATS_ROUTES', 'RNAV_ROUTES') for line in read(kind)])
    start = datetime.datetime.strptime(day, '%Y%m%d').date()
    rows = lambda items: ',\n'.join(items)
    head = {'from': start.isoformat(), 'until': (start + CYCLE).isoformat(), 'source': '国土交通省航空局 AIP関連データ（KML）、SWIM AIPファイルダウンロードサービス',
            'url': 'https://top.swim.mlit.go.jp/swim/servicedetails/reference/S2002',
            'licence': 'Free to reuse for any purpose under the terms of the AIS Center (2026-10-22). Changed: only names, positions, MEA and directions, in another format. Not made by the Government of Japan.'}
    target = Path(__file__).resolve().parent.parent / 'cavok' / 'airways.json'
    target.write_text(json.dumps(head, ensure_ascii=False, indent=1)[:-2] + ',\n "points": {\n'
                      + rows(f'{json.dumps(k)}: {json.dumps(v)}' for k, v in sorted(points.items())) + '},\n "segments": [\n'
                      + rows(json.dumps(s) for s in segments) + ']}\n', encoding='utf-8')
    print(len(points), 'points', len(segments), 'segments', sum(s[4] for s in segments), 'one way')
