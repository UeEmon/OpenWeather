"""The weather at a point far from every aerodrome, read from JMA's charts.

Nothing reports or forecasts a point at sea, so the charts are all there is. The code knows how each chart is
drawn (a polar stereographic map, fitted to the aerodrome marks and to the lines of latitude and longitude), so
it can mark the point on the chart, cut out its surroundings, and read what is printed there as a colour or as a
number of a grid. Wind barbs, cloud heights and fronts are left to the AI and to the reader of the marked chart.
A chart of another size than expected has a new layout, and is refused rather than read in the wrong place.
"""
import base64
import cmath
import math
import struct
import subprocess
from xml.sax.saxutils import escape

from . import geo, mapsvg, taf, units
from .flight import BACK, ORDER, ROLES, add, epoch

H = 3600
CLOSE_KM, AROUND_KM, THUNDER_KM = 10, 50, 100  # a thunderstorm symbol stands for an area, so it counts from farther away
FAR_HOURS = 3  # a chart for a time farther from the stay than this gives no attention point
USABLE_HOURS = 6  # and one farther than this is not chosen for the point
MARK = '#e6007e'

# Low-level significant weather charts: two maps side by side, 1000 x 734 px. {area: (name, scale and turn, place of the North Pole)}
LOW_SIZE, LOW_FRAME, LOW_RIGHT = (1000, 734), (31, 28, 495, 491), 474
LOW = {
    'fbsp': ('北海道', 6078.77 + 211.65j, 189.48 - 2435.82j),
    'fbsn': ('東北', 6086.06 - 2.33j, 268.09 - 2685.26j),
    'fbtk': ('東日本', 6082.62 - 3.70j, 336.40 - 2880.71j),
    'fbos': ('西日本', 6040.85 - 741.16j, 304.55 - 3040.58j),
    'fbkg': ('奄美', 5992.06 - 1059.90j, 335.50 - 3348.06j),
    'fbok': ('沖縄', 5903.06 - 1472.32j, 250.91 - 3478.01j),
}
COLOURS = {'rain': (179, 255, 179), 'snow': (204, 178, 255), 'vis5': (255, 205, 129), 'vis1': (255, 153, 51), 'thunder': (255, 1, 1)}

