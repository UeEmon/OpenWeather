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

from . import charts, collector, flight, taf
from .forecaster import changed

CHART_SECONDS = 170  # how long the answer about the charts of one document is kept
_seen, _lock = {}, threading.Lock()


def head(url):
    """When the file at this address changed (epoch seconds), or None when the server does not say."""
    request = urllib.request.Request(url, headers={'User-Agent': collector.USER_AGENT}, method='HEAD')
    with urllib.request.urlopen(request, timeout=10) as response:
        stamp = response.headers.get('Last-Modified')
    return email.utils.parsedate_to_datetime(stamp).timestamp() if stamp else None


def reports(document, read):
    """METAR, TAF, SIGMET and NOTAM files that came after the document. major: more than a routine report in the same category."""
    old, metar, forecast = document['facts'], read('metar'), read('taf')
    new = [flight.metar_fact(f['station'], metar) for f in old if f['type'] == 'METAR']
    new += [flight.taf_facts('', f['station'], document['request']['eta'], forecast)[0] for f in old if f['type'] == 'TAF']
    for way in (document, document.get('back')):
        if way:
            plan = document['request'] if way is document else document['request']['return']
            new += flight.sigmet_facts(read('sigmet'), way['route'], flight.epoch(plan['etd']), flight.epoch(plan['eta']), plan.get('altitude_ft'))
    category = lambda facts, i: next(((f.get('decoded') or {}).get('category') for f in facts if f['id'] == i), None)
    out = [{**c, 'major': c['type'] != 'METAR' or category(old, c['id']) != category(new, c['id'])} for c in changed(old, new)]
    for c in out:
        c['name'] = f"{c['type']} {c['station'] or ''}".strip()
    notams = read('notam')
    if notams and 'notam_at' in document and notams['fetched_at'] != document['notam_at']:
        out.append({'id': 'notam', 'type': 'NOTAM', 'name': '入れ直したNOTAMのファイル', 'raw': None, 'major': True})
    return out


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
