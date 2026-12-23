"""Make cavok/airways.json from the airway file (awy.dat, version 640) that FlightGear distributes.

    curl -L -o awy.dat.gz https://gitlab.com/flightgear/fgdata/-/raw/next/Navaids/awy.dat.gz
    python tools/build_airways.py awy.dat.gz

That file is data cycle 2013.10, (C) 2013 Robin A. Peel, GPL version 2 or later; it is the newest one that
may be passed on. To use a newer source, write the same JSON shape from it and change "cycle", "source" and "licence".
"""
import gzip
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cavok import geo  # noqa: E402

# A rough outline of the Fukuoka FIR, only to leave out airways of the neighbouring countries. Not the legal boundary.
FIR = [(45.75, 140), (45.75, 143), (44.3, 145.4), (43.3, 146), (42, 150), (21, 150), (21, 122.9), (28, 123), (30, 124), (30, 125.4),
       (32.5, 126.8), (32.5, 127.5), (34.67, 129.17), (35.2, 129.8), (36, 130.5), (37.5, 132.9), (39, 133.5), (40.5, 136), (43, 138)]


def build(lines):
    points, segments = {}, {}
    for line in lines:
        part = line.split()
        if len(part) != 10:
            continue
        a, b, names = part[0], part[3], [n for n in part[9].split('-') if re.fullmatch(r'[A-Z]\d{1,3}', n)]
        ends = {a: (float(part[1]), float(part[2])), b: (float(part[4]), float(part[5]))}
        if not names or a == b or not all(geo.inside(p, FIR) for p in ends.values()):
            continue
        for name, at in ends.items():
            kept = points.setdefault(name, [round(v, 5) for v in at])
            if geo.distance_km(kept, at) > 1:
                raise ValueError(f'two points are called {name}')
        base = int(part[7]) * 100
        for name in names:  # the low and the high layer list the same segment; the lower base is kept
            key = (min(a, b), max(a, b), name)
            segments[key] = min(base, segments.get(key, base))
    return points, [[*key, base] for key, base in sorted(segments.items())]


if __name__ == '__main__':
    with gzip.open(sys.argv[1], 'rt', encoding='latin-1') as file:
        points, segments = build(file)
    rows = lambda items: ',\n'.join(items)
    head = {'cycle': '2013.10', 'current': False, 'source': 'FlightGear / X-Plane awy.dat 640 (2013.10)', 'url': 'https://gitlab.com/flightgear/fgdata/-/blob/next/Navaids/awy.dat.gz',
            'licence': 'Copyright (C) 2013 Robin A. Peel. GNU General Public License version 2 or later. Changed: only airways around Japan, in another format.'}
    target = Path(__file__).resolve().parent.parent / 'cavok' / 'airways.json'
    target.write_text(json.dumps(head, ensure_ascii=False, indent=1)[:-2] + ',\n "points": {\n'
                      + rows(f'{json.dumps(k)}: {json.dumps(v)}' for k, v in sorted(points.items())) + '},\n "segments": [\n'
                      + rows(json.dumps(s) for s in segments) + ']}\n', encoding='utf-8')
    print(len(points), 'points', len(segments), 'segments')
