"""Where the route lies in the areas of JMA's domestic significant weather chart (FBJP), read from the colours of the drawing.

Each kind of area has a colour of its own, so the code finds the closed outlines and the parts of the route inside. The heights stand in
labels beside the areas: two numbers with a stroke between them, in the colour of the area, and a thin arrow from the label to the outline.
Models took the flight levels of the jet streams for the height of the turbulence, and could not follow the arrows. What the code cannot
read for sure it leaves open, and the reader is sent to the chart.
"""
import math
import subprocess

from . import aloft, geo, mapsvg, point, sky

SIZE = (1525, 1130)
FRAME = (346, 42, 1478, 1087)  # the map in the sheet: left, top, right, bottom
FIT = (complex(3909), complex(1184.4, -1508))  # scale, and the place of the North Pole, fitted to the lines of latitude
AREAS = {'cat': ((153, 0, 51), '乱気流域', 7), 'wave': ((124, 96, 53), '山岳波の域', 7), 'cb': ((60, 60, 60), '積乱雲などの囲み', 3)}  # colour, name, half the gap between two dashes
COVER = [(dx, dy) for dx in range(-8, 9, 2) for dy in range(-8, 9, 2)]
THUNDER = '雷電'
LEAST = 1000  # pixels; the eye of a letter is no area
LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
ENDS_NM = 100  # climb and descent
STEP_KM = 5
DIGITS = [  # 9 by 13 pixels each, how dark from 0 to 9, drawn with Noto Sans JP like the chart
    '015885100078448700392002930670000760850000580950000590940000491950000590950000590770000770492002940188227810027997200',
    '002571000069992000022592000000492000000492000000492000000492000000492000000492000000492000000492000122593220499999970',
    '047974000785349700510004920000002940000003930000006910000029500000188000000681000006920000069300000696344440999999991',
    '003688720069634881012000394000000294000000592000236930000799710000012782000000087000000068040000087296323793026999730',
    '000003740000018960000067760000392760001850860006800860039200860185000860597777987344444874000000860000000860000000860',
    '007777773019644442029300000029200000039100000039798740027202693000000087000000069000000069020000197395223882026999820',
    '004798610049633660195000000591000000770000000851466400968657940981000780850000491770000391392000690087115940026999500',
    '777777771444444880000004920000008500000049100000085000000392000000680000000860000001950000002940000003930000004930000',
    '027886200187436920491000850490000660294000830059735700039899300392028920850001780930000491950000590594003850058998500',
    '036885000395358600860003930930000860930000680960001890594237790047972580000000770000001950000005920563259400379984000',
]


def pixels(raw):
    done = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-i', '-', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], input=raw, capture_output=True, timeout=60)
    if len(done.stdout) != SIZE[0] * SIZE[1] * 3:
        raise ValueError('図の大きさが変わりました')
    return done.stdout


def placed(data):
    """Whether the map still lies where it did: the dotted line of 140E runs straight down the picture."""
    column = lambda x: sum(sum(data[(y * SIZE[0] + x) * 3:(y * SIZE[0] + x) * 3 + 3]) < 400 for y in range(FRAME[1] + 750, FRAME[3] - 10))
    return max(column(x) for x in range(1182, 1188)) > 60 and max(column(x) for x in (*range(1172, 1179), *range(1191, 1198))) < 30