# FBJP112-412: four maps, 2428 x 2048 px, one bit a pixel. The last one prints a cloud index on a grid.
ELEMENTS_SIZE, ELEMENTS_FRAME = (2428, 2048), (116, 85, 1246, 1041)
ELEMENTS = (4322.7 + 0j, 996 - 1649.9j)
ELEMENTS_MAPS = [(0, 0, 'ジェット軸・鉛直シアー・CBの可能域'), (1155, 0, '前線・700hPaの湿り'), (0, 982, '0℃線・着氷域'), (1155, 982, '雲量の指数')]
GRID, STEP, WINDOW, INK = (1306.5, 1182.5), (44.46, 46.18), (26, 34), 100
# The digits as they are printed, 34 rows of 26 bits.
GLYPHS = {
    1: 0x3e00000f800007e00003f80001fe00003f800007e000007800001e000007800001e000007800001e000007800001e000007800001e000007800001e000007800001e00003ff0000ffc0003ff0000ffc << 136,
    2: 0x1ff0000ffe0003ffc001fff800fc3f007e07c00f00f001803c00000f000003c00000f00000fc00007f00003f80003fc0001fe0000fe00007f00007f80003f80000fc00003e00000ffff003fffc00ffff003fffc << 108,
    3: 0x7fe0003ffc001fff800ffff007f0fc01f81f003c03c00601f00000fc001fff0007ff8001ffc0007ff800003f000007c00000f000003c00000f001803c00f00f007e07c00fc3f001fff8003ffc000ffe0001ff << 88,
    4: 0xe000007c00001f00000fc00003f00001fc0000ff00003fc0001ff00007fc0003ef0000fbc0007cf0003f3c000f8f0007fff801fffe003fff800fffe00003c00000f000003c00000f000003c00000f << 112,
    5: 0x1fffe007fff801fffe007fff801e000007800001e000007800001e000007ff8001fff0007ffe001fffc00001f800003e000007800001e000007800c01e007807803f03e007e1f800fffc001ffe0003ff0000ff8 << 84,
    6: 0xc000007800003f00001f80000fc00007e00003f00001f80000fc00007f00003ff0001ffe000fffc007fff801f87e007c0f801e01e007807801e01e007807801e01e007c0f801fffe003fff0007ff8000ffc << 136,
    7: 0x3fffe00ffff803fffe00ffff00000f800003e00001f000007c00003e00000f800007c00001f00000f800007e00001f00000f800003e00001f000007c00003e00000f800007c00003f00000f800003c000007 << 96,
    8: 0x7fe0003ffc001fff800ffff003f0fc00f81f803c03c00f01f003e0fc00ffff001fff8003ffc001fff800fc3f003e07c00f00f003c03c00f00f003c03c00f00f003e07c00fc3f001fff8007ffc000ffe0001ff << 88,
    9: 0x3ff0001ffe000fffc007fff801f87e007c0f801e01e007807801e01e007807801f03e007c0f801fffe003fff0007ff8000ffc0000fe00003f00001f80000fc00007e00003f00001f80000fc00001e000003 << 96,
}
ALL, MUCH, SOME, NONE = '全天', '多い', '散在', 'なし'
SKY = {  # the legend of FBJP412: (lower, middle, 400 hPa); an index stands for a range
    9: ((ALL, MUCH), (ALL, MUCH), (ALL, MUCH)), 8: ((ALL, MUCH), (ALL, MUCH), (MUCH, NONE)), 7: ((ALL, MUCH), (MUCH, NONE), (ALL, MUCH)),
    6: ((ALL, MUCH), (MUCH, NONE), (MUCH, NONE)), 5: ((MUCH, SOME), (ALL, MUCH), (ALL, MUCH)), 4: ((MUCH, NONE), (ALL, MUCH), (MUCH, NONE)),
    3: ((MUCH, SOME), (MUCH, SOME), (ALL, MUCH)), 2: ((MUCH, SOME), (MUCH, SOME), (MUCH, NONE)), 1: ((MUCH, NONE), (NONE,), (ALL, NONE)),
}

# FXFE502 and FXFE504, drawn 3600 px wide: the lower maps show pressure, precipitation and wind at the surface.
SURFACE_WIDTH, SURFACE_HEIGHTS = 3600, (2840, 2866)
SURFACE_FRAME, SURFACE_NEXT = (166, 1408, 1824, 2684), 1717
SURFACE = (2881.8 + 0j, 1291 + 610.7j)

RAIN = [((242, 242, 255), '1mm/h未満'), ((160, 210, 255), '1〜5mm/h'), ((33, 140, 255), '5〜10mm/h'), ((0, 65, 255), '10〜20mm/h'), ((250, 245, 0), '20〜30mm/h'),
        ((255, 153, 0), '30〜50mm/h'), ((255, 40, 0), '50〜80mm/h'), ((180, 0, 104), '80mm/h以上')]
WMO = {45: '霧', 48: '霧', 56: '着氷性の霧雨', 57: '着氷性の霧雨', 66: '着氷性の雨', 67: '着氷性の雨', 95: '雷雨', 96: 'ひょうを伴う雷雨', 99: 'ひょうを伴う雷雨',
       **dict.fromkeys((51, 53, 55), '霧雨'), **dict.fromkeys((61, 63, 65), '雨'), **dict.fromkeys((71, 73, 75, 77), '雪'), **dict.fromkeys((80, 81, 82), 'しゅう雨'), **dict.fromkeys((85, 86), 'しゅう雪')}
ITEMS = {'wind': '風向・風速', 'precipitation': '降水・現象', 'visibility': '視程', 'cloud_low': '下層の雲', 'cloud_mid': '中層の雲', 'cloud_high': '高層の雲'}
NAMES = {'low': '下層悪天予想図', 'elements': '国内悪天12時間予想図', 'surface': '地上の予想図', 'radar': '今のレーダー', 'satellite': '今の衛星画像'}
MODEL_LAYERS = {'cloud_low': ('low', '約10,000ftまで'), 'cloud_mid': ('mid', '約10,000〜26,000ft'), 'cloud_high': ('high', '約26,000ftより上')}


