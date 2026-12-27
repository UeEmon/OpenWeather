"""What the lines of the surface chart say about a route: fronts, the spacing of the isobars, and what changes until the forecast chart.

The lines come from the message JMA draws its chart from. The figures are CAVOK's own estimates from them, and so is which centre or front of
the analysis is the same one in the forecast chart: JMA gives the positions for each time, not what became of each one.

The spacing is a plane fitted to the isobars around a point. Closely spaced isobars mean strong wind (FAA-H-8083-28B, chapter 10). The
geostrophic wind is what that gradient gives without friction, so it holds above the lowest few thousand feet, not at the surface.
"""
import math

from . import geo, units, waters

COMPASS = '北 北北東 北東 東北東 東 東南東 南東 南南東 南 南南西 南西 西南西 西 西北西 北西 北北西'.split()
NEAR_KM = 150  # nearer than this a direction from the route says little
FRONT_KM = 500  # a front this near to the route is told
ATTACHED_KM, JOINED_KM = 150, 60  # how near a front has to end to a centre to belong to it, and to another front to go on from it
FIT_KM, WIDTH_KM = 500, 200  # the isobars used for the spacing at a point, and how fast their weight falls with the distance
STEP_HPA = 4  # between two isobars of JMA's chart
AIR = 1.25  # kg/m3
PACE_KT, FARTHEST_KM = 35, 800  # a centre is not taken for one farther from where it was expected than this
SAME = {'台風': '低気圧', '熱帯低気圧': '低気圧'}


