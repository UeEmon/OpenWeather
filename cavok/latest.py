"""What was published after a document was made: reports, forecasts, NOTAM files and charts.

Nothing here uses an AI or the wind model. A chart is only asked for its time of
change (HEAD), so a look at one flight costs the publisher almost nothing.
"""
import datetime as dt
import email.utils
import json
import logging
import threading
import time
import urllib.error
import urllib.request

from . import charts, collector, flight, navwarn, notam, taf
from .forecaster import changed

CHART_SECONDS = 170  # how long the answer about the charts of one document is kept
AROUND_HOURS = 3  # a forecast that says the same for the planned time and this long before and after it is no reason to write again
WIND_KT, WIND_DEG = 10, 60  # smaller changes of the wind are only shown; the usual criteria for amending a TAF
SAME = '予定時刻と前後3時間の予報は、資料を作ったときから変わっていません（風の小さな違いを除く）。'
_seen, _lock = {}, threading.Lock()


def head(url):
    """When the file at this address changed (epoch seconds), or None when the server does not say."""
    request = urllib.request.Request(url, headers={'User-Agent': collector.USER_AGENT}, method='HEAD')
    with urllib.request.urlopen(request, timeout=10) as response:
        stamp = response.headers.get('Last-Modified')
    return email.utils.parsedate_to_datetime(stamp).timestamp() if stamp else None


def same_weather(old, new, times):
    """Do two TAFs (AWC items) say the same for these times? Visibility, ceiling, weather and wind shear exactly, the wind within the limits above.

    The lowest category of the changes before and after the planned time, which the attention points name, has to be the same too.
    """
    if not times:
        return False
    for t in sorted({t + h * 3600 for t in times for h in range(-AROUND_HOURS, AROUND_HOURS + 1)}):
        a, b = (taf.judge(item, dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()) for item in (old, new))
        if t in times and not (a['available'] and b['available']):
            return False
        if not (a['available'] and b['available']):
            continue  # the start or the end of a period of validity
        if t in times and a['worst_overall']['category'] != b['worst_overall']['category']:
            return False
        if a['limits'] != b['limits'] or len(a['at_time']) != len(b['at_time']):
            return False
        if any(a['worst_at_time'][k] != b['worst_at_time'][k] for k in ('category', 'severity', 'visibility', 'ceiling', 'cb')) or set(a['worst_at_time']['weather']) != set(b['worst_at_time']['weather']):
            return False
        if abs((a['worst_at_time']['max_wind_kt'] or 0) - (b['worst_at_time']['max_wind_kt'] or 0)) >= WIND_KT:
            return False
        for x, y in zip(a['at_time'], b['at_time']):
            if any(x.get(k) != y.get(k) for k in ('visibility', 'ceiling', 'wind_shear')) or x.get('weather', '') != y.get('weather', ''):
                return False
            v, w = x.get('wind'), y.get('wind')
            if (v is None) != (w is None):
                return False
            if v and max(v['speed_kt'], w['speed_kt']) >= WIND_KT and v['dir'] != w['dir']:
                if not (isinstance(v['dir'], int) and isinstance(w['dir'], int)) or abs((v['dir'] - w['dir'] + 180) % 360 - 180) >= WIND_DEG:
                    return False
    return True


def times_at(document, station):
    """When this flight is at the places judged with the forecast of this station (epoch seconds)."""
    out = set()
    for role, a in document['airports'].items():
        if station in (a['icao'], a.get('near', {}).get('taf', {}).get('icao')):
            out |= set(flight.during(flight.epoch(a['at']), flight.epoch(a['until']))) if 'until' in a else {flight.epoch(a['at'])}
    return {int(t) for t in out}