def alone(bundle):
    """[(role, place)] of the points where the flight stays with no forecast of an aerodrome nearby."""
    return [(r, a) for r, a in bundle['airports'].items() if a.get('kind') == 'point' and 'taf' not in (a.get('near') or {})]


# where things are on a chart

def plane(lat, lon):
    return cmath.rect(math.tan(math.pi / 4 - math.radians(lat) / 2), math.pi / 2 - math.radians(lon - 140))


def spot(fit, lat, lon):
    """The pixel of a position. In the picture y goes down, and south is down too."""
    p = fit[0] * plane(lat, lon) + fit[1]
    return p.real, p.imag


def position(fit, x, y):
    z = (complex(x, y) - fit[1]) / fit[0]
    return 90 - 2 * math.degrees(math.atan(abs(z))), 140 + 90 - math.degrees(cmath.phase(z))


def room(frame, x, y):
    """Pixels from the nearest edge of the map; negative outside it."""
    return min(x - frame[0], y - frame[1], frame[2] - x, frame[3] - y)


def shows(fit, frame, lat, lon):
    return room(frame, *spot(fit, lat, lon)) >= 0


def low_area(lat, lon):
    """The low-level chart that shows the most around this position, or None outside them all."""
    left = {area: room(LOW_FRAME, *spot(fit, lat, lon)) for area, (_, *fit) in LOW.items()}
    best = max(left, key=left.get)
    return best if left[best] >= 0 else None


# pictures

def size_of(path):
    with open(path, 'rb') as f:
        head = f.read(24)
    return struct.unpack('>II', head[16:24])


def cropped(source, box, codec, pixels):
    x, y, w, h = box
    done = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-i', str(source), '-vf', f'crop={w}:{h}:{x}:{y}:exact=1', '-frames:v', '1', '-f', *codec, '-pix_fmt', pixels, '-'], capture_output=True, timeout=60)
    if done.returncode or not done.stdout:
        raise ValueError('図を切り出せません')
    return done.stdout


class Pixels:
    """The colours of a part of a picture, asked for by the coordinates of the whole."""

    def __init__(self, source, box):
        self.x, self.y, self.w, self.h = box
        self.raw = cropped(source, box, ['rawvideo'], 'rgb24')

    def at(self, x, y):
        i = ((y - self.y) * self.w + x - self.x) * 3
        return tuple(self.raw[i:i + 3])


def near(a, b, tolerance=26):
    return all(abs(p - q) <= tolerance for p, q in zip(a, b))


