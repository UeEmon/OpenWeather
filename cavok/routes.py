"""Route candidates along the airways, compared by distance, forecast wind and known hazards.

The airways come from the AIP of one 28-day cycle: airways.json, or a newer cycle
taken in on the settings screen. Every answer says which one and whether it covers
the flight. It has no SIDs, STARs or closures, so the legs between an aerodrome
and the airway are plain straight lines. Nothing here clears a route; the
candidates only save typing before the operator checks the AIP.
"""
import datetime
import heapq
import json
import logging
import math
import time
from collections import defaultdict
from pathlib import Path

from . import collector, flight, geo, upper
from .flight import RequestError, epoch

JOIN_NM, JOIN_LEAST = 60, 5  # an aerodrome is joined to every point this near, or to the nearest few
JOIN_COST, LEAVE_COST, CHANGE_NM, REUSE = 1.15, 1.4, 4, 1.25  # prefer airways to straight lines, few changes of airway, and other ways once one is found
CANDIDATES, AROUND, TRIES, SHARED, LONGEST = 4, 2, 16, 0.75, 1.4
SAMPLES, AVOID = 7, 50.0
DIRECT = 'DCT'
JST = datetime.timezone(datetime.timedelta(hours=9))
WIND_SECONDS = 8  # a person is waiting for the candidates


def network():
    out = defaultdict(list)
    for a, b, airway, base, one_way in AIRWAYS['segments']:
        nm = geo.distance_km(POINTS[a], POINTS[b]) / geo.KM_PER_NM
        out[a].append((b, airway, base, nm))
        if not one_way:
            out[b].append((a, airway, base, nm))
    return out


def use(data):
    global AIRWAYS, POINTS, NETWORK
    AIRWAYS, POINTS = data, {name: tuple(at) for name, at in data['points'].items()}
    NETWORK = network()


use(json.loads((Path(__file__).parent / 'airways.json').read_text(encoding='utf-8')))


def refresh(folder, now=None):
    """Take the newest cycle in the folder that has started. A cycle saved before its day waits there."""
    today = datetime.datetime.fromtimestamp(now or time.time(), JST).date().isoformat()
    started = [f for f in sorted(Path(folder).glob('????-??-??.json')) if AIRWAYS['from'] < f.stem <= today]
    if started:
        use(json.loads(started[-1].read_text(encoding='utf-8')))


def current(etd, now=None):
    """Whether the airway data is in force both today and on the day of the flight. A cycle changes at midnight in Japan."""
    days = [datetime.datetime.fromtimestamp(t, JST).date().isoformat() for t in (now or time.time(), etd)]
    return max(days) < AIRWAYS['until']


def at(point):
    return point['lat'], point['lon']


def joins(end):
    """[(name, cost in NM)] where this end meets the network. A point of an airway can also be left by a straight line, at a higher cost."""
    near = sorted((geo.distance_km(at(end), p) / geo.KM_PER_NM, name) for name, p in POINTS.items())
    own = end['name'] in POINTS and near[0][0] < 0.5
    return [(name, nm * (LEAVE_COST if own else JOIN_COST)) for i, (nm, name) in enumerate(near) if nm <= JOIN_NM or i < JOIN_LEAST]


def shortest(start, end, altitude, used):
    """Cheapest [(name, airway into it)] between two ends, or None. used raises the cost of legs that were taken before."""
    goal = dict(joins(end))
    heap, best, came = [], {}, {}

    def reach(cost, state, before):
        if cost < best.get(state, math.inf):
            best[state], came[state] = cost, before
            heapq.heappush(heap, (cost, state))

    for name, cost in joins(start):
        reach(cost * used[(None, name)], (name, DIRECT), None)
    while heap:
        cost, state = heapq.heappop(heap)
        if cost > best[state]:
            continue
        if state == ('', ''):
            path, state = [], came[state]
            while state:
                path.append(state)
                state = came[state]
            return path[::-1]
        name, current = state
        if name in goal:
            reach(cost + goal[name] * used[(name, None)], ('', ''), state)
        for other, airway, base, nm in NETWORK[name]:
            if altitude is None or base <= altitude:
                reach(cost + nm * used[frozenset((name, other))] + (CHANGE_NM if airway != current else 0), (other, airway), state)
    return None