def reports(document, read):
    """METAR, TAF, SIGMET, NOTAM files and navigational warnings that came after the document. major: it can change what the document says about this flight."""
    old, metar, forecast = document['facts'], read('metar'), read('taf')
    new = [flight.metar_fact(f['station'], metar) for f in old if f['type'] == 'METAR']
    new += [flight.taf_facts('', f['station'], document['request']['eta'], forecast)[0] for f in old if f['type'] == 'TAF']
    for way in (document, document.get('back')):
        if way:
            plan = document['request'] if way is document else document['request']['return']
            new += flight.sigmet_facts(read('sigmet'), way['route'], flight.epoch(plan['etd']), flight.epoch(plan['eta']), plan.get('altitude_ft'))
    then, now = document.get('tafs') or {}, (forecast or {}).get('forecasts') or {}
    category = lambda facts, i: next(((f.get('decoded') or {}).get('category') for f in facts if f['id'] == i), None)
    out = [{**c, 'major': c['type'] != 'METAR' or category(old, c['id']) != category(new, c['id'])} for c in changed(old, new)]
    for c in out:
        c['name'] = f"{c['type']} {c['station'] or ''}".strip()
        if c['type'] == 'TAF' and c['station'] in then and c['station'] in now and same_weather(then[c['station']], now[c['station']], times_at(document, c['station'])):
            c.update(major=False, note=SAME)
        if c['type'] == 'SIGMET':  # one for another time or altitude is only shown
            c['major'] = any(f['in_time'] and f['at_altitude'] is not False for f in new if f['type'] == 'SIGMET' and f.get('raw') == c['raw'])
    notams = read('notam')
    if notams and 'notam_at' in document and notams['fetched_at'] != document['notam_at']:
        out.append({'id': 'notam', 'type': 'NOTAM', 'name': '入れ直したNOTAMのファイル', 'raw': None, 'major': notams_differ(document, notams)})
    warned = read('navwarn')
    # They are fetched every hour, so only a change for this flight is worth a word.
    if warned and 'navwarn_at' in document and warned['fetched_at'] != document['navwarn_at'] and navwarns_differ(document, warned, notams):
        out.append({'id': 'navwarn', 'type': '航行警報', 'name': 'この飛行にかかる航行警報の変更', 'raw': None, 'major': True})
    return out


def navwarns_differ(document, data, notams):
    listed = navwarn.brief(data, flight.ways_flown(document), (notams or {}).get('notams'))[0]
    return {(w['number'], w['raw']) for w in listed} != {(w['number'], w['raw']) for w in document.get('navwarns') or []}


def notams_differ(document, data):
    """Does the new file change which NOTAMs touch this flight, or what they say?"""
    line = [p for way in (document, document.get('back')) if way for p in way['route']]
    stops = {r: (a['icao'], flight.ROLES[r]) for r, a in document['airports'].items() if 'until' in a and a['kind'] != 'point'}
    listed = notam.brief(data, document['request'], line, stops=stops)[0]
    return {(n['number'], n['raw']) for n in listed} != {(n['number'], n['raw']) for n in document.get('notams') or []}


def newer_charts(document, now, get=charts.http_get, ask=head):
    """Charts of the document that have a later issue now. Satellite and radar change every few minutes and are left out."""
    held, times, out = {c['id']: c for c in document['charts']}, {}, []
    made = flight.epoch(document['collected_at'])
    for chart in charts.plan(document, now, get):
        have = held.get(chart['id'])
        if not have or 'spot' in chart or 'candidates' not in chart or 'issued' not in have and have['available']:
            continue
        for url, base, valid in chart['candidates'][:6]:
            if url not in times:
                try:
                    times[url] = ask(url)
                except urllib.error.HTTPError as exc:
                    if exc.code != 404:
                        raise
                    times[url] = False
            if times[url] is False:
                continue
            if found := charts.settle(chart, times[url], base, valid):
                if found[0] and found[0] > (have['issued'] or 0 if have['available'] else made):
                    out.append({'id': chart['id'], 'type': '気象図', 'name': chart['name'], 'raw': None, 'issued_jst': taf.label(found[0]), 'major': True})
                break
    return out


def check(did, document, store, now=None):
    """{'at': when the reports were asked for, 'changes': [...], 'missed': what could not be checked}"""
    now = now or time.time()
    collector.freshen(store, 150)
    out, missed = reports(document, store.read), []
    states = store.status()
    if any(states[k]['state'] != 'ok' for k in ('metar', 'taf', 'sigmet')):
        missed.append('電文')
    with _lock:
        for key in [k for k, v in _seen.items() if now - v[0] > CHART_SECONDS]:
            del _seen[key]
        kept = _seen.get(did)
    if not kept:
        try:
            kept = (now, newer_charts(document, now))
            with _lock:
                _seen[did] = kept
        except (OSError, ValueError, KeyError) as exc:
            logging.warning('charts not checked: %s', type(exc).__name__)
            missed.append('気象図')
    return {'at': dt.datetime.fromtimestamp(now, taf.JST).isoformat(timespec='seconds'), 'changes': out + (kept[1] if kept else []), 'missed': missed}
