"""JMA's surface chart for a flight: the highs and lows, the fronts, the spacing of the isobars, and what changes until the forecast chart.

JMA draws the chart on its website from an XML message that it also publishes, so nothing has to be read off the picture. The file
name of the picture tells the message. Only the analysis says how a system moves; the forecast charts give position and pressure.

Only the systems that matter to the flight are kept. The chart covers all of East Asia, and a centre far away explains nothing
about the weather on the route. The limits below are CAVOK's own guide, not an official one.
"""
import datetime as dt
import json
import logging
import math
import re
import unicodedata
import urllib.error
import xml.etree.ElementTree as ET

from . import geo, surface, taf, units
from .surface import COMPASS, NEAR_KM, bearing, compass

LISTING = 'https://www.jma.go.jp/bosai/weather_map/data/list.json'
XML = 'https://www.data.jma.go.jp/developer/xml/'
PRODUCTS = {'now': ('VZSA50', 0), 'ft24': ('VZSF50', 24), 'ft48': ('VZSF51', 48)}
KINDS = ('低気圧', '高気圧', '台風', '熱帯低気圧')
SHOWN = 3  # systems told in the video, the nearest first
CLOSE_KM = 500  # a centre this near at the time of the flight matters by itself
TYPHOON_KM = 800  # 超大型の台風: strong winds reach 800 km or more
REACH_KM = 1000  # up to here it matters when a closed isobar around it or its front reaches the route; farther away never
FRONT_KM = 200  # how near the front of a farther low has to come to the route
CARRY = 24 * 3600  # a centre is carried on with its movement for no longer than this
STAMP = '%Y%m%d%H%M%S'


def fetch(url):
    from . import charts  # charts needs flight, which needs this module
    return charts.http_get(url)[0]


def message(name, product, get):
    """The XML message a chart was drawn from. Both carry nearly the same time; the feed of the last hours tells where they differ."""
    made = dt.datetime.strptime(name[:14], STAMP)
    for late in (0, 1):
        try:
            return get(f'{XML}data/{made + dt.timedelta(seconds=late):{STAMP}}_0_{product}_010000.xml')
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    listed = set(re.findall(rf'data/(\d{{14}})_0_{product}_010000\.xml', get(XML + 'feed/regular.xml').decode()))
    found = min(listed, key=lambda t: abs(dt.datetime.strptime(t, STAMP) - made), default=None)
    if not found or abs(dt.datetime.strptime(found, STAMP) - made) > dt.timedelta(minutes=2):
        raise ValueError('no message for this chart')
    return get(f'{XML}data/{found}_0_{product}_010000.xml')


def moving(centre):
    """{'toward', 'speed_kt', 'moving'}: moving is the words for it, None where the chart says nothing."""
    text = lambda e: (e.text or '').strip() if e is not None else ''
    direction, speeds = text(centre.find('{*}Direction')), {s.get('unit'): s for s in centre.findall('{*}Speed')}
    knots, said = text(speeds.get('ノット')), unicodedata.normalize('NFKC', speeds['km/h'].get('description') or '') if 'km/h' in speeds else ''
    toward = compass(float(direction)) if direction else None
    if toward and knots:
        return {'toward': toward, 'speed_kt': int(knots), 'moving': f'{toward}へ{int(knots)}kt'}
    slow = said if said and not re.search(r'\d', said) else None  # ゆっくり or ほとんど停滞
    return {'toward': toward, 'speed_kt': None, 'moving': f'{toward}へ{slow}' if toward and slow else slow or (f'{toward}へ（速度の記載なし）' if toward else None)}


def line(part):
    return [(float(a), float(b)) for a, b in re.findall(r'([+-][\d.]+)([+-][\d.]+)', part.findtext('.//{*}Line') or '')]


def carried(at, system, seconds):
    """A point moved on as the system moves; as it is when the chart gives no speed."""
    if not system['speed_kt'] or not system['toward'] or not seconds:
        return at
    way, nm = math.radians(COMPASS.index(system['toward']) * 22.5), system['speed_kt'] * seconds / 3600
    return at[0] + nm * math.cos(way) / 60, at[1] + nm * math.sin(way) / 60 / max(0.1, math.cos(math.radians(at[0])))