def length(points):
    return sum(geo.distance_km(a, b) for a, b in zip(points, points[1:])) / geo.KM_PER_NM


def through(areas, start, end):
    """The legs that run into an area, each with a cost that makes any other way cheaper."""
    boxes = [([lat for lat, _ in a], [lon for _, lon in a], a) for a in areas if len(a) >= 3]
    used = defaultdict(lambda: 1.0)

    def add(leg, a, b):
        for lats, lons, area in boxes:
            apart = max(a[0], b[0]) < min(lats) or min(a[0], b[0]) > max(lats) or max(a[1], b[1]) < min(lons) or min(a[1], b[1]) > max(lons)
            if not apart and any(geo.inside(p, area) for p in geo.densify([a, b], 10)):
                used[leg] = AVOID

    for a, b, *_ in AIRWAYS['segments']:
        add(frozenset((a, b)), POINTS[a], POINTS[b])
    for name, _ in joins(start):
        add((None, name), at(start), POINTS[name])
    for name, _ in joins(end):
        add((name, None), POINTS[name], at(end))
    return used


def search(start, end, altitude, areas=()):
    """Up to CANDIDATES different ways between two ends as lists of waypoints, around the areas. Points at the ends themselves are left out."""
    used, found = through(areas, start, end), []
    for _ in range(TRIES):
        path = shortest(start, end, altitude, used)
        if not path:
            break
        names = [name for name, _ in path]
        legs = [(None, names[0]), *map(frozenset, zip(names, names[1:])), (names[-1], None)]
        for leg in legs:
            used[leg] *= REUSE
        line = [at(start), *(POINTS[n] for n in names), at(end)]
        sizes = dict(zip(legs, (length(pair) for pair in zip(line, line[1:]))))
        total = sum(sizes.values())
        if all(via == DIRECT for _, via in path) or found and total > found[0][1] * LONGEST:
            continue  # only a point next to the straight line, or a long way round
        if all(sum(nm for leg, nm in sizes.items() if leg in other) <= SHARED * total for _, _, other in found):
            found.append((path, total, sizes))
        if len(found) == CANDIDATES:
            break
    out = []
    for path, _, _ in found:
        points = [{'name': n, 'lat': POINTS[n][0], 'lon': POINTS[n][1], 'via': '' if via == DIRECT else via} for n, via in path]
        last = points[-1]['via'] if geo.distance_km(at(points[-1]), at(end)) < 1 else ''
        points = [p for p in points if geo.distance_km(at(p), at(start)) >= 1 and geo.distance_km(at(p), at(end)) >= 1]
        if points or last:
            out.append((points, last))
    return out


def paths(points, altitude, areas=()):
    """Like search, from the first point to the last by way of those between, which stay in every answer."""
    parts = []
    for a, b in zip(points, points[1:]):
        parts.append(search(a, b, altitude, areas) if geo.distance_km(at(a), at(b)) >= 0.5 else [])
    out = []
    for n in range(max(map(len, parts))):  # the best of every part together, then the second best, and so on
        route, via = [], ''
        for part, stop in zip(parts, points[1:]):
            found, via = part[min(n, len(part) - 1)] if part else ([], '')
            route += [*found, {**stop, 'via': via}]
        out.append((route[:-1], via))
    return out


def speed(req):
    """An assumed true airspeed, used only to compare the candidates with each other."""
    if req['aircraft'] == 'helicopter':
        return 120
    altitude = req.get('altitude_ft') or 0
    return 450 if altitude >= 25000 else 300 if altitude >= 14000 else 160


def bearing(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    return math.atan2(math.sin(lo2 - lo1) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1))


