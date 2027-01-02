"""Close-ups of JMA's upper-air charts around a flight, for the AI's analysis of the upper air.

Each sheet covers all of East Asia, so on a whole sheet Japan is a tenth of the width and the figures of the stations
run into each other. The sheets are drawings without a fixed size (PDF): the surroundings of the route are drawn
again larger, map by map, with the route on top. The maps are polar stereographic, fitted to their lines of latitude.
A sheet of another size than expected has a new layout, and is refused rather than cut in the wrong place.

The AI answers where it sees a trough, a jet and so on as latitudes and longitudes. They are drawn over the same
close-ups, beside the lines that synoptic.py worked out from the numerical forecast for the same time.
"""
import base64
import logging
import math
import re
import subprocess

from . import mapsvg, point

H = 3600
# Weather comes from the west, so the close-up reaches farther to that side. Degrees around the route.
WEST, EAST, SOUTH, NORTH = 20, 8, 7, 11
LONGEST = 1120  # pixels of the longer side of a close-up
MARK, GRID = '#e6007e', '#0891b2'
OLD, NEW = (725.67, 1060.23), (915.55, 725.67)  # sizes of the two kinds of sheet in points
# In points of the sheet: (left, top, right, bottom) of the map, its scale, and the place of the North Pole.
UP, DOWN = ((19.5, 43, 705, 510), 783.8, (487.8, -128.8)), ((19.5, 544.5, 705, 1012), 783.8, (487.8, 373.0))
SCALE = 915.55 / 3600


def quarter(right, low):
    """One of the four maps of a forecast sheet."""
    x, y = right * 1716.5 * SCALE, low * 1371 * SCALE
    return (166 * SCALE + x, 35 * SCALE + y, 1825 * SCALE + x, 1316 * SCALE + y), 2881.6 * SCALE, (1291 * SCALE + x, -760 * SCALE + y)


KINDS = {  # what can be marked: (name, line, area or spot, colour)
    'trough': ('気圧の谷', 'line', '#d9480f'), 'ridge': ('気圧の尾根', 'line', '#7a7300'), 'jet': ('ジェット気流の軸', 'line', '#6d28d9'), 'front': ('前線帯', 'line', '#1d4ed8'),
    'isotherm': ('寒気の等温線', 'line', '#0369a1'),
    'cold': ('寒気', 'spot', '#0369a1'), 'warm': ('暖気', 'spot', '#b91c1c'), 'vorticity': ('正の渦度の中心', 'spot', '#0f766e'), 'vortex': ('寒冷渦・低気圧の中心', 'spot', '#111827'),
    'moist': ('湿った域', 'area', '#15803d'), 'ascent': ('上昇流の域', 'area', '#a16207'), 'descent': ('下降流の域', 'area', '#475569'),
}
TEMPERATURE = re.compile(r'(500|850)hPaの(?:高度・)?気温')  # the maps that show the lines of equal temperature of a level
# On paper without colours the lines differ in their dashes: none, long, dots, dash and dot.
DASHES = {'ridge': '22 12', 'isotherm': '2 13', 'front': '26 10 3 10', 'moist': '10 8', 'descent': '3 9'}
LETTERS, FADED = 25, .55  # pixels of a label, to be read at half the width of a page; how dark the chart stays under the lines
LEAST = {'line': 2, 'area': 3, 'spot': 1}
MOST_MARKS, LABEL = 16, 28

# {sheet: (size, hours ahead of the maps at the right, [(map, what it shows, level of the computed lines that belong on it)])}
FORECAST = [(0, '500hPaの気温と700hPaの湿り（T-Tdが3℃未満の域）の予想', None), (1, '850hPaの気温・風と700hPaの上昇流・下降流の予想', None)]
SHEETS = {
    'aupq35': (OLD, None, [(UP, '300hPaの高度・気温・等風速線（kt）の実況', 300), (DOWN, '500hPaの高度・気温と観測の風の実況', 500)]),
    'aupq78': (OLD, None, [(UP, '700hPaの高度・気温・風と湿りの実況', None), (DOWN, '850hPaの高度・気温・風と湿りの実況', None)]),
    'fxfe5782': (NEW, 24, FORECAST), 'fxfe5784': (NEW, 48, FORECAST),
    'fxfe502': (NEW, 24, [(0, '500hPaの高度と渦度の予想', 500)]), 'fxfe504': (NEW, 48, [(0, '500hPaの高度と渦度の予想', 500)]),
}