def matters(system, when, ways, rings, fronts):
    """Why a system matters to the flight, in words, or None. ways: [(route, middle time)]; rings: closed isobars; fronts: the lines that extend from it."""
    centre, found = (system['lat'], system['lon']), []
    for route, middle in ways:
        ahead = max(0, min(CARRY, middle - when))
        km = min(geo.distance_km(p, carried(centre, system, ahead)) for p in route)
        if km <= (TYPHOON_KM if system['kind'] in ('台風', '熱帯低気圧') else CLOSE_KM):
            found.append((0, km, '経路のすぐ近く' if km < NEAR_KM else f'経路から約{units.miles(km, 10)}'))
        elif km <= REACH_KM:
            here = [carried(p, system, -ahead) for p in route]  # the same as moving every line of the chart, but shorter
            if any(geo.inside(centre, ring) and any(geo.inside(p, ring) for p in here) for ring in rings):
                found.append((1, km, '経路が、この中心を囲む等圧線の中に入る'))
            elif '低気圧' in system['kind'] and any(min(geo.distance_km(p, q) for p in here for q in front[::4] + front[-1:]) <= FRONT_KM for front in fronts):
                found.append((1, km, 'この低気圧の前線が、経路の近くにかかる'))
    return min(found)[2] if found else None


def read(raw, ways):
    """One message, with every centre, front and isobar: {'time', 'time_jst', 'forecast', 'systems', 'fronts', 'isobars'}. A system that matters to the flight has 'why'."""
    root = ET.fromstring(raw)
    if root.findtext('{*}Control/{*}Status') != '通常':
        raise ValueError('not an ordinary message')
    info = root.find('{*}Body/{*}MeteorologicalInfos/{*}MeteorologicalInfo')
    when, systems = info.find('{*}DateTime'), []
    t = int(dt.datetime.fromisoformat(when.text).timestamp())
    parts, route = info.findall('{*}Item/{*}Kind/{*}Property'), [p for points, _ in ways for p in points]
    lines = [(part.findtext('{*}Type') or '', line(part), (part.findtext('.//{*}Pressure') or '').strip()) for part in parts]
    rings = [points for kind, points, _ in lines if kind == '等圧線' and len(points) > 8 and geo.distance_km(points[0], points[-1]) < 60]
    for part in parts:
        kind, centre = part.findtext('{*}Type'), part.find('{*}CenterPart')
        if kind not in KINDS or centre is None:
            continue
        lat, lon = (float(v) for v in re.match(r'([+-][\d.]+)([+-][\d.]+)', centre.findtext('{*}Coordinate')).groups())
        km, close = min((geo.distance_km(p, (lat, lon)), p) for p in route)
        pressure = (centre.findtext('{*}Pressure') or '').strip()
        where = '経路の近く' if km < NEAR_KM else f'経路の{compass(bearing(close, (lat, lon)), 8)}約{units.miles(km, 10)}'
        systems.append({'kind': kind, 'pressure_hpa': int(pressure) if pressure else None, 'lat': round(lat, 1), 'lon': round(lon, 1), 'area': surface.place(lat, lon), 'km': round(km), 'distance_nm': round(km / geo.KM_PER_NM), 'where': where, **moving(centre)})
    systems.sort(key=lambda s: s['km'])
    fronts = [{'kind': kind, 'points': points} for kind, points, _ in lines if '前線' in kind and len(points) > 1]
    lows = [i for i, s in enumerate(systems) if '低気圧' in s['kind']]
    for front, owner in zip(fronts, surface.owners([f['points'] for f in fronts], [(systems[i]['lat'], systems[i]['lon']) for i in lows])):
        front.update(owner=None if owner is None else lows[owner], **surface.lies(front['points'], ways, called(ways)))
    for i, system in enumerate(systems):
        system['why'] = matters(system, t, ways, rings, [f['points'] for f in fronts if f['owner'] == i])
    return {'time': t, 'time_jst': taf.label(t), 'forecast': when.get('type') != '実況', 'systems': systems, 'fronts': sorted(fronts, key=lambda f: f['km']),
            'isobars': [(float(hpa), points) for kind, points, hpa in lines if kind == '等圧線' and hpa and points]}


