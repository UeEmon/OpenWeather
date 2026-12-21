"""Collect the facts a briefing is allowed to talk about.

Every fact keeps the provider's original text (raw) so that the video can show
it next to the AI narration. Nothing here invents or fills missing values: a
dataset that is not available becomes an explicit "unavailable" fact.
"""
import datetime as dt
import json
import math
import re
import urllib.error
import urllib.request

import taf_judge

ICAO = re.compile(r'^[A-Z]{4}$')
MAX_WAYPOINTS = 20
NEAR_KM = 150
EARTH_KM = 6371.0
NOT_CONNECTED = {
    'notam': ('NOTAM', 'NOTAMは未接続です（SWIM・FAA NOTAM APIの利用申請待ち）。AIS Japan等の正式な情報で必ず確認してください。'),
    'navwarn': ('航行警報', '航行警報は未接続です（海しる APIの利用申請待ち）。海上保安庁の航行警報を必ず確認してください。'),
}


class RequestError(ValueError):
    """The user's request cannot be briefed (bad input or missing airport data)."""


def validate_request(data):
    if not isinstance(data, dict):
        raise RequestError('JSONオブジェクトで指定してください。')
    unknown = set(data) - {'departure', 'arrival', 'waypoints', 'sea_area', 'etd', 'eta'}
    if unknown:
        raise RequestError('不明な項目: ' + ', '.join(sorted(unknown)))
    req = {}
    for key in ('departure', 'arrival'):
        code = str(data.get(key, '')).strip().upper()
        if not ICAO.match(code):
            raise RequestError(f'{key}は4文字のICAOコードで指定してください。')
        req[key] = code
    points = data.get('waypoints') or []
    if not isinstance(points, list) or len(points) > MAX_WAYPOINTS:
        raise RequestError(f'経由地点は最大{MAX_WAYPOINTS}点です。')
    req['waypoints'] = []
    for i, p in enumerate(points):
        try:
            lat, lon = float(p['lat']), float(p['lon'])
        except (TypeError, KeyError, ValueError):
            raise RequestError(f'経由地点{i + 1}の緯度・経度が不正です。') from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise RequestError(f'経由地点{i + 1}の緯度・経度が範囲外です。')
        name = str(p.get('name') or f'WP{i + 1}')[:20]
        req['waypoints'].append({'lat': lat, 'lon': lon, 'name': name})
    sea = data.get('sea_area')
    if sea not in (None, ''):
        if not isinstance(sea, str) or not re.match(r'^[a-z0-9_-]{1,40}$', sea):
            raise RequestError('sea_areaが不正です。')
        req['sea_area'] = sea
    times = {}
    for key in ('etd', 'eta'):
        value = data.get(key)
        if value in (None, ''):
            continue
        try:
            parsed = dt.datetime.fromisoformat(str(value))
        except ValueError:
            raise RequestError(f'{key}はISO 8601形式（例 2026-12-10T21:00+09:00）で指定してください。') from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=taf_judge.JST)
        parsed = parsed.astimezone(taf_judge.JST)  # slides and narration print this clock time as JST
        times[key] = parsed
        req[key] = parsed.isoformat(timespec='minutes')
    if len(times) == 2 and times['eta'] <= times['etd']:
        raise RequestError('到着予定は出発予定より後の時刻にしてください。')
    return req