def pdf_size(raw):
    done = subprocess.run(['pdfinfo', '-'], input=raw, capture_output=True, timeout=30)
    found = re.search(rb'Page size:\s+([\d.]+) x ([\d.]+)', done.stdout)
    if not found:
        raise ValueError('図の大きさが分かりません')
    return float(found[1]), float(found[2])


def window(route, frame, fit):
    """The part of a map around the route, in points of the sheet: (x, y, width, height)."""
    lats, lons = [p[0] for p in route], [p[1] for p in route]
    south, north, west, east = min(lats) - SOUTH, max(lats) + NORTH, min(lons) - WEST, max(lons) + EAST
    edge = [point.spot(fit, south + (north - south) * i / 8, west + (east - west) * j / 8) for i in range(9) for j in range(9)]
    x, y = max(frame[0], min(p[0] for p in edge)), max(frame[1], min(p[1] for p in edge))
    w, h = min(frame[2], max(p[0] for p in edge)) - x, min(frame[3], max(p[1] for p in edge)) - y
    if w < 60 or h < 60:
        raise ValueError('経路が図の外です')
    return x, y, w, h


def picture(png, size, shapes, path, strength=1):
    """The PNG with shapes laid over it. strength: how dark the PNG stays, so that the shapes stand out."""
    mapsvg.to_png(f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{size[0]}" height="{size[1]}" viewBox="0 0 {size[0]} {size[1]}" font-family="{mapsvg.FONT}">'
                  f'<rect width="{size[0]}" height="{size[1]}" fill="#fff"/><image opacity="{strength}" width="{size[0]}" height="{size[1]}" xlink:href="data:image/png;base64,{base64.b64encode(png).decode()}"/>' + ''.join(shapes) + '</svg>', path)


def graticule(at, size):
    """Lines every 5 degrees, each with its number at the last place where it is in the picture."""
    out = []
    inside = lambda p: 0 <= p[0] <= size[0] and 0 <= p[1] <= size[1]
    lines = [(f'{lat}N', [at(lat, 90 + k) for k in range(101)]) for lat in range(10, 75, 5)] + [(f'{lon}E', [at(70 - k, lon) for k in range(61)]) for lon in range(90, 190, 5)]
    for name, line in lines:
        seen = [p for p in line if inside(p)]
        if len(seen) < 2:
            continue
        out.append(f'<polyline points="{" ".join("%.1f,%.1f" % p for p in seen)}" fill="none" stroke="{GRID}" stroke-width="1.2" stroke-opacity=".55"/>')
        x, y = seen[0] if name.endswith('N') else seen[-1]
        x, y = min(max(x, 4), size[0] - 46), min(max(y, 18), size[1] - 6)
        out.append(f'<rect x="{x - 2:.0f}" y="{y - 15:.0f}" width="46" height="18" fill="#fff" fill-opacity=".85"/><text x="{x:.0f}" y="{y:.0f}" font-size="16" font-weight="bold" fill="{GRID}">{name}</text>')
    return out


def cut(raw, box, fit, bundle, path):
    """Render one part of the sheet larger, with a grid and the route. Returns where things are on it."""
    x, y, w, h = box
    zoom = LONGEST / max(w, h)  # pixels a point
    size = round(w * zoom), round(h * zoom)
    place = ['-r', f'{72 * zoom:.3f}', '-x', str(round(x * zoom)), '-y', str(round(y * zoom)), '-W', str(size[0]), '-H', str(size[1])]
    done = subprocess.run(['pdftoppm', '-png', '-singlefile', *place, '-'], input=raw, capture_output=True, timeout=60)
    if done.returncode or not done.stdout.startswith(b'\x89PNG'):
        raise ValueError('図を切り出せません')
    fit = fit[0] * zoom, complex((fit[1].real - x) * zoom, (fit[1].imag - y) * zoom)
    at = lambda lat, lon: point.spot(fit, lat, lon)
    shapes = graticule(at, size)
    for way in ways(bundle):
        shapes.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="3" stroke-opacity=".75"/>' % (' '.join('%.1f,%.1f' % at(*p) for p in way), MARK))
    for role in ('departure', 'arrival'):
        px, py = at(bundle['airports'][role]['lat'], bundle['airports'][role]['lon'])
        shapes.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="7" fill="none" stroke="{MARK}" stroke-width="3"/>')
    picture(done.stdout, size, shapes, path)
    return {'size': list(size), 'fit': [round(v, 3) for v in (fit[0].real, fit[1].real, fit[1].imag)]}