def called(ways):
    return ['往路の', '復路の'] if len(ways) > 1 else ['']


def change(now, ahead, ways):
    """What becomes of the centres, the fronts and the isobars near the route from the analysis to a forecast chart."""
    hours = (ahead['time'] - now['time']) / 3600
    if hours <= 0:
        return None
    centres = surface.same_centres(now['systems'], ahead['systems'], hours, carried)
    fronts = surface.same_fronts(now['fronts'], ahead['fronts'], hours, centres)
    places = surface.gradients(ways, called(ways))
    become = [(a, ahead['systems'][centres[i]] if i in centres else None) for i, a in enumerate(now['systems'])] + [(None, b) for j, b in enumerate(ahead['systems']) if j not in centres.values()]
    moved = [(a, ahead['fronts'][fronts[i]] if i in fronts else None) for i, a in enumerate(now['fronts'])] + [(None, b) for j, b in enumerate(ahead['fronts']) if j not in fronts.values()]
    found = [surface.front_change(a, b, places, hours) for a, b in moved if min(f['km'] for f in (a, b) if f) <= surface.FRONT_KM or a and b and surface.passes(a['points'], b['points'], places)]
    return {'to': ahead['time'], 'to_jst': ahead['time_jst'], 'hours': round(hours), 'systems': [surface.centre_change(a, b, hours) for a, b in become if a and a['why'] or b and b['why']],
            'fronts': found, 'gradient': [c for a, b in zip(now['gradient'], ahead['gradient']) if (c := surface.spacing_change(a, b, hours))]}


def shown(chart):
    """A chart as the document keeps it: only what matters to the flight, without the lines."""
    kept = [{k: v for k, v in s.items() if k != 'km'} for s in chart['systems'] if s['why']]
    fronts = []
    for f in chart['fronts']:
        if f['km'] <= surface.FRONT_KM:
            low = None if f['owner'] is None else chart['systems'][f['owner']]
            fronts.append({k: f[k] for k in ('kind', 'distance_nm', 'where', 'area')} | {'low': None if not low else f"{low['area']}の{low['kind']}" if low['why'] else '遠方の低気圧'})
    return {**{k: chart[k] for k in ('time', 'time_jst', 'forecast', 'gradient', 'narrowest')}, 'systems': kept, 'left_out': len(chart['systems']) - len(kept), 'fronts': fronts}


def fact(ways, get=None):
    """The latest analysis, the forecast chart nearest to the flight, and what changes between them. ways: [(the points of the route, the time of its middle)]."""
    out = {'id': 'pressure', 'type': '地上天気図の解析', 'raw': None}
    get = get or fetch
    try:
        listing = json.loads(get(LISTING))['near']
        made = {}
        for key, (product, ahead) in PRODUCTS.items():
            if names := listing.get(key):
                base = dt.datetime.strptime(re.match(r'\d{14}_0_Z__C_010000_(\d{14})_', names[-1])[1], STAMP).replace(tzinfo=dt.timezone.utc).timestamp()
                made[key] = (base + ahead * 3600, names[-1], product)
        later = [k for k in made if k != 'now' and ('now' not in made or made[k][0] > made['now'][0])]
        nearest = {min(later, key=lambda k: abs(made[k][0] - m)) for _, m in ways} if later else set()
        found = [read(message(made[k][1], made[k][2], get), ways) for k in PRODUCTS if k in made and (k == 'now' or k in nearest)]
        if not found:
            raise ValueError('no chart')
        for chart in found:
            chart['gradient'] = [{'at': name, **(surface.spacing(p, chart['isobars']) or {})} for name, p in surface.gradients(ways, called(ways))]
            chart['narrowest'] = surface.narrowest(ways, chart['isobars'], called(ways))
        changes = [] if found[0]['forecast'] else [c for ahead in found[1:] if (c := change(found[0], ahead, ways))]
    except Exception as exc:  # the briefing goes on without this fact and says so
        logging.warning('the surface chart failed: %s', type(exc).__name__)
        return {**out, 'available': False, 'note': '地上天気図の高気圧・低気圧、前線、等圧線のデータを、取得できていません。'}
    return {**out, 'available': True, 'charts': [shown(c) for c in found], 'changes': changes,
            'note': '気象庁防災情報XML（地上実況図・地上予想図）の値と、その線からの計算です。移動は実況図の時刻のもので、予想図には移動の記載がありません。海域と地域の名前（area）は気象庁の予報用語、位置（where）は経路のいちばん近い所から見た方角と距離です。'
                    '飛行に影響する中心だけを選び（whyが理由）、遠い中心（left_outが件数）は省いています。前線は経路から約270NM以内のものです。等圧線の間隔（interval_km）は4hPaごとの間隔、地衡風（geostrophic_kt）はその傾きから求めた、地面の摩擦が効かない高さの風の目安で、地上の風ではありません。'
                    '実況図と予想図の中心や前線の対応（changes）、選ぶ範囲、間隔の計算はCAVOKの推定で、気象庁の発表ではありません。'}


