"""METAR, TAF and international SIGMET from the NOAA/NWS Aviation Weather Center Data API.

Server-side only: the API does not allow CORS, limits clients to 100 requests/minute
and asks for a custom User-Agent. Each collection is one request for all configured
Japanese stations (or one global SIGMET request filtered by FIR), so the collector
stays far below the limit.
"""
import datetime as dt
import json
import re
import urllib.parse
import urllib.request

BASE = 'https://aviationweather.gov/api/data/'
KINDS = {'aviation-metar', 'aviation-taf', 'aviation-isigmet'}
ENDPOINT = {'aviation-metar': 'metar', 'aviation-taf': 'taf', 'aviation-isigmet': 'isigmet'}
USER_AGENT = 'Umibiyori-Collector/1.0 (aviation briefing; server-side scheduled collection)'
ICAO = re.compile(r'^[A-Z]{4}$')
LIMIT = 4 * 1024 * 1024
METAR_HOURS = 2
METAR_MAX_AGE = 3 * 3600
COMMON = {
    'official_briefing': False,
    'notice': '参考情報。運航判断・飛行計画には航空局・気象庁の正式な航空気象情報（MetAir等）で確認すること。',
    'transformation': 'AWC Data APIのJSONを海日和が対象空港・FIRで抽出。電文原文と提供元の解読値は変更しない。',
}


def stations(source):
    codes = source.get('stations', [])
    if not codes or len(codes) > 80 or not all(isinstance(c, str) and ICAO.match(c) for c in codes):
        raise ValueError('invalid station list')
    return codes


def firs(source):
    codes = source.get('fir_ids', [])
    if not codes or not all(isinstance(c, str) and ICAO.match(c) for c in codes):
        raise ValueError('invalid FIR list')
    return codes


def url(kind, source):
    # Only documented parameters: the API rejects undocumented ones with HTTP 400.
    if kind == 'aviation-isigmet':
        params = {'format': 'json'}
    else:
        params = {'ids': ','.join(stations(source)), 'format': 'json'}
        if kind == 'aviation-metar':
            params['hours'] = str(METAR_HOURS)
    return BASE + ENDPOINT[kind] + '?' + urllib.parse.urlencode(params, safe=',')


def decode(raw):
    """204 No Content (valid request, nothing to return) arrives as an empty body."""
    if not raw.strip():
        return []
    data = json.loads(raw)
    if isinstance(data, dict) and data.get('status') == 'error':
        raise ValueError('upstream error')
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError('unexpected AWC response shape')
    return data


def epoch(value):
    if type(value) is not int:
        raise ValueError('missing time')
    return value


def iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def parse_metar(items, source, now):
    wanted = stations(source)
    reports = []
    for item in items:
        if item.get('icaoId') not in wanted or not isinstance(item.get('rawOb'), str):
            continue
        observed = epoch(item.get('obsTime'))
        if observed > now + 600:
            continue
        reports.append({**item, 'obsTimeIso': iso(observed)})
    reports.sort(key=lambda r: (r['icaoId'], -r['obsTime']))
    latest = {}
    for report in reports:
        latest.setdefault(report['icaoId'], report)
    if not reports:
        raise ValueError('no METAR for configured stations')
    if min(now - r['obsTime'] for r in latest.values()) > METAR_MAX_AGE:
        raise ValueError('no recent METAR')
    return {'stations_requested': wanted, 'latest': latest, 'reports': reports,
            'stations_without_report': [s for s in wanted if s not in latest],
            'lookback_hours': METAR_HOURS,
            'scope': f'過去{METAR_HOURS}時間のMETAR/SPECI。報告のない空港は欠測として扱い、補完しない。', **COMMON}


def parse_taf(items, source, now):
    wanted = stations(source)
    forecasts = {}
    for item in items:
        code = item.get('icaoId')
        if code not in wanted or not isinstance(item.get('rawTAF'), str):
            continue
        valid_from, valid_to = epoch(item.get('validTimeFrom')), epoch(item.get('validTimeTo'))
        if valid_to <= now or valid_to <= valid_from:
            continue
        previous = forecasts.get(code)
        if previous is None or item.get('issueTime', '') > previous.get('issueTime', ''):
            forecasts[code] = {**item, 'validFromIso': iso(valid_from), 'validToIso': iso(valid_to)}
    return {'stations_requested': wanted, 'forecasts': forecasts,
            'stations_without_taf': [s for s in wanted if s not in forecasts],
            'scope': '各空港の最新の有効期間内TAF。TAFが返されない空港は「発表なし」と断定しない。', **COMMON}


def parse_isigmet(items, source, now):
    wanted = firs(source)
    sigmets = []
    for item in items:
        if item.get('firId') not in wanted or not isinstance(item.get('rawSigmet'), str):
            continue
        valid_from, valid_to = epoch(item.get('validTimeFrom')), epoch(item.get('validTimeTo'))
        if valid_to <= now:
            continue
        coords = item.get('coords')
        if not isinstance(coords, list) or not all(
                isinstance(c, dict) and isinstance(c.get('lat'), (int, float)) and isinstance(c.get('lon'), (int, float))
                and -90 <= c['lat'] <= 90 and -180 <= c['lon'] <= 180 for c in coords):
            coords = []
        sigmets.append({**item, 'coords': coords, 'validFromIso': iso(valid_from), 'validToIso': iso(valid_to)})
    sigmets.sort(key=lambda s: (s['firId'], s['validTimeFrom']))
    return {'fir_ids': wanted, 'sigmets': sigmets, 'count': len(sigmets),
            'scope': 'AWCが受信した対象FIRの国際SIGMET。0件でもSIGMETが発表されていないことの保証ではない。',
            'coordinates': 'lat/lon（度、WGS84）。geomがAREA以外や座標欠落時は空配列。', **COMMON}


PARSERS = {'aviation-metar': parse_metar, 'aviation-taf': parse_taf, 'aviation-isigmet': parse_isigmet}


def parse(kind, raw, source, now=None):
    now = int(dt.datetime.now(dt.timezone.utc).timestamp()) if now is None else int(now)
    return PARSERS[kind](decode(raw), source, now)


def fetch(kind, source):
    req = urllib.request.Request(url(kind, source), headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=25) as response:
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('response too large')
    return parse(kind, raw, source)