def ground_speed(tas, track, wind):
    """(ground speed, tailwind) in knots."""
    angle = math.radians(wind['wind_dir']) - track
    tail, cross = -wind['wind_kt'] * math.cos(angle), wind['wind_kt'] * math.sin(angle)
    return math.sqrt(max(0.0, tas ** 2 - cross ** 2)) + tail, tail


def winds(lines, req, get, passages):
    """Forecast at SAMPLES points of every line, in one request for the two levels around the planned altitude."""
    altitude, etd, eta = req.get('altitude_ft'), epoch(req['etd']), epoch(req['eta'])
    pair = next(((a, b) for a, b in zip(range(len(upper.LEVELS)), range(1, len(upper.LEVELS))) if altitude and upper.ALTITUDES[a] <= altitude <= upper.ALTITUDES[b]), None)
    if not pair:
        return None
    fractions = [i / (SAMPLES - 1) for i in range(SAMPLES)]
    points = [geo.along(line, f) for line in lines for f in fractions]
    try:
        data = upper.fetch(points, etd // 3600 * 3600, -(-eta // 3600) * 3600, get or (lambda url: collector.download(url, WIND_SECONDS)), [upper.LEVELS[i] for i in pair])
    except Exception as exc:  # the candidates are still worth showing by distance
        logging.warning('route wind failed: %s', type(exc).__name__)
        return None
    columns = [upper.column(block['hourly'], passages[i // SAMPLES].at(fractions[i % SAMPLES])) for i, block in enumerate(data)]
    if any(len(c) != 2 for c in columns):
        return None
    return [columns[i:i + SAMPLES] for i in range(0, len(columns), SAMPLES)]


def measure(line, columns, altitude, tas, stay=0):
    """Time (with the minutes of stay on the way), wind, shear and icing along a line; columns are the two levels around the altitude at points in equal steps."""
    nm, last, speeds, tails, cruise = length(line), len(columns) - 1, [], [], [upper.at_altitude(c, altitude) for c in columns]
    for n, wind in enumerate(cruise):
        f = n / last
        gs, tail = ground_speed(tas, bearing(geo.along(line, max(0, f - 0.01)), geo.along(line, min(1, f + 0.01))), wind)
        speeds.append(max(gs, 30))
        tails.append(tail)
    return {'minutes': round(sum(nm / len(columns) / s for s in speeds) * 60) + stay, 'tailwind_kt': round(sum(tails) / len(columns)),
            'shear_kt': max(upper.layers(c)[0]['shear_kt'] for c in columns), 'icing': sum(flight.icing(w) for w in cruise)}


def sigmet_hits(sigmets, line, req, altitude):
    """The SIGMETs a line runs through during the flight and at the altitude."""
    return [f for f in flight.sigmet_facts(sigmets, geo.densify(line), epoch(req['etd']), epoch(req['eta']), altitude)
            if f.get('relation') == 'crosses' and f['in_time'] and f['at_altitude'] is not False]


def assess(routes, req, sigmets, tas, get=None):
    """Compare whole routes (lists of waypoints), best first: no SIGMET in the way, then the shortest time."""
    ends = [at(flight.place_of(req, role)) for role in ('departure', 'arrival')]
    lines = [[ends[0], *map(at, points), ends[1]] for points in routes]
    passages = [flight.Passage(line, points, epoch(req['etd']), epoch(req['eta'])) for line, points in zip(lines, routes)]
    air, altitude = winds(lines, req, get, passages), req.get('altitude_ft')
    out, areas = [], {}
    for i, (points, line) in enumerate(zip(routes, lines)):
        nm = length(line)
        item = {'waypoints': points, 'text': flight.route_text({**req, 'waypoints': points}), 'distance_nm': round(nm),
                'minutes': None, 'tailwind_kt': None, 'shear_kt': None, 'icing': None, 'sigmets': None}
        if sigmets is not None:
            hits = sigmet_hits(sigmets, line, req, altitude)
            areas.update({f['raw']: f['coords'] for f in hits})
            item['sigmets'] = [flight.HAZARDS.get(f['hazard'], f['hazard'] or '悪天') for f in hits]
        if air:
            item.update(measure(line, air[i], altitude, tas, flight.held(points)))
        item['order'] = (len(item['sigmets'] or []), item['minutes'] if air else 0, nm)
        out.append(item)
    out.sort(key=lambda item: item['order'])
    for item in out:
        del item['order']
    return out, [{'coords': c} for c in areas.values()]


def answer(body, read, get=None):
    """The routes of a plan. section: [i, j] keeps the rest and offers other ways between two points (0 is the departure). evaluate: only the plan's own route."""
    body = dict(body) if isinstance(body, dict) else {}
    section, evaluate = body.pop('section', None), body.pop('evaluate', False)
    req = flight.validate(body, unfinished=True)
    sigmets = read('sigmet')
    kept, altitude, limit = req['waypoints'], req.get('altitude_ft'), flight.MAX_WAYPOINTS
    from . import cruise  # here, because it builds on this module
    ceiling = altitude or ('performance' in req and cruise.KINDS[req['performance']][2]) or None  # without an altitude, only airways this kind of airplane can reach
    start, end = ({k: flight.place_of(req, role)[k] for k in ('name', 'lat', 'lon')} for role in ('departure', 'arrival'))
    everything, notes, straight = [start, *kept, end], [], None
    named = lambda points: [p for p in points if 'hold_min' in p]  # the plan itself asks for these
    if evaluate:
        found = [kept]
    elif section is None and not named(kept) and geo.distance_km(at(start), at(end)) < 0.5:
        found, straight = [[]], []
        notes.append('出発地と到着地が同じです。経由地を加えるか、「ルートの一部を変える」で地点を加えてください。')
    else:
        if section is None:  # the whole way, whatever points the plan has now
            everything = [start, *named(kept), end]
            kept, section = [], [0, len(everything) - 1]
        if not (isinstance(section, list) and len(section) == 2 and all(type(n) is int for n in section) and 0 <= section[0] < section[1] < len(everything)):
            raise RequestError('変更する区間の始まりと終わりを選んでください。')
        first, last = section
        found = []
        fixed = [everything[first], *named(everything[first + 1:last]), everything[last]]
        ways = paths(fixed, ceiling)
        hazards = [f for points, _ in ways for f in sigmet_hits(sigmets, [at(p) for p in (everything[first], *points, everything[last])], req, altitude)] if sigmets else []
        if hazards:  # some candidate runs into a SIGMET, so look for ways around as well
            ways += [w for w in paths(fixed, ceiling, [f['coords'] for f in hazards])[:AROUND] if w not in ways]
        for points, via in [*ways, ([{**p, 'via': ''} for p in fixed[1:-1]], '')]:
            after = [{**everything[last], 'via': via}, *everything[last + 1:-1]] if last < len(everything) - 1 else []
            route = [*everything[1:first + 1], *points, *after]
            straight = route  # the last one asked for
            if route not in found and len(route) <= limit:
                found.append(route)
        if kept:
            found = [r for r in found if r != kept]
        if not any(route != straight for route in found):
            higher = ceiling is not None and paths(fixed, None)
            notes.append(('この巡航高度' if altitude else 'この区分の飛行機') + 'で使える航空路が、データに見つかりません。' + ('高度を上げると見つかります。' if altitude else '') if higher else '使える航空路が、データに見つかりません。')
    tas = speed(req)
    listed, areas = assess(found, req, sigmets, tas, get)
    for item in listed:
        item['direct'] = item['waypoints'] == straight
    # Without an airway a flight on instruments cannot be planned, so the straight line is never the first choice when there is another.
    listed.sort(key=lambda item: item['direct'])
    if listed and listed[0]['minutes'] is None:
        notes.append('巡航高度を入れると、上空の風で所要時間を比べます。' if altitude is None else '上空の風の予報を使えないため、距離だけで比べています。')
    return {'routes': listed, 'tas_kt': tas, 'areas': areas, 'notes': notes, 'data': {'from': AIRWAYS['from'], 'until': AIRWAYS['until'], 'current': current(epoch(req['etd']))}}
