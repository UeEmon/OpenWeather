"""Scheduled collection from the NOAA/NWS Aviation Weather Center Data API, and of navigational warnings from 海しる.

Server-side only: the API does not allow CORS, limits clients to 100 requests a
minute and asks for a custom User-Agent. One request covers every station, so
the collector stays far below the limit. Raw text and the provider's decoded
values are kept unchanged; a station without a report stays missing.
"""
import datetime as dt
import json
import logging
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import navwarn
from .places import STATIONS
from .store import SOURCES

BASE = 'https://aviationweather.gov/api/data/'
USER_AGENT = 'CAVOK-Collector/2.0 (aviation weather outlook; server-side scheduled collection)'
LIMIT = 4 * 1024 * 1024
METAR_HOURS, METAR_MAX_AGE = 2, 3 * 3600
AIREPORT_CENTER, AIREPORT_NM, AIREPORT_HOURS = 'RJTT', 900, 8
# Only documented parameters: the API rejects others with HTTP 400.
PARAMS = {
    'metar': ('metar', {'ids': ','.join(STATIONS), 'hours': METAR_HOURS}),
    'taf': ('taf', {'ids': ','.join(STATIONS)}),
    'sigmet': ('isigmet', {}),
    'aireport': ('pirep', {'id': AIREPORT_CENTER, 'distance': AIREPORT_NM, 'age': AIREPORT_HOURS}),
}


def url(kind):
    endpoint, params = PARAMS[kind]
    return BASE + endpoint + '?' + urllib.parse.urlencode({**params, 'format': 'json'}, safe=',')


def decode(raw):
    """204 No Content (valid request, nothing to return) arrives as an empty body."""
    if not raw.strip():
        return []
    data = json.loads(raw)
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError('unexpected AWC response shape')
    return data


def epoch(value):
    if type(value) is not int:
        raise ValueError('missing time')
    return value


def iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def point_ok(p):
    return (isinstance(p, dict) and isinstance(p.get('lat'), (int, float)) and isinstance(p.get('lon'), (int, float))
            and -90 <= p['lat'] <= 90 and -180 <= p['lon'] <= 180)


def parse_metar(items, now):
    latest = {}
    for item in items:
        code = item.get('icaoId')
        if code not in STATIONS or not isinstance(item.get('rawOb'), str) or epoch(item.get('obsTime')) > now + 600:
            continue
        if code not in latest or item['obsTime'] > latest[code]['obsTime']:
            latest[code] = {**item, 'obsTimeIso': iso(item['obsTime'])}
    if not latest or min(now - r['obsTime'] for r in latest.values()) > METAR_MAX_AGE:
        raise ValueError('no recent METAR')
    return {'latest': latest}


def parse_taf(items, now):
    forecasts = {}
    for item in items:
        code = item.get('icaoId')
        if code not in STATIONS or not isinstance(item.get('rawTAF'), str):
            continue
        start, end = epoch(item.get('validTimeFrom')), epoch(item.get('validTimeTo'))
        if end <= now or end <= start:
            continue
        if code not in forecasts or item.get('issueTime', '') > forecasts[code].get('issueTime', ''):
            forecasts[code] = {**item, 'validFromIso': iso(start), 'validToIso': iso(end)}
    return {'forecasts': forecasts}


def parse_sigmet(items, now):
    firs, found = SOURCES['sigmet']['fir_ids'], []
    for item in items:
        if item.get('firId') not in firs or not isinstance(item.get('rawSigmet'), str):
            continue
        start, end = epoch(item.get('validTimeFrom')), epoch(item.get('validTimeTo'))
        if end <= now:
            continue
        coords = item.get('coords')
        if not isinstance(coords, list) or not all(point_ok(c) for c in coords):
            coords = []
        found.append({**item, 'coords': coords, 'validFromIso': iso(start), 'validToIso': iso(end)})
    return {'sigmets': sorted(found, key=lambda s: (s['firId'], s['validTimeFrom']))}


def parse_aireport(items, now):
    found = [{**i, 'obsTimeIso': iso(i['obsTime'])} for i in items
             if isinstance(i.get('rawOb'), str) and type(i.get('obsTime')) is int and i['obsTime'] <= now + 600 and point_ok(i)]
    return {'reports': sorted(found, key=lambda i: -i['obsTime'])}


PARSERS = {'metar': parse_metar, 'taf': parse_taf, 'sigmet': parse_sigmet, 'aireport': parse_aireport}


def download(address, timeout=25, **headers):
    request = urllib.request.Request(address, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json', **headers})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('response too large')
    return raw


def collect(store, kind, get=download):
    try:
        if kind == 'navwarn':
            key = {'Ocp-Apim-Subscription-Key': store.key(kind) or navwarn.TRIAL}
            store.save(kind, navwarn.fetch(lambda address: get(address, **key), int(time.time())))
        else:
            store.save(kind, PARSERS[kind](decode(get(url(kind))), int(time.time())))
        return True
    except Exception as exc:  # one failing source must not stop the others
        code, headers = getattr(exc, 'code', None), getattr(exc, 'headers', None)
        retry = (headers.get('Retry-After') or '') if headers else ''
        error = type(exc).__name__ + (f' {code}' if code else '')
        store.fail(kind, error, int(retry) if retry.isdigit() else 0)
        logging.warning('collection failed kind=%s error=%s', kind, error)
        return False


def freshen(store, seconds):
    """Ask at once for everything older than this. A slow answer must not hold up a briefing, so the wait is short."""
    kinds = store.older(seconds)
    if kinds:
        with ThreadPoolExecutor(len(kinds)) as pool:
            list(pool.map(lambda kind: collect(store, kind, lambda address, **headers: download(address, 8, **headers)), kinds))


def loop(store, stop):
    while not stop.is_set():
        try:
            for kind in store.due():
                collect(store, kind)
        except Exception:
            logging.exception('collection loop')
        stop.wait(10)
