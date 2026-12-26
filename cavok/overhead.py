"""What the analysis of the upper air and of the hazards (上空と悪天の解析) says in a video.

The words of the AI's study come first: the opening sentence of each part, and the whole part for the AI that words the
script. What a document has no study of is told from the numerical forecast that upper.py and synoptic.py worked out.
"""
import re

from . import geo, surface, synoptic, upper
from .flight import feet

ALOFT = ('jet', 'trough', 'thermal', 'moisture', 'change')  # the parts of a study that go with the pattern aloft
HAZARDS = {'turbulence': '乱気流', 'icing': '着氷', 'convection': '対流雲・雷', 'low': '霧・低い雲・低層の風'}
SHEAR_KT, ICING_C = 12, (-20, 0)  # kt per 1,000 ft that point to turbulence; where supercooled water is likely
WEST, EAST = 25, 5  # degrees of longitude beside the route in which a trough still matters
AXIS_DEG = 1  # how well the axis of a jet is known, in degrees of latitude


def fact(document, fid):
    return next((f for f in document['facts'] if f['id'] == fid and f['available']), None)


def jet(axes, route):
    """How the nearest jet stream lies to the route."""
    best = None
    for axis in axes:
        across = [(-lon, lat) for lat, lon in axis['line']]  # lon_at() wants its first figure to fall
        gaps = [(p[0] - lat, p) for p in route if (lat := synoptic.lon_at(across, -p[1])) is not None]
        if gaps and (best is None or min(abs(g) for g, _ in gaps) < min(abs(g) for g, _ in best[1])):
            best = axis, gaps
    if not best:
        return '300hPaで80kt以上のジェット気流の軸は、経路の近くに現れていません。'
    axis, gaps = best
    close, point = min(gaps, key=lambda g: abs(g[0]))
    crossed = min(g for g, _ in gaps) < 0 < max(g for g, _ in gaps)
    where = '経路を横切ります' if crossed else '経路のほぼ真上にあります' if abs(close) <= AXIS_DEG else f"経路の{'南' if close > 0 else '北'}側、約{10 * round(abs(close) * 6)}NMにあります"
    return f"300hPaのジェット気流の軸は、最大約{axis['max_kt']}ktで、{surface.place(*point) + 'で' if crossed else ''}{where}。"


