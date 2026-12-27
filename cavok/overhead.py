"""What the analysis of the upper air and of the hazards (上空と悪天の解析) says in a video.

The words of the AI's study come first: the opening sentence of each part, and the whole part for the AI that words the
script. What a document has no study of is told from the numerical forecast that upper.py and synoptic.py worked out.
"""
import re

from . import geo, surface, synoptic, upper
from .flight import feet

ALOFT, AIR = ('jet', 'trough', 'change'), ('thermal', 'moisture')  # the parts of a study that go with the pattern aloft, and with the cold and the moist air
HAZARDS = {'turbulence': '乱気流', 'icing': '着氷', 'convection': '対流雲・雷', 'low': '霧・低い雲・低層の風'}
SHEAR_KT, ICING_C = 12, (-20, 0)  # kt per 1,000 ft that point to turbulence; where supercooled water is likely
WEST, EAST = 25, 5  # degrees of longitude beside the route in which a trough still matters; a ridge does on both sides
AXIS_DEG = 1  # how well the axis of a jet is known, in degrees of latitude


def fact(document, fid):
    return next((f for f in document['facts'] if f['id'] == fid and f['available']), None)


def lies(line, route):
    """(degrees of latitude, words): how a line from west to east lies to the route, or None when it does not reach there."""
    across = [(-lon, lat) for lat, lon in line]  # lon_at() wants its first figure to fall
    gaps = [(p[0] - lat, p) for p in route if (lat := synoptic.lon_at(across, -p[1])) is not None]
    if not gaps:
        return None
    close, point = min(gaps, key=lambda g: abs(g[0]))
    if min(g for g, _ in gaps) < 0 < max(g for g, _ in gaps):
        return 0, f'{surface.place(*point)}で経路を横切る見込みです'
    return abs(close), '経路のほぼ真上にある見込みです' if abs(close) <= AXIS_DEG else f"経路の{'南' if close > 0 else '北'}側、約{10 * round(abs(close) * 6)}NMにある見込みです"


def jet(axes, route):
    """How the nearest jet stream lies to the route."""
    found = [(at, axis) for axis in axes if (at := lies(axis['line'], route))]
    if not found:
        return '300hPaで80kt以上のジェット気流の軸は、経路の近くに現れていません。'
    (_, where), axis = min(found, key=lambda f: f[0][0])
    return f"300hPaのジェット気流の軸は、最大約{axis['max_kt']}ktで、{where}。"


def cold(lines, route):
    """Where the edge of the cold air lies at each level: the nearest line of equal temperature."""
    out = []
    for level in (500, 850):
        found = [(at, c) for c in lines if c['level'] == level and (at := lies(c['line'], route))]
        if found:
            (_, where), c = min(found, key=lambda f: f[0][0])
            out.append(f"{level}hPaの{c['temp_c']}℃の線は、{where}。")
    return [*out, '線の北側ほど、冷たい空気です。'] if out else []


def moist(document):
    """The parts of the route under moist air at 700 hPa, where JMA's charts are shaded."""
    profile = fact(document, 'upper')
    seen = [(p['fraction'], l['temp_c'] - upper.dew_point(l['temp_c'], l['rh']) < synoptic.MOIST_C) for p in (profile or {}).get('points', []) for l in p['levels'] if l['hpa'] == 700]
    if len(seen) < 2:
        return []
    spans, whole = [], document['distance_nm']
    for i, (f, wet) in enumerate(seen):
        if wet and i and seen[i - 1][1]:
            spans[-1][1] = f
        elif wet:
            spans.append([f, f])
    miles = lambda f: 10 * round(f * whole / 10)
    where = ['経路の全体' if a == 0 and b == 1 else f'出発地から約{miles(a):,}NMの付近' if a == b else f'出発地から約{miles(a):,}〜{miles(b):,}NMの区間' for a, b in spans]
    return [f'700hPaの湿った域（気温と露点の差が{synoptic.MOIST_C}℃未満）は、' + (f"{'と'.join(where)}にかかる見込みです。" if spans else '経路にかからない見込みです。')]