def around(frame, x, y, reach):
    """A square box (x, y, width, height) around a point, moved so that it stays in the frame."""
    side = min(2 * reach, frame[2] - frame[0], frame[3] - frame[1])
    left = min(max(frame[0], round(x) - side // 2), frame[2] - side)
    top = min(max(frame[1], round(y) - side // 2), frame[3] - side)
    return left, top, side, side


def marked(source, parts, name, path, side, columns):
    """Cut-outs side by side, each with its caption and a mark at the point. parts: [(caption, box, x, y)]"""
    out, bar, gap = [], 34, 12
    rows = -(-len(parts) // columns)
    width, height = columns * (side + gap) - gap, rows * (side + bar + gap) - gap
    for i, (caption, box, x, y) in enumerate(parts):
        left, top, scale = i % columns * (side + gap), i // columns * (side + bar + gap) + bar, side / box[2]
        picture = base64.b64encode(cropped(source, box, ['image2pipe', '-c:v', 'png'], 'rgb24')).decode()
        px, py = left + (x + .5 - box[0]) * scale, top + (y + .5 - box[1]) * scale
        arms = ''.join(f'M{px + dx * 30:.1f},{py + dy * 30:.1f}l{dx * 22},{dy * 22}' for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
        tag_y = py - 60 if py - top > 90 else py + 78
        out.append(f'<text x="{left + 4}" y="{top - 10}" font-size="19" font-weight="bold" fill="#12262f">{escape(caption)}</text>'
                   f'<image x="{left}" y="{top}" width="{side}" height="{side}" href="data:image/png;base64,{picture}"/>'
                   f'<rect x="{left}" y="{top}" width="{side}" height="{side}" fill="none" stroke="#12262f"/>'
                   f'<circle cx="{px:.1f}" cy="{py:.1f}" r="30" fill="none" stroke="#fff" stroke-width="6"/><circle cx="{px:.1f}" cy="{py:.1f}" r="30" fill="none" stroke="{MARK}" stroke-width="3.5"/>'
                   f'<path d="{arms}" stroke="{MARK}" stroke-width="3.5"/>' + mapsvg.tag(max(left + 60, min(left + side - 60, px)), tag_y, name, 17))
    mapsvg.to_png(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="{mapsvg.FONT}" xml:lang="ja">'
                  f'<rect width="{width}" height="{height}" fill="#fff"/>' + ''.join(out) + '</svg>', path)


def expect(source, sizes):
    if size_of(source) not in sizes:
        raise ValueError('図の大きさが変わりました')


# one reader for each kind of chart: it writes the marked cut-out and returns what the code itself can read

def cut_low(source, place, path, area, ahead):
    expect(source, {LOW_SIZE})
    fit = LOW[area][1:]
    x, y = spot(fit, place['lat'], place['lon'])
    if room(LOW_FRAME, x, y) < 0:
        raise ValueError('地点が図の外です')
    box = around(LOW_FRAME, x, y, 110)
    marked(source, [('降水・雷・乱気流', box, x, y), ('視程・雲の範囲と雲頂／雲底・0℃線', (box[0] + LOW_RIGHT, *box[1:]), x + LOW_RIGHT, y)], place['name'], path, 660, 2)
    left, right = Pixels(source, (0, 0, 500, 500)), Pixels(source, (LOW_RIGHT, 0, 500, 500))
    close, wide = {k: 0 for k in COLOURS}, {k: [] for k in COLOURS}
    blank = seen = 0
    for py in range(LOW_FRAME[1], LOW_FRAME[3]):
        for px in range(LOW_FRAME[0], LOW_FRAME[2]):
            if abs(px - x) > 80 or abs(py - y) > 80:
                continue
            away = geo.distance_km((place['lat'], place['lon']), position(fit, px, py))
            if away > THUNDER_KM:
                continue
            for picture, shift, kinds in ((left, 0, ('rain', 'snow', 'thunder')), (right, LOW_RIGHT, ('vis5', 'vis1'))):
                colour = picture.at(px + shift, py)
                kind = next((k for k in kinds if near(colour, COLOURS[k])), None)
                if away <= CLOSE_KM:
                    seen += 1
                    blank += kind is None and max(colour) < 200  # under a printed line or number
                if kind and (away <= AROUND_KM or kind == 'thunder'):
                    close[kind] += away <= CLOSE_KM
                    wide[kind].append((px, py))

    def found(kind, least=12):
        if close[kind] * 2 >= max(1, seen) * .2:
            return {'at': True}
        if len(wide[kind]) < least:
            return {'at': False}
        cx, cy = (sum(p[i] for p in wide[kind]) / len(wide[kind]) for i in (0, 1))
        return {'at': False, 'side': side_of(place, position(fit, cx, cy))}
    return {'covered': blank > seen * .6, **{k: found(k) for k in COLOURS}}


def side_of(place, other):
    """The direction of another position, in one of eight words."""
    north, east = other[0] - place['lat'], (other[1] - place['lon']) * math.cos(math.radians(place['lat']))
    return '北 北東 東 南東 南 南西 西 北西'.split()[round(math.degrees(math.atan2(east, north)) / 45) % 8] + '側'


def digit(cell):
    """The digit whose print fits these bits best, None for an empty cell, or 0 when nothing fits."""
    ink = cell.bit_count()
    if ink < INK:
        return None
    w, full = WINDOW[0], (1 << WINDOW[0] * WINDOW[1]) - 1

    def fit(glyph):
        moved = ((glyph << n if n >= 0 else glyph >> -n) & full for i in range(-3, 4) for n in range(i * w - 3, i * w + 4))
        return max(2 * (m & cell).bit_count() / (m.bit_count() + ink) for m in moved)
    best, which = max((fit(g), d) for d, g in GLYPHS.items())
    return which if best >= .8 else 0


def cut_elements(source, place, path, area, ahead):
    expect(source, {ELEMENTS_SIZE})
    x, y = spot(ELEMENTS, place['lat'], place['lon'])
    if room(ELEMENTS_FRAME, x, y) < 0:
        raise ValueError('地点が図の外です')
    box = around(ELEMENTS_FRAME, x, y, 200)
    marked(source, [(caption, (box[0] + dx, box[1] + dy, *box[2:]), x + dx, y + dy) for dx, dy, caption in ELEMENTS_MAPS], place['name'], path, 620, 2)
    px, py = x + ELEMENTS_MAPS[3][0], y + ELEMENTS_MAPS[3][1]
    column, row = (round((p - start) / step) for p, start, step in zip((px, py), GRID, STEP))
    if not (0 <= column <= 24 and -2 <= row <= 18) or row < 0 and column < 16 or row > 14 and column > 16:
        return {'index': 0}  # under the legend or the title, or outside the grid
    corner = [round(start + n * step) - size // 2 for start, n, step, size in zip(GRID, (column, row), STEP, WINDOW)]
    raw = cropped(source, (*corner, *WINDOW), ['rawvideo'], 'gray')
    return {'index': digit(int(''.join('1' if v < 128 else '0' for v in raw), 2))}


def cut_surface(source, place, path, area, ahead):
    width, height = size_of(source)
    if width != SURFACE_WIDTH or not SURFACE_HEIGHTS[0] <= height <= SURFACE_HEIGHTS[1]:
        raise ValueError('図の大きさが変わりました')
    x, y = spot(SURFACE, place['lat'], place['lon'])
    if room(SURFACE_FRAME, x, y) < 0:
        raise ValueError('地点が図の外です')
    box, shift = around(SURFACE_FRAME, x, y, 230), SURFACE_NEXT if ahead // H % 24 == 0 else 0
    marked(source, [('地上の気圧・前12時間の降水量・風', (box[0] + shift, *box[1:]), x + shift, y)], place['name'], path, 1000, 1)
    return {}


CUT = {'low': cut_low, 'elements': cut_elements, 'surface': cut_surface}


def read_radar(place, template, get, zoom=8):
    """The strongest rain at the point and around it, from the colours of the radar tiles."""
    cx, cy = mapsvg.x_of(place['lon'], zoom), mapsvg.y_of(place['lat'], zoom)
    scale = 156.543 * math.cos(math.radians(place['lat'])) / 2 ** zoom  # km a pixel
    reach, best = int(AROUND_KM / scale), {'close': -1, 'around': -1}
    for ty in range(int(cy - reach) // 256, int(cy + reach) // 256 + 1):
        for tx in range(int(cx - reach) // 256, int(cx + reach) // 256 + 1):
            done = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-i', '-', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'], input=get(template.format(z=zoom, x=tx, y=ty)), capture_output=True, timeout=60)
            if len(done.stdout) != 256 * 256 * 4:
                raise ValueError('レーダーのタイルを読めません')
            for i in range(0, len(done.stdout), 4):
                if done.stdout[i + 3] < 128:
                    continue
                away = math.hypot(tx * 256 + i // 4 % 256 - cx, ty * 256 + i // 1024 - cy) * scale
                if away > AROUND_KM:
                    continue
                strength = next((n for n, (colour, _) in enumerate(RAIN) if near(done.stdout[i:i + 3], colour, 12)), -1)
                best['around'] = max(best['around'], strength)
                if away <= CLOSE_KM:
                    best['close'] = max(best['close'], strength)
    return {k: RAIN[v][1] if v >= 0 else None for k, v in best.items()}


# from the readings to the words

def spread(values, unit='', digits=0):
    low, high = min(values), max(values)
    show = lambda v: f'{v:,.{digits}f}'
    return f'{show(low)}{unit}' if show(low) == show(high) else f'{show(low)}〜{show(high)}{unit}'


def model_lines(hours):
    """{item: words} from the hourly model values of the stay; an hour or a kind without a value is left out."""
    have = lambda key: [h[key] for h in hours if h.get(key) is not None]
    out, known = {}, [h for h in hours if h.get('wind_kt') is not None and h.get('wind_dir') is not None]
    if known:
        wind = lambda h: f"{units.bearing(round(h['wind_dir'] / 10) * 10)}から{round(h['wind_kt'])}kt"
        words = list(dict.fromkeys(wind(h) for h in (known[0], known[-1])))
        out['wind'] = '海面・地面から10mの風は' + '、のち'.join(words) + (f"、最大瞬間は{round(max(have('gust_kt')))}kt" if have('gust_kt') else '')
    rain, codes = have('rain_mm'), list(dict.fromkeys(WMO[c] for c in have('code') if c in WMO))
    if rain or codes:
        out['precipitation'] = '・'.join(filter(None, [f"1時間の降水量は{spread(rain, 'mm', 1)}" if rain else '', '、'.join(codes)]))
    if have('visibility_m'):
        worst = min(have('visibility_m'))
        out['visibility'] = '最も低い視程は' + ('10km以上' if worst >= 9999 else f'約{worst / 1000:.1f}km')
    for item, (key, height) in MODEL_LAYERS.items():
        if have(key):
            out[item] = f"雲量は{spread(have(key), '%')}（{height}）"
    return out


def low_words(reading, kinds, outside):
    """The words for areas of the low-level chart. kinds: [(key, words)], the worst first; outside: the words for them all."""
    if reading['covered']:
        return '地点に線か文字が重なり、範囲の内外を読み取れません'
    hit = next((words for key, words in kinds if reading[key]['at']), None)
    beside = [f"{reading[key]['side']}に{words}" for key, words in kinds if reading[key].get('side')]
    more = f"。約{AROUND_KM}km以内の{'、'.join(beside)}があります" if beside else ''
    return (f'地点は{hit}の中です' if hit else f'地点は{outside}の外です') + more


def facts(bundle, charts):
    """One fact for each point without an aerodrome nearby: what the charts and the model say of each item, and where it was read."""
    out, models = [], {f['role']: f for f in bundle['facts'] if f['type'] == '地点の数値予報'}
    for role, place in alone(bundle):
        start, end = epoch(place['at']), epoch(place['until'])
        lines, shown = {k: [] for k in ITEMS}, [c for c in charts if role in (c.get('spot') or {}).get('roles', ())]
        tell = lambda item, source, text, chart=None, gap=0: lines[item].append({'source': source, 'text': text, **({'chart': chart} if chart else {}), **({'gap_hours': gap} if gap else {})})
        for c in sorted((c for c in shown if c['available']), key=lambda c: list(NAMES).index(c['spot']['kind'])):  # forecasts first, then what is there now
            read, kind = c.get('reading') or {}, c['spot']['kind']
            gap = away_hours(c['valid'], start, end)
            label = NAMES[kind] + f"（{c['valid_jst']}）"
            if kind == 'low':
                tell('precipitation', label, low_words(read, [('snow', '雪の予想域'), ('rain', '雨の予想域')], '雨と雪の予想域'), c['id'], gap)
                if read['thunder']['at'] or read['thunder'].get('side'):
                    tell('precipitation', label, f'約{THUNDER_KM}km以内に発雷の予想の記号があります', c['id'], gap)
                tell('visibility', label, low_words(read, [('vis1', '視程1km未満の予想域'), ('vis5', '視程5km未満の予想域')], '視程5km未満の予想域'), c['id'], gap)
                tell('cloud_low', label, '雲の範囲と雲頂・雲底は、印の周りの線と数字で確かめてください', c['id'], gap)
            elif kind == 'elements':
                for n, item in enumerate(('cloud_low', 'cloud_mid', 'cloud_high')):
                    index = read['index']
                    tell(item, label, '数字の記載がなく、凡例の雲の組み合わせに当たりません' if index is None else '雲量の指数を読み取れません' if not index
                         else f"雲は「{'」〜「'.join(SKY[index][n])}」（指数{index}）", c['id'], gap)
            elif kind == 'surface':
                tell('wind', label, '印に近い矢羽が、地上（海上）の予想の風です', c['id'], gap)
            elif kind == 'radar' and read:
                now = f"地点の降水は{read['close']}" if read['close'] else '地点に降水は描かれていません（遠い海上の弱い雨は写らないことがあります）'
                tell('precipitation', label, now + (f"。約{AROUND_KM}km以内の最大は{read['around']}" if read['around'] and read['around'] != read['close'] else ''), c['id'])
            elif kind == 'satellite':
                tell('cloud_high', label, '印の濃淡で雲の層を見ます。最も明るければ高層の雲か厚い雲、中くらいなら中層の雲、海面や地面に近い暗さなら低層の雲か雲のない所です', c['id'])
        model = models.get(role)
        for item, text in (model_lines(model['hours']) if model and model['available'] else {}).items():
            tell(item, '数値予報（Open-Meteo）', text)
        lost = [c['name'] for c in shown if not c['available']]
        items = [{'item': k, 'title': title, 'lines': lines[k]} for k, title in ITEMS.items()]
        out.append({'id': 'point:' + role.replace('_', '-'), 'type': '滞空地点の解析', 'role': role, 'available': any(lines.values()), 'raw': None, 'items': items,
                    'note': '100km以内に予報のある空港がないため、気象図の地点の位置を計算して読み取りました。観測や、この地点あての予報ではありません。'
                            + (f"取得できなかった図: {'、'.join(lost)}。" if lost else '')})
    return out


def away_hours(when, start, end):
    """How many hours a chart's time is before (negative) or after the stay; 0 when it falls in it."""
    return round((min(when - start, 0) or max(when - end, 0)) / H, 1)


def points(bundle, found, charts):
    """Attention points of these places, in place of 'no forecast'. Only from charts and hours close to the stay."""
    out, read = [], {f['role']: f for f in found if f['available']}
    names = {f'滞空する{bundle["airports"][r]["name"]}の近くに予報のある空港がありません' for r in read}
    kept = [p for p in bundle['attention'] if p['title'] not in names]
    models = {f['role']: f for f in bundle['facts'] if f['type'] == '地点の数値予報' and f['available']}
    for role, fact in read.items():
        place, name = ROLES[role], ('復路で' if role.startswith(BACK) else '') + '滞空する' + bundle['airports'][role]['name']
        start, end = (epoch(bundle['airports'][role][k]) for k in ('at', 'until'))
        for c in charts:
            if not (c['available'] and c.get('spot') and role in c['spot']['roles'] and c['spot']['kind'] == 'low') or abs(away_hours(c['valid'], start, end)) > FAR_HOURS:
                continue
            r, tell = c['reading'], lambda level, title, detail: add(out, level, place, title, detail, [fact['id']], '下層悪天予想図の色と記号を、地点の位置で読み取り')
            when = f"{c['name']}、{c['valid_jst']}の予想。"
            if r['vis1']['at']:
                tell('warning', f'{name}は視程1km未満の予想域の中', when)
            elif r['vis5']['at']:
                tell('caution', f'{name}は視程5km未満の予想域の中', when)
            if r['snow']['at']:
                tell('caution', f'{name}は雪の予想域の中', when)
            if r['thunder']['at'] or r['thunder'].get('side'):
                tell('caution', f'{name}の約{THUNDER_KM}km以内に発雷の予想', when)
        hours = models[role]['hours'] if role in models else []
        storm = [h['time_jst'] for h in hours if (h.get('code') or 0) >= 95]
        dim = [h['visibility_m'] for h in hours if h.get('visibility_m') is not None and h['visibility_m'] < 5000]
        if storm:
            add(out, 'caution', place, f'{name}に雷雨の数値予報', f'{storm[0]}ごろ。Open-Meteoの値です。', [fact['id'], models[role]['id']], '数値予報の天気コード95以上')
        if dim:
            add(out, 'caution', place, f'{name}の視程が5km未満の数値予報', f'最も低い値は約{min(dim) / 1000:.1f}km。Open-Meteoの値です。', [fact['id'], models[role]['id']], '数値予報の視程')
    return sorted([*out, *kept], key=lambda p: ORDER[p['level']])


def told(line):
    """Whether a line says something of the weather, and not only how to read the chart."""
    return not line['text'].endswith(('ください', 'の風です', '雲です'))


def sentences(fact):
    """The same facts as short sentences for the video: one for each item, without the hints for reading a chart."""
    out = []
    for item in fact['items']:
        useful = [l for l in item['lines'] if told(l) and abs(l.get('gap_hours', 0)) <= FAR_HOURS][:1]
        out += [f"{item['title']}は、{l['source'].split('（')[0]}では、{l['text'].rstrip('。')}。" for l in useful]
    return out
