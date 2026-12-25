"""The highs and lows of JMA's surface chart: central pressure, where they lie and which way they move.

JMA draws the chart on its website from an XML message that it also publishes, so nothing has to be read off the picture. The file
name of the picture tells the message. Only the analysis says how a system moves; the forecast charts give position and pressure.
"""
import datetime as dt
import json
import logging
import math
import re
import unicodedata
import urllib.error
import xml.etree.ElementTree as ET

from . import geo, taf, waters

LISTING = 'https://www.jma.go.jp/bosai/weather_map/data/list.json'
XML = 'https://www.data.jma.go.jp/developer/xml/'
PRODUCTS = {'now': ('VZSA50', 0), 'ft24': ('VZSF50', 24), 'ft48': ('VZSF51', 48)}
KINDS = ('低気圧', '高気圧', '台風', '熱帯低気圧')
COMPASS = '北 北北東 北東 東北東 東 東南東 南東 南南東 南 南南西 南西 西南西 西 西北西 北西 北北西'.split()
NEAR_KM = 150  # nearer than this a direction from the route says little
SHOWN = 3  # systems told in the video, the nearest first
STAMP = '%Y%m%d%H%M%S'


def fetch(url):
    from . import charts  # charts needs flight, which needs this module
    return charts.http_get(url)[0]


def compass(degrees, points=16):
    return COMPASS[round(degrees / (360 / points)) % points * (16 // points)]


def bearing(a, b):
    la1, la2, d = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    return math.degrees(math.atan2(math.sin(d) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(d))) % 360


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


def read(raw, route):
    """{'time', 'time_jst', 'forecast', 'systems'} of one message, the systems nearest to the route first."""
    root = ET.fromstring(raw)
    if root.findtext('{*}Control/{*}Status') != '通常':
        raise ValueError('not an ordinary message')
    info = root.find('{*}Body/{*}MeteorologicalInfos/{*}MeteorologicalInfo')
    when, systems = info.find('{*}DateTime'), []
    for part in info.iterfind('{*}Item/{*}Kind/{*}Property'):
        kind, centre = part.findtext('{*}Type'), part.find('{*}CenterPart')
        if kind not in KINDS or centre is None:
            continue
        lat, lon = (float(v) for v in re.match(r'([+-][\d.]+)([+-][\d.]+)', centre.findtext('{*}Coordinate')).groups())
        km, close = min((geo.distance_km(p, (lat, lon)), p) for p in route)
        pressure = (centre.findtext('{*}Pressure') or '').strip()
        where = '経路の近く' if km < NEAR_KM else f'経路の{compass(bearing(close, (lat, lon)), 8)}約{round(km, -2):,.0f}km'
        area = waters.name(lat, lon) or f"{'北緯' if lat >= 0 else '南緯'}{abs(round(lat))}°・{'東経' if lon >= 0 else '西経'}{abs(round(lon))}°付近"
        systems.append({'kind': kind, 'pressure_hpa': int(pressure) if pressure else None, 'lat': round(lat, 1), 'lon': round(lon, 1), 'area': area, 'km': round(km), 'where': where, **moving(centre)})
    t = int(dt.datetime.fromisoformat(when.text).timestamp())
    return {'time': t, 'time_jst': taf.label(t), 'forecast': when.get('type') != '実況', 'systems': sorted(systems, key=lambda s: s['km'])}


def fact(route, middles, get=None):
    """The latest analysis, and the forecast chart where one is nearer to the flight. route: its points; middles: the middle of each way."""
    out = {'id': 'pressure', 'type': '地上天気図の高気圧・低気圧', 'raw': None}
    get = get or fetch
    try:
        listing = json.loads(get(LISTING))['near']
        made = {}
        for key, (product, ahead) in PRODUCTS.items():
            if names := listing.get(key):
                base = dt.datetime.strptime(re.match(r'\d{14}_0_Z__C_010000_(\d{14})_', names[-1])[1], STAMP).replace(tzinfo=dt.timezone.utc).timestamp()
                made[key] = (base + ahead * 3600, names[-1], product)
        nearest = {min(made, key=lambda k: abs(made[k][0] - m)) for m in middles}
        found = [read(message(made[k][1], made[k][2], get), route) for k in PRODUCTS if k in made and (k == 'now' or k in nearest)]
    except Exception as exc:  # the briefing goes on without this fact and says so
        logging.warning('highs and lows failed: %s', type(exc).__name__)
        return {**out, 'available': False, 'note': '地上天気図の高気圧・低気圧の気圧と動きを、取得できていません。'}
    return {**out, 'available': True, 'charts': found,
            'note': '気象庁防災情報XML（地上実況図・地上予想図）の値です。移動は実況図の時刻のもので、予想図には移動の記載がありません。海域と地域の名前（area）は気象庁の予報用語、位置（where）は経路のいちばん近い所から見た方角と距離です。'}


def told(document, count=SHOWN, ahead=SHOWN):
    """Sentences for the video: the nearest systems now (count), and in the forecast chart when there is one (ahead)."""
    held = next((f for f in document['facts'] if f['id'] == 'pressure' and f['available']), None)
    out = []
    for chart in held['charts'] if held else []:
        name = f"{chart['time_jst']}の{'予想図' if chart['forecast'] else '地上天気図'}では、"
        for s in chart['systems'][:ahead if chart['forecast'] else count]:
            what = (f"中心の気圧が{s['pressure_hpa']}hPaの" if s['pressure_hpa'] else '') + s['kind']
            how = {None: 'があります', 'ほとんど停滞': 'があり、ほとんど停滞しています'}.get(s['moving'], f"があり、{s['moving']}{'で' if s['speed_kt'] else ''}進んでいます")
            out.append(f"{name}{'経路に近い' if s['km'] < NEAR_KM else ''}{s['area']}に、{what}{how}。")
            name = ''
        if not chart['systems']:
            out.append(f'{name}高気圧・低気圧の中心の記載がありません。')
    return out