def trough(lines, route):
    """The trough nearest to the route, where it lies at the latitude of the route."""
    lats, lons = sorted(p[0] for p in route), [p[1] for p in route]
    found = []
    for t in lines:
        ends = t['line'][-1][0], t['line'][0][0]
        lat = max(ends[0], min(ends[1], lats[len(lats) // 2]))
        lon = synoptic.lon_at(t['line'], lat)
        if lon is not None and min(lons) - WEST <= lon <= max(lons) + EAST:
            found.append((max(0, min(lons) - lon, lon - max(lons)), lat, lon, t))
    if not found:
        return '500hPaの気圧の谷は、経路の近くにはっきり現れていません。'
    _, lat, lon, t = min(found, key=lambda f: f[:3])
    speed = t.get('east_kt')
    return f"500hPaの気圧の谷は、{surface.place(lat, lon)}を通り、" + ('あります。' if speed is None else f'東へ約{speed}ktで進んでいます。' if speed >= 3 else 'ほとんど動いていません。')


def aloft(document):
    """The pattern above the route from the numerical forecast, in sentences."""
    pattern, route = fact(document, 'pattern'), geo.densify([tuple(p) for p in document['corners']], 50)
    if not pattern:
        return []
    last, along = pattern['times'][-1], pattern['along']
    out = [f"{last['time_jst']}の数値予報からの計算です。", jet(last['jets'], route), trough(last['troughs'], route)]
    if along:
        temps, change = sorted(p['t500_c'] for p in along), max((p['t500_change_12h'] for p in along), key=abs)
        out.append(f"経路の500hPaの気温は、{f'{temps[0]}℃' if temps[0] == temps[-1] else f'{temps[0]}℃から{temps[-1]}℃'}です。" + (f"12時間で、最大{abs(change):g}℃{'下がります' if change < 0 else '上がります'}。" if abs(change) >= 1 else ''))
    return out


def turbulence(points):
    base, top, shear = max(((l['base_ft'], l['top_ft'], l['shear_kt']) for p in points for l in p['layers']), key=lambda l: l[2], default=(0, 0, 0))
    said = f'{feet(base)}から{feet(top)}で、鉛直シアーが最大{shear:g}kt/1,000ftです。乱気流の可能性の目安を超えています。' if shear >= SHEAR_KT else f'鉛直シアーが最大{shear:g}kt/1,000ftで、乱気流の可能性の目安の{SHEAR_KT}kt/1,000ftを下回ります。薄い層の強いシアーは数値予報に現れないため、悪天予想図の範囲も確かめてください。'
    clouds = [p['cloud_base_ft'] for p in points if p.get('cloud_base_ft')]
    return said + (f'約{feet(min(clouds))}の中層雲の雲底では、乱気流が起こりやすい条件です。' if clouds else '')


def icing(points):
    wet = [l['ft'] for p in points for l in p['levels'] if ICING_C[0] <= l['temp_c'] <= ICING_C[1] and l['rh'] >= upper.CLOUD_RH]
    if not wet:
        return '気温が0℃から-20℃で湿った層は、数値予報に現れていません。着氷がないことの保証ではありません。'
    low, high = feet(round(min(wet), -2)), feet(round(max(wet), -2))
    return f"気温が0℃から-20℃で湿った層が、{f'約{low}付近' if low == high else f'約{low}から{high}'}にあります。雲の中では、着氷の可能性があります。"


def convection(points, ground):
    lowest = min((p['showalter'] for p in points if p.get('showalter') is not None), default=None)
    shaky = [a['name'] for a in ground if synoptic.unstable(a)]
    said = '' if lowest is None else f'ショワルター安定指数は、経路で最低{lowest:g}です。' + ('0以下で、対流雲が発達しやすい状態です。' if lowest <= 0 else '')
    return said + (f"{'と'.join(shaky)}は、大気の状態が不安定の予想です。" if shaky else '')


def low(ground):
    if not ground:
        return ''
    foggy = [a['name'] for a in ground if synoptic.foggy(a)]
    capped = [a['name'] for a in ground if a.get('inversions')]
    return (f"{'と'.join(foggy)}は、霧の出やすい気温・湿り・風の予想です。" if foggy else '予定時刻に、霧の出やすい条件は、数値予報に現れていません。') + (f"{'と'.join(capped)}の低い所に、逆転層があります。" if capped else '')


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
    """{'overview', 'aloft': [sentences], 'aloft_notes', 'hazards': {part: (opening, whole text)}, 'hazard_notes'}: what there is to tell of the two chapters."""
    study = document['result'].get('study') or {}
    text = lambda key: ((study.get(key) or {}).get('text') or '').strip()
    computed, above = hazards(document), aloft(document)
    parts = {k: (opening(text(k)), text(k)) if text(k) else (computed[k], computed[k]) for k in HAZARDS if text(k) or k in computed}
    written = [text(k) for k in ALOFT if text(k)]
    return {'overview': opening(study.get('overview') or '', 2), 'aloft': [opening(t) for t in written] or above, 'aloft_notes': written and written + above,
            'hazards': parts, 'hazard_notes': [f'{HAZARDS[k]}: {t}' for k, (_, t) in parts.items() if text(k)] + ([f"確からしさ: {text('agreement')}"] if text('agreement') else []),
            'sure': opening(text('agreement'))}


def pictures(document):
    """At most two charts of the pattern aloft: the close-ups of the jet stream and of the troughs, with the lines drawn on them."""
    charts = [c for c in document['charts'] if c['available']]
    close = {n['id']: {**c, 'name': n['name'], 'file': n.get('marked') or n['file']} for c in charts for n in c.get('near') or []}
    whole = {c['id']: c for c in charts}
    first = lambda *ids: next((found[i] for i in ids for found in (close, whole) if i in found), None)
    pair = first('chart:upper-300/1', 'chart:upper-300'), first('chart:forecast-vorticity/1', 'chart:upper-300/2', 'chart:forecast-500/1', 'chart:forecast-vorticity', 'chart:forecast-500')
    return [c for c in pair if c]


def hazard_chart(document):
    """The chart of hazards to show: the one for the levels of the flight."""
    charts = [c for c in document['charts'] if c['available']]
    return next((c for want in ('chart:sigwx', 'chart:low-', 'chart:elements', 'chart:section') for c in charts if c['id'].startswith(want)), None)
