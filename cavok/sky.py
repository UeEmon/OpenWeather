"""What the satellite and the radar pictures show along the route, read from the colours of JMA's tiles.

Rain is read three times: an hour ago, now, and in an hour as JMA's nowcast expects it. The infrared picture is read now and an hour ago; its
brightness follows the temperature of the cloud top, but JMA gives no scale for these pictures, so the values only compare places and times.
"""
import datetime as dt
import json
import math
import subprocess

from . import geo, mapsvg, surface, taf
from .point import RAIN, near

ZOOM = {'radar': 6, 'satellite': 5}
HOUR = 3600
CLOSE_NM, AROUND_NM = 5, 30  # rain this near is on the route, and beside it
CLOSE_KM, AROUND_KM = CLOSE_NM * geo.KM_PER_NM, AROUND_NM * geo.KM_PER_NM
GAP_KM = 60  # rain farther apart than this along the route is told as two stretches
SPOTS = 12  # places along the route where the brightness is told
SCALE = 156.543  # km a pixel at the equator, at zoom 0


def utc(stamp):
    return dt.datetime.strptime(stamp, '%Y%m%d%H%M%S').replace(tzinfo=dt.timezone.utc).timestamp()


def at_time(times, target, slack):
    """The entry of a list of times nearest to the target, or None when none is near enough."""
    best = min(times, key=lambda t: abs(utc(t['validtime']) - target), default=None)
    return best if best and abs(utc(best['validtime']) - target) <= slack else None


