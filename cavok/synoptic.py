"""The large pattern aloft and the air near the ground, worked out from the numerical forecast without an AI.

Troughs, ridges and the jet stream are found on a coarse grid of Open-Meteo's values around Japan: where the 500 hPa
height curves most along a circle of latitude, and where the 300 hPa wind is strongest along a meridian. The lines are
good to about a degree. They give the AI figures to compare its reading of JMA's charts with, and they are drawn on
the charts beside the AI's lines. The times are 00 and 12 UTC, for which JMA's upper-air charts are drawn.
"""
import datetime as dt
import logging
import math
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import geo, taf, upper

H = 3600
LATS, LONS = [26 + 4 * i for i in range(7)], [102.5 + 2.5 * i for i in range(24)]
FIELDS = {'geopotential_height_500hPa': 'z', 'temperature_500hPa': 't5', 'temperature_850hPa': 't8', 'wind_speed_300hPa': 'jet'}
BEND, JET_KT, REACH = 45, 80, 4  # metres over 10 + 10 degrees that make a trough; what JMA's guide calls a jet; grid steps of 2.5 degrees
PART = 48  # points in one request; the service refuses longer addresses
STEP_DEG, KEEP = 6, 3  # how far a line may move between two latitudes; lines of each kind
ISOTHERM_C, ISOTHERMS = 6, 2  # degrees between the lines of cold air that are considered; how many are kept at a level
MOIST_C = 3  # JMA's charts shade 700 hPa where the dew point is closer to the temperature than this
GROUND = {'temperature_2m': 'temp_c', 'dew_point_2m': 'dew_c', 'wind_speed_10m': 'wind_kt', 'wind_gusts_10m': 'gust_kt', 'cape': 'cape', 'lifted_index': 'lifted_index'}
FOG_SPREAD_C, FOG_WIND_KT = 2, 5  # FAA-H-8083-28B, chapter 18: rare with a larger spread; a stronger wind clears it


def address(points, fields, start, end):
    hour = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M')
    return upper.URL + '?' + urllib.parse.urlencode({
        'latitude': ','.join(f'{p[0]:.2f}' for p in points), 'longitude': ','.join(f'{p[1]:.2f}' for p in points), 'hourly': ','.join(fields),
        'wind_speed_unit': 'kn', 'timeformat': 'unixtime', 'timezone': 'GMT', 'start_hour': hour(start), 'end_hour': hour(end)}, safe=',:')


def peak(values, i):
    """Where between the grid points a parabola through three values has its top, in steps from i."""
    a, b, c = values[i - 1], values[i], values[i + 1]
    return 0 if a + c == 2 * b else max(-.5, min(.5, (a - c) / (2 * (a - 2 * b + c))))


def linked(rows, step):
    """Lines through the points of neighbouring rows: [[(row, place, strength)]], each point in one line, the nearest pairs first."""
    lines = []
    for n, row in enumerate(rows):
        open_ends = [line for line in lines if line[-1][0] == n - 1]
        pairs = sorted((abs(line[-1][1] - place), i, k) for i, line in enumerate(open_ends) for k, (place, _) in enumerate(row) if abs(line[-1][1] - place) <= step)
        used, taken = set(), set()
        for _, i, k in pairs:
            if i not in used and k not in taken:
                used.add(i)
                taken.add(k)
                open_ends[i].append((n, *row[k]))
        lines += [[(n, *p)] for k, p in enumerate(row) if k not in taken]
    return lines


def bends(z, sign):
    """Troughs (1) or ridges (-1) of the height field z[latitude][longitude], strongest first: [{line, strength_m}], the lines from north to south."""
    rows = []
    for row in reversed(z):
        curve = [sign * (row[i - REACH] + row[i + REACH] - 2 * row[i]) if REACH <= i < len(row) - REACH else -9e9 for i in range(len(row))]  # nothing is known near both ends
        rows.append([(LONS[i] + 2.5 * peak(curve, i), curve[i]) for i in range(REACH + 1, len(row) - REACH - 1) if curve[i] >= BEND and curve[i] == max(curve[i - 1:i + 2])])
    found = [line for line in linked(rows, STEP_DEG) if len(line) > 1]
    found.sort(key=lambda line: -sum(p[2] for p in line))
    return [{'line': [[LATS[-1 - n], round(lon, 1)] for n, lon, _ in line], 'strength_m': round(max(p[2] for p in line))} for line in found[:KEEP]]


