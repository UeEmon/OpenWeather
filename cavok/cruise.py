"""The cruising altitude CAVOK recommends when the plan has none.

Rules only. The candidates are the altitudes that article 177 of the Ordinance for Enforcement of the Civil
Aeronautics Act gives a flight on instruments for its magnetic direction, and none is below the highest MEA of the
airways flown. Among those, the fewest SIGMETs come first; then, of those that need little more fuel than the best,
the least forecast shear and ice. The fuel is a comparison by general figures and the forecast wind, not the
performance of an aircraft. Where the MEA of a stretch is not known, nothing is recommended.
"""
import math

from . import flight, geo, routes, upper
from .units import feet

# What the plan calls the aircraft: name, lowest and highest altitude looked at, assumed true airspeed, the altitude of the
# least fuel per mile, and [(ft below it, extra fuel per mile)]. General figures: weight and type are not known.
KINDS = {
    'jet': ('ジェット機', 10000, 41000, 450, 37000, [(0, 0), (2000, .02), (4000, .05), (6000, .09), (8000, .15), (12000, .25), (27000, .60)]),
    'turboprop': ('ターボプロップ機', 8000, 25000, 300, 25000, [(0, 0), (17000, .25)]),
    'piston': ('ピストン機', 3000, 10000, 160, 8000, [(0, 0), (8000, .04)]),
    'helicopter': ('ヘリコプター', 3000, 10000, 120, 5000, [(0, 0), (5000, .03)])}
ABOVE = .005  # extra fuel per 1,000 ft above the best altitude
FT_PER_NM = 100  # a short flight does not climb higher than 1,000 ft for every 10 NM
FUEL_MARGIN, BAND = 1.10, 1.03  # how much more than the least fuel is accepted to avoid shear and ice; what still belongs to the recommended band
MODERATE_SHOWN = 6  # candidates in the table of the document


def variation(lat, lon):
    """Degrees that magnetic north lies west of true north in Japan: a quadratic fit for 2020, good to well under a degree around Japan."""
    y, x = max(-13, min(9, lat - 37)), max(-16, min(12, lon - 138))
    return (495.822 + 18.462 * y - 7.726 * x + .007 * y * y - .007 * x * y - .655 * x * x) / 60


def legs(corners, waypoints):
    """[(from, to, NM, MEA or None, whether it only leads to or from an aerodrome)]"""
    out = []
    names = [None, *(p['name'] for p in waypoints), None]
    grounds = [True, *('place' in p for p in waypoints), True]
    vias = [*(p.get('via') or '' for p in waypoints), '']
    for i, (a, b) in enumerate(zip(corners, corners[1:])):
        pair = {names[i], names[i + 1]}
        found = [base for p, q, airway, base, _ in routes.AIRWAYS['segments'] if vias[i] and airway == vias[i] and {p, q} == pair]
        # Climbing and descending are not cruising. A flight straight from one aerodrome to the other has no such stretch.
        ends = grounds[i] != grounds[i + 1]
        out.append((a, b, geo.distance_km(a, b) / geo.KM_PER_NM, max(found) if found else None, ends))
    return out


def eastbound(a, b):
    """Whether the magnetic direction from a to b is 000-179 degrees."""
    middle = geo.between(a, b, .5)
    return (math.degrees(routes.bearing(a, b)) + variation(*middle)) % 360 < 180