class Tiles:
    """The pixels of a tiled map, each tile fetched and opened once."""

    def __init__(self, template, zoom, get, pixels):
        self.template, self.zoom, self.get, self.pixels, self.size, self.held = template, zoom, get, pixels, {'rgba': 4, 'gray': 1}[pixels], {}

    def around(self, lat, lon, km):
        """(distance in km, the bytes of the pixel) of every pixel within some km."""
        cx, cy = mapsvg.x_of(lon, self.zoom), mapsvg.y_of(lat, self.zoom)
        scale = SCALE * math.cos(math.radians(lat)) / 2 ** self.zoom
        reach = int(km / scale) + 1
        for y in range(int(cy) - reach, int(cy) + reach + 1):
            for x in range(int(cx) - reach, int(cx) + reach + 1):
                away = math.hypot(x + .5 - cx, y + .5 - cy) * scale
                if away <= km:
                    raw, i = self.tile(x // 256, y // 256), (y % 256 * 256 + x % 256) * self.size
                    yield away, raw[i:i + self.size]

    def tile(self, x, y):
        if (x, y) not in self.held:
            done = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-i', '-', '-f', 'rawvideo', '-pix_fmt', self.pixels, '-'], input=self.get(self.template.format(z=self.zoom, x=x, y=y)), capture_output=True, timeout=60)
            if len(done.stdout) != 256 * 256 * self.size:
                raise ValueError('タイルを読めません')
            self.held[x, y] = done.stdout
        return self.held[x, y]


def distances(route):
    out = [0]
    for a, b in zip(route, route[1:]):
        out.append(out[-1] + geo.distance_km(a, b))
    return out


def rain(tiles, point):
    """(the strongest rain on the route here, and within 30 NM), as numbers of RAIN, -1 for none."""
    on = around = -1
    for away, rgba in tiles.around(*point, AROUND_KM):
        if rgba[3] >= 128:
            strength = next((n for n, (colour, _) in enumerate(RAIN) if near(rgba, colour, 12)), -1)
            around = max(around, strength)
            if away <= CLOSE_KM:
                on = max(on, strength)
    return on, around


def runs(flags, gone):
    """[(first, last)] of the points that are set, taken as one stretch where only a short gap lies between."""
    out = []
    for i, held in enumerate(flags):
        if held and out and gone[i] - gone[out[-1][1]] <= GAP_KM:
            out[-1][1] = i
        elif held:
            out.append([i, i])
    return out


def sections(route, values, seen='を観測しました'):
    """The parts of the route with rain on it, and those with rain beside it only: [{'from_nm', 'to_nm', 'on_route', 'strongest', 'text'}]. values: rain() of each point. seen: how the rain is told, observed or expected."""
    gone, out = distances(route), []
    on = runs([v[0] >= 0 for v in values], gone)
    beside = runs([v[1] >= 0 and not any(first <= i <= last for first, last in on) for i, v in enumerate(values)], gone)
    for what, found in ((0, on), (1, beside)):
        for first, last in found:
            strongest = RAIN[max(v[what] for v in values[first:last + 1])][1]
            start, end = (5 * round(gone[i] / geo.KM_PER_NM / 5) for i in (first, last))
            stretch = '出発地の近く' if end < 10 else f'出発地から約{end:,}NMまで' if start < 10 else f'出発地から約{start:,}NMの所' if end - start < 10 else f'出発地から約{start:,}〜{end:,}NMの区間'
            limit = '' if strongest.endswith(('未満', '以上')) else '最大'
            out.append({'from_nm': start, 'to_nm': end, 'on_route': not what, 'strongest': strongest, 'text': f"{stretch}は、{f'経路の{AROUND_NM}NM以内' if what else '経路'}に{limit}{strongest}の降水{seen}。"})
    return sorted(out, key=lambda s: (s.get('from_nm', s.get('from_km')), not s['on_route']))


SEEN = {'1時間前の実況': 'を観測しました', '実況': 'を観測しました', '1時間後の予想': 'がある見込みです'}


def read_radar(ways, listing, root, get, now):
    """[{'when', 'time_jst', 'ways'}] of the rain along each way: an hour ago, now, and JMA's nowcast for an hour later. listing(name): a list of times; now: the entry shown in the picture."""
    out, base = [], utc(now['validtime'])
    wanted = [('1時間前の実況', lambda: at_time(listing('N1'), base - HOUR, 600)), ('実況', lambda: now), ('1時間後の予想', lambda: at_time(listing('N2'), base + HOUR, 600))]
    for name, choose in wanted:
        try:
            if not (t := choose()):
                continue
            tiles = Tiles(f"{root}{t['basetime']}/none/{t['validtime']}/surf/hrpns/{{z}}/{{x}}/{{y}}.png", ZOOM['radar'], get, 'rgba')
            read = []
            for route in ways:
                values = [rain(tiles, p) for p in route]
                read.append({'share_percent': round(100 * sum(v[0] >= 0 for v in values) / len(values)), 'sections': sections(route, values, SEEN[name])})
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            if name == '実況':
                raise
            continue
        out.append({'when': name, 'time_jst': taf.label(utc(t['validtime'])), 'ways': read})
    return out


def read_satellite(ways, listing, root, get, now):
    """[{'when', 'time_jst', 'ways'}]: how bright the infrared picture is along each way, 0 to 100, now and an hour ago."""
    out = []
    for name, t in (('1時間前の実況', at_time(listing('jp'), utc(now['validtime']) - HOUR, 900)), ('実況', now)):
        if not t:
            continue
        try:
            tiles, read = Tiles(f"{root}{t['basetime']}/jp/{t['validtime']}/B13/TBB/{{z}}/{{x}}/{{y}}.jpg", ZOOM['satellite'], get, 'gray'), []
            for route in ways:
                total, spots = distances(route)[-1], []
                for n in range(SPOTS):
                    p = geo.along(route, n / (SPOTS - 1))
                    values = [(away, raw[0]) for away, raw in tiles.around(*p, AROUND_KM)]
                    here = [v for away, v in values if away <= 2 * CLOSE_KM]
                    spots.append({'from_departure_nm': round(total * n / (SPOTS - 1) / geo.KM_PER_NM), 'area': surface.place(*p), 'brightness': round(sum(here) / len(here) / 2.55), 'brightest_within_30nm': round(max(v for _, v in values) / 2.55)})
                read.append(spots)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            if name == '実況':
                raise
            continue
        out.append({'when': name, 'time_jst': taf.label(utc(t['validtime'])), 'ways': read})
    return out


def read(kind, bundle, now, get, base):
    """What a picture of the whole route shows along it. now: the entry of the list of times it was made from; base: the address of JMA's data."""
    ways = [w['route'] for w in (bundle, bundle.get('back')) if w]
    if kind == 'radar':
        root = base + 'jmatile/data/nowc/'
        return read_radar(ways, lambda n: json.loads(get(f'{root}targetTimes_{n}.json')), root, get, now)
    root = base + 'himawari/data/satimg/'
    return read_satellite(ways, lambda n: json.loads(get(f'{root}targetTimes_{n}.json')), root, get, now)


def fact(bundle, charts):
    """What both pictures show along the route, as a fact, or None when neither could be read."""
    held = {c['id']: c.get('reading') for c in charts if c['available']}
    radar, satellite = held.get('chart:radar'), held.get('chart:satellite')
    if not radar and not satellite:
        return None
    names = ['往路', '復路'] if bundle.get('back') else ['']
    named = lambda read, key: [{**r, 'ways': [{'way': n, **(w if key is None else {key: w})} for n, w in zip(names, r['ways'])]} for r in read or []]
    return {'id': 'sky', 'type': '衛星・レーダーと経路', 'available': True, 'raw': None, 'radar': named(radar, None), 'satellite': named(satellite, 'along'),
            'note': f'気象庁のレーダーと赤外画像の色を、経路に沿ってコードが読み取った値です。距離は出発地から（復路は復路の出発地から）、降水は経路の{CLOSE_NM}NM以内を「経路にかかる」、{AROUND_NM}NM以内を「近く」としています。'
                    '1時間後は気象庁の降水ナウキャストの予想です。遠い海上や山の陰の弱い降水は、レーダーに写らないことがあります。'}


def told(document, most=2):
    """Sentences for the video: the rain on the route now, and in an hour."""
    held = next((f for f in document['facts'] if f['id'] == 'sky' and f['available']), None)
    out = []
    for r in (held or {'radar': []})['radar']:
        if r['when'] == '1時間前の実況':
            continue
        start = f"{r['time_jst']}の{'レーダー' if r['when'] == '実況' else '1時間後の予想'}では、"
        for w in r['ways']:
            way = w['way'] and w['way'] + 'の'
            found = [s for s in w['sections'] if s['on_route']] or w['sections']
            found = sorted(sorted(found, key=lambda s: -[n for _, n in RAIN].index(s['strongest']))[:most], key=lambda s: s.get('from_nm', s.get('from_km')))
            texts = [s['text'] for s in found] or [f'経路の{AROUND_NM}NM以内に、' + ('降水は写っていません。' if r['when'] == '実況' else '降水はない見込みです。')]
            out += [start + way + texts[0], *texts[1:]]
            start = ''
    return out