def ways(bundle):
    return [bundle['route'], *([bundle['back']['route']] if bundle.get('back') else [])]


def close_ups(raw, url, ahead, bundle, path, cid):
    """[{id, file, name, level, size, fit}]: the maps of this sheet around the route, for the time the chart was chosen for."""
    sheet = re.search(r'/(\w+)_\d\d\.pdf$', url)[1]
    size, right, maps = SHEETS[sheet]
    if any(abs(a - b) > 1 for a, b in zip(pdf_size(raw), size)):
        raise ValueError('図の大きさが変わりました')
    route, out = [*bundle['route'], *(bundle['back']['route'] if bundle.get('back') else [])], []
    for n, (where, name, level) in enumerate(maps, 1):
        frame, scale, pole = where if right is None else quarter(round(ahead / H) == right, where)
        fit, target = (complex(scale), complex(*pole)), path.with_name(f'{path.stem}-near-{n}.png')
        out.append({'id': f'{cid}/{n}', 'file': target.name, 'name': name, 'level': level, **cut(raw, window(route, frame, fit), fit, bundle, target)})
    return out


# what was read from the charts, drawn on them

def usable(marks, charts):
    """The marks that can be drawn: a known close-up and kind, and enough places in that picture. The others are left out."""
    held, out = {n['id']: n for c in charts for n in c.get('near') or [] if not n.get('lettered')}, []  # the code has read the lettered one already
    for m in marks[:MOST_MARKS]:
        near, kind = held.get(m['chart']), KINDS.get(m['kind'])
        places = [p for p in m['points'] if near and shown(near, p['lat'], p['lon'])]
        if not near or not kind or len(places) < LEAST[kind[1]]:
            logging.warning('mark left out: %s %s', m['kind'], m['chart'])
            continue
        out.append({**m, 'points': places[:1] if kind[1] == 'spot' else places, 'label': m['label'][:LABEL]})
    return out


def spot(near, lat, lon):
    scale, x, y = near['fit']
    return point.spot((complex(scale), complex(x, y)), lat, lon)


def shown(near, lat, lon):
    if not (math.isfinite(lat) and math.isfinite(lon) and 0 < lat < 85):
        return False
    x, y = spot(near, lat, lon)
    return -20 <= x <= near['size'][0] + 20 and -20 <= y <= near['size'][1] + 20


def curve(places, closed=False):
    """A smooth line through the places (Catmull-Rom)."""
    n, at = len(places), (lambda i: places[i % len(places)]) if closed else (lambda i: places[min(max(i, 0), len(places) - 1)])
    out = ['M%.1f,%.1f' % places[0]]
    for i in range(n if closed else n - 1):
        a, b, c, d = (at(i + k) for k in (-1, 0, 1, 2))
        out.append('C%.1f,%.1f %.1f,%.1f %.1f,%.1f' % (b[0] + (c[0] - a[0]) / 6, b[1] + (c[1] - a[1]) / 6, c[0] - (d[0] - b[0]) / 6, c[1] - (d[1] - b[1]) / 6, *c))
    return ''.join(out)