def told(document, count=SHOWN, ahead=SHOWN):
    """Sentences for the video, as [(the chart, its sentences)]: the centres (count), the fronts and the isobars now, then what changes until the forecast chart (ahead)."""
    held = next((f for f in document['facts'] if f['id'] == 'pressure' and f['available']), None)
    charts, changes, out = held['charts'] if held else [], {c['to']: c for c in (held or {}).get('changes', [])}, []
    spacing = []
    for chart in charts:
        said, most = [], ahead if chart['forecast'] else count
        name = f"{chart['time_jst']}の{'予想図' if chart['forecast'] else '地上天気図'}では、"
        if change := changes.get(chart.get('time')):
            steepest = max(change['gradient'], key=lambda g: abs(math.log(g['to_km'] / g['from_km'])), default=None)
            texts = [s['text'] for s in change['systems'][:most]] + [f['text'] for f in change['fronts'][:max(1, most - 1)]] + ([steepest['text']] if steepest and most > 1 else [])
            out.append((chart, [f"{chart['time_jst']}の予想図までの変化です。", *texts] if texts else [f'{name}経路の近くに、高気圧と低気圧の中心と前線はない見込みです。']))
            continue
        for s in chart['systems'][:most]:
            what = (f"中心の気圧が{s['pressure_hpa']}hPaの" if s['pressure_hpa'] else '') + s['kind']
            if chart['forecast']:
                said.append(f"{name}{s['area']}に、{what}がある見込みです。")
                name = ''
                continue
            how = {None: 'があります', 'ほとんど停滞': 'があり、ほとんど停滞しています'}.get(s['moving'], f"があり、{s['moving']}{'で' if s['speed_kt'] else ''}進んでいます")
            said.append(f"{name}{'経路に近い' if s.get('where') == '経路の近く' else ''}{s['area']}に、{what}{how}。")
            name = ''
        if not chart['systems']:
            said.append(f"{name}この飛行に影響する範囲に、高気圧と低気圧の中心は{'ない見込みです' if chart['forecast'] else 'ありません'}。")
        for f in chart.get('fronts', [])[:max(1, most - 1)]:
            crosses = f['where'].startswith('経路を横切る')
            where = ('経路を横切る' if crosses else f['where'] + 'にある') + '見込みです' if chart['forecast'] else '経路を横切っています' if crosses else f['where'] + 'にあります'
            said.append(f"{f['low'] + 'から伸びる' if f['low'] else ''}{f['kind']}が、{where}。")
        if (close := chart.get('narrowest')) and close['interval_km']:
            spacing.append(f"等圧線の間隔は{close['at']}で最も狭く、約{close['interval_km']}km{'の見込み' if chart['forecast'] else ''}です。"
                           + (f"この気圧の傾きに見合う上空の風は、約{close['geostrophic_kt']}ktの見込みです。" if chart['forecast'] and close['geostrophic_kt'] else ''))  # an analysis is told without what follows from it
        if most > 1:
            said, spacing = said + spacing, []
        out.append((chart, said))
    if spacing and out:  # a short video tells what changes first, and this when there is room
        out[-1][1].append(spacing[0])
    return out
