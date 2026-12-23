"""Other ways to fly when the forecast shows bad weather on the planned route.

Rules only. A reason is a SIGMET across the route at the time and altitude of the flight, strong forecast shear at the
planned altitude, or a stretch of it where ice is likely. Then other airways and other altitudes are compared, and only
those that are better by the same rules are shown. Nothing here says that a route can be flown.
"""
import logging

from . import flight, geo, routes, upper
from .flight import epoch

STEPS = (-4000, -2000, 2000, 4000)  # keeps the direction rule of the cruising levels
LOWEST, HIGHEST = 10000, 41000  # terrain is not in the data, so no lower altitude is offered below this
ICY = 0.25  # of the route
LONGEST = 1.5
OFFERS, LETTERS = 3, 'ABCDEF'  # the way back of a round trip goes on with D
UNKNOWN = '上空の風の予報を使えず、シアー・着氷・時間は比べていない'


def trouble(item, samples):
    """How much of what we look for a route meets: (SIGMETs, strong shear, icing stretch). Smaller is better."""
    return (len(item['sigmets'] or []), int((item['shear_kt'] or 0) >= flight.SHEAR_STRONG), int((item['icing'] or 0) / samples >= ICY))


def reasons(item, samples):
    sigmets, shear, ice = trouble(item, samples)
    return ([f"{'・'.join(dict.fromkeys(item['sigmets']))}のSIGMETの範囲を通る"] if sigmets else []) + (
        [f"計画高度付近の鉛直シアーの予報が{item['shear_kt']:g}kt/1,000ft（乱気流の可能性の目安は17）"] if shear else []) + (
        ['着氷しやすい気温と湿りの区間が続く予報'] if ice else [])


def lowest(points):
    """The highest MEA of the airways flown, in feet."""
    out = 0
    for a, b in zip(points, points[1:]):
        if b['via']:
            out = max([out, *(base for p, q, airway, base, _ in routes.AIRWAYS['segments'] if airway == b['via'] and {p, q} == {a['name'], b['name']})])
    return out


def pairs(points, altitude):
    """The two levels around the altitude at every point of the profile, or None when it is outside the data."""
    columns = [next(([a, b] for a, b in zip(p['levels'], p['levels'][1:]) if a['ft'] <= altitude <= b['ft']), None) for p in points]
    return columns if columns and all(columns) else None


def other_altitudes(plan, req, line, sigmets, points, tas):
    """The planned route at other altitudes, from the forecast already taken for the document."""
    out = []
    for step in STEPS:
        altitude = req['altitude_ft'] + step
        if not LOWEST <= altitude <= HIGHEST or altitude < lowest(req['waypoints']):
            continue
        if not (columns := pairs(points, altitude)):
            continue
        hits = routes.sigmet_hits(sigmets, line, req, altitude) if sigmets else []
        out.append({**plan, **routes.measure(line, columns, altitude, tas, flight.held(req['waypoints'])), 'altitude_ft': altitude, 'kind': 'altitude',
                    'sigmets': None if sigmets is None else [flight.HAZARDS.get(f['hazard'], f['hazard'] or '悪天') for f in hits]})
    return out