def outlined(data, colour, gap):
    """[{'inside', 'box', 'middle'}] of every closed outline of a colour. Pixels of 'inside' are those of the map, row by row."""
    left, top, right, bottom = FRAME
    w, h, (r, g, b) = right - left, bottom - top, colour
    disc = lambda n: [(dx, dy) for dx in range(-n, n + 1) for dy in range(-n, n + 1) if dx * dx + dy * dy <= n * n]
    own, wall = [], bytearray(w * h)
    for y in range(h):
        row = data[((y + top) * SIZE[0] + left) * 3:((y + top) * SIZE[0] + right) * 3]
        own += [(x, y) for x in range(w) if abs(row[3 * x] - r) < 12 and abs(row[3 * x + 1] - g) < 12 and abs(row[3 * x + 2] - b) < 12]
    covered = set()  # by a line of another colour, which was drawn over the outline
    for x, y in own:
        for dx, dy in COVER:
            a, c = x + dx, y + dy
            if 0 <= a < w and 0 <= c < h:
                at = ((c + top) * SIZE[0] + left + a) * 3
                if max(data[at:at + 3]) - min(data[at:at + 3]) > 40:
                    covered.add((a, c))
    for x, y in {*own, *covered}:
        for dx, dy in disc(gap):
            if 0 <= x + dx < w and 0 <= y + dy < h:
                wall[(y + dy) * w + x + dx] = 1
    out, seen = [], bytearray(wall)
    for start in range(w * h):
        if seen[start]:
            continue
        seen[start], todo, held, edge = 1, [start], [], False
        while todo:
            i = todo.pop()
            held.append(i)
            x = i % w
            edge |= x in (0, w - 1) or i < w or i >= w * (h - 1)
            for j in (i - 1 if x else -1, i + 1 if x < w - 1 else -1, i - w, i + w):
                if 0 <= j < w * h and not seen[j]:
                    seen[j] = 1
                    todo.append(j)
        if not edge and len(held) >= LEAST:
            xs, ys = [i % w for i in held], [i // w for i in held]
            box = min(xs), min(ys), max(xs) + 1, max(ys) + 1
            if len(held) < .97 * (box[2] - box[0]) * (box[3] - box[1]):  # the frame of a label is a rectangle
                out.append({'inside': set(held), 'box': box, 'middle': (sum(xs) / len(xs) + left, sum(ys) / len(ys) + top)})
    return out


# ---- the labels ----
def shade(data, kind, colour):
    """A function (x, y) -> how much of the colour a pixel holds, 0 to 1. Lines are smoothed, so a thin one is paler than its colour."""
    dark = min(range(3), key=lambda n: colour[n])

    def ink(x, y):
        at = (y * SIZE[0] + x) * 3
        p = data[at:at + 3]
        if kind == 'cb':  # grey, between the coast lines in black and their own pale edges
            return 1 - (p[0] - 60) / 195 if max(p) - min(p) < 6 and 50 <= p[0] <= 250 else 0
        part = (255 - p[dark]) / (255 - colour[dark])
        return min(1, part) if all(abs(255 - part * (255 - colour[n]) - p[n]) < 40 for n in range(3)) else 0
    return ink


def number(ink, x, y):
    """The three digits whose top left corner is about here, or None when one of them is not clearly one digit."""
    out = ''
    for place in range(3):
        rated = []
        for digit, drawn in enumerate(DIGITS):
            rated.append((min(sum(abs(ink(x + round(10.3 * place) + dx + n % 9, y + dy + n // 9) - int(v) / 9) for n, v in enumerate(drawn)) for dx in (-1, 0, 1) for dy in (-1, 0, 1)) / len(drawn), digit))
        (best, digit), (second, _) = sorted(rated)[:2]
        if best > .24 or second - best < .03:
            return None
        out += str(digit)
    return int(out)


def symbol(data, ink, kind, x, y):
    """(what the numbers belong to, strength), from the sign left of them."""
    black = sum(max(data[(b * SIZE[0] + a) * 3:(b * SIZE[0] + a) * 3 + 3]) < 30 for a in range(x - 36, x - 4) for b in range(y - 14, y + 15))
    if kind == 'wave':
        return '山岳波', '並'  # unless the chart remarks otherwise
    if kind == 'cb' and black < 25 and sum(ink(a, b) > .8 for a in range(x - 36, x - 4) for b in range(y - 14, y + 15)) > 90:
        return 'CB', ''
    rows = range(y - 20, y + 16)
    columns = [a for a in range(x - 42, x - 1) if any(ink(a, b) > .35 for b in rows)]
    if not columns:
        return ('着氷' if black >= 25 else '乱気流'), ''
    if black >= 25:
        return '着氷', ''
    middle = (columns[0] + columns[-1]) // 2
    double = any(b - c > 4 for a in range(middle - 1, middle + 2) for c, b in zip(*(lambda r: (r, r[1:]))([b for b in rows if ink(a, b) > .35])))  # one peak over another
    wavy = kind == 'cat' and any(ink(a, b) > .6 for a in range(x - 70, x - 46) for b in range(y - 12, y + 6)) and not any(ink(a, b) > .6 for a in range(x - 70, x - 46) for b in (*range(y - 20, y - 13), *range(y + 8, y + 14)))
    return '乱気流', ('並〜強' if wavy else '強') if double else '並'


def labels(data, kind, colour):
    """[{'x', 'y', 'what', 'strength', 'top', 'base'}]: every pair of numbers of this colour, found by the stroke between them."""
    left, top, right, bottom = FRAME
    ink, whole, out = shade(data, kind, colour), bytes(colour), []
    for y in range(top + 26, bottom - 26):
        line, x = data[(y * SIZE[0] + left) * 3:(y * SIZE[0] + right) * 3], 0
        at = line.find(whole * 38)
        while at >= 0:
            if at % 3 == 0:
                x = end = at // 3
                while line[3 * end:3 * end + 3] == whole:
                    end += 1
                if end - x <= 46 and x > 75:
                    below = 3 if kind == 'cb' else 5
                    high, low = number(ink, left + x + 6, y - (17 if kind == 'cb' else 19)), number(ink, left + x + 6, y + below)
                    what, strength = symbol(data, ink, kind, left + x, y)
                    good = high is not None and low is not None and 0 <= low < high <= 600 and not high % 10 and not low % 10
                    out.append({'x': left + x, 'y': y, 'what': what, 'strength': strength, **({'top': high, 'base': low} if good else {})})
                at = line.find(whole * 38, 3 * end)
            else:
                at = line.find(whole * 38, at + 1)
    return out


def thunder(data):
    """[(x, y)], the middles of the red signs of a thunderstorm: an upright on the left, a stroke along the top, and no stroke at the bottom."""
    left, top, right, bottom = FRAME
    red = {(x, y) for y in range(top, bottom) for x in range(left, right) for r, g, b in [data[(y * SIZE[0] + x) * 3:(y * SIZE[0] + x) * 3 + 3]] if 195 <= r <= 230 and g < 80 and abs(g - b) < 6}
    out = []
    while red:
        todo, held = [red.pop()], set()
        while todo:
            x, y = todo.pop()
            held.add((x, y))
            for p in [(x + a, y + b) for a in range(-2, 3) for b in range(-2, 3)]:
                if p in red:
                    red.remove(p)
                    todo.append(p)
        xs, ys = [x for x, _ in held], [y for _, y in held]
        wide, high = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if 12 <= wide <= 26 and 10 <= high <= 26:
            upright = sum((min(xs), y) in held for y in range(min(ys), max(ys) + 1)) / high
            over, under = (sum((x, y) in held for x in range(min(xs), max(xs) + 1)) / wide for y in (min(ys), max(ys)))
            if upright > .8 and over > .6 > under:
                out.append((min(xs) + wide // 2, min(ys) + high // 2))
    return out


def arrows(data, kind, colour):
    """[(end, other end)] of the thin lines of this colour that are long enough to lead from a label to an area."""
    left, top, right, bottom = FRAME
    ink, least = shade(data, kind, colour), .65 if kind == 'cb' else .2
    held = {(x, y) for y in range(top, bottom) for x in range(left, right) if data[(y * SIZE[0] + x) * 3 + 1] < 235 and ink(x, y) > least}
    solid = {p for p in held if all((p[0] + a, p[1] + b) in held and ink(p[0] + a, p[1] + b) > .6 for a in (-1, 0, 1) for b in (-1, 0, 1))}
    around = lambda n: [(a, b) for a in range(-n, n + 1) for b in range(-n, n + 1)]
    thin, out, close = held - {(x + a, y + b) for x, y in solid for a, b in around(3)}, [], around(4 if kind == 'cb' else 3)
    while thin:
        todo, line = [thin.pop()], []
        while todo:
            x, y = todo.pop()
            line.append((x, y))
            for a, b in close:
                if (x + a, y + b) in thin:
                    thin.remove((x + a, y + b))
                    todo.append((x + a, y + b))
        first = max(line, key=lambda p: math.dist(p, line[0]))
        last = max(line, key=lambda p: math.dist(p, first))
        if math.dist(first, last) > 35 and first[1] != last[1]:
            out.append((first, last))
    return out


def reach(area, spot):
    """How far a place is from an area, in pixels."""
    w = FRAME[2] - FRAME[0]
    x, y = spot[0] - FRAME[0], spot[1] - FRAME[1]
    return next((n for n in range(0, 25) for a in range(-n, n + 1) for b in ((-n, n) if abs(a) < n else range(-n, n + 1)) if (y + b) * w + x + a in area['inside']), 99)


def belong(data, kind, colour, areas, storms=()):
    """Give each area the labels whose arrow ends at it, and return every label. An area that two labels or none point at keeps none.

    storms: the signs of thunderstorms. One inside an area, or in the box that belongs to it, holds for the area, up to the height of its clouds.
    """
    told = labels(data, kind, colour)
    groups = []
    for label in told:  # the lines of one box stand under each other
        group = next((g for g in groups if kind == 'cb' and abs(g[0]['x'] - label['x']) < 90 and label['y'] - g[-1]['y'] < 60), None)
        group.append(label) if group else groups.append([label])
    # From the numbers to where an arrow may begin: the edge of a box, or the words beside the numbers.
    edge = lambda g, p: max(0, min(l['x'] for l in g) - 140 - p[0], p[0] - max(l['x'] for l in g) - 60, g[0]['y'] - 30 - p[1], p[1] - g[-1]['y'] - (70 if kind == 'cb' else 30))
    ends = []
    for a, b in arrows(data, kind, colour):
        for tail, tip in ((a, b), (b, a)):
            near = sorted((edge(g, tail), n) for n, g in enumerate(groups))
            hit = sorted((reach(area, tip), n) for n, area in enumerate(areas))
            if near and hit and near[0][0] <= 12 and hit[0][0] <= 20 and edge(groups[near[0][1]], tip) > 0:
                ends.append((near[0][1], hit[0][1]))
    for n, area in enumerate(areas):
        mine = {g for g, a in ends if a == n}
        alone = len(mine) == 1 and len({a for g, a in ends if g in mine}) == 1
        area['labels'] = [{k: v for k, v in l.items() if k not in 'xy'} for l in groups[min(mine)] if 'top' in l] if alone else []
        if kind == 'cb' and any(reach(area, s) == 0 or alone and edge(groups[min(mine)], s) == 0 for s in storms):
            area['thunder'] = True
            cloud = next((i for i, l in enumerate(area['labels']) if l['what'] == 'CB'), None)
            if cloud is not None:
                area['labels'].insert(cloud + 1, {**area['labels'][cloud], 'what': THUNDER})
    return told


def read(raw, bundle, path):
    """({'areas': [{'letter', 'kind', 'name', 'labels': [heights], 'ways': [[[from, to] in NM]]}], 'heights': [[base, top] of every label], 'all_read'}, [a close-up with the routes and the letters])"""
    data = pixels(raw)
    if not placed(data):
        raise ValueError('地図の位置が変わりました')
    left, top, right, bottom = FRAME
    found = [{'kind': k, 'name': name, **o} for k, (colour, name, gap) in AREAS.items() for o in outlined(data, colour, gap)][:len(LETTERS)]
    storms = thunder(data)
    every = [label for kind, (colour, _, _) in AREAS.items() for label in belong(data, kind, colour, [f for f in found if f['kind'] == kind], storms)]
    routes, areas = aloft.ways(bundle), []
    for letter, area in zip(LETTERS, found):
        ways = []
        for route in routes:
            line = geo.densify(route, STEP_KM)
            gone, here = sky.distances(line), [point.spot(FIT, *p) for p in line]
            inside = [left <= x < right and top <= y < bottom and (int(y) - top) * (right - left) + int(x) - left in area['inside'] for x, y in here]
            ways.append([[5 * round(gone[i] / geo.KM_PER_NM / 5) for i in run] for run in sky.runs(inside, gone)])
        areas.append({'letter': letter, 'kind': area['kind'], 'name': area['name'], 'labels': area['labels'], 'ways': ways, **({'thunder': True} if area.get('thunder') else {})})
    heights = sorted({(l['base'], l['top']) for l in every if 'top' in l})
    grades = sorted({(l['base'], l['top'], l['strength']) for l in every if 'top' in l and l['what'] == '乱気流'})
    return {'areas': areas, 'heights': [list(h) for h in heights], 'grades': [list(g) for g in grades], 'all_read': bool(every) and all('top' in l for l in every)}, [close_up(raw, routes, found, path)]


def close_up(raw, routes, found, path):
    """The map alone, larger, with the routes on it and a letter in every area that was found."""
    left, top, right, bottom = FRAME
    zoom = 1.4
    size = round((right - left) * zoom), round((bottom - top) * zoom)
    png = subprocess.run(['ffmpeg', '-v', 'error', '-i', '-', '-vf', f'crop={right - left}:{bottom - top}:{left}:{top},scale={size[0]}:{size[1]}:flags=lanczos', '-f', 'image2', '-c:v', 'png', '-'], input=raw, capture_output=True, timeout=60).stdout
    if not png.startswith(b'\x89PNG'):
        raise ValueError('図を切り出せません')
    fit = FIT[0] * zoom, complex((FIT[1].real - left) * zoom, (FIT[1].imag - top) * zoom)
    shapes = ['<polyline points="%s" fill="none" stroke="%s" stroke-width="4"/>' % (' '.join('%.1f,%.1f' % point.spot(fit, *p) for p in way), aloft.MARK) for way in routes]
    for letter, area in zip(LETTERS, found):
        x, y = ((area['middle'][0] - left) * zoom, (area['middle'][1] - top) * zoom)
        shapes.append(mapsvg.tag(x, y + 9, letter, 28))
    target = path.with_name(f'{path.stem}-near-1.png')
    aloft.picture(png, size, shapes, target)
    return {'id': 'chart:sigwx/1', 'file': target.name, 'name': '経路（ピンクの線）と、プログラムが見つけた域の文字（A、B…）を重ねた地図', 'level': None, 'lettered': True,
            'size': list(size), 'fit': [round(v, 3) for v in (fit[0].real, fit[1].real, fit[1].imag)]}


# ---- for the document ----
def fact(bundle, charts):
    """The areas and the routes as a fact, or None when the chart could not be read."""
    chart = next((c for c in charts if c['id'] == 'chart:sigwx' and c.get('available') and c.get('reading')), None)
    if not chart:
        return None
    areas = chart['reading']['areas']
    met = crossed(areas, bundle, chart.get('valid_jst'))
    return {'id': 'hazard', 'type': '悪天予想図と経路', 'available': True, 'raw': None, 'valid_jst': chart.get('valid_jst'), 'areas': areas, 'texts': told(areas, bundle),
            'met': met, 'heights': chart['reading']['heights'], 'grades': chart['reading'].get('grades', []), 'all_read': chart['reading']['all_read'],
            'note': '国内悪天予想図の色の線と、域に付く表示の数字、雷電の記号を、コードが読み取った値です。距離は出発地から（復路は復路の出発地から）。A、B…の文字は、経路を重ねた切り抜き図のもの。線が途切れて読めなかった域や、図にない悪天は含みません。'}


WITHIN, CLEAR = '巡航高度がこの範囲に入ります', '巡航高度は、この予想域の高度の外であり、影響はありません'  # the organisation's own wording
NEAR = '巡航高度は、この予想域の高度の外ですが、CBに近いため、影響を受けるおそれがあります'
ABOVE_CB = 50  # flight levels over the top of a CB; a rule of thumb, for it is rough above the cloud too, and below it there are downbursts and hail


def levels(label):
    return f"FL{label['base']:03d}〜FL{label['top']:03d}"


def layers(area):
    """The labels of an area, those of the same heights together."""
    return [[l for l in area['labels'] if (l['base'], l['top']) == heights] for heights in dict.fromkeys((l['base'], l['top']) for l in area['labels'])]


def named(labels):
    return '・'.join(l['what'] + (f"（{l['strength']}）" if l['strength'] else '') for l in labels)


def outside(label, level, cloudy):
    """What to say of a cruising level that is not within the heights of a label. cloudy: the label belongs to a CB."""
    return NEAR if cloudy and level < label['top'] + ABOVE_CB else CLEAR


def passes(labels, run, altitude, distance):
    """In which part of the flight the heights of these labels, which are the same, are met within this part of the route."""
    label = labels[0]
    level = altitude / 100
    ends = [words for words, near in (('上昇', run[0] < ENDS_NM), ('降下', run[1] > distance - ENDS_NM)) if near and label['base'] < level]
    if label['base'] <= level <= label['top']:
        return WITHIN
    return f"{'・'.join(ends)}中に通る可能性があります。" * bool(ends) + outside(label, level, any(l['what'] == 'CB' for l in labels))


def trips(bundle):
    """[(words, planned altitude, route, its length in NM)], in the order of an area's 'ways'."""
    back = bundle.get('back')
    out = [('往路の' if back else '', bundle['request'].get('altitude_ft'), bundle['route'])]
    out += [('復路の', bundle['request']['return'].get('altitude_ft') or bundle['request'].get('altitude_ft'), back['route'])] if back else []
    return [(*trip, sky.distances(trip[2])[-1] / geo.KM_PER_NM) for trip in out]


def part(first, last, total):
    return 'の全体' if first < 10 and last > total - 10 else f'の出発地から約{last}NMまで' if first < 10 else f'の出発地から約{first}NMの所から到着地まで' if last > total - 10 else f'の出発地から約{first}〜{last}NMの区間'


def crossed(areas, bundle, valid):
    """[{'kind', 'base', 'top', 'level', 'what', 'text'}]: the areas whose heights the flight meets, each with a sentence a document can take as it is."""
    out, when = [], f"（{valid.removesuffix(' JST')}の予想）" if valid else ''
    for n, (way, altitude, _, total) in enumerate(trips(bundle)):
        for area in areas if altitude else []:
            for first, last in area['ways'][n]:
                for mine in layers(area):
                    base, top, met = mine[0]['base'], mine[0]['top'], passes(mine, (first, last), altitude, total)
                    if met in (CLEAR, NEAR):
                        continue
                    what = named(mine)
                    strong = any('強' in l['strength'] or l['what'] == 'CB' for l in mine) or met == WITHIN
                    out.append({'kind': area['kind'], 'base': base, 'top': top, 'level': 'caution' if strong else None, 'what': what, 'way': way,
                                'text': f"国内悪天予想図{when}では、{way}経路{part(first, last, total)}に、{what}の予想域（{levels(mine[0])}）があり、{met}。"})
    return out


def points(held):
    """The attention points of a fact: what is stronger than moderate, holds thunderclouds or lies at the cruising level."""
    return [{'level': m['level'], 'place': m['way'] + '経路', 'title': f"{m['way']}経路に{m['what']}の予想域", 'detail': m['text'], 'refs': ['hazard'],
             'rule': '国内悪天予想図の域と経路の重なり。強さに「強」を含む乱気流、CB、巡航高度が範囲に入る域'} for m in (held or {}).get('met', []) if m['level']]


def told(areas, bundle):
    texts = []
    for n, (way, altitude, _, total) in enumerate(trips(bundle)):
        said = []
        for area in areas:
            for first, last in area['ways'][n]:
                stretch = part(first, last, total)
                heights = [f"{named(mine)}の予想域は{levels(mine[0])}" + (f'で、{passes(mine, (first, last), altitude, total)}' if altitude else 'です') for mine in layers(area)]
                said.append(f"{way}経路{stretch}は、{area['name']}{area['letter']}の内側です。" + ('。'.join(heights) + '。' if heights else f"{THUNDER}の記号があります。" * bool(area.get('thunder')) + '高度は、図の表示で確かめてください。'))
        texts += said or [f'{way}経路は、線を読み取れた乱気流域・山岳波の域・積乱雲などの囲みの内側を通りません。']
    return texts