def compass(degrees, points=16):
    return COMPASS[round(degrees / (360 / points)) % points * (16 // points)]


def bearing(a, b):
    la1, la2, d = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    return math.degrees(math.atan2(math.sin(d) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(d))) % 360


def tens(km):
    """About how far along the route or from it: 600 km -> 約320NM."""
    return '約' + units.miles(km, 10)


def around(km):
    return f'約{round(km, -1 if km < 100 else -2):,.0f}km'


def place(lat, lon):
    return waters.name(lat, lon) or f"{'北緯' if lat >= 0 else '南緯'}{abs(round(lat))}°・{'東経' if lon >= 0 else '西経'}{abs(round(lon))}°付近"


def nearest(point, points):
    """(km, index) of the nearest of the points."""
    return min((geo.distance_km(point, q), i) for i, q in enumerate(points))


# Fronts

def owners(fronts, centres):
    """For every front the index of the centre it extends from, or None. A warm and a cold front go on from the end of an occluded one."""
    found = []
    for front in fronts:
        km, i = min(((min(geo.distance_km(c, front[0]), geo.distance_km(c, front[-1])), i) for i, c in enumerate(centres)), default=(math.inf, None))
        found.append(i if km <= ATTACHED_KM else None)
    for _ in fronts:
        for i, front in enumerate(fronts):
            if found[i] is None:
                found[i] = next((found[j] for j, other in enumerate(fronts) if found[j] is not None and min(geo.distance_km(a, b) for a in (front[0], front[-1]) for b in (other[0], other[-1])) <= JOINED_KM), None)
    return found


def crossing(route, front):
    """How far along the route, in km, the front crosses it first, or None."""
    gone = 0
    for a, b in zip(route, route[1:]):
        for c, d in zip(front, front[1:]):
            if abs(c[1] - d[1]) > 180:
                continue
            side = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
            if side(a, b, c) * side(a, b, d) <= 0 and side(c, d, a) * side(c, d, b) <= 0 and side(a, b, c) != side(a, b, d):
                return gone + geo.distance_km(a, b) * abs(side(c, d, a)) / ((abs(side(c, d, a)) + abs(side(c, d, b))) or 1)
        gone += geo.distance_km(a, b)
    return None


def spot(way, km, names):
    """A place on one way, in words. names: what each way is called, empty when there is only one."""
    return f"{names[way]}出発地から{tens(km)}の所" if km >= 50 else f'{names[way]}出発地の近く'


def lies(front, ways, names):
    """{'km', 'distance_nm', 'where', 'area'}: how a front lies to the route."""
    for i, (route, _) in enumerate(ways):
        if (at := crossing(route, front)) is not None:
            total = sum(geo.distance_km(a, b) for a, b in zip(route, route[1:]))
            p = geo.along(route, at / total if total else 0)
            return {'km': 0, 'distance_nm': 0, 'where': f'経路を横切る（{spot(i, at, names)}）', 'area': place(*p)}
    km, p, q = min((geo.distance_km(p, q), p, q) for route, _ in ways for p in route for q in front)
    return {'km': round(km), 'distance_nm': round(km / geo.KM_PER_NM), 'where': '経路の近く' if km < NEAR_KM else f'経路の{compass(bearing(p, q), 8)}{tens(km)}', 'area': place(*q)}


# The spacing of the isobars

def spacing(point, isobars):
    """The pressure and its gradient at a point, or None where fewer than two isobars are near. isobars: [(hPa, points)]."""
    lat, lon = point
    east = 111.2 * math.cos(math.radians(lat))
    rows = []
    for hpa, points in isobars:
        for a, b in points:
            x, y = ((b - lon + 180) % 360 - 180) * east, (a - lat) * 111.2
            if (km := math.hypot(x, y)) <= FIT_KM:
                rows.append((math.exp(-(km / WIDTH_KM) ** 2), x, y, hpa))
    if len({r[3] for r in rows}) < 2:
        return None
    total = sum(r[0] for r in rows)
    mx, my, mp = (sum(r[0] * r[k] for r in rows) / total for k in (1, 2, 3))
    xx, yy, xy, xp, yp = (sum(r[0] * f(r[1] - mx, r[2] - my, r[3] - mp) for r in rows) / total
                          for f in (lambda x, y, p: x * x, lambda x, y, p: y * y, lambda x, y, p: x * y, lambda x, y, p: x * p, lambda x, y, p: y * p))
    det = xx * yy - xy * xy
    if det < 1e-6 * (xx + yy) ** 2:  # all of them on one straight line
        return None
    gx, gy = (xp * yy - yp * xy) / det, (yp * xx - xp * xy) / det  # hPa for each km
    slope = math.hypot(gx, gy)
    out = {'pressure_hpa': round(mp - gx * mx - gy * my), 'hpa_per_100km': round(slope * 100, 1), 'interval_km': None, 'lower': None, 'wind_from': None, 'geostrophic_kt': None}
    if slope * 100 >= 0.2:  # below this the pressure is even, and the direction means nothing
        low = math.degrees(math.atan2(-gx, -gy)) % 360
        out.update(interval_km=round(STEP_HPA / slope, -1), lower=compass(low, 8))
        if lat >= 20:  # the balance with the turning of the earth does not hold near the equator
            out.update(wind_from=compass(low - 90, 8), geostrophic_kt=5 * round(slope * 0.1 / (AIR * 2 * 7.292e-5 * math.sin(math.radians(lat))) * 1.944 / 5))
    if out['interval_km']:
        out['interval_km'] = int(out['interval_km'])
    return out


def gradients(ways, names):
    """The places on the route where the spacing is looked at: [(name, point)]. The way back adds only what lies elsewhere."""
    out = []
    for i, (route, _) in enumerate(ways):
        for name, fraction in (('出発地', 0), ('経路の中ほど', 0.5), ('到着地', 1)):
            p = geo.along(route, fraction)
            if all(geo.distance_km(p, q) > 50 for _, q in out):
                out.append((names[i] + name, p))
    return out


def narrowest(ways, isobars, names):
    """The place on the route with the steepest gradient, or None."""
    found = []
    for i, (route, _) in enumerate(ways):
        total = sum(geo.distance_km(a, b) for a, b in zip(route, route[1:]))
        for n in range(11):
            if s := spacing(geo.along(route, n / 10), isobars):
                found.append((s['hpa_per_100km'], -i, -n, {'at': spot(i, total * n / 10, names), **s}))
    return max(found, key=lambda f: f[:3])[3] if found else None


# From the analysis to the forecast chart

def pairs(costs):
    """The cheapest pairs of {(a, b): cost}, every a and every b once."""
    out = {}
    for a, b in sorted(costs, key=costs.get):
        if a not in out and b not in out.values():
            out[a] = b
    return out


def same_centres(now, ahead, hours, carried):
    """{index now: index ahead} of the centres taken for the same one: of one kind, and near where its movement leads."""
    group, limit = lambda s: SAME.get(s['kind'], s['kind']), min(FARTHEST_KM, PACE_KT * geo.KM_PER_NM * hours)
    costs = {}
    for i, a in enumerate(now):
        expected = carried((a['lat'], a['lon']), a, hours * 3600)
        for j, b in enumerate(ahead):
            km = geo.distance_km(expected, (b['lat'], b['lon']))
            if group(a) == group(b) and km <= limit:
                costs[i, j] = km
    return pairs(costs)


def same_fronts(now, ahead, hours, centres):
    """{index now: index ahead} of the fronts taken for the same one. Each front: {'kind', 'points', 'owner'}; centres: the pairs of centres."""
    apart = lambda a, b: sum(nearest(p, b)[0] for p in a[::8]) / len(a[::8])
    costs, limit = {}, min(1.5 * FARTHEST_KM, PACE_KT * geo.KM_PER_NM * hours)
    for i, a in enumerate(now):
        for j, b in enumerate(ahead):
            if a['kind'] != b['kind'] or a['owner'] is not None and b['owner'] is not None and centres.get(a['owner']) != b['owner']:
                continue
            km = (apart(a['points'], b['points']) + apart(b['points'], a['points'])) / 2
            if km <= limit:
                costs[i, j] = km
    return pairs(costs)


def passes(before, after, places):
    """The places a front moves over between two charts: it lies on the other side, and beside the place, not only its end."""
    out = []
    for name, p in places:
        (km0, i), (km1, j) = nearest(p, before), nearest(p, after)
        if min(km0, km1) < 20 or i in (0, len(before) - 1) or j in (0, len(after) - 1):
            continue
        turn = abs((bearing(p, before[i]) - bearing(p, after[j]) + 180) % 360 - 180)
        if turn > 120:
            out.append(name)
    return out


def centre_change(a, b, hours):
    """What becomes of one centre, with a sentence. a or b is None when it is in one chart only."""
    hpa = lambda s: f"（{s['pressure_hpa']}hPa）" if s['pressure_hpa'] else ''
    if not b:
        return {'kind': a['kind'], 'text': f"{a['area']}の{a['kind']}{hpa(a)}は、予想図に対応する中心がありません。"}
    if not a:
        return {'kind': b['kind'], 'text': f"予想図では、{b['area']}に{b['kind']}{hpa(b)}がある見込みです。実況図に対応する中心はありません。"}
    start, end = (a['lat'], a['lon']), (b['lat'], b['lon'])
    km, change = geo.distance_km(start, end), b['pressure_hpa'] - a['pressure_hpa'] if a['pressure_hpa'] and b['pressure_hpa'] else None
    stays = km < 100
    toward = None if stays else compass(bearing(start, end))
    went = 'ほとんど動かない' if stays else f"{toward}へ{around(km)}進" + ('む' if a['area'] == b['area'] else f"んで{b['area']}に移る")
    level = '' if change is None else f"中心の気圧は、{'変わらず' if not change else str(abs(change)) + 'hPa' + ('上がって' if change > 0 else '下がって')}{b['pressure_hpa']}hPaになる見込みです。"
    return {'kind': b['kind'], 'from': a['area'], 'to': b['area'], 'from_hpa': a['pressure_hpa'], 'to_hpa': b['pressure_hpa'], 'hpa_change': change, 'moved_km': round(km, -1), 'toward': toward,
            'mean_kt': round(km / geo.KM_PER_NM / hours), 'text': f"{a['area']}の{a['kind']}は、約{hours:.0f}時間で{went}見込みです。{level}"}


def front_change(a, b, places, hours):
    """What becomes of one front, with a sentence. a or b is None when it is in one chart only."""
    way = lambda f: f['where'].replace('横切る', '横切る位置')
    if not b:
        return {'kind': a['kind'], 'from': a['where'], 'to': None, 'passes': [], 'text': f"今{way(a)}にある{a['kind']}は、予想図に対応する前線がありません。"}
    if not a:
        return {'kind': b['kind'], 'from': None, 'to': b['where'], 'passes': [], 'text': f"予想図では、{way(b)}に{b['kind']}がある見込みです。実況図に対応する前線はありません。"}
    over = passes(a['points'], b['points'], places)
    went = f'{way(a)}で、約{hours:.0f}時間後もほぼ同じ位置にとどまる見込み' if way(a) == way(b) and not over else f"{way(a)}から、約{hours:.0f}時間後に{way(b)}へ動く見込み"
    return {'kind': b['kind'], 'from': a['where'], 'to': b['where'], 'passes': over, 'text': f"{a['kind']}は、{went}です。" + (f"その間に、{'と'.join(over)}を通過する計算です。" if over else '')}


def spacing_change(a, b, hours):
    if not a.get('interval_km') or not b.get('interval_km'):
        return None
    ratio = b['interval_km'] / a['interval_km']
    trend = '狭まり、気圧の傾きが強まる見込みです' if ratio <= 0.8 else '広がり、気圧の傾きが弱まる見込みです' if ratio >= 1.25 else 'ほぼ変わらない見込みです'
    tail = f"約{b['interval_km']}kmで、{trend}" if trend.startswith('ほぼ') else f"約{a['interval_km']}kmから約{b['interval_km']}kmに{trend}"
    return {'at': a['at'], 'from_km': a['interval_km'], 'to_km': b['interval_km'], 'from_lower': a['lower'], 'to_lower': b['lower'], 'text': f"{a['at']}の等圧線の間隔は、{tail}。"}