def shape(kind, places, text, computed=False):
    """(the shape, its label as (x, y, text, colour))"""
    _, form, colour = KINDS[kind]
    x, y = places[len(places) // 2] if form == 'line' and not computed else places[-1] if form == 'line' else (sum(p[i] for p in places) / len(places) for i in (0, 1))
    dash = '14 9' if computed else DASHES.get(kind)
    style = f'stroke="{colour}" stroke-width="{4 if computed else 7}" stroke-linecap="{"butt" if computed else "round"}"' + (f' stroke-dasharray="{dash}"' if dash else '')
    edge = lambda path: f'<path d="{path}" fill="none" stroke="#fff" stroke-opacity=".85" stroke-width="{9 if computed else 13}"/>'
    if form == 'line':
        drawn = edge(curve(places)) + f'<path d="{curve(places)}" fill="none" {style}/>'
        if kind == 'jet':  # the wind blows towards the east end
            (ax, ay), (bx, by) = places[-2:]
            turn = math.degrees(math.atan2(by - ay, bx - ax))
            drawn += f'<path d="M0,-11 L20,0 L0,11 Z" fill="{colour}" transform="translate({bx:.1f} {by:.1f}) rotate({turn:.0f})"/>'
    elif form == 'area':
        drawn = edge(curve(places, True)) + f'<path d="{curve(places, True)}" fill="{colour}" fill-opacity=".2" {style}/>'
    else:
        drawn = f'<circle cx="{x:.1f}" cy="{y:.1f}" r="17" fill="#fff" fill-opacity=".8" stroke="{colour}" stroke-width="7"/>'
        y -= 34
    return drawn, (x, y, text, colour)


def labels(wanted, size):
    """The labels as shapes, moved up or down where one would cover another."""
    out, taken, high = [], [], LETTERS + 14
    for x, y, text, colour in wanted:
        wide = sum(1 if ord(c) >= 0x2E80 else .62 for c in text) * LETTERS / 2 + 10
        x, y = min(max(x, wide), size[0] - wide), min(max(y, 36), size[1] - 14)
        clear = lambda at: 36 <= at <= size[1] - 14 and all(abs(x - a) >= wide + w or abs(at - b) >= high for a, b, w in taken)
        y = next((at for n in range(9) for at in (y - n * high, y + n * high) if clear(at)), y)
        taken.append((x, y, wide))
        out.append(mapsvg.tag(x, y, text, LETTERS).replace('#0d2233', colour))
    return out


def computed(near, chart, facts):
    """[(kind, places, text)] of the lines worked out for this level and time."""
    out, seen = [], []
    for found in (t for f in facts if f['id'].startswith('pattern') and f['available'] for t in f['times']):
        if found['time'] != chart.get('valid') or found in seen:
            continue
        seen.append(found)
        lines = [] if near['level'] is None else [('jet', j['line'], f"計算の軸 最大{j['max_kt']}kt") for j in found['jets']] if near['level'] == 300 else [(k, t['line'], text) for k, text in (('trough', '計算の谷'), ('ridge', '計算の尾根')) for t in found[k + 's']]
        shows = TEMPERATURE.match(near['name'])
        lines += [('isotherm', c['line'], f"計算の{c['temp_c']}℃線") for c in found.get('cold', []) if shows and c['level'] == int(shows[1])]
        for kind, line, text in lines:
            places = [spot(near, *p) for p in line if shown(near, *p)]
            if len(places) > 1:
                out.append((kind, places, text))
    return out


def draw(charts, facts, marks, folder, target=None, ending='marked', routes=()):
    """Draw the marks over their close-ups, and the routes again, since the chart under them is made lighter. Returns {id of the close-up: file name}; a close-up with nothing to draw is not in it."""
    out = {}
    for c in charts:
        for near in c.get('near') or []:
            lines = [shape(kind, places, text, True) for kind, places, text in computed(near, c, facts)]
            lines += [shape(m['kind'], [spot(near, p['lat'], p['lon']) for p in m['points']], m['label'] or KINDS[m['kind']][0]) for m in marks if m['chart'] == near['id']]
            if not lines:
                continue
            lined = ['<polyline points="%s" fill="none" stroke="%s" stroke-width="5"/>' % (' '.join('%.1f,%.1f' % spot(near, *p) for p in way), MARK) for way in routes]
            name = near['file'].replace('.png', f'-{ending}.png')
            picture((folder / near['file']).read_bytes(), near['size'], [*lined, *(s for s, _ in lines), *labels([t for _, t in lines], near['size'])], (target or folder) / name, FADED)
            out[near['id']] = name
    return out