def trough(lines, route, name='気圧の谷', east=EAST):
    """The trough, or the ridge, nearest to the route, where it lies at the latitude of the route."""
    lats, lons = sorted(p[0] for p in route), [p[1] for p in route]
    found = []
    for t in lines:
        ends = t['line'][-1][0], t['line'][0][0]
        lat = max(ends[0], min(ends[1], lats[len(lats) // 2]))
        lon = synoptic.lon_at(t['line'], lat)
        if lon is not None and min(lons) - WEST <= lon <= max(lons) + east:
            found.append((max(0, min(lons) - lon, lon - max(lons)), lat, lon, t))
    if not found:
        return f'500hPaの{name}は、経路の近くにはっきり現れていません。'
    _, lat, lon, t = min(found, key=lambda f: f[:3])
    speed = t.get('east_kt')
    return f"500hPaの{name}は、{surface.place(lat, lon)}" + ('にある見込みです。' if speed is None else f'を通り、東へ約{speed}ktで進む見込みです。' if speed >= 3 else 'を通り、ほとんど動かない見込みです。')


def aloft(document):
    """The pattern above the route from the numerical forecast, in sentences."""
    pattern, route = fact(document, 'pattern'), geo.densify([tuple(p) for p in document['corners']], 50)
    if not pattern:
        return []
    last = pattern['times'][-1]
    return [f"{last['time_jst']}の数値予報からの計算です。", jet(last['jets'], route), trough(last['troughs'], route), trough(last['ridges'], route, '気圧の尾根', WEST)]


def air(document):
    """The cold and the moist air on the route from the numerical forecast, in sentences."""
    pattern, route, out = fact(document, 'pattern'), geo.densify([tuple(p) for p in document['corners']], 50), []
    along = pattern['along'] if pattern else []
    if pattern:
        out += cold(pattern['times'][-1].get('cold', []), route)
    if along:
        temps, change = sorted(p['t500_c'] for p in along), max((p['t500_change_12h'] for p in along), key=abs)
        out.append(f"経路の500hPaの気温は、{f'{temps[0]}℃' if temps[0] == temps[-1] else f'{temps[0]}℃から{temps[-1]}℃'}の見込みです。" + (f"12時間で、最大{abs(change):g}℃{'下がる' if change < 0 else '上がる'}見込みです。" if abs(change) >= 1 else ''))
    return out + moist(document)


def turbulence(points):
    base, top, shear = max(((l['base_ft'], l['top_ft'], l['shear_kt']) for p in points for l in p['layers']), key=lambda l: l[2], default=(0, 0, 0))
    said = f'{feet(base)}から{feet(top)}で、鉛直シアーが最大{shear:g}kt/1,000ftとなる見込みです。乱気流の可能性の目安を超えています。' if shear >= SHEAR_KT else f'鉛直シアーが最大{shear:g}kt/1,000ftで、乱気流の可能性の目安の{SHEAR_KT}kt/1,000ftを下回る見込みです。薄い層の強いシアーは数値予報に現れないため、悪天予想図の範囲も確かめてください。'
    clouds = [p['cloud_base_ft'] for p in points if p.get('cloud_base_ft')]
    return said + (f'約{feet(min(clouds))}の中層雲の雲底では、乱気流が起こりやすい条件となる見込みです。' if clouds else '')


def icing(points):
    wet = [l['ft'] for p in points for l in p['levels'] if ICING_C[0] <= l['temp_c'] <= ICING_C[1] and l['rh'] >= upper.CLOUD_RH]
    if not wet:
        return '気温が0℃から-20℃で湿った層は、数値予報に現れていません。着氷がないことの保証ではありません。'
    low, high = feet(round(min(wet), -2)), feet(round(max(wet), -2))
    return f"気温が0℃から-20℃で湿った層が、{f'約{low}付近' if low == high else f'約{low}から{high}'}にある見込みです。雲の中では、着氷の可能性があります。"


def convection(points, ground):
    lowest = min((p['showalter'] for p in points if p.get('showalter') is not None), default=None)
    shaky = [a['name'] for a in ground if synoptic.unstable(a)]
    said = '' if lowest is None else f'ショワルター安定指数は、経路で最低{lowest:g}の見込みです。' + ('0以下で、対流雲が発達しやすい状態となる見込みです。' if lowest <= 0 else '')
    return said + (f"{'と'.join(shaky)}は、大気の状態が不安定となる見込みです。" if shaky else '')


def low(ground):
    if not ground:
        return ''
    foggy = [a['name'] for a in ground if synoptic.foggy(a)]
    capped = [a['name'] for a in ground if a.get('inversions')]
    return (f"{'と'.join(foggy)}は、霧の出やすい気温・湿り・風となる見込みです。" if foggy else '予定時刻に、霧の出やすい条件は、数値予報に現れていません。') + (f"{'と'.join(capped)}の低い所に、逆転層ができる見込みです。" if capped else '')


def hazards(document):
    """{part: words} from the numerical forecast, for the parts it says something about. The way back is told where it differs, by its own chapter."""
    profile, near = fact(document, 'upper'), (fact(document, 'ground') or {}).get('airports', [])
    near = list({a['name']: a for a in near}.values())
    points = profile['points'] if profile else []
    found = {'turbulence': turbulence(points) if points else '', 'icing': icing(points) if points else '', 'convection': convection(points, near), 'low': low(near)}
    return {k: v for k, v in found.items() if v}


def opening(text, most=1):
    """The first sentences of a part of the study."""
    return ''.join([s for s in re.split(r'(?<=。)', text.strip()) if s.strip()][:most])


def told(document):
    """{'overview', 'aloft': [sentences], 'aloft_notes', 'air', 'air_notes', 'hazards': {part: (opening, whole text)}, 'hazard_notes'}: what there is to tell of the two chapters."""
    study = document['result'].get('study') or {}
    text = lambda key: ((study.get(key) or {}).get('text') or '').strip()
    computed, above, masses = hazards(document), aloft(document), air(document)
    parts = {k: (opening(text(k)), text(k)) if text(k) else (computed[k], computed[k]) for k in HAZARDS if text(k) or k in computed}
    written, more = ([text(k) for k in keys if text(k)] for keys in (ALOFT, AIR))
    first = [opening(text(k), 2 if k == 'trough' else 1) for k in ALOFT if text(k)]  # the ridge comes after the trough
    return {'overview': opening(study.get('overview') or '', 2), 'aloft': first or above, 'aloft_notes': written and written + above, 'air': [opening(t) for t in more] or masses, 'air_notes': more and more + masses,
            'hazards': parts, 'hazard_notes': [f'{HAZARDS[k]}: {t}' for k, (_, t) in parts.items() if text(k)] + ([f"確からしさ: {text('agreement')}"] if text('agreement') else []),
            'sure': opening(text('agreement'))}


def pictures(document):
    """(charts of the pattern aloft, charts of the cold and the moist air), at most two each: the close-ups, with the lines drawn on them."""
    charts = [c for c in document['charts'] if c['available']]
    close = {n['id']: {**c, 'name': n['name'], 'file': n.get('marked') or n['file']} for c in charts for n in c.get('near') or []}
    whole = {c['id']: c for c in charts}
    first = lambda *ids: next((found[i] for i in ids for found in (close, whole) if i in found), None)
    kept = lambda *found: [c for c in found if c]
    return (kept(first('chart:upper-300/1', 'chart:upper-300'), first('chart:forecast-vorticity/1', 'chart:upper-300/2', 'chart:forecast-vorticity')),
            kept(first('chart:forecast-500/1', 'chart:upper-850/1'), first('chart:forecast-500/2', 'chart:upper-850/2')) or kept(first('chart:forecast-500', 'chart:upper-850')))


def hazard_chart(document):
    """The chart of hazards to show: the one for the levels of the flight."""
    charts = [c for c in document['charts'] if c['available']]
    return next((c for want in ('chart:sigwx', 'chart:low-', 'chart:elements', 'chart:section') for c in charts if c['id'].startswith(want)), None)