def allowed(east, low, high):
    """The cruising altitudes of article 177 on instruments, up to 41,000 ft: odd thousands to the east, even ones to the west."""
    return [ft for ft in range(1000, 42000, 1000) if (ft // 1000 % 2 == 1) == east and low <= ft <= high]


def extra(kind, ft):
    best, table = KINDS[kind][4:]
    if ft >= best:
        return ABOVE * (ft - best) / 1000
    below = best - ft
    for (a, p), (b, q) in zip(table, table[1:]):
        if below <= b:
            return p + (q - p) * (below - a) / (b - a)
    return table[-1][1]


def look(ft, kind, corners, points, plan, sigmets):
    """What the forecast has for the route at one altitude, or None where it does not reach."""
    winds = [upper.at_altitude(p['levels'], ft) for p in points]
    if not all(winds):
        return None
    tas, nm, fuel = KINDS[kind][3], routes.length(corners), 0
    tails = []
    for p, wind in zip(points, winds):
        f = p['fraction']
        speed, tail = routes.ground_speed(tas, routes.bearing(geo.along(corners, max(0, f - .01)), geo.along(corners, min(1, f + .01))), wind)
        fuel += nm / len(points) * tas / max(speed, 30)
        tails.append(tail)
    shear = max(layer['shear_kt'] for p in points for layer in p['layers'] if layer['base_ft'] <= ft <= layer['top_ft'])
    hits = routes.sigmet_hits(sigmets, corners, plan, ft) if sigmets else []
    return {'altitude_ft': ft, 'fuel': fuel * (1 + extra(kind, ft)), 'tailwind_kt': round(sum(tails) / len(tails)), 'shear_kt': shear, 'icing': sum(map(flight.icing, winds)),
            'points': len(points), 'sigmets': [flight.HAZARDS.get(f['hazard'], f['hazard'] or '悪天') for f in hits]}


def rough(c):
    """Shear and ice, smaller is better."""
    return c['shear_kt'] >= flight.SHEAR_STRONG, c['icing'] / c['points'] >= .25, c['shear_kt'] >= flight.SHEAR_MODERATE, c['icing']


def recommend(plan, corners, profile, sigmets, ending='', words=''):
    """The fact with the altitude for one way, or with the reason why there is none."""
    kind = 'helicopter' if plan.get('aircraft') == 'helicopter' else plan.get('performance', 'jet')
    name, low, high = KINDS[kind][:3]
    fact = {'id': 'cruise' + ending, 'type': words + '推奨の巡航高度', 'raw': None, 'kind': name}
    none = lambda why: {**fact, 'available': False, 'note': why}
    if not profile['available']:
        return none('上空の予報を取得できていないため、推奨の高度を選べません。')
    route = legs(corners, plan['waypoints'])
    cruising = [leg for leg in route if not leg[4]]
    if not cruising or any(leg[3] is None for leg in cruising):
        return none('MEAの分からない区間があるため、推奨の高度を選べません。ルートで航空路を選ぶと選べます。')
    mea = max(leg[3] for leg in cruising)
    toward = {side: sum(leg[2] for leg in cruising if eastbound(*leg[:2]) == side) for side in (True, False)}
    east = toward[True] >= toward[False]
    against = round(100 * toward[not east] / (sum(toward.values()) or 1))
    # The shortest flight between two landings decides how high it is worth climbing.
    flown, nm = [], 0
    for leg, landed in zip(route, [*('place' in p for p in plan['waypoints']), True]):
        nm += leg[2]
        if landed:
            flown, nm = [*flown, nm], 0
    base = max(low, mea)
    levels = allowed(east, base, high)
    if not levels:
        return none(f'経路のMEA（最も高い区間で{feet(mea)}）以上で、{name}に当てはめた高度の範囲（{feet(high)}まで）に、基準に合う高度がありません。')
    levels = [ft for ft in levels if ft <= min(flown) * FT_PER_NM] or levels[:1]
    points = [p for p in profile['points'] if 'hold' not in p]
    found = [c for c in (look(ft, kind, corners, points, plan, sigmets) for ft in levels) if c]
    if not found:
        return none('基準に合う高度の予報がないため、推奨の高度を選べません。')
    least = min(c['fuel'] for c in found)
    for c in found:
        c['fuel_percent'] = round(100 * (c.pop('fuel') / least - 1), 1)
    fewest = min(len(c['sigmets']) for c in found)
    clear = [c for c in found if len(c['sigmets']) == fewest]
    limit = lambda c, most, start: 1 + c['fuel_percent'] / 100 <= (1 + start / 100) * most + 1e-9
    cheapest = min(c['fuel_percent'] for c in clear)
    best = min((c for c in clear if limit(c, FUEL_MARGIN, cheapest)), key=lambda c: (rough(c), c['fuel_percent']))
    same = {c['altitude_ft'] for c in clear if rough(c)[:3] == rough(best)[:3] and c['icing'] <= best['icing'] and limit(c, BAND, best['fuel_percent'])}
    band = [best['altitude_ft']] * 2
    while band[0] - 2000 in same:
        band[0] -= 2000
    while band[1] + 2000 in same:
        band[1] += 2000
    shown = sorted(sorted(found, key=lambda c: abs(c['altitude_ft'] - best['altitude_ft']))[:MODERATE_SHOWN], key=lambda c: -c['altitude_ft'])
    side = ('東行き（磁方位0°以上180°未満）', '奇数') if east else ('西行き（磁方位180°以上360°未満）', '偶数')
    why = [f"{side[0]}なので、計器飛行方式の基準（航空法施行規則第177条）に合う、1,000ftの{side[1]}倍の高度から選びました。",
           f'経路のMEAは、最も高い区間で{feet(mea)}です。それより低い高度は選んでいません。',
           ('比べた高度の中で、燃料の目安が最も少ない高度です。' if not best['fuel_percent'] else f"燃料の目安は、比べた中で最も少ない高度より約{best['fuel_percent']:g}%多くなりますが、揺れと着氷かSIGMETの少ないほうを選びました。")
           + f"平均の{'追い風' if best['tailwind_kt'] >= 0 else '向かい風'}は{abs(best['tailwind_kt'])}kt、鉛直シアーは最大{best['shear_kt']:g}kt/1,000ft、着氷しやすい気温と湿りは{best['icing']}/{best['points']}地点です。"]
    if against:
        why.append(f'経路の約{against}%は、基準の東西が逆になる向きです。その区間の高度は、管制機関の指示か基準で確かめてください。')
    if best['sigmets']:
        why.append(f"比べたどの高度も、SIGMET（{'・'.join(dict.fromkeys(best['sigmets']))}）の範囲にかかります。")
    text = lambda c: (f"{feet(c['altitude_ft'])}: 燃料の目安 +{c['fuel_percent']:g}%、平均の追い風 {c['tailwind_kt']:+d}kt、シアー最大 {c['shear_kt']:g}kt/1,000ft、着氷しやすい地点 {c['icing']}/{c['points']}"
                      + (f"、SIGMET {'・'.join(dict.fromkeys(c['sigmets']))}" if c['sigmets'] else ''))
    return {**fact, 'available': True, 'altitude_ft': best['altitude_ft'], 'band_ft': band, 'mea_ft': mea, 'why': why, 'candidates': [text(c) for c in shown], 'compared': shown,
            'note': f'{name}の一般的な燃費の傾向と数値予報の風による目安です。機体の性能・重量、地形、管制の制限、SID・STARは見ていません。運航規程と性能表で確かめてください。'
                    + ('SIGMETは取得できておらず、比べていません。' if sigmets is None else '')}