def jets(speed):
    """The axes of the strongest wind, from west to east: [{line, max_kt}]."""
    rows = []
    for i in range(len(LONS)):
        column = [row[i] for row in speed]
        rows.append([(LATS[k] + 4 * peak(column, k), column[k]) for k in range(1, len(LATS) - 1) if column[k] >= JET_KT and column[k] == max(column[k - 1:k + 2])])
    found = [line for line in linked(rows, 3) if len(line) > 3]
    found.sort(key=lambda line: -sum(p[2] for p in line))
    smooth = lambda line: [sum(p[1] for p in line[max(0, i - 1):i + 2]) / len(line[max(0, i - 1):i + 2]) for i in range(len(line))]
    return [{'line': [[round(lat, 1), LONS[p[0]]] for p, lat in zip(line, smooth(line))], 'max_kt': round(max(p[2] for p in line))} for line in found[:KEEP]]


def isotherms(field, level, route):
    """The edges of the cold air near the route, from west to east: [{level, temp_c, line}]. Only 0 degrees and colder; north of the line it is colder."""
    here = [t for t in (inside(field, *p) for p in route) if t is not None]
    if not here:
        return []
    mean, out = sum(here) / len(here), []
    steps = [ISOTHERM_C * n for n in range(-12, 1)]
    for wanted in sorted(steps, key=lambda t: abs(t - mean))[:ISOTHERMS]:
        rows = []
        for i in range(len(LONS)):
            column = [row[i] for row in field]
            at = next((k for k in range(len(LATS) - 1) if column[k] > wanted >= column[k + 1]), None)  # the first from the south
            rows.append([] if at is None else [(LATS[at] + 4 * (column[at] - wanted) / (column[at] - column[at + 1]), 0)])
        line = max(linked(rows, STEP_DEG), key=len, default=[])
        if len(line) > 3 and abs(wanted - mean) <= 1.5 * ISOTHERM_C:
            out.append({'level': level, 'temp_c': wanted, 'line': [[round(lat, 1), LONS[n]] for n, lat, _ in line]})
    return out


def inside(field, lat, lon):
    """The value at a position between the points of the grid, or None outside it."""
    y, x = (lat - LATS[0]) / 4, (lon - LONS[0]) / 2.5
    if not (0 <= y <= len(LATS) - 1 and 0 <= x <= len(LONS) - 1):
        return None
    i, k = min(int(y), len(LATS) - 2), min(int(x), len(LONS) - 2)
    b, a = y - i, x - k
    return (field[i][k] * (1 - a) + field[i][k + 1] * a) * (1 - b) + (field[i + 1][k] * (1 - a) + field[i + 1][k + 1] * a) * b


def lon_at(line, lat):
    for (a, x), (b, y) in zip(line, line[1:]):
        if b <= lat <= a:
            return x + (y - x) * (a - lat) / (a - b)
    return None