def find(bundle, req, read, get=None, ending=''):
    """{'reasons', 'plan', 'routes', 'note'} for one way (req and ending from flight.ways) whose route meets bad weather, else None."""
    sigmets = read('sigmet')
    tas, altitude = routes.speed(req), req.get('altitude_ft')
    start, end = ({k: flight.place_of(req, role)[k] for k in ('name', 'lat', 'lon')} for role in ('departure', 'arrival'))
    line = [routes.at(start), *map(routes.at, req['waypoints']), routes.at(end)]
    (plan,), _ = routes.assess([req['waypoints']], req, sigmets, tas, get)
    samples, profile = routes.SAMPLES, next(f for f in bundle['facts'] if f['id'] == 'upper' + ending)
    levels = [p for p in profile['points'] if 'hold' not in p] if altitude and profile['available'] else []  # those in equal steps
    if plan['minutes'] is None and (columns := pairs(levels, altitude)):
        plan.update(routes.measure(line, columns, altitude, tas, flight.held(req['waypoints'])))
        samples = len(columns)
    why = reasons(plan, samples)
    if not why:
        return None
    found, hits = [], routes.sigmet_hits(sigmets, line, req, altitude) if sigmets else []
    areas = [f['coords'] for f in hits]
    stops = [p for p in req['waypoints'] if 'hold_min' in p]
    if stops or geo.distance_km(line[0], line[-1]) >= 0.5:  # not for a flight back to the same place
        near = [f['coords'] for f in flight.sigmet_facts(sigmets, geo.densify(line), epoch(req['etd']), epoch(req['eta']), altitude)
                if f.get('relation') in ('crosses', 'near') and f['in_time'] and f['at_altitude'] is not False] if sigmets else []
        ways = []
        for way in (*routes.paths([start, *stops, end], altitude, near), *routes.paths([start, *stops, end], altitude)):
            if way[0] and way[0] != req['waypoints'] and way[0] not in ways and len(way[0]) <= flight.MAX_WAYPOINTS:
                ways.append(way[0])
        if ways:
            listed, _ = routes.assess(ways, req, sigmets, tas, get)
            found += [{**r, 'altitude_ft': altitude, 'kind': 'route'} for r in listed if r['distance_nm'] <= LONGEST * plan['distance_nm']]
    if levels:
        found += other_altitudes(plan, req, line, sigmets, levels, tas)
    # The same number of points is not used for both kinds, so icing is compared as a share of the route.
    count = lambda r: len(levels) if r['kind'] == 'altitude' else routes.SAMPLES
    # A candidate whose wind could not be read is not known to be better in shear or icing, only in SIGMETs.
    known = lambda r: r['minutes'] is not None or len(r['sigmets'] or []) < len(plan['sigmets'] or [])
    better = [r for r in found if known(r) and trouble(r, count(r)) < trouble(plan, samples)]
    better.sort(key=lambda r: (trouble(r, count(r)), r['minutes'] or 0, r['distance_nm']))
    offers = []
    for kind_limit in (2, OFFERS):  # at most two of one kind at first, so that both ways out are seen
        for r in better:
            if r not in offers and len(offers) < OFFERS and sum(o['kind'] == r['kind'] for o in offers) < kind_limit:
                offers.append(r)
    offers.sort(key=better.index)
    for r in offers:
        r.update(remaining=reasons(r, count(r)) + ([UNKNOWN] if r['minutes'] is None else []), extra_nm=r['distance_nm'] - plan['distance_nm'],
                 extra_minutes=None if r['minutes'] is None or plan['minutes'] is None else r['minutes'] - plan['minutes'])
    stuck = [name for name, p in (('出発地', line[0]), *((f"経由地の{p['name']}", routes.at(p)) for p in stops), ('到着地', line[-1])) if any(len(a) >= 3 and geo.inside(p, a) for a in areas)]
    note = ('・'.join(stuck) + 'がSIGMETの範囲の中にあります。経路を変えても避けられないので、時刻や行き先の見直しも考えてください。' if stuck else
            '' if offers else '同じ基準で今より良い経路や高度は、データの中に見つかりませんでした。時刻の変更などを考えてください。')
    logging.info('detour: %s reasons, %s of %s candidates', len(why), len(offers), len(found))
    return {'reasons': why, 'plan': plan, 'routes': offers, 'note': note, 'areas': areas}


def fact(found, ending='', words=''):
    """What the AI may say about it."""
    lines = [f"{'経路の変更' if r['kind'] == 'route' else '高度の変更'}: {r['text']} {flight.feet(r['altitude_ft']) if r['altitude_ft'] else ''} 計画より{r['extra_nm']:+d}NM"
             + (f"、{r['extra_minutes']:+d}分" if r['extra_minutes'] is not None else '') + (f"。残る点: {'、'.join(r['remaining'])}" if r['remaining'] else '。左の理由は当てはまらない') for r in found['routes']]
    return {'id': 'detour' + ending, 'type': words + '代替の経路', 'available': bool(found['routes']), 'raw': None, 'reasons': found['reasons'], 'candidates': lines, 'note': found['note']}


def point(found, ending='', words=''):
    """The attention point that sends the reader to the candidates."""
    detail = '、'.join(found['reasons']) + '。' + (f"代替の候補を{len(found['routes'])}件、「経路と上空」に示しました。" if found['routes'] else '') + found['note']
    return {'level': 'warning' if found['plan']['sigmets'] or (found['plan']['shear_kt'] or 0) >= flight.SHEAR_STRONG else 'caution', 'place': words + '経路',
            'title': words + '経路か高度の変更を検討する予報', 'detail': detail, 'refs': ['detour' + ending], 'rule': 'SIGMETの範囲・時間・高度、鉛直シアー17kt/1,000ft、着氷しやすい区間が経路の4分の1以上'}


def lines(bundle):
    """[(letter, points, points of the plan)] of the offers that leave the planned track, for the map."""
    out = []
    for first, way in ((0, bundle), (OFFERS, bundle.get('back') or {})):
        for i, r in enumerate((way.get('detour') or {'routes': []})['routes']):
            if r['kind'] == 'route':
                out.append((LETTERS[first + i], geo.densify([tuple(way['corners'][0]), *map(routes.at, r['waypoints']), tuple(way['corners'][-1])]), way['route']))
    return out