def get_json(base, path, timeout=10):
    try:
        with urllib.request.urlopen(base.rstrip('/') + path, timeout=timeout) as r:
            return json.loads(r.read(8 * 1024 * 1024))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def haversine(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH_KM * math.asin(math.sqrt(min(1.0, h)))


def interpolate(a, b, f):
    """Great-circle interpolation between (lat, lon) points."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = haversine(a, b) / EARTH_KM
    if d < 1e-9:
        return a
    s1, s2 = math.sin((1 - f) * d) / math.sin(d), math.sin(f * d) / math.sin(d)
    x = s1 * math.cos(la1) * math.cos(lo1) + s2 * math.cos(la2) * math.cos(lo2)
    y = s1 * math.cos(la1) * math.sin(lo1) + s2 * math.cos(la2) * math.sin(lo2)
    z = s1 * math.sin(la1) + s2 * math.sin(la2)
    return (math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x)))


def densify(points, step_km=20):
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        n = max(1, math.ceil(haversine(a, b) / step_km))
        out += [interpolate(a, b, i / n) for i in range(1, n + 1)]
    return out


def inside(point, polygon):
    lat, lon = point
    hit = False
    for (a_lat, a_lon), (b_lat, b_lon) in zip(polygon, polygon[1:] + polygon[:1]):
        if (a_lat > lat) != (b_lat > lat) and lon < (b_lon - a_lon) * (lat - a_lat) / (b_lat - a_lat) + a_lon:
            hit = not hit
    return hit


def sigmet_relation(coords, route):
    if len(coords) < 3:
        return 'no_geometry'
    polygon = [(c['lat'], c['lon']) for c in coords]
    if any(inside(p, polygon) for p in route):
        return 'crosses'
    edge = densify(polygon + polygon[:1], 30)
    if min(haversine(p, q) for p in route[::3] for q in edge) <= NEAR_KM:
        return 'near'
    return None


def airport(code, metar, taf):
    for item in ((metar or {}).get('latest', {}).get(code), (taf or {}).get('forecasts', {}).get(code)):
        if item and isinstance(item.get('lat'), (int, float)) and isinstance(item.get('lon'), (int, float)):
            return {'icao': code, 'lat': item['lat'], 'lon': item['lon'], 'name': item.get('name') or code}
    return None


def jst(iso):
    if not iso:
        return None
    t = dt.datetime.fromisoformat(iso.replace('Z', '+00:00'))
    return t.astimezone(dt.timezone(dt.timedelta(hours=9))).strftime('%m/%d %H:%M JST')


def metar_fact(code, metar):
    item = (metar or {}).get('latest', {}).get(code)
    if not item:
        why = '未取得' if metar is None else '過去2時間に報告なし（欠測扱い・補完しない）'
        return {'id': f'metar:{code}', 'type': 'METAR', 'station': code, 'available': False, 'raw': None, 'note': why}
    keys = ('wdir', 'wspd', 'wgst', 'visib', 'wxString', 'clouds', 'temp', 'dewp', 'altim', 'fltCat')
    return {'id': f'metar:{code}', 'type': 'METAR', 'station': code, 'available': True, 'raw': item['rawOb'],
            'time': item.get('obsTimeIso'), 'time_jst': jst(item.get('obsTimeIso')),
            'decoded': {k: item[k] for k in keys if item.get(k) not in (None, '')}}


def taf_fact(code, taf):
    item = (taf or {}).get('forecasts', {}).get(code)
    if not item:
        why = '未取得' if taf is None else '有効なTAFを取得できず（発表なしとは断定しない）'
        return {'id': f'taf:{code}', 'type': 'TAF', 'station': code, 'available': False, 'raw': None, 'note': why}
    return {'id': f'taf:{code}', 'type': 'TAF', 'station': code, 'available': True, 'raw': item['rawTAF'],
            'time': item.get('issueTime'), 'valid': f"{jst(item.get('validFromIso'))}〜{jst(item.get('validToIso'))}"}


def taf_judgement(role, code, when, taf):
    """TAF at the planned time. The time is never estimated: without it there is no judgement."""
    fact = {'id': f'tafjudge:{role}', 'type': 'TAF判定', 'station': code, 'role': role, 'raw': None}
    item = (taf or {}).get('forecasts', {}).get(code)
    if not when:
        name = '出発' if role == 'departure' else '到着'
        return {**fact, 'available': False, 'note': f'{name}予定時刻の入力がないため、TAFの時刻判定はしていません。'}
    if not item:
        return {**fact, 'available': False, 'note': 'TAFを取得できていないため、時刻判定はしていません。'}
    return {**fact, **taf_judge.judge(item, when)}


def gather(api_base, req, fetch=get_json):
    metar = fetch(api_base, '/api/v1/aviation-metar')
    taf = fetch(api_base, '/api/v1/aviation-taf')
    isigmet = fetch(api_base, '/api/v1/aviation-isigmet')
    airports = {}
    for role in ('departure', 'arrival'):
        info = airport(req[role], metar, taf)
        if not info:
            raise RequestError(f'{req[role]}の位置を取得できません。収集対象の空港か、METAR/TAFの収集状況を確認してください。')
        airports[role] = info
    corners = [(airports['departure']['lat'], airports['departure']['lon'])]
    corners += [(w['lat'], w['lon']) for w in req['waypoints']]
    corners.append((airports['arrival']['lat'], airports['arrival']['lon']))
    route = densify(corners)
    facts = []
    for role in ('departure', 'arrival'):
        when = req.get('etd' if role == 'departure' else 'eta')
        facts += [metar_fact(req[role], metar), taf_fact(req[role], taf), taf_judgement(role, req[role], when, taf)]
    sigmets = []
    if isigmet is None:
        facts.append({'id': 'sigmet:none', 'type': 'SIGMET', 'available': False, 'raw': None, 'note': '国際SIGMETを取得できません。'})
    else:
        for item in isigmet.get('sigmets', []):
            relation = sigmet_relation(item.get('coords') or [], route)
            if relation is None:
                continue
            fact = {'id': f'sigmet:{len(sigmets)}', 'type': 'SIGMET', 'available': True, 'raw': item['rawSigmet'],
                    'relation': relation, 'fir': item.get('firId'), 'hazard': item.get('hazard'),
                    'qualifier': item.get('qualifier'), 'base_ft': item.get('base'), 'top_ft': item.get('top'),
                    'valid': f"{jst(item.get('validFromIso'))}〜{jst(item.get('validToIso'))}",
                    'coords': [[c['lat'], c['lon']] for c in item.get('coords') or []]}
            sigmets.append(fact)
        facts += sigmets
        if not sigmets:
            facts.append({'id': 'sigmet:none', 'type': 'SIGMET', 'available': True, 'raw': None,
                          'note': '経路付近（約150km以内）に該当する国際SIGMETは収集データにありません。発表がないことの保証ではありません。'})
    sea = None
    if req.get('sea_area'):
        areas = fetch(api_base, '/api/v1/areas') or {}
        area = areas.get(req['sea_area'])
        if not area:
            raise RequestError('指定の海域が見つかりません。')
        marine = fetch(api_base, f"/api/v1/marine?area={req['sea_area']}")
        weather = fetch(api_base, f"/api/v1/weather?area={req['sea_area']}")
        sea = {'id': 'sea', 'type': '海域', 'name': area['name'], 'lat': area['lat'], 'lon': area['lon'],
               'available': bool(marine or weather), 'raw': None}
        cur_m, cur_w = (marine or {}).get('current') or {}, (weather or {}).get('current') or {}
        values = {'有義波高 m': cur_m.get('wave_height'), '波周期 秒': cur_m.get('wave_period'),
                  '波向 °': cur_m.get('wave_direction'), '海面水温 °C': cur_m.get('sea_surface_temperature'),
                  '気温 °C': cur_w.get('temperature_2m'), '風速 m/s': cur_w.get('wind_speed_10m'),
                  '降水量 mm': cur_w.get('precipitation')}
        sea['values'] = {k: v for k, v in values.items() if isinstance(v, (int, float))}
        sea['time'] = cur_m.get('time') or cur_w.get('time')
        sea['raw'] = ' / '.join(f'{k} {v}' for k, v in sea['values'].items()) or None
        sea['note'] = 'Open-Meteoの海洋・気象モデル推定値（観測値ではない）。海域代表点の値。'
        facts.append(sea)
    for key, (label, note) in NOT_CONNECTED.items():
        facts.append({'id': key, 'type': label, 'available': False, 'raw': None, 'note': note})
    return {'request': req, 'airports': airports, 'route': [list(p) for p in route], 'corners': [list(p) for p in corners],
            'distance_nm': round(sum(haversine(a, b) for a, b in zip(corners, corners[1:])) / 1.852),
            'sea': sea, 'facts': facts,
            'collected_at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}


def focus_options(bundle):
    options = ['route', 'airport:departure', 'airport:arrival']
    options += [f['id'] for f in bundle['facts'] if f['type'] == 'SIGMET' and f.get('coords')]
    if bundle.get('sea'):
        options.append('sea')
    return options