def moved(before, after, hours):
    """How fast each line went east since the one it came from, at the middle of their common latitudes."""
    for line in after:
        middle, best = line['line'], None
        for old in before:
            common = [lat for lat, _ in middle if lon_at(old['line'], lat) is not None]
            if common:
                lat = common[len(common) // 2]
                gone = lon_at(middle, lat) - lon_at(old['line'], lat)
                if -4 <= gone <= 15 * hours / 12 and (best is None or abs(gone - 6) < abs(best[0] - 6)):
                    best = gone, lat
        if best:
            line['east_kt'] = round(best[0] * 60 * math.cos(math.radians(best[1])) / hours)
    return after


def pattern_fact(route, etd, eta, get=None, fid='pattern'):
    """Troughs, ridges, jets and the edges of the cold air at the chart time nearest to the flight and in the day before it, and how the temperature aloft changes along the route."""
    fact = {'id': fid, 'type': '上空の気圧配置の計算', 'raw': None,
            'note': 'Open-Meteoの数値予報の格子（緯度4度・経度2.5度）からコードが計算した位置で、1度前後の誤差があります。観測値でも、気象庁の解析でもありません。'}
    last = round((etd + eta) / 2 / (12 * H)) * 12 * H
    times, points = [last - 24 * H, last - 12 * H, last], [(lat, lon) for lat in LATS for lon in LONS]
    try:
        parts = [points[i:i + PART] for i in range(0, len(points), PART)]
        with ThreadPoolExecutor(len(parts)) as pool:
            data = [d for part in pool.map(lambda some: upper.ask(address(some, FIELDS, times[0], last), len(some), get), parts) for d in part]
        hours = data[0]['hourly']['time']
        grid = {t: {name: [[data[r * len(LONS) + c]['hourly'][field][hours.index(t)] + 0 for c in range(len(LONS))] for r in range(len(LATS))] for field, name in FIELDS.items()} for t in times}
    except Exception as exc:  # the briefing goes on without this fact and says so
        logging.warning('pattern aloft failed: %s', type(exc).__name__)
        return {**fact, 'available': False, 'note': '谷・尾根・ジェット気流の位置を計算する数値予報を、取得できていません。'}
    way = [geo.along(route, f / 4) for f in range(5)]
    found = [{'time': t, 'time_jst': taf.label(t), 'troughs': bends(grid[t]['z'], 1), 'ridges': bends(grid[t]['z'], -1), 'jets': jets(grid[t]['jet']),
              'cold': [*isotherms(grid[t]['t5'], 500, way), *isotherms(grid[t]['t8'], 850, way)]} for t in times]
    for a, b in zip(found, found[1:]):
        moved(a['troughs'], b['troughs'], 12)
        moved(a['ridges'], b['ridges'], 12)
    along = []
    for f in (0, .5, 1):
        lat, lon = geo.along(route, f)
        now, before = ({k: inside(grid[t][k], lat, lon) for k in ('z', 't5', 't8')} for t in (last, last - 12 * H))
        if None not in now.values():
            along.append({'fraction': f, 'lat': round(lat, 1), 'lon': round(lon, 1), 't500_c': round(now['t5']), 't500_change_12h': round(now['t5'] - before['t5'], 1),
                          't850_c': round(now['t8']), 't850_change_12h': round(now['t8'] - before['t8'], 1), 'z500_change_12h_m': round(now['z'] - before['z'])})
    from . import overhead  # here, because it builds on this module
    return {**fact, 'available': True, 'times': found, 'along': along, 'jet_to_route': {'time_jst': found[-1]['time_jst'], 'text': overhead.jet(found[-1]['jets'], geo.densify(route, 50))}}


def ground_fact(airports, get=None):
    """The air near the ground at each aerodrome when the flight is there: fog, stability and what lies above it."""
    fact = {'id': 'ground', 'type': '空港の下層の計算', 'raw': None, 'note': 'Open-Meteoの数値予報の値で、観測値ではありません。盆地・海岸など狭い地形の影響は現れません。'}
    asked = [(role, a, taf_epoch(a['at'])) for role, a in airports.items() if a.get('kind') != 'point']
    try:
        start, end = min(t for *_, t in asked) // H * H, -(-max(t for *_, t in asked) // H) * H
        points, fields = [(a['lat'], a['lon']) for _, a, _ in asked], [*GROUND, *(f'{f}_{p}hPa' for p in upper.LEVELS[:5] for f in upper.FIELDS)]
        data, out = upper.ask(address(points, fields, start, end), len(points), get), []
        for (role, a, when), block in zip(asked, data):
            hourly = block['hourly']
            i = min(range(len(hourly['time'])), key=lambda n: abs(hourly['time'][n] - when))
            here = {name: hourly[field][i] for field, name in GROUND.items()}
            levels = upper.column(hourly, when)
            if None in (here['temp_c'], here['dew_c'], here['wind_kt']):
                raise ValueError('no values at the ground')
            above = next((l for l in levels if l['hpa'] == 925), None)
            out.append({'role': role, 'name': a['name'], 'time_jst': taf.label(when), **here, 'spread_c': round(here['temp_c'] - here['dew_c'], 1),
                        'wind_925_kt': above and round(above['wind_kt']), 'wind_925_dir': above and above['wind_dir'],
                        'inversions': [[v['base_ft'], v['top_ft'], v['warmer_c']] for v in upper.indices(levels)['inversions']] if levels else None})
        return {**fact, 'available': True, 'airports': out}
    except Exception as exc:
        logging.warning('air near the ground failed: %s', type(exc).__name__)
        return {**fact, 'available': False, 'note': '空港の下層の気温・湿り・安定度の予報を、取得できていません。'}


def taf_epoch(iso):
    return int(dt.datetime.fromisoformat(iso).timestamp())


def foggy(place):
    return place['spread_c'] <= FOG_SPREAD_C and place['wind_kt'] <= FOG_WIND_KT


def unstable(place):
    return (place['lifted_index'] or 0) < 0 and (place['cape'] or 0) > 0
